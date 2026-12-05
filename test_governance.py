"""v5 feature-switch governance (docs/28-governance.md).

Governance can only switch on the shield pool / private staking pools, pause or resume their deposits, or record a text proposal.
Votes are weighted by bonded stake = min(bonded at the proposal, bonded at the end of voting); a delegator's own vote overrides its
validator's. A passed feature proposal needs miner signalling and then switches on after a delay. Withdrawals are never paused."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.governance import proposals as G
from artcoin.validator import registry as registry_mod
from artcoin.validator.registry import ValidatorInfo
from artcoin.wallet.wallet import Wallet

ART = 10 ** 8
ZERO = "0" * 64


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    RegtestConfig.apply()
    monkeypatch.setattr(registry_mod, "MIN_ACTIVE_BLOCKS", 0)
    monkeypatch.setattr(C, "FEATURE_GOVERNANCE", True)
    monkeypatch.setattr(C, "SHIELD_ACTIVATION_HEIGHT", 1)
    monkeypatch.setattr(C, "SPOOL_ACTIVATION_HEIGHT", 1)
    monkeypatch.setattr(C, "GOV_MIN_VALIDATORS", 2)
    monkeypatch.delenv("ARTCOIN_SIGNAL", raising=False)
    yield


def _mine(bc, who, n=1):
    for _ in range(n):
        ok, msg = bc.submit_block(mine_instant(bc, who))
        assert ok, msg


def _send(bc, tx, who):
    """Put `tx` in the next block (mined by `who`); returns (ok, msg) of the mempool admission."""
    ok, msg = bc.add_transaction(tx)
    if ok:
        _mine(bc, who)
    return ok, msg


def _setup(n_blocks=8):
    bc = Blockchain(testnet=True)
    m = Wallet("govminer")
    _mine(bc, m.address, n_blocks)
    a, b, d = Wallet("gov-a"), Wallet("gov-b"), Wallet("gov-d")
    for w, n in ((a, 3), (b, 3), (d, 1)):             # coins for fees (the stake injected below is locked out of them)
        _mine(bc, w.address, n)
    reg = bc.registry
    reg.validators[a.address] = ValidatorInfo(address=a.address, stake=100.0, nft_ids=[], nft_boost=0, registered_at=0, ema_bond=100.0)
    reg.validators[b.address] = ValidatorInfo(address=b.address, stake=80.0, nft_ids=[], nft_boost=0, registered_at=0, ema_bond=80.0)
    reg.staker_balances[b.address][d.address] = 30.0          # d delegates 30 of B's 80 (B's own stake: 50)
    return bc, m, a, b, d


def _propose(bc, m, body):
    tx = m.create_action(bc, "gov_propose", ZERO, C.GOV_DEPOSIT, json.dumps(body))
    ok, msg = _send(bc, tx, m.address)
    assert ok, msg
    return tx.tx_hash()


def _vote(bc, m, w, pid, choice):
    ok, msg = _send(bc, w.vote_tx(bc, pid, choice), m.address)
    assert ok, msg


SHIELD_ON = {"kind": "feature", "feature": "shield", "action": "activate", "title": "Switch on the shield pool"}


def _to(bc, m, height):
    while bc.height < height:
        _mine(bc, m.address)


def test_a_feature_stays_off_until_governance_switches_it_on_and_the_whole_life_of_a_proposal():
    bc, m, a, b, d = _setup()
    dep = bc.chain_id and m.create_action(bc, "shield_deposit", ZERO, 1 * ART,
                                          json.dumps({"denom": ART, "pk": "02" + "11" * 32}))
    ok, msg = bc.add_transaction(dep)
    assert not ok and "not been switched on by governance" in msg

    pid = _propose(bc, m, SHIELD_ON)
    p = bc.governance.proposals[pid]
    assert p["status"] == "voting" and p["vote_end"] == p["created"] + C.GOV_VOTING_PERIOD
    assert p["snapshot"] == {"ext": {b.address: {d.address: 30 * ART}}, "own": {a.address: 100 * ART, b.address: 50 * ART}}

    _vote(bc, m, a, pid, "yes")
    _vote(bc, m, b, pid, "no")
    _vote(bc, m, d, pid, "yes")                       # the delegator overrides its validator for its own 30
    _vote(bc, m, b, pid, "no")                        # a repeated vote replaces the earlier one
    _to(bc, m, p["vote_end"])
    p = bc.governance.proposals[pid]                  # (the block state transition works on copies: read the live record)
    assert p["tally"] == {"eligible": 180 * ART, "yes": 130 * ART, "no": 50 * ART, "veto": 0}
    assert p["status"] == "signalling"
    assert int(round(bc.registry.staker_rewards[m.address] * ART)) == C.GOV_DEPOSIT       # deposit refunded (claimable)

    os.environ["ARTCOIN_SIGNAL"] = pid[:16]           # every miner signals
    try:
        _to(bc, m, p["vote_end"] + C.GOV_SIGNAL_WINDOW)
    finally:
        del os.environ["ARTCOIN_SIGNAL"]
    p = bc.governance.proposals[pid]
    assert bc.chain[p["vote_end"] + 1].transactions[0].memo == "gov:" + pid[:16]
    assert p["signals"] == C.GOV_SIGNAL_WINDOW and p["status"] == "scheduled"
    assert p["enact_at"] == p["vote_end"] + C.GOV_ENACT_DELAY

    _to(bc, m, p["enact_at"] - 2)
    assert not bc.governance.feature_active("shield")
    _mine(bc, m.address)                              # block enact_at - 1: the switch applies from block enact_at on
    assert bc.governance.feature_active("shield") and bc.governance.proposals[pid]["status"] == "enacted"
    assert bc.add_transaction(m.create_action(bc, "shield_deposit", ZERO, 1 * ART,
                                              json.dumps({"denom": ART, "pk": "02" + "22" * 32})))[0]


def test_no_miner_signals_means_failed_signal_and_a_cooldown_for_that_switch():
    bc, m, a, b, d = _setup()
    pid = _propose(bc, m, SHIELD_ON)
    _vote(bc, m, a, pid, "yes")
    _vote(bc, m, b, pid, "yes")
    end = bc.governance.proposals[pid]["vote_end"]
    _to(bc, m, end + C.GOV_SIGNAL_WINDOW)
    p = bc.governance.proposals[pid]
    assert p["status"] == "failed_signal" and p["signals"] == 0
    until = bc.governance.cooldown["shield:activate"]
    assert until == p["vote_end"] + C.GOV_SIGNAL_WINDOW + C.GOV_COOLDOWN
    tx = m.create_action(bc, "gov_propose", ZERO, C.GOV_DEPOSIT, json.dumps(SHIELD_ON))
    ok, msg = bc.add_transaction(tx)
    assert not ok and "Cooldown" in msg
    body = {"kind": "feature", "feature": "spool", "action": "activate", "title": "staking pools"}
    assert _propose(bc, m, body)                       # another switch is not affected
    _to(bc, m, until - 1)
    assert _propose(bc, m, SHIELD_ON)                  # from `until` on (the tx sits in block `until`)


def test_quorum_veto_and_rejection_and_who_gets_the_deposit_back():
    bc, m, a, b, d = _setup()
    refunds = lambda: int(round(bc.registry.staker_rewards.get(m.address, 0.0) * ART))
    # quorum: only d (30 of 180 = 16.7 %) votes -> failed_quorum, deposit burned
    p1 = _propose(bc, m, {"kind": "text", "title": "t1", "text": ""})
    _vote(bc, m, d, p1, "yes")
    _to(bc, m, bc.governance.proposals[p1]["vote_end"])
    assert bc.governance.proposals[p1]["status"] == "failed_quorum" and refunds() == 0
    # veto: B (50 own + 30 of its silent delegator) vetoes: 80 of 180 >= 1/3 -> vetoed, burned
    p2 = _propose(bc, m, {"kind": "text", "title": "t2", "text": "x"})
    _vote(bc, m, a, p2, "yes")
    _vote(bc, m, b, p2, "veto")
    _to(bc, m, bc.governance.proposals[p2]["vote_end"])
    pr = bc.governance.proposals[p2]
    assert pr["tally"] == {"eligible": 180 * ART, "yes": 100 * ART, "no": 0, "veto": 80 * ART}
    assert pr["status"] == "vetoed" and refunds() == 0
    # rejection: yes 100 < 2/3 of 180 -> rejected, refunded
    p3 = _propose(bc, m, {"kind": "text", "title": "t3", "text": ""})
    _vote(bc, m, a, p3, "yes")
    _vote(bc, m, b, p3, "no")
    _to(bc, m, bc.governance.proposals[p3]["vote_end"])
    assert bc.governance.proposals[p3]["status"] == "rejected" and refunds() == C.GOV_DEPOSIT
    # a text proposal that passes changes nothing but is refunded
    p4 = _propose(bc, m, {"kind": "text", "title": "t4", "text": ""})
    _vote(bc, m, a, p4, "yes")
    _vote(bc, m, b, p4, "yes")
    _to(bc, m, bc.governance.proposals[p4]["vote_end"])
    assert bc.governance.proposals[p4]["status"] == "passed" and refunds() == 2 * C.GOV_DEPOSIT
    assert not bc.governance.feature_active("shield") and not bc.governance.feature_active("spool")


def test_weight_is_the_smaller_of_the_stake_bonded_at_the_proposal_and_at_the_end():
    bc, m, a, b, d = _setup()
    pid = _propose(bc, m, {"kind": "text", "title": "w", "text": ""})
    late = Wallet("gov-late")
    _mine(bc, late.address)
    reg = bc.registry
    reg.validators[a.address].stake = 120.0           # stake added during the vote does not count
    reg.staker_balances[b.address][d.address] = 10.0  # stake removed during the vote does not count either
    reg.validators[b.address].stake = 60.0
    reg.validators[late.address] = ValidatorInfo(address=late.address, stake=10.0, nft_ids=[], nft_boost=0, registered_at=0, ema_bond=10.0)
    _vote(bc, m, a, pid, "yes")
    _vote(bc, m, late, pid, "no")                     # may vote (bonded now) but was not in the snapshot: weight 0
    _to(bc, m, bc.governance.proposals[pid]["vote_end"])
    t = bc.governance.proposals[pid]["tally"]
    assert t == {"eligible": (100 + 50 + 10) * ART, "yes": 100 * ART, "no": 0, "veto": 0}


def test_pause_stops_deposits_but_never_withdrawals_and_resume_opens_them_again():
    bc, m, a, b, d = _setup()
    bc.governance.features["shield"]["active"] = True
    pid = _propose(bc, m, {"kind": "feature", "feature": "shield", "action": "pause", "title": "pause"})
    _vote(bc, m, a, pid, "yes")
    _vote(bc, m, b, pid, "yes")
    os.environ["ARTCOIN_SIGNAL"] = pid
    try:
        _to(bc, m, bc.governance.proposals[pid]["enact_at"] or bc.governance.proposals[pid]["vote_end"] + C.GOV_ENACT_DELAY)
    finally:
        del os.environ["ARTCOIN_SIGNAL"]
    assert bc.governance.feature_paused("shield")
    assert "paused by governance" in G.feature_problem(bc.governance, "shield_deposit", bc.height + 1)
    assert G.feature_problem(bc.governance, "shield_withdraw", bc.height + 1) is None      # the door out stays open
    ok, msg = bc.add_transaction(m.create_action(bc, "gov_propose", ZERO, C.GOV_DEPOSIT, json.dumps(
        {"kind": "feature", "feature": "shield", "action": "pause", "title": "again"})))
    assert not ok and "already paused" in msg
    assert _propose(bc, m, {"kind": "feature", "feature": "shield", "action": "resume", "title": "resume"})


def test_payload_and_voting_rules(monkeypatch):
    monkeypatch.setattr(C, "ACTION_FAIL_LIMIT", 1000)
    bc, m, a, b, d = _setup()
    bad = [
        ({"kind": "feature", "feature": "shield", "action": "activate"}, "Invalid gov_propose payload"),                 # no title
        ({**SHIELD_ON, "extra": 1}, "Invalid gov_propose payload"),
        ({"kind": "text", "title": "t"}, "Invalid gov_propose payload"),                                                 # no text key
        ({"kind": "law", "title": "t"}, "Invalid gov_propose payload"),
        ({"kind": "text", "title": "", "text": ""}, "Title must be"),
        ({"kind": "text", "title": "x" * 101, "text": ""}, "Title must be"),
        ({"kind": "text", "title": "t", "text": "x" * 1001}, "Text must be"),
        ({"kind": "feature", "feature": "mint", "action": "activate", "title": "t"}, "Unknown feature"),
        ({"kind": "feature", "feature": "shield", "action": "resume", "title": "t"}, "is not paused"),
        ({"kind": "feature", "feature": "spool", "action": "pause", "title": "t"}, "not active"),
    ]
    for body, err in bad:
        ok, msg = bc.add_transaction(m.create_action(bc, "gov_propose", ZERO, C.GOV_DEPOSIT, json.dumps(body)))
        assert not ok and err in msg, (body, msg)
    ok, msg = bc.add_transaction(m.create_action(bc, "gov_propose", ZERO, C.GOV_DEPOSIT - 1, json.dumps(SHIELD_ON)))
    assert not ok and "must burn exactly" in msg
    pid = _propose(bc, m, SHIELD_ON)
    ok, msg = bc.add_transaction(m.create_action(bc, "gov_propose", ZERO, C.GOV_DEPOSIT, json.dumps(SHIELD_ON)))
    assert not ok and "already open" in msg
    for w, body, err in [(m, {"prop": pid, "choice": "yes"}, "Only bonded stake"),
                         (a, {"prop": pid, "choice": "maybe"}, "Invalid choice"),
                         (a, {"prop": "f" * 64, "choice": "yes"}, "Proposal not found"),
                         (a, {"prop": pid, "choice": "yes", "x": 1}, "Invalid gov_vote payload")]:
        ok, msg = bc.add_transaction(w.create_action(bc, "gov_vote", memo=json.dumps(body)))
        assert not ok and err in msg, (body, msg)
    _to(bc, m, bc.governance.proposals[pid]["vote_end"])
    ok, msg = bc.add_transaction(a.vote_tx(bc, pid, "yes"))
    assert not ok and "Voting has ended" in msg


def test_too_few_validators_fails_the_vote_and_refunds(monkeypatch):
    bc, m, a, b, d = _setup()
    monkeypatch.setattr(C, "GOV_MIN_VALIDATORS", 3)
    pid = _propose(bc, m, {"kind": "text", "title": "few", "text": ""})
    _vote(bc, m, a, pid, "yes")
    _vote(bc, m, b, pid, "yes")
    _to(bc, m, bc.governance.proposals[pid]["vote_end"])
    assert bc.governance.proposals[pid]["status"] == "failed_validators"
    assert int(round(bc.registry.staker_rewards[m.address] * ART)) == C.GOV_DEPOSIT


def test_open_proposal_limit_and_the_start_height(monkeypatch):
    bc = Blockchain(testnet=True)
    m = Wallet("govminer")
    _mine(bc, m.address, C.GOV_START_HEIGHT - 2)
    ok, msg = bc.add_transaction(m.create_action(bc, "gov_propose", ZERO, C.GOV_DEPOSIT,
                                                 json.dumps({"kind": "text", "title": "early", "text": ""})))
    assert not ok and "Governance starts at block" in msg
    _mine(bc, m.address, 4)
    monkeypatch.setattr(C, "GOV_MAX_OPEN", 2)
    _propose(bc, m, {"kind": "text", "title": "1", "text": ""})
    _propose(bc, m, {"kind": "text", "title": "2", "text": ""})
    ok, msg = bc.add_transaction(m.create_action(bc, "gov_propose", ZERO, C.GOV_DEPOSIT,
                                                 json.dumps({"kind": "text", "title": "3", "text": ""})))
    assert not ok and "Too many open proposals" in msg


def test_signal_memo_format():
    assert G.signal_tokens("gov:0123456789abcdef gov:FFFF gov:0123456789abcdeg x") == {"0123456789abcdef"}
    assert G.signal_memo(["ab" * 32, "0123456789abcdef", "short"]) == "gov:0123456789abcdef gov:abababababababab"


def test_regtest_keeps_the_height_rule_only():
    RegtestConfig.apply()
    assert C.FEATURE_GOVERNANCE is False
    g = G.Governance()
    assert G.feature_problem(g, "shield_deposit", 5) is None


def test_a_remote_miner_chooses_its_signals_per_candidate(monkeypatch):
    """`/mine/candidate?signal=<ids>` (standalone miners) overrides the node's ARTCOIN_SIGNAL; only signalling proposals count."""
    bc, m, a, b, d = _setup()
    pid = _propose(bc, m, SHIELD_ON)
    _vote(bc, m, a, pid, "yes")
    _vote(bc, m, b, pid, "yes")
    _to(bc, m, bc.governance.proposals[pid]["vote_end"])
    monkeypatch.setenv("ARTCOIN_SIGNAL", "")
    assert bc.create_candidate(m.address, signal=pid[:16]).transactions[0].memo == "gov:" + pid[:16]
    assert bc.create_candidate(m.address, signal="ab" * 8).transactions[0].memo == ""          # not a signalling proposal
    monkeypatch.setenv("ARTCOIN_SIGNAL", pid)
    assert bc.create_candidate(m.address).transactions[0].memo == "gov:" + pid[:16]
    assert bc.create_candidate(m.address, signal="").transactions[0].memo == ""                # an explicit "none" wins
