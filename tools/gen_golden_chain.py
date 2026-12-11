"""Writes docs/golden_chain_a.json: a PoW-mined chain with real signed transfers, stalls and ASERT
changes, plus INVALID blocks the Python node rejects. `state_hash` is recorded after every accepted
block. The Rust core must accept every block, reject every invalid one, and reproduce every hash.

Stage A = coinbase + transfers + NFT mint (no validators yet).
Usage: python3 tools/gen_golden_chain.py
"""
import copy, hashlib, json, os, random, shutil, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from artcoin.core import constants as C, poaw as P
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block, Transaction, merkle_root
from artcoin.core.state_hash import state_hash, state_view
from artcoin.wallet.wallet import Wallet
from artcoin.validator import registry as registry_mod
from artcoin.governance import proposals as gov_mod
from artcoin.core.fixed import to_sat, to_bps

ZERO = "0" * 64


C.GOVERNANCE_ENABLED = True       # (on in the shipped constants too)


def params() -> dict:
    from artcoin.core.consensus_params import consensus_params
    return consensus_params()


def mine(blk: Block) -> Block:
    blk.merkle_root = merkle_root([t.tx_hash() for t in blk.transactions])
    for n in range(50_000_000):
        blk.nonce = n
        h = blk.compute_hash()
        if P.meets_difficulty(h, blk.difficulty):
            blk.hash = h
            return blk
    raise RuntimeError("no nonce")


def transfer(w, to, amount, fee, nonce, ts, chain_id, memo="", ttype="transfer"):
    tx = Transaction(sender=w.address, recipient=to, amount=amount, fee=fee, nonce=nonce, timestamp=ts,
                     tx_type=ttype, memo=memo, public_key=w.public_key_hex, chain_id=chain_id)
    tx.signature = w.sign(tx.tx_hash())
    return tx


MERGE_NEEDED = {"Common": 10, "Uncommon": 5, "Rare": 3, "Epic": 2, "Legendary": 2}
MERGE_FEE_ART = {"Common": 10, "Uncommon": 25, "Rare": 60, "Epic": 150, "Legendary": 400}
ACTION_FEE = 100_000


def groups(bc, addr, exclude=()):
    """{rarity: [nft_id, ...]} of the unstaked NFTs `addr` owns (deterministic order)."""
    g = {}
    for k in sorted(bc.nfts):
        n = bc.nfts[k]
        if n.owner == addr and not n.staked_to and k not in exclude:
            g.setdefault(n.rarity, []).append(k)
    return g


def merge_memo(rnd, ids):
    """Valid memos in different spellings (all accepted by json.loads and by the Rust parser)."""
    style = rnd.randrange(5)
    if style == 0:
        return json.dumps({"nfts": ids})
    if style == 1:
        return json.dumps({"nfts": ids, "x": float("nan")})                 # NaN in an unused field
    if style == 2:
        return '{"nfts": ["bogus"], "nfts": ' + json.dumps(ids) + "}"       # duplicate key: the last wins
    if style == 3:
        return " \n" + json.dumps({"nfts": ids, "note": "é😀"}, ensure_ascii=False) + "\t "
    return json.dumps({"z": [1, 2.5, None, True], "nfts": ids}, ensure_ascii=True)


def _wi(ws, w):
    """index of w among the validator wallets (0 for a wallet that is not one, e.g. an applicant)"""
    return ws.index(w) if w in ws else 0


def main(seed=424242, n_blocks=240, write=True):
    C.INITIAL_DIFFICULTY = 4
    C.LAUNCH_TIMESTAMP = 1_699_999_000
    C.COINBASE_MATURITY = 1      # (the vectors spend a coinbase right after mining it; tools/gen_maturity_golden.py covers the rule)   # just before block 1 (~1.7e9): the ASERT anchor is the LAUNCH time, not block 1's timestamp
    C.MAX_FUTURE_DRIFT = 10 ** 9
    # compact validator economy so a few hundred blocks exercise the whole life cycle
    C.VALIDATOR_PHASE_START = 10
    C.VALIDATOR_STAKE_MIN = 100 * 10 ** 8
    C.STAKE_CAP_PCT = 0.5
    C.STAKE_CAP_MIN_VALIDATORS = 3
    C.EPOCH_BLOCKS = 12
    C.ARTNAMES_ACTIVATION_HEIGHT = 1; C.ARTNFT_TRANSFER_HEIGHT = 1     # (rules v10; the vectors move ArtNFTs early)
    C.VALIDATOR_UNBONDING = 8
    registry_mod.MIN_ACTIVE_BLOCKS = 10
    # v5 feature-switch governance (docs/28-governance.md), compact periods so the chain runs several whole proposals
    C.FEATURE_GOVERNANCE = True
    C.GOV_START_HEIGHT = 10
    C.GOV_VOTING_PERIOD = 24
    C.GOV_SIGNAL_WINDOW = 8
    C.GOV_ENACT_DELAY = 12
    C.GOV_MIN_VALIDATORS = 2
    C.GOV_COOLDOWN = 40
    C.GOV_MAX_OPEN = 4
    C.SHIELD_ACTIVATION_HEIGHT = 60
    C.SPOOL_ACTIVATION_HEIGHT = 60
    rnd = random.Random(seed)
    bc = Blockchain(testnet=True)
    ws = [Wallet(f"g{i}", _entropy=hashlib.sha256(b"golden%d-%d" % (seed, i)).digest()[:16]) for i in range(5)]
    ap = Wallet("applicant", _entropy=hashlib.sha256(b"golden-applicant-%d" % seed).digest()[:16])   # never registers; feeds the reg_* variants
    by_addr = {w.address: w for w in ws}
    by_addr[ap.address] = ap
    mid = Wallet("mid-voter", _entropy=hashlib.sha256(b"golden-mid-%d" % seed).digest()[:16])   # holds ~7% of the supply for the quorum-boundary proposals
    by_addr[mid.address] = mid
    nonce = {w.address: 0 for w in ws}
    nonce[ap.address] = 0
    nonce[mid.address] = 0
    out = {"stage": "a", "params": params(), "testnet": True, "chain_id": bc.chain_id,
           "genesis_hash": bc.chain[0].hash, "wallets": [w.address for w in ws],
           "blocks": [], "rejects": []}
    all_txs = []
    attested = set()
    semi_funded = set()
    ts = 1_700_000_000
    gaps = [30] * 6 + [1, 600, 9000, 2, 20000, 7300]

    for i in range(1, n_blocks + 1):
        miner = rnd.choices(ws, weights=[4, 3, 3, 1, 1])[0]
        ts += rnd.choice(gaps) if i > 1 else 0
        want = rnd.randrange(0, 4) if i % 6 != 3 else rnd.randrange(1, 4)
        bc.pending_tx = []
        for _ in range(want):
            s = rnd.choice(ws)
            bal = bc.get_balance(s.address)
            if bal < 3 * C.BLOCK_REWARD // 50:
                continue
            r = rnd.choice([w for w in ws if w is not s])
            amt = rnd.randrange(C.MIN_TX_AMOUNT, max(C.MIN_TX_AMOUNT + 1, bal // 3))
            memo = rnd.choice(["", "hi", "é😀", 'q"uote'])
            nonce[s.address] = max(nonce[s.address], bc.account_nonces[s.address]) + 1
            t = transfer(s, r.address, amt, 5_000, nonce[s.address], ts - rnd.randrange(0, 50), bc.chain_id, memo)
            bc.pending_tx.append(t)

        # ---------- validator life cycle (genuine, valid transactions) ----------
        used, spent_now = set(), {}
        reg = bc.registry
        tip_h = bc.height

        def q(w_, to, amount, fee, memo, ttype):
            nonce[w_.address] = max(nonce[w_.address], bc.account_nonces[w_.address]) + 1
            bc.pending_tx.append(transfer(w_, to, amount, fee, nonce[w_.address], ts - 5, bc.chain_id, memo, ttype))
            spent_now[w_.address] = spent_now.get(w_.address, 0) + amount + fee

        def spendable(a):
            return bc.get_balance(a) - spent_now.get(a, 0)

        exiting = set()
        if i >= 25 and i % 40 == 25:                                  # keep the applicant funded
            rich = max(ws, key=lambda w_: spendable(w_.address))
            if spendable(ap.address) < 250 * 10 ** 8 and spendable(rich.address) > 400 * 10 ** 8:
                q(rich, ap.address, 350 * 10 ** 8, 5_000, "", "transfer")
        if i >= 20 and sum(len(x) for x in groups(bc, ap.address).values()) < 24 and rnd.random() < 0.9:
            donors = [w_ for w_ in ws if groups(bc, w_.address, used) and spendable(w_.address) > 2 * ACTION_FEE]
            if donors:
                d_ = rnd.choice(donors)
                pick_ = rnd.choice([x for rr in groups(bc, d_.address, used).values() for x in rr])
                used.add(pick_)
                q(d_, ap.address, 0, ACTION_FEE, pick_, "nft_transfer")
        if i >= 30 and i % 7 == 0:                                   # register (and re-register after an exit)
            for k, vw in enumerate(ws[:3]):
                info = reg.validators.get(vw.address)
                if info is not None and not info.exited:
                    continue
                if k == 2 and i < 45:
                    continue
                pool_ids = [x for ids in groups(bc, vw.address, used).values() for x in ids]
                need_sat = reg.era_requirements(tip_h)["stake_required"]
                if len(pool_ids) >= 20 and spendable(vw.address) >= int(round(need_sat * 10 ** 8)) + C.VALIDATOR_BURN + 2 * ACTION_FEE:
                    by_boost = sorted(pool_ids, key=lambda x: (-bc.nfts[x].boost_pct, x))
                    lock, burn = by_boost[:10], by_boost[10:20]
                    used.update(lock + burn)
                    name = ["Golomt Bank", "Монгол Банк", ""][k]
                    q(vw, ZERO, C.VALIDATOR_BURN, ACTION_FEE,
                      json.dumps({"burn": burn, "lock": lock, "name": name}, ensure_ascii=(k == 0)), "validator_register")
        if i % 11 == 0:                                              # name a validator that registered without one
            for vw in ws[:3]:
                info = reg.validators.get(vw.address)
                if info is not None and not info.exited and not info.name and spendable(vw.address) > 2 * ACTION_FEE:
                    q(vw, ZERO, 0, ACTION_FEE, "  Khan   Bank ", "validator_set_name")
                    break
        if i % 13 == 0:                                              # one legal commission change (cooldown is 1000 blocks)
            info = reg.validators.get(ws[1].address)
            if info is not None and not info.exited and info.commission_updated_at == 0 and spendable(ws[1].address) > 2 * ACTION_FEE:
                q(ws[1], ZERO, 0, ACTION_FEE, json.dumps({"bps": rnd.randrange(0, 5001)}), "validator_commission")
        if i % 5 == 2:                                               # delegate
            live = [a for a, x in reg.validators.items() if not x.exited and x.active]
            if live:
                tgt = rnd.choice(sorted(live))
                d = rnd.choice(ws)
                amt = rnd.randrange(10 ** 8, 30 * 10 ** 8)
                room = reg._stake_room_sat(tgt)
                if (room is None or amt <= room) and spendable(d.address) > amt + 2 * ACTION_FEE:
                    q(d, ZERO, 0, ACTION_FEE, json.dumps({"validator": tgt, "amount": amt}), "stake")
        if i % 9 == 4:                                               # undelegate (all or part)
            cands = sorted((v_, s_, a_) for v_, dd in reg.staker_balances.items() for s_, a_ in dd.items()
                           if a_ * 10 ** 8 >= 2 * 10 ** 8 and s_ in by_addr)
            if cands:
                v_, s_, a_ = rnd.choice(cands)
                staked = int(round(a_ * 10 ** 8))
                amt = staked if rnd.random() < 0.5 else rnd.randrange(10 ** 8, staked - 10 ** 8 + 1)
                if spendable(s_) > 2 * ACTION_FEE:
                    q(by_addr[s_], ZERO, 0, ACTION_FEE, json.dumps({"validator": v_, "amount": amt}), "unstake")
        if i % 8 == 5:                                               # claim rewards
            for w_ in ws:
                if w_ is ws[0] and 120 <= i <= 152:
                    continue
                owed = int(round(reg.staker_rewards.get(w_.address, 0.0) * 10 ** 8))
                vi = reg.validators.get(w_.address)
                owed += int(round(vi.total_earned * 10 ** 8)) if vi else 0
                if owed > 0 and spendable(w_.address) > 2 * ACTION_FEE:
                    q(w_, ZERO, 0, ACTION_FEE, "", "claim")
                    break
        if i == 150:                                                 # a validator leaves (its delegators unbond too)
            info = reg.validators.get(ws[0].address)
            if info is not None and not info.exited and spendable(ws[0].address) > 2 * ACTION_FEE:
                q(ws[0], ZERO, 0, ACTION_FEE, "", "validator_exit")

        # ---------- governance (v5 feature switches, docs/28-governance.md) ----------
        gov = bc.governance
        if i >= 30 and i % 17 == 0 and len(gov.unfinished()) < C.GOV_MAX_OPEN:
            open_feats = {p_["feature"] for p_ in gov.unfinished() if p_["kind"] == "feature"}
            choices = [{"kind": "text", "title": "Plain text proposal", "text": ""},
                       {"kind": "text", "title": "Монгол нэртэй санал", "text": "é😀 " * 20}]
            for f in ("shield", "spool"):
                st_ = gov.features[f]
                act_ = "activate" if not st_["active"] else ("resume" if st_["paused"] else "pause")
                if f not in open_feats and i >= gov.cooldown.get(f"{f}:{act_}", 0):
                    choices += [{"kind": "feature", "feature": f, "action": act_, "title": f"{act_} {f}"}] * 2
            body = rnd.choice(choices)
            for pw in rnd.sample(ws, len(ws)):
                if spendable(pw.address) > C.GOV_DEPOSIT + 3 * ACTION_FEE:
                    memo = rnd.choice([json.dumps(body), json.dumps(body, ensure_ascii=False)])
                    q(pw, ZERO, C.GOV_DEPOSIT, ACTION_FEE, memo, "gov_propose")
                    break
        bonded = [w_ for w_ in list(ws) + [ap, mid] if bc.registry.has_bonded_stake(w_.address)]
        for pid, pr in sorted(gov.proposals.items()):
            if pr["status"] != "voting" or i > pr["vote_end"]:
                continue
            mood = int(pid[:4], 16) % 4          # 0: nobody votes (quorum fails), 1: one voter, 2: popular, 3: contested
            if mood == 0:
                continue
            for vw in rnd.sample(bonded, len(bonded)):
                if rnd.random() < 0.6 or spendable(vw.address) < 2 * ACTION_FEE:
                    continue
                if any(t.sender == vw.address and t.tx_type == "gov_vote" for t in bc.pending_tx):
                    continue
                choice = {1: "yes", 2: rnd.choice(["yes", "yes", "yes", "no"]), 3: rnd.choice(["no", "veto", "yes"])}[mood]
                q(vw, ZERO, 0, ACTION_FEE, json.dumps({"prop": pid, "choice": choice}), "gov_vote")
                if mood == 1:
                    break
        # miners signal for most signalling proposals (some only half the time: those fail the 75 % rule)
        os.environ["ARTCOIN_SIGNAL"] = ",".join(pid for pid, pr in sorted(gov.proposals.items()) if pr["status"] == "signalling"
                                                and (int(pid[4:8], 16) % 3 != 0 or rnd.random() < 0.5))
        # genuine NFT actions (disjoint NFTs per block, so each tx is valid on its own)
        for _ in range(rnd.randrange(0, 3)):
            s = rnd.choice(ws)
            bal = bc.get_balance(s.address) - spent_now.get(s.address, 0)
            kind = rnd.choice(["transfer", "transfer", "merge"])
            if kind == "merge":
                for rar, ids in sorted(groups(bc, s.address, used).items(), key=lambda kv: -len(kv[1])):
                    need = MERGE_NEEDED.get(rar)
                    fee_art = MERGE_FEE_ART.get(rar)
                    if need and len(ids) >= need and bal >= (fee_art + 1) * 10**8:
                        pick = ids[:need]
                        used.update(pick)
                        rnd.shuffle(pick)        # order must not matter for the merged NFT id, only for `parents`
                        spent_now[s.address] = spent_now.get(s.address, 0) + fee_art * 10**8 + ACTION_FEE
                        nonce[s.address] = max(nonce[s.address], bc.account_nonces[s.address]) + 1
                        bc.pending_tx.append(transfer(s, ZERO, fee_art * 10**8, ACTION_FEE, nonce[s.address], ts - 5,
                                                      bc.chain_id, merge_memo(rnd, pick), "nft_merge"))
                        break
            elif bal > 2 * ACTION_FEE:
                mine_ids = [k for ids in groups(bc, s.address, used).values() for k in ids]
                if mine_ids:
                    nid = rnd.choice(mine_ids)
                    used.add(nid)
                    needy = [w for w in ws[:3] if w is not s and (w.address not in reg.validators or reg.validators[w.address].exited)
                             and sum(len(x) for x in groups(bc, w.address).values()) < 24]
                    if needy and rnd.random() < 0.85:        # feed the wallets that still lack NFTs for a validator registration
                        to = needy[0]
                    else:
                        to = ws[0] if rnd.random() < 0.3 and s is not ws[0] else rnd.choice([w for w in ws if w is not s])
                    spent_now[s.address] = spent_now.get(s.address, 0) + ACTION_FEE
                    nonce[s.address] = max(nonce[s.address], bc.account_nonces[s.address]) + 1
                    bc.pending_tx.append(transfer(s, to.address, 0, ACTION_FEE, nonce[s.address], ts - 5,
                                                  bc.chain_id, nid, "nft_transfer"))
        # validators sign "I saw block h" for the last few blocks (some skip, so uptimes differ)
        for idx_w, vw in enumerate(ws[:5]):
            info = bc.registry.validators.get(vw.address)
            if info is None or info.exited:
                continue
            uptime = {0: 0.97, 1: 0.9, 2: 0.6}.get(idx_w, 0.9)
            for h in range(max(i - 3, C.VALIDATOR_PHASE_START), i):
                if (vw.address, h) in attested or not info.is_active(h):
                    continue
                attested.add((vw.address, h))
                if rnd.random() < uptime:
                    at = Transaction(sender=vw.address, recipient=ZERO, amount=0, fee=0, nonce=h, timestamp=0,
                                     tx_type="attestation", memo=bc.chain[h].hash, public_key=vw.public_key_hex,
                                     chain_id=bc.chain_id)
                    at.signature = vw.sign(at.tx_hash())
                    ok_, msg_ = bc.add_attestation(at)
                    assert ok_, msg_
        cand = bc.create_candidate(miner.address)
        cand.timestamp = ts
        cand.transactions[0].timestamp = ts      # create_candidate stamps the coinbase with the wall clock
        cand.difficulty = bc.required_difficulty(ts)
        cand = mine(cand)
        user_txs = [t for t in cand.transactions[1:] if t.signature]
        for t in user_txs:
            nonce[t.sender] = max(nonce[t.sender], t.nonce)

        # ---- invalid variants (only against a chain that is about to accept `cand`) ----
        if i % 6 == 3 and user_txs:
            before = state_hash(bc)
            ut = user_txs[0]
            w = by_addr[ut.sender]
            bal = bc.get_balance(ut.sender)
            old = all_txs[0] if all_txs else None

            def variant(name, fn, fix=True):
                v = copy.deepcopy(cand)
                fn(v)
                if fix:   # keep the coinbase exactly at the allowed amount so ONLY the tested rule can fail
                    v.transactions[0].amount = bc.miner_base_reward(v.index) + v.total_fees()
                v.difficulty = bc.required_difficulty(v.timestamp)
                mine(v)
                ok, msg = bc.submit_block(copy.deepcopy(v))
                assert not ok, f"python ACCEPTED invalid variant {name}"
                assert state_hash(bc) == before, name
                out["rejects"].append({"before_block": i, "name": name, "now": v.timestamp,
                                       "block": v.to_dict(), "py_error": msg})

            def put(v, tx, idx=1):
                v.transactions[idx] = tx

            variant("bad_sig", lambda v: put(v, Transaction(**{**v.transactions[1].to_dict(),
                    "signature": v.transactions[1].signature[:-2] + ("00" if v.transactions[1].signature[-2:] != "00" else "01")})))
            variant("wrong_chain_id", lambda v: put(v, transfer(w, ut.recipient, ut.amount, ut.fee, ut.nonce, ut.timestamp, "bad-chain")))
            variant("stale_nonce", lambda v: put(v, transfer(w, ut.recipient, ut.amount, ut.fee, bc.account_nonces[ut.sender], ut.timestamp, bc.chain_id)))
            variant("overspend", lambda v: put(v, transfer(w, ut.recipient, bal + 1, ut.fee, ut.nonce, ut.timestamp, bc.chain_id)))
            variant("low_fee", lambda v: put(v, transfer(w, ut.recipient, ut.amount, 1, ut.nonce, ut.timestamp, bc.chain_id)))
            variant("dust", lambda v: put(v, transfer(w, ut.recipient, 5, ut.fee, ut.nonce, ut.timestamp, bc.chain_id)))
            variant("bad_recipient", lambda v: put(v, transfer(w, "ART1xyz", ut.amount, ut.fee, ut.nonce, ut.timestamp, bc.chain_id)))
            variant("negative_amount", lambda v: put(v, transfer(w, ut.recipient, -5, ut.fee, ut.nonce, ut.timestamp, bc.chain_id)))
            variant("huge_amount", lambda v: put(v, transfer(w, ut.recipient, C.MAX_SUPPLY + 1, ut.fee, ut.nonce, ut.timestamp, bc.chain_id)))
            variant("unknown_type", lambda v: put(v, transfer(w, ut.recipient, ut.amount, ut.fee, ut.nonce, ut.timestamp, bc.chain_id, ttype="weird")))
            variant("long_memo", lambda v: put(v, transfer(w, ut.recipient, ut.amount, 100_000, ut.nonce, ut.timestamp, bc.chain_id, memo="m" * 257)))
            variant("no_signature", lambda v: put(v, Transaction(**{**v.transactions[1].to_dict(), "signature": ""})))
            other = ws[(_wi(ws, w) + 1) % 5]      # (w may be a non-validator wallet, e.g. an applicant)
            variant("pubkey_mismatch", lambda v: put(v, Transaction(**{**v.transactions[1].to_dict(), "public_key": other.public_key_hex})))
            def _spoof(v):
                t = Transaction(sender=w.address, recipient=ut.recipient, amount=ut.amount, fee=ut.fee, nonce=ut.nonce,
                                timestamp=ut.timestamp, tx_type="transfer", public_key=other.public_key_hex, chain_id=bc.chain_id)
                t.signature = other.sign(t.tx_hash())      # VALID signature, but by a key that is not `sender`
                put(v, t)
            variant("signed_by_other_key", _spoof)
            # ---------- NFT action variants: ONE broken rule each ----------
            def act(v, who, to, amount, memo, ttype, fee=ACTION_FEE):
                n = max(bc.account_nonces[who.address], max((t.nonce for t in v.transactions if t.sender == who.address), default=0)) + 1
                v.transactions.append(transfer(who, to, amount, fee, n, ts - 5, bc.chain_id, memo, ttype))

            touched = set()
            for t in cand.transactions[1:]:
                if t.tx_type == "nft_transfer":
                    touched.add(t.memo)
                elif t.tx_type == "nft_merge":
                    touched.update(json.loads(t.memo)["nfts"])
            for A in ws:
                gs = groups(bc, A.address, touched)
                feasible = [(r, ids) for r, ids in gs.items() if r in MERGE_NEEDED and len(ids) >= MERGE_NEEDED[r]]
                pend = sum(t.amount + t.fee for t in cand.transactions[1:] if t.sender == A.address)
                if feasible and bc.get_balance(A.address) - pend > (MERGE_FEE_ART[feasible[0][0]] + 1) * 10**8 + 5 * ACTION_FEE:
                    break
            else:
                A = None
            B = ws[(_wi(ws, by_addr[ut.sender]) + 2) % 5]
            if A is not None:
                rar, ids = feasible[0]
                need, fee = MERGE_NEEDED[rar], MERGE_FEE_ART[rar] * 10**8
                good = ids[:need]
                foreign = next((k for k in sorted(bc.nfts) if bc.nfts[k].owner != A.address and k not in touched), None)
                other_rar = next((k for k in sorted(bc.nfts) if bc.nfts[k].owner == A.address and bc.nfts[k].rarity != rar
                                  and not bc.nfts[k].staked_to and k not in touched), None)
                mm = lambda ids_: json.dumps({"nfts": ids_})
                variant("merge_too_few", lambda v: act(v, A, ZERO, fee, mm(good[:-1]), "nft_merge"))
                if len(ids) > need:
                    variant("merge_too_many", lambda v: act(v, A, ZERO, fee, mm(ids[:need + 1]), "nft_merge"))
                variant("merge_duplicate_id", lambda v: act(v, A, ZERO, fee, mm(good[:-1] + [good[0]]), "nft_merge"))
                variant("merge_unknown_id", lambda v: act(v, A, ZERO, fee, mm(good[:-1] + ["ab" * 32]), "nft_merge"))
                if foreign:
                    variant("merge_not_owner", lambda v: act(v, A, ZERO, fee, mm(good[:-1] + [foreign]), "nft_merge"))
                if other_rar:
                    variant("merge_mixed_rarity", lambda v: act(v, A, ZERO, fee, mm(good[:-1] + [other_rar]), "nft_merge"))
                variant("merge_fee_too_low", lambda v: act(v, A, ZERO, fee - 1, mm(good), "nft_merge"))
                variant("merge_fee_too_high", lambda v: act(v, A, ZERO, fee + 1, mm(good), "nft_merge"))
                variant("merge_zero_fee", lambda v: act(v, A, ZERO, 0, mm(good), "nft_merge"))
                variant("merge_recipient_not_zero", lambda v: act(v, A, B.address, fee, mm(good), "nft_merge"))
                variant("merge_empty_list", lambda v: act(v, A, ZERO, 0, mm([]), "nft_merge"))
                variant("merge_non_string_ids", lambda v: act(v, A, ZERO, fee, '{"nfts":[1,2,3]}', "nft_merge"))
                variant("merge_empty_id", lambda v: act(v, A, ZERO, fee, mm(good[:-1] + [""]), "nft_merge"))
                variant("merge_long_id", lambda v: act(v, A, ZERO, fee, mm(good[:-1] + ["a" * 129]), "nft_merge"))
                variant("merge_not_json", lambda v: act(v, A, ZERO, fee, "not json", "nft_merge"))
                variant("merge_json_array", lambda v: act(v, A, ZERO, fee, json.dumps(good), "nft_merge"))
                variant("merge_nfts_not_list", lambda v: act(v, A, ZERO, fee, '{"nfts":"x"}', "nft_merge"))
                variant("merge_last_duplicate_key_wins", lambda v: act(v, A, ZERO, fee, '{"nfts":' + json.dumps(good) + ',"nfts":[]}', "nft_merge"))
                variant("merge_too_deep_json", lambda v: act(v, A, ZERO, fee, '{"nfts":' + json.dumps(good) + ',"x":' + "[" * 17 + "]" * 17 + "}", "nft_merge"))
                variant("merge_lone_surrogate", lambda v: act(v, A, ZERO, fee, '{"nfts":' + json.dumps(good) + ',"x":"\\ud800"}', "nft_merge"))
                variant("merge_memo_too_long", lambda v: act(v, A, ZERO, fee, mm(good) + " " * 4096, "nft_merge", 200_000))
                # same block: the NFT was already transferred away by an earlier transaction
                def moved_then_merge(v):
                    act(v, A, B.address, 0, good[0], "nft_transfer")
                    act(v, A, ZERO, fee, mm(good), "nft_merge")
                variant("merge_nft_transferred_earlier_in_block", moved_then_merge)
                def merged_twice(v):
                    act(v, A, ZERO, fee, mm(good), "nft_merge")
                    act(v, A, ZERO, fee, mm(good), "nft_merge")
                variant("merge_same_nfts_twice", merged_twice)
            for A2 in ws:
                mine_ids = [k for k in sorted(bc.nfts) if bc.nfts[k].owner == A2.address and not bc.nfts[k].staked_to and k not in touched]
                pend2 = sum(t.amount + t.fee for t in cand.transactions[1:] if t.sender == A2.address)
                if mine_ids and bc.get_balance(A2.address) - pend2 > 10 * ACTION_FEE:
                    nid = mine_ids[0]
                    foreign2 = next((k for k in sorted(bc.nfts) if bc.nfts[k].owner != A2.address and k not in touched), None)
                    C2 = ws[(ws.index(A2) + 1) % 5]
                    variant("nft_transfer_to_self", lambda v: act(v, A2, A2.address, 0, nid, "nft_transfer"))
                    variant("nft_transfer_bad_recipient", lambda v: act(v, A2, "ART1abc", 0, nid, "nft_transfer"))
                    variant("nft_transfer_zero_recipient", lambda v: act(v, A2, ZERO, 0, nid, "nft_transfer"))
                    variant("nft_transfer_unknown_nft", lambda v: act(v, A2, C2.address, 0, "ab" * 32, "nft_transfer"))
                    variant("nft_transfer_memo_with_space", lambda v: act(v, A2, C2.address, 0, nid + " ", "nft_transfer"))
                    variant("nft_transfer_nonzero_amount", lambda v: act(v, A2, C2.address, 1, nid, "nft_transfer"))
                    if foreign2:
                        variant("nft_transfer_not_owner", lambda v: act(v, A2, C2.address, 0, foreign2, "nft_transfer"))
                    def twice(v):
                        act(v, A2, C2.address, 0, nid, "nft_transfer")
                        act(v, A2, C2.address, 0, nid, "nft_transfer")
                    variant("nft_transfer_twice_in_block", twice)
                    variant("nft_transfer_memo_too_long", lambda v: act(v, A2, C2.address, 0, nid + "x" * 4097, "nft_transfer", 300_000))
                    break
            # ---------- validator / stake / attestation variants: ONE broken rule each ----------
            vals = bc.registry.validators
            live_ws = [w_ for w_ in ws if w_.address in vals and not vals[w_.address].exited]
            registering = {t.sender for t in cand.transactions if t.tx_type in ('validator_register',)}
            non_v = [w_ for w_ in ws if (w_.address not in vals or vals[w_.address].exited) and w_.address not in registering]
            pend = lambda a: sum(t.amount + t.fee for t in cand.transactions[1:] if t.sender == a)
            free_bal = lambda a: bc.get_balance(a) - pend(a)
            BURN = C.VALIDATOR_BURN
            stake_need = int(round(bc.registry.era_requirements(bc.height)["stake_required"] * 10 ** 8))
            tag = lambda m: m            # readability
            # candidate "applicants": not a live validator, >= 20 free NFTs, enough money for stake + burn + fees
            APPL = None
            for w_ in [ap] + non_v:
                ids_ = [x for rr in groups(bc, w_.address, touched).values() for x in rr]
                if len(ids_) >= 21 and free_bal(w_.address) >= stake_need + BURN + 8 * ACTION_FEE and w_.address not in registering:
                    APPL = (w_, sorted(ids_)[:10], sorted(ids_)[10:20], sorted(ids_)[20:21])
                    break
            named = [v_.name for v_ in vals.values() if v_.name and not v_.exited]
            regm = lambda b, l, **kw: json.dumps({"burn": b, "lock": l, **kw})
            if APPL is not None:
                Pw, lk, bn, extra1 = APPL
                other_own = next((k for k in sorted(bc.nfts) if bc.nfts[k].owner != Pw.address and k not in touched), None)
                def _broke(v):
                    keep = stake_need // 2
                    act(v, Pw, ws[0].address, free_bal(Pw.address) - keep - 3 * ACTION_FEE, "", "transfer", 5_000)
                    act(v, Pw, ZERO, BURN, regm(bn, lk), "validator_register")
                variant("reg_insufficient_stake", _broke)
                variant("reg_wrong_burn_amount", lambda v: act(v, Pw, ZERO, BURN - 1, regm(bn, lk), "validator_register"))
                variant("reg_burn_amount_too_high", lambda v: act(v, Pw, ZERO, BURN + 1, regm(bn, lk), "validator_register"))
                variant("reg_recipient_not_zero", lambda v: act(v, Pw, ws[0].address if ws[0] is not Pw else ws[1].address, BURN, regm(bn, lk), "validator_register"))
                variant("reg_too_few_burn", lambda v: act(v, Pw, ZERO, BURN, regm(bn[:-1], lk), "validator_register"))
                variant("reg_too_many_burn", lambda v: act(v, Pw, ZERO, BURN, regm(bn + extra1, lk), "validator_register"))
                variant("reg_too_many_lock", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk + extra1), "validator_register"))
                variant("reg_too_few_lock", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk[:-1]), "validator_register"))
                variant("reg_same_nft_twice", lambda v: act(v, Pw, ZERO, BURN, regm(bn, [bn[0]] + lk[1:]), "validator_register"))
                variant("reg_unknown_nft", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk[:-1] + ["cd" * 32]), "validator_register"))
                if other_own:
                    variant("reg_foreign_nft", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk[:-1] + [other_own]), "validator_register"))
                variant("reg_name_too_short", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk, name="ab"), "validator_register"))
                variant("reg_name_bad_char", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk, name="<b>Acme</b>"), "validator_register"))
                variant("reg_name_mixed_scripts", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk, name="G\u043e\u043egle"), "validator_register"))
                variant("reg_name_reserved", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk, name="Official"), "validator_register"))
                variant("reg_name_looks_like_address", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk, name="art1fake"), "validator_register"))
                variant("reg_name_not_text", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk, name=5), "validator_register"))
                variant("reg_name_whitespace_only", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk, name="   "), "validator_register"))
                variant("reg_name_non_latin_cyrillic_script", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk, name="\u4e2d\u6587\u94f6\u884c"), "validator_register"))
                if named:
                    look = named[0].lower().replace(" ", "-")
                    variant("reg_name_taken_lookalike", lambda v: act(v, Pw, ZERO, BURN, regm(bn, lk, name=look), "validator_register"))
                variant("reg_payload_not_json", lambda v: act(v, Pw, ZERO, BURN, "burn me", "validator_register"))
                variant("reg_payload_burn_missing", lambda v: act(v, Pw, ZERO, BURN, json.dumps({"lock": lk}), "validator_register"))
                variant("reg_payload_burn_not_list", lambda v: act(v, Pw, ZERO, BURN, json.dumps({"burn": "x", "lock": lk}), "validator_register"))
                variant("reg_payload_id_not_str", lambda v: act(v, Pw, ZERO, BURN, json.dumps({"burn": [1] * 10, "lock": lk}), "validator_register"))
            for Rw in live_ws[:1]:
                variant("reg_already_registered", lambda v: act(v, Rw, ZERO, BURN, regm([], []), "validator_register"))
                locked = list(vals[Rw.address].nft_ids)
                if locked:
                    variant("nft_transfer_locked_nft", lambda v: act(v, Rw, ws[(ws.index(Rw) + 1) % 5].address, 0, locked[0], "nft_transfer"))
                    variant("nft_merge_with_locked_nft", lambda v: act(v, Rw, ZERO, 0, json.dumps({"nfts": locked[:2]}), "nft_merge"))
                variant("name_already_set_or_invalid", lambda v: act(v, Rw, ZERO, 0, "Another Name" if vals[Rw.address].name else "ab", "validator_set_name"))
                variant("name_set_with_amount", lambda v: act(v, Rw, ZERO, 1, "Fresh Name Co", "validator_set_name"))
                variant("commission_above_max", lambda v: act(v, Rw, ZERO, 0, json.dumps({"bps": 5001}), "validator_commission"))
                variant("commission_above_10000", lambda v: act(v, Rw, ZERO, 0, json.dumps({"bps": 10001}), "validator_commission"))
                variant("commission_negative", lambda v: act(v, Rw, ZERO, 0, json.dumps({"bps": -1}), "validator_commission"))
                variant("commission_string", lambda v: act(v, Rw, ZERO, 0, '{"bps":"100"}', "validator_commission"))
                variant("commission_bool", lambda v: act(v, Rw, ZERO, 0, '{"bps":true}', "validator_commission"))
                variant("commission_float", lambda v: act(v, Rw, ZERO, 0, '{"bps":100.0}', "validator_commission"))
                variant("commission_missing", lambda v: act(v, Rw, ZERO, 0, "{}", "validator_commission"))
                variant("commission_not_json", lambda v: act(v, Rw, ZERO, 0, "five", "validator_commission"))
                if vals[Rw.address].commission_updated_at > 0:
                    variant("commission_cooldown", lambda v: act(v, Rw, ZERO, 0, json.dumps({"bps": 100}), "validator_commission"))
                variant("exit_with_amount", lambda v: act(v, Rw, ZERO, 1, "", "validator_exit"))
                variant("exit_recipient_not_zero", lambda v: act(v, Rw, ws[(ws.index(Rw) + 1) % 5].address, 0, "", "validator_exit"))
                variant("exit_twice_in_block", lambda v: (act(v, Rw, ZERO, 0, "", "validator_exit"), act(v, Rw, ZERO, 0, "", "validator_exit")))
                variant("exit_then_commission", lambda v: (act(v, Rw, ZERO, 0, "", "validator_exit"), act(v, Rw, ZERO, 0, json.dumps({"bps": 10}), "validator_exit")))
            for Nw in non_v[:1]:
                variant("exit_not_a_validator", lambda v: act(v, Nw, ZERO, 0, "", "validator_exit"))
                variant("name_not_a_validator", lambda v: act(v, Nw, ZERO, 0, "Fresh Name Co", "validator_set_name"))
                pure = next((w_ for w_ in non_v if w_.address not in vals), None)     # never registered (an EXITED validator may still change its commission)
                if pure is not None:
                    variant("commission_not_a_validator", lambda v: act(v, pure, ZERO, 0, json.dumps({"bps": 100}), "validator_commission"))
                if live_ws:
                    busy0 = {t.sender for t in cand.transactions[1:] if t.tx_type in ("stake", "unstake", "validator_exit")}
                    Zw = next((w_ for w_ in ws if w_.address not in bc.registry.staker_balances.get(live_ws[0].address, {})
                               and w_.address not in busy0 and live_ws[0].address not in busy0), None)
                    if Zw is not None:
                        variant("unstake_nothing_staked", lambda v: act(v, Zw, ZERO, 0, json.dumps({"validator": live_ws[0].address, "amount": 10 ** 8}), "unstake"))
            if live_ws:
                T = live_ws[0].address
                S = next((w_ for w_ in ws if free_bal(w_.address) > 40 * 10 ** 8 and w_.address != T), None)
                if S is not None:
                    smp = lambda val, amt: json.dumps({"validator": val, "amount": amt})
                    variant("stake_unknown_validator", lambda v: act(v, S, ZERO, 0, smp(ws[4].address if ws[4].address != T else ws[3].address, 10 ** 8), "stake"))
                    variant("stake_amount_zero", lambda v: act(v, S, ZERO, 0, smp(T, 0), "stake"))
                    variant("stake_amount_negative", lambda v: act(v, S, ZERO, 0, smp(T, -5), "stake"))
                    variant("stake_amount_string", lambda v: act(v, S, ZERO, 0, '{"validator":"%s","amount":"5"}' % T, "stake"))
                    variant("stake_amount_float", lambda v: act(v, S, ZERO, 0, '{"validator":"%s","amount":1.5}' % T, "stake"))
                    variant("stake_amount_bool", lambda v: act(v, S, ZERO, 0, '{"validator":"%s","amount":true}' % T, "stake"))
                    variant("stake_amount_huge", lambda v: act(v, S, ZERO, 0, smp(T, 10 ** 30), "stake"))
                    variant("stake_validator_not_str", lambda v: act(v, S, ZERO, 0, '{"validator":7,"amount":100000000}', "stake"))
                    variant("stake_not_json", lambda v: act(v, S, ZERO, 0, "stake it", "stake"))
                    variant("stake_below_min_delegation", lambda v: act(v, S, ZERO, 0, smp(T, 10 ** 8 - 1), "stake"))
                    variant("stake_with_amount", lambda v: act(v, S, ZERO, 5, smp(T, 10 ** 8), "stake"))
                    room = bc.registry._stake_room_sat(T)
                    # the cap depends on every validator's stake and on how many are live: only test it when this
                    # block does not itself change either
                    chg = any(t.tx_type in ("stake", "unstake", "validator_register", "validator_exit") for t in cand.transactions)
                    if chg:
                        room = None
                    if room is not None:
                        variant("stake_over_cap", lambda v: act(v, S, ZERO, 0, smp(T, max(room, 0) + 1), "stake"))
                    # more than the staker can spend (and within the cap, so only the balance rule fires)
                    poor = free_bal(S.address)
                    if room is None or poor + 1 <= room:
                        variant("stake_insufficient_balance", lambda v: act(v, S, ZERO, 0, smp(T, poor + 1), "stake"))
                    ex = next((a for a, x in vals.items() if x.exited), None)
                    if ex:
                        variant("stake_to_exited_validator", lambda v: act(v, S, ZERO, 0, smp(ex, 10 ** 8), "stake"))
                        variant("exit_already_exited", lambda v: act(v, by_addr[ex], ZERO, 0, "", "validator_exit"))
                # unstake variants on a real delegation
                busy = {t.sender for t in cand.transactions[1:] if t.tx_type in ("stake", "unstake", "validator_exit")}
                dl = next(((v_, s_, a_) for v_, dd in sorted(bc.registry.staker_balances.items()) for s_, a_ in sorted(dd.items())
                           if s_ in by_addr and s_ not in busy and v_ not in busy), None)
                if dl:
                    v_, s_, a_ = dl
                    staked = int(round(a_ * 10 ** 8))
                    U = by_addr[s_]
                    umm = lambda amt: json.dumps({"validator": v_, "amount": amt})
                    variant("unstake_more_than_staked", lambda v: act(v, U, ZERO, 0, umm(staked + 1), "unstake"))
                    variant("unstake_zero", lambda v: act(v, U, ZERO, 0, umm(0), "unstake"))
                    variant("unstake_unknown_validator", lambda v: act(v, U, ZERO, 0, json.dumps({"validator": "x" * 10, "amount": 10 ** 8}), "unstake"))
                    if staked >= 2 * 10 ** 8:
                        variant("unstake_leaves_dust", lambda v: act(v, U, ZERO, 0, umm(staked - 5 * 10 ** 7), "unstake"))
                    variant("unstake_twice_the_stake", lambda v: (act(v, U, ZERO, 0, umm(staked), "unstake"), act(v, U, ZERO, 0, umm(1), "unstake")))
                # claims
                for Cw in non_v + live_ws:
                    owed = int(round(bc.registry.staker_rewards.get(Cw.address, 0.0) * 10 ** 8))
                    owed += int(round(vals[Cw.address].total_earned * 10 ** 8)) if Cw.address in vals else 0
                    if owed == 0:
                        variant("claim_nothing", lambda v: act(v, Cw, ZERO, 0, "", "claim"))
                        break
                variant("claim_with_amount", lambda v: act(v, ws[0], ZERO, 1, "", "claim"))
                variant("claim_recipient_not_zero", lambda v: act(v, ws[0], ws[1].address, 0, "", "claim"))
            # attestations
            if live_ws:
                Aw = live_ws[0]
                nxt = i                                                  # index of the block being built
                def att(h, memo=None, **kw):
                    a = dict(sender=Aw.address, recipient=ZERO, amount=0, fee=0, nonce=h, timestamp=0, tx_type="attestation",
                             memo=bc.chain[h].hash if memo is None else memo, public_key=Aw.public_key_hex, chain_id=bc.chain_id)
                    a.update(kw)
                    t = Transaction(**a)
                    t.signature = Aw.sign(t.tx_hash())
                    return t
                fresh = [h for h in range(max(nxt - 3, C.VALIDATOR_PHASE_START), nxt)
                         if Aw.address not in bc.attest_book.get(h, ()) and vals[Aw.address].is_active(h)
                         and not any(t.tx_type == "attestation" and t.sender == Aw.address and t.nonce == h for t in cand.transactions)]
                if fresh:
                    h0 = fresh[0]
                    variant("att_wrong_hash", lambda v: v.transactions.append(att(h0, memo="ee" * 32)))
                    variant("att_nonzero_fee", lambda v: v.transactions.append(att(h0, fee=1)))
                    variant("att_nonzero_amount", lambda v: v.transactions.append(att(h0, amount=1)))
                    variant("att_nonzero_timestamp", lambda v: v.transactions.append(att(h0, timestamp=5)))
                    variant("att_recipient_not_zero", lambda v: v.transactions.append(att(h0, recipient=ws[1].address)))
                    variant("att_wrong_chain_id", lambda v: v.transactions.append(att(h0, chain_id="other-chain")))
                    variant("att_duplicate_in_block", lambda v: (v.transactions.append(att(h0)), v.transactions.append(att(h0, memo=bc.chain[h0].hash))))
                    bad_sig = att(h0)
                    bad_sig.signature = bad_sig.signature[:-2] + ("00" if bad_sig.signature[-2:] != "00" else "01")
                    variant("att_bad_signature", lambda v: v.transactions.append(copy.deepcopy(bad_sig)))
                    variant("att_height_in_the_future", lambda v: v.transactions.append(att(nxt, memo="ab" * 32)))
                    if nxt - 4 >= 0:
                        variant("att_height_outside_window", lambda v: v.transactions.append(att(nxt - 4)))
                    if non_v:
                        Xw = non_v[0]
                        def att_x(v):
                            t = Transaction(sender=Xw.address, recipient=ZERO, amount=0, fee=0, nonce=h0, timestamp=0, tx_type="attestation",
                                            memo=bc.chain[h0].hash, public_key=Xw.public_key_hex, chain_id=bc.chain_id)
                            t.signature = Xw.sign(t.tx_hash())
                            v.transactions.append(t)
                        variant("att_not_a_validator", att_x)
                    def att_other_key(v):
                        t = att(h0)
                        o = ws[(ws.index(Aw) + 1) % 5]
                        t.public_key = o.public_key_hex
                        t.signature = o.sign(t.tx_hash())
                        v.transactions.append(t)
                    variant("att_signed_by_other_key", att_other_key)
                    variant("att_no_signature", lambda v: v.transactions.append(Transaction(**{**att(h0).to_dict(), "signature": ""})))
                done = [h for h in range(max(nxt - 3, C.VALIDATOR_PHASE_START), nxt) if Aw.address in bc.attest_book.get(h, ())]
                if done:
                    variant("att_already_in_the_chain", lambda v: v.transactions.append(att(done[0])))
            # ---------- governance variants ----------
            gv = bc.governance
            cost = C.GOV_DEPOSIT
            Gw = next((w_ for w_ in ws if free_bal(w_.address) > cost + 6 * ACTION_FEE), None)
            body = {"kind": "text", "title": "T", "text": "D"}
            gp = lambda v, amount=cost, memo=None, to=ZERO: act(v, Gw, to, amount, json.dumps(body) if memo is None else memo, "gov_propose")
            if Gw is not None:
                feat = lambda **kw: json.dumps({"kind": "feature", "feature": "shield", "action": "activate", "title": "t", **kw})
                variant("gov_propose_cost_too_low", lambda v: gp(v, cost - 1))
                variant("gov_propose_cost_too_high", lambda v: gp(v, cost + 1))
                variant("gov_propose_free", lambda v: gp(v, 0))
                variant("gov_propose_recipient_not_zero", lambda v: gp(v, to=ws[1].address if Gw is not ws[1] else ws[2].address))
                variant("gov_propose_not_json", lambda v: gp(v, memo="please"))
                variant("gov_propose_empty_object", lambda v: gp(v, memo="{}"))
                variant("gov_propose_json_array", lambda v: gp(v, memo='["title"]'))
                variant("gov_propose_no_kind", lambda v: gp(v, memo=json.dumps({"title": "t", "text": ""})))
                variant("gov_propose_unknown_kind", lambda v: gp(v, memo=json.dumps({"kind": "law", "title": "t", "text": ""})))
                variant("gov_propose_extra_key", lambda v: gp(v, memo=json.dumps({**body, "x": 1})))
                variant("gov_propose_text_missing", lambda v: gp(v, memo=json.dumps({"kind": "text", "title": "t"})))
                variant("gov_propose_empty_title", lambda v: gp(v, memo=json.dumps({"kind": "text", "title": "", "text": ""})))
                variant("gov_propose_title_too_long", lambda v: gp(v, memo=json.dumps({"kind": "text", "title": "ё" * 101, "text": ""})))
                variant("gov_propose_text_too_long", lambda v: gp(v, memo=json.dumps({"kind": "text", "title": "t", "text": "x" * 1001})))
                variant("gov_propose_title_not_text", lambda v: gp(v, memo='{"kind":"text","title":5,"text":""}'))
                variant("gov_propose_unknown_feature", lambda v: gp(v, memo=json.dumps({"kind": "feature", "feature": "mint", "action": "activate", "title": "t"})))
                variant("gov_propose_unknown_action", lambda v: gp(v, memo=feat(action="delete")))
                variant("gov_propose_feature_with_text", lambda v: gp(v, memo=feat(text="")))
                if not gv.feature_paused("spool"):
                    variant("gov_propose_resume_not_paused", lambda v: gp(v, memo=json.dumps({"kind": "feature", "feature": "spool", "action": "resume", "title": "t"})))
                open_f = [p_["feature"] for p_ in gv.unfinished() if p_["kind"] == "feature"]
                if open_f:
                    variant("gov_propose_feature_already_open", lambda v: gp(v, memo=json.dumps({"kind": "feature", "feature": open_f[0], "action": "pause", "title": "t"})))
                variant("gov_propose_too_deep", lambda v: gp(v, memo='{"kind":"text","title":"t","text":"","x":' + "[" * 17 + "]" * 17 + "}"))
                variant("gov_propose_lone_surrogate", lambda v: gp(v, memo='{"kind":"text","title":"\\ud800","text":""}'))
            live_p = [pid for pid, pr in sorted(gv.proposals.items()) if pr["status"] == "voting" and i <= pr["vote_end"]]
            done_p = [pid for pid, pr in sorted(gv.proposals.items()) if pr["status"] != "voting"]
            Vw = next((w_ for w_ in ws if bc.registry.has_bonded_stake(w_.address) and free_bal(w_.address) > 4 * ACTION_FEE), None)
            in_block = {t.sender for t in cand.transactions[1:] if t.tx_type in ("stake", "validator_register")}
            NB = next((w_ for w_ in list(ws) + [ap, mid] if not bc.registry.has_bonded_stake(w_.address)
                       and w_.address not in in_block and free_bal(w_.address) > 4 * ACTION_FEE), None)
            if Vw is not None:
                vm = lambda prop, choice: json.dumps({"prop": prop, "choice": choice})
                variant("gov_vote_unknown_proposal", lambda v: act(v, Vw, ZERO, 0, vm("0" * 64, "yes"), "gov_vote"))
                variant("gov_vote_not_json", lambda v: act(v, Vw, ZERO, 0, "yes", "gov_vote"))
                variant("gov_vote_empty_object", lambda v: act(v, Vw, ZERO, 0, "{}", "gov_vote"))
                variant("gov_vote_with_amount", lambda v: act(v, Vw, ZERO, 1, vm("0" * 64, "yes"), "gov_vote"))
                variant("gov_vote_prop_not_text", lambda v: act(v, Vw, ZERO, 0, '{"prop":1,"choice":"yes"}', "gov_vote"))
                variant("gov_vote_choice_missing", lambda v: act(v, Vw, ZERO, 0, '{"prop":"x"}', "gov_vote"))
                if live_p:
                    pid = live_p[0]
                    variant("gov_vote_choice_maybe", lambda v: act(v, Vw, ZERO, 0, vm(pid, "maybe"), "gov_vote"))
                    variant("gov_vote_choice_uppercase", lambda v: act(v, Vw, ZERO, 0, vm(pid, "YES"), "gov_vote"))
                    variant("gov_vote_choice_not_text", lambda v: act(v, Vw, ZERO, 0, json.dumps({"prop": pid, "choice": 1}), "gov_vote"))
                    variant("gov_vote_extra_key", lambda v: act(v, Vw, ZERO, 0, json.dumps({"prop": pid, "choice": "yes", "w": 1}), "gov_vote"))
                    if NB is not None:
                        variant("gov_vote_without_bonded_stake", lambda v: act(v, NB, ZERO, 0, vm(pid, "yes"), "gov_vote"))
                if done_p:
                    variant("gov_vote_after_the_vote_ended", lambda v: act(v, Vw, ZERO, 0, vm(done_p[0], "yes"), "gov_vote"))
            variant("duplicate_in_block", lambda v: v.transactions.append(copy.deepcopy(v.transactions[1])))
            variant("second_coinbase", lambda v: v.transactions.append(Transaction(ZERO, miner.address, 0, 0, i, 0, tx_type="coinbase")))
            variant("coinbase_nonce", lambda v: setattr(v.transactions[0], "nonce", i + 1), fix=False)
            variant("coinbase_inflation", lambda v: setattr(v.transactions[0], "amount", v.transactions[0].amount + 1), fix=False)
            variant("coinbase_bad_sender", lambda v: setattr(v.transactions[0], "sender", ut.sender), fix=False)
            variant("coinbase_empty_recipient", lambda v: setattr(v.transactions[0], "recipient", ""), fix=False)
            variant("coinbase_not_first", lambda v: v.transactions.reverse(), fix=False)
            variant("coinbase_fee", lambda v: setattr(v.transactions[0], "fee", 1), fix=False)
            variant("no_coinbase", lambda v: v.transactions.pop(0), fix=False)
            variant("empty_block", lambda v: setattr(v, "transactions", []), fix=False)
            if old is not None:
                variant("replayed_old_tx", lambda v: v.transactions.append(copy.deepcopy(old)))
            variant("backwards_timestamp", lambda v: setattr(v, "timestamp", bc.last_block.timestamp - 1))
            def _future(v):
                v.index += 1
                v.transactions[0].nonce = v.index
            variant("future_index", _future)
            v = copy.deepcopy(cand)
            for n in range(100_000):
                v.nonce = n
                v.hash = v.compute_hash()
                if not P.meets_difficulty(v.hash, v.difficulty):
                    break
            assert not P.meets_difficulty(v.hash, v.difficulty)
            assert not bc.submit_block(copy.deepcopy(v))[0]
            out["rejects"].append({"before_block": i, "name": "insufficient_pow", "now": v.timestamp, "block": v.to_dict(), "py_error": "pow"})
            # bad merkle / bad difficulty / bad hash: tampered AFTER mining
            v = copy.deepcopy(cand); v.merkle_root = "f" * 64; v.hash = v.compute_hash()
            assert not bc.submit_block(copy.deepcopy(v))[0]
            out["rejects"].append({"before_block": i, "name": "bad_merkle", "now": v.timestamp, "block": v.to_dict(), "py_error": "merkle"})
            v = copy.deepcopy(cand); v.hash = "0" * 64
            assert not bc.submit_block(copy.deepcopy(v))[0]
            out["rejects"].append({"before_block": i, "name": "bad_hash", "now": v.timestamp, "block": v.to_dict(), "py_error": "hash"})
            v = copy.deepcopy(cand); v.difficulty += 1; v.hash = v.compute_hash()
            assert not bc.submit_block(copy.deepcopy(v))[0]
            out["rejects"].append({"before_block": i, "name": "wrong_difficulty", "now": v.timestamp, "block": v.to_dict(), "py_error": "difficulty"})
            assert state_hash(bc) == before

        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, (i, msg)
        all_txs.extend(t for t in cand.transactions[1:])
        out["blocks"].append({"block": rec, "now": cand.timestamp, "state_hash": state_hash(bc)})

    out["final_state_view"] = state_view(bc)
    out["final_state_hash"] = state_hash(bc)
    if not write:
        return out
    path = os.path.join(ROOT, "docs", "golden_chain_a.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    dst = os.path.join(ROOT, "artcoin-rs", "vectors")
    os.makedirs(dst, exist_ok=True)
    shutil.copy(path, dst)
    print("wrote", path, os.path.getsize(path), "bytes;", len(out["blocks"]), "blocks,",
          len(out["rejects"]), "invalid variants, nfts:", len(bc.nfts), "utxo:", len(out["final_state_view"]["utxo"]))
    return out


def cap_scenario():
    """MAX_SUPPLY = 120 ART: 2 blocks of 50 ART fit, the third coinbase would exceed the cap."""
    C.INITIAL_DIFFICULTY = 4
    C.LAUNCH_TIMESTAMP = 1_699_999_000
    C.COINBASE_MATURITY = 1      # (the vectors spend a coinbase right after mining it; tools/gen_maturity_golden.py covers the rule)   # just before block 1 (~1.7e9): the ASERT anchor is the LAUNCH time, not block 1's timestamp
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.MAX_SUPPLY = 120 * 10 ** 8
    bc = Blockchain(testnet=True)
    w = Wallet("cap", _entropy=hashlib.sha256(b"cap").digest()[:16])
    out = {"stage": "cap", "params": params(), "testnet": True, "chain_id": bc.chain_id,
           "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    ts = 1_700_000_000
    for i in (1, 2):
        cand = bc.create_candidate(w.address)
        cand.timestamp = ts + 30 * i
        cand.transactions[0].timestamp = cand.timestamp
        cand.difficulty = bc.required_difficulty(cand.timestamp)
        cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        assert bc.submit_block(cand)[0]
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
    cand = bc.create_candidate(w.address)
    cand.timestamp = ts + 90
    cand.transactions[0].timestamp = cand.timestamp
    cand.difficulty = bc.required_difficulty(cand.timestamp)
    cand = mine(cand)
    before = state_hash(bc)
    ok, msg = bc.submit_block(copy.deepcopy(cand))
    assert not ok and "Supply cap" in msg, msg
    assert state_hash(bc) == before
    out["rejects"].append({"before_block": 3, "name": "supply_cap", "now": cand.timestamp, "block": cand.to_dict(), "py_error": msg})
    # a smaller coinbase (the miner burns the difference) still fits
    cand.transactions[0].amount = 20 * 10 ** 8
    cand = mine(cand)
    rec = copy.deepcopy(cand.to_dict())
    assert bc.submit_block(cand)[0]
    out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    path = os.path.join(ROOT, "docs", "golden_chain_cap.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    shutil.copy(path, os.path.join(ROOT, "artcoin-rs", "vectors"))
    print("wrote", path)


def attest_scenario():
    """One validator registers at height 22 and must be ACTIVE (22 + MIN_ACTIVE_BLOCKS = 27) at the height it
    attests. Boundary cases: the last inactive height (26) attested from block 27 (when the block index is
    already >= 27) is invalid; height 27 is valid."""
    C.INITIAL_DIFFICULTY = 4
    C.LAUNCH_TIMESTAMP = 1_699_999_000
    C.COINBASE_MATURITY = 1      # (the vectors spend a coinbase right after mining it; tools/gen_maturity_golden.py covers the rule)   # just before block 1 (~1.7e9): the ASERT anchor is the LAUNCH time, not block 1's timestamp
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.VALIDATOR_PHASE_START = 5
    C.VALIDATOR_STAKE_MIN = 100 * 10 ** 8
    C.EPOCH_BLOCKS = 12
    C.ARTNAMES_ACTIVATION_HEIGHT = 1; C.ARTNFT_TRANSFER_HEIGHT = 1     # (rules v10; the vectors move ArtNFTs early)
    registry_mod.MIN_ACTIVE_BLOCKS = 5
    bc = Blockchain(testnet=True)
    w = Wallet("att", _entropy=hashlib.sha256(b"att").digest()[:16])
    reporter = Wallet("reporter", _entropy=hashlib.sha256(b"att-reporter").digest()[:16])   # submits the slash evidence
    out = {"stage": "attest", "params": params(), "testnet": True, "chain_id": bc.chain_id,
           "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    ts, nonce = 1_700_000_000, 0
    attested = set()
    for i in range(1, 46):
        ts += 30
        bc.pending_tx = []
        if i == 23:
            ids = sorted(bc.nfts)[:20]
            nonce += 1
            bc.pending_tx.append(transfer(w, ZERO, C.VALIDATOR_BURN, ACTION_FEE, nonce, ts - 5, bc.chain_id,
                                          json.dumps({"burn": ids[:10], "lock": ids[10:]}), "validator_register"))
        if i == 30:                                  # fund the reporter (it pays the slash transaction's fee)
            nonce += 1
            bc.pending_tx.append(transfer(w, reporter.address, 5 * 10 ** 8, ACTION_FEE, nonce, ts - 5, bc.chain_id))
        slash_tx = None
        if i == 40:
            # v4 equivocation: the validator signed block 35 AND another block at height 35 -> slashed (docs/27-chainlocks.md)
            def ev(a_hash, b_hash, chain_id=None, sig_from=None, validator=None):
                cid = chain_id or bc.chain_id
                sa = w.create_attestation(cid, 35, a_hash)
                sb = (sig_from or w).create_attestation(cid, 35, b_hash)
                return json.dumps({"validator": validator or w.address, "height": 35, "pk": w.public_key_hex,
                                   "a": {"hash": a_hash, "sig": sa.signature}, "b": {"hash": b_hash, "sig": sb.signature}},
                                  separators=(",", ":"), sort_keys=True)
            slash_tx = transfer(reporter, ZERO, 0, ACTION_FEE, 1, ts - 5, bc.chain_id, ev(bc.chain[35].hash, "ab" * 32),
                                "validator_slash")
            bad_ev = {"slash_same_block": ev(bc.chain[35].hash, bc.chain[35].hash),
                      "slash_bad_signature": ev(bc.chain[35].hash, "ab" * 32, sig_from=reporter),
                      "slash_other_chain": ev(bc.chain[35].hash, "ab" * 32, chain_id="ffffffffffffmain"),
                      "slash_not_a_validator": ev(bc.chain[35].hash, "ab" * 32, validator=reporter.address)}
        info = bc.registry.validators.get(w.address)
        if info is not None and i % 4 != 0:          # every 4th block carries none: the next one catches up on 2-3 heights
            for h in range(max(i - 3, C.VALIDATOR_PHASE_START), i):
                if (h in attested) or not info.is_active(h):
                    continue
                attested.add(h)
                at = Transaction(sender=w.address, recipient=ZERO, amount=0, fee=0, nonce=h, timestamp=0, tx_type="attestation",
                                 memo=bc.chain[h].hash, public_key=w.public_key_hex, chain_id=bc.chain_id)
                at.signature = w.sign(at.tx_hash())
                ok_, msg_ = bc.add_attestation(at)
                assert ok_, msg_
        cand = bc.create_candidate(w.address)
        cand.timestamp = ts
        cand.transactions[0].timestamp = ts
        cand.difficulty = bc.required_difficulty(ts)
        cand = mine(cand)
        if slash_tx is not None:
            before = state_hash(bc)
            for name, memo in bad_ev.items():
                v = copy.deepcopy(cand)
                v.transactions.append(transfer(reporter, ZERO, 0, ACTION_FEE, 1, ts - 5, bc.chain_id, memo, "validator_slash"))
                v.merkle_root = merkle_root([t.tx_hash() for t in v.transactions])
                mine(v)
                ok, msg = bc.submit_block(copy.deepcopy(v))
                assert not ok, f"python accepted {name}"
                assert state_hash(bc) == before
                out["rejects"].append({"before_block": i, "name": name, "now": v.timestamp, "block": v.to_dict(), "py_error": msg})
            cand.transactions.append(slash_tx)
            cand.merkle_root = merkle_root([t.tx_hash() for t in cand.transactions])
            cand = mine(cand)
        if info is not None:
            before = state_hash(bc)
            for h in range(max(i - 3, C.VALIDATOR_PHASE_START), i):
                if info.is_active(h):
                    continue
                at = Transaction(sender=w.address, recipient=ZERO, amount=0, fee=0, nonce=h, timestamp=0, tx_type="attestation",
                                 memo=bc.chain[h].hash, public_key=w.public_key_hex, chain_id=bc.chain_id)
                at.signature = w.sign(at.tx_hash())
                v = copy.deepcopy(cand)
                v.transactions.append(at)
                v.difficulty = bc.required_difficulty(v.timestamp)
                mine(v)
                ok, msg = bc.submit_block(copy.deepcopy(v))
                assert not ok, f"python accepted an attestation for inactive height {h} in block {i}"
                assert state_hash(bc) == before
                out["rejects"].append({"before_block": i, "name": f"att_inactive_h{h - info.registered_at}_in_block_{i - info.registered_at}",
                                       "now": v.timestamp, "block": v.to_dict(), "py_error": msg})
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, (i, msg)
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    path = os.path.join(ROOT, "docs", "golden_chain_attest.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    shutil.copy(path, os.path.join(ROOT, "artcoin-rs", "vectors"))
    print("wrote", path, len(out["blocks"]), "blocks,", len(out["rejects"]), "invalid variants")


def _claim_cap_chain(max_supply, mode):
    """A single validator (also the only miner) earns rewards; at block K it claims them.
    mode "probe" -> returns (supply before the block, coinbase of the claim block, claimable) without a cap;
    mode "reject" / "accept" -> MAX_SUPPLY = supply + coinbase + claimable (- 1 for reject)."""
    K = 60
    C.INITIAL_DIFFICULTY = 4
    C.LAUNCH_TIMESTAMP = 1_699_999_000
    C.COINBASE_MATURITY = 1      # (the vectors spend a coinbase right after mining it; tools/gen_maturity_golden.py covers the rule)   # just before block 1 (~1.7e9): the ASERT anchor is the LAUNCH time, not block 1's timestamp
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.VALIDATOR_PHASE_START = 5
    C.VALIDATOR_STAKE_MIN = 100 * 10 ** 8
    C.EPOCH_BLOCKS = 12
    C.ARTNAMES_ACTIVATION_HEIGHT = 1; C.ARTNFT_TRANSFER_HEIGHT = 1     # (rules v10; the vectors move ArtNFTs early)
    registry_mod.MIN_ACTIVE_BLOCKS = 5
    if max_supply is not None:
        C.MAX_SUPPLY = max_supply
    bc = Blockchain(testnet=True)
    w = Wallet("claimcap", _entropy=hashlib.sha256(b"claimcap").digest()[:16])
    out = {"stage": "claim_cap_" + mode, "params": params(), "testnet": True, "chain_id": bc.chain_id,
           "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    ts, nonce, attested = 1_700_000_000, 0, set()
    for i in range(1, K + 1):
        ts += 30
        bc.pending_tx = []
        if i == 23:
            ids = sorted(bc.nfts)[:20]
            nonce += 1
            bc.pending_tx.append(transfer(w, ZERO, C.VALIDATOR_BURN, ACTION_FEE, nonce, ts - 5, bc.chain_id,
                                          json.dumps({"burn": ids[:10], "lock": ids[10:]}), "validator_register"))
        info = bc.registry.validators.get(w.address)
        if info is not None:
            for h in range(max(i - 3, C.VALIDATOR_PHASE_START), i):
                if h in attested or not info.is_active(h):
                    continue
                attested.add(h)
                at = Transaction(sender=w.address, recipient=ZERO, amount=0, fee=0, nonce=h, timestamp=0, tx_type="attestation",
                                 memo=bc.chain[h].hash, public_key=w.public_key_hex, chain_id=bc.chain_id)
                at.signature = w.sign(at.tx_hash())
                assert bc.add_attestation(at)[0]
        claim_block = (i == K and mode in ("probe", "accept", "reject"))
        if claim_block:
            nonce += 1
            bc.pending_tx.append(transfer(w, ZERO, 0, ACTION_FEE, nonce, ts - 5, bc.chain_id, "", "claim"))
        cand = bc.create_candidate(w.address)
        cand.timestamp = ts
        cand.transactions[0].timestamp = ts
        cand.difficulty = bc.required_difficulty(ts)
        cand = mine(cand)
        if claim_block:
            owed = int(round(bc.registry.staker_rewards.get(w.address, 0.0) * 10 ** 8)) + int(round(bc.registry.validators[w.address].total_earned * 10 ** 8))
            assert owed > 0, "the validator has nothing to claim yet"
            if mode == "probe":
                return bc.utxo.total_supply(), cand.transactions[0].amount, owed
            if mode == "reject":
                before = state_hash(bc)
                ok, msg = bc.submit_block(copy.deepcopy(cand))
                assert not ok and "Supply cap" in msg, msg
                assert state_hash(bc) == before
                out["rejects"].append({"before_block": i, "name": "claim_mint_exceeds_supply_cap", "now": cand.timestamp,
                                       "block": cand.to_dict(), "py_error": msg})
                # the same block without the claim is fine
                bc.pending_tx = []
                cand = bc.create_candidate(w.address)
                cand.timestamp = ts
                cand.transactions[0].timestamp = ts
                cand.difficulty = bc.required_difficulty(ts)
                cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, (i, msg)
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    return out


def claim_cap_scenarios():
    supply, cb, owed = _claim_cap_chain(None, "probe")
    default_cap = C.MAX_SUPPLY
    for mode, cap in (("reject", supply + cb + owed - 1), ("accept", supply + cb + owed)):
        out = _claim_cap_chain(cap, mode)
        path = os.path.join(ROOT, "docs", f"golden_chain_claim_cap_{mode}.json")
        with open(path, "w") as f:
            json.dump(out, f, separators=(",", ":"))
        shutil.copy(path, os.path.join(ROOT, "artcoin-rs", "vectors"))
        print("wrote", path, "cap", cap, "supply", supply, "coinbase", cb, "claim", owed)
        C.MAX_SUPPLY = default_cap


if __name__ == "__main__":
    import subprocess
    if len(sys.argv) > 1 and sys.argv[1] == "cap":
        cap_scenario()
    elif len(sys.argv) > 1 and sys.argv[1] == "attest":
        attest_scenario()
    elif len(sys.argv) > 1 and sys.argv[1] == "claimcap":
        claim_cap_scenarios()
    else:
        main()
        # the cap scenario patches global constants, so run it in a fresh interpreter
        subprocess.run([sys.executable, __file__, "cap"], check=True)
        subprocess.run([sys.executable, __file__, "attest"], check=True)
        subprocess.run([sys.executable, __file__, "claimcap"], check=True)
