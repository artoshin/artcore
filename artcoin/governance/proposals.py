"""ArtCoin -- feature-switch governance (consensus rules v5, docs/28-governance.md).

Governance can only flip switches the released code already has: activate a dormant feature (the shield pool, the private
staking pools), pause / resume new deposits into it, or record a text proposal. It cannot change code or any other rule.

Votes are weighted by BONDED stake: the smaller of what was bonded when the proposal was made and when voting ends (the same
own / delegated snapshot the epoch rewards use). A delegator's own vote overrides its validator's; a silent delegator follows
its validator. Everything is integer artoshi; the Rust twin is artcoin-rs/consensus/src/governance.rs.

Life of a proposal (statuses):
    voting -> failed_validators | failed_quorum | vetoed | rejected | passed (text) | signalling (feature)
    signalling -> failed_signal | scheduled -> enacted
"""
from typing import Dict, List, Optional, Tuple

from ..core import constants as C

FEATURES = ("shield", "spool")
FEATURE_ACTIONS = ("activate", "pause", "resume")
CHOICES = ("yes", "no", "veto")
TITLE_MAX = 100
TEXT_MAX = 1000
UNFINISHED = ("voting", "signalling", "scheduled")
_FAILED = ("failed_validators", "failed_quorum", "vetoed", "rejected", "failed_signal")

# Back-compat names (tools / old tests import them); the deposit is C.GOV_DEPOSIT (artoshi).
PROPOSAL_COST = 100.0


def signal_tokens(memo) -> set:
    """The proposal id prefixes (16 hex) a coinbase memo signals for: space-separated tokens 'gov:<16 hex>'."""
    out = set()
    if not isinstance(memo, str):
        return out
    for tok in memo.split(" "):
        if tok.startswith("gov:") and len(tok) == 20:
            h = tok[4:]
            if all(c in "0123456789abcdef" for c in h):
                out.add(h)
    return out


def signal_memo(prefixes) -> str:
    """Coinbase memo a miner writes to signal for the given proposal ids (any length >= 16; sorted, deduplicated)."""
    ps = sorted({str(p).strip().lower()[:16] for p in prefixes if p and len(str(p).strip()) >= 16})
    return " ".join("gov:" + p for p in ps)


def _min_view(then: dict, now: dict) -> List[Tuple[str, str, int]]:
    """[(validator, holder, weight)] with weight = min(then, now) > 0; holder == validator for the own stake. Sorted."""
    out = []
    for v in sorted(then.get("own", {})):
        w = min(int(then["own"][v]), int(now.get("own", {}).get(v, 0)))
        if w > 0:
            out.append((v, v, w))
    for v in sorted(then.get("ext", {})):
        later = now.get("ext", {}).get(v, {})
        for d in sorted(then["ext"][v]):
            w = min(int(then["ext"][v][d]), int(later.get(d, 0)))
            if w > 0:
                out.append((v, d, w))
    return out


class Governance:
    def __init__(self):
        self.proposals: Dict[str, dict] = {}
        self.features: Dict[str, dict] = {f: {"active": False, "paused": False} for f in FEATURES}
        self.cooldown: Dict[str, int] = {}

    # -- queries --------------------------------------------------------------------------------------------------
    def feature_active(self, feature: str) -> bool:
        return bool(self.features.get(feature, {}).get("active"))

    def feature_paused(self, feature: str) -> bool:
        return bool(self.features.get(feature, {}).get("paused"))

    def unfinished(self) -> List[dict]:
        return [p for k, p in sorted(self.proposals.items()) if p["status"] in UNFINISHED]

    def get_active(self, height: int = 0) -> List[dict]:
        return self.unfinished()

    # -- proposal ---------------------------------------------------------------------------------------------------
    def propose(self, d, proposer: str, prop_id: str, tip: int, block_index: int, snapshot: dict) -> Optional[str]:
        """Validate and store a proposal (the deposit is burned by the transaction itself). Error text or None."""
        if not C.GOVERNANCE_ENABLED:
            return "Governance is disabled in this version"
        if block_index < C.GOV_START_HEIGHT:
            return f"Governance starts at block {C.GOV_START_HEIGHT}"
        if not isinstance(d, dict):
            return "Invalid gov_propose payload"
        kind = d.get("kind")
        if kind == "feature":
            keys = {"kind", "feature", "action", "title"}
        elif kind == "text":
            keys = {"kind", "title", "text"}
        else:
            return "Invalid gov_propose payload"
        if set(d) != keys or not all(isinstance(d[k], str) for k in keys):
            return "Invalid gov_propose payload"
        title = d["title"]
        if not (1 <= len(title) <= TITLE_MAX):
            return f"Title must be 1-{TITLE_MAX} characters"
        if kind == "text" and len(d["text"]) > TEXT_MAX:
            return f"Text must be at most {TEXT_MAX} characters"
        if kind == "feature" and (d["feature"] not in FEATURES or d["action"] not in FEATURE_ACTIONS):
            return "Unknown feature or action"
        open_ = self.unfinished()
        if len(open_) >= C.GOV_MAX_OPEN:
            return f"Too many open proposals (max {C.GOV_MAX_OPEN})"
        if any(p["id"][:16] == prop_id[:16] for p in open_):
            return "Proposal id prefix clash"
        feature = action = ""
        if kind == "feature":
            feature, action = d["feature"], d["action"]
            if any(p["kind"] == "feature" and p["feature"] == feature for p in open_):
                return f"A proposal for {feature} is already open"
            st = self.features[feature]
            if action == "activate" and st["active"]:
                return f"{feature} is already active"
            if action == "pause" and (not st["active"] or st["paused"]):
                return f"{feature} is not active or already paused"
            if action == "resume" and (not st["active"] or not st["paused"]):
                return f"{feature} is not paused"
            until = self.cooldown.get(f"{feature}:{action}", 0)
            if block_index < until:
                return f"Cooldown: a new {feature} {action} proposal is possible from block {until}"
        if prop_id in self.proposals:
            return "Proposal id already exists"
        self.proposals[prop_id] = {
            "id": prop_id, "proposer": proposer, "kind": kind, "feature": feature, "action": action,
            "title": title, "text": d.get("text", ""), "created": int(tip), "vote_end": int(tip) + C.GOV_VOTING_PERIOD,
            "snapshot": snapshot, "votes": {}, "status": "voting",
            "tally": None, "signals": 0, "enact_at": 0,
        }
        return None

    def vote(self, d, voter: str, block_index: int, has_stake: bool) -> Optional[str]:
        if not C.GOVERNANCE_ENABLED:
            return "Governance is disabled in this version"
        if not isinstance(d, dict) or set(d) != {"prop", "choice"} or not isinstance(d["prop"], str) \
                or not isinstance(d["choice"], str):
            return "Invalid gov_vote payload"
        p = self.proposals.get(d["prop"])
        if p is None:
            return "Proposal not found"
        if p["status"] != "voting" or block_index > p["vote_end"]:
            return "Voting has ended"
        if d["choice"] not in CHOICES:
            return "Invalid choice (yes, no or veto)"
        if not has_stake:
            return "Only bonded stake can vote"
        p["votes"][voter] = d["choice"]
        return None

    # -- block hook -------------------------------------------------------------------------------------------------
    def block_hook(self, block_index: int, coinbase_memo, active_validators: int, snapshot_now: dict, refund) -> None:
        """End of block `block_index` (after its transactions and unbonding). `refund(addr, artoshi)` credits a claimable
        reward. Order: tally, signal counting / decision, enactment -- each over proposals sorted by id."""
        n = int(block_index)
        sig = signal_tokens(coinbase_memo)
        for pid in sorted(self.proposals):
            p = self.proposals[pid]
            if p["status"] == "voting" and n >= p["vote_end"]:
                self._tally(p, n, active_validators, snapshot_now, refund)
            elif p["status"] == "signalling":
                if p["vote_end"] < n <= p["vote_end"] + C.GOV_SIGNAL_WINDOW and pid[:16] in sig:
                    p["signals"] += 1
                if n >= p["vote_end"] + C.GOV_SIGNAL_WINDOW:
                    if p["signals"] * 10_000 >= C.GOV_SIGNAL_WINDOW * C.GOV_SIGNAL_BPS:
                        p["status"] = "scheduled"
                        p["enact_at"] = max(p["vote_end"] + C.GOV_ENACT_DELAY, _earliest(p["feature"]))
                    else:
                        self._fail(p, "failed_signal", n)
        for pid in sorted(self.proposals):
            p = self.proposals[pid]
            if p["status"] == "scheduled" and p["enact_at"] <= n + 1:
                st = self.features[p["feature"]]
                if p["action"] == "activate":
                    st["active"] = True
                elif p["action"] == "pause":
                    st["paused"] = True
                else:
                    st["paused"] = False
                p["status"] = "enacted"

    def _fail(self, p: dict, status: str, n: int) -> None:
        p["status"] = status
        if p["kind"] == "feature":
            self.cooldown[f"{p['feature']}:{p['action']}"] = n + C.GOV_COOLDOWN

    def _tally(self, p: dict, n: int, active_validators: int, snapshot_now: dict, refund) -> None:
        votes = p["votes"]
        eligible = yes = no = veto = 0
        for v, holder, w in _min_view(p["snapshot"], snapshot_now):
            eligible += w
            choice = votes.get(holder)          # own stake: the validator's vote; a delegation: the delegator's...
            if choice is None:
                choice = votes.get(v)           # ...or, if it did not vote, its validator's
            if choice == "yes":
                yes += w
            elif choice == "no":
                no += w
            elif choice == "veto":
                veto += w
        voted = yes + no + veto
        p["tally"] = {"eligible": eligible, "yes": yes, "no": no, "veto": veto}
        deposit = C.GOV_DEPOSIT
        if active_validators < C.GOV_MIN_VALIDATORS:
            self._fail(p, "failed_validators", n)
            refund(p["proposer"], deposit)
        elif eligible == 0 or voted * 10_000 < eligible * C.GOV_QUORUM_BPS:
            self._fail(p, "failed_quorum", n)
        elif 3 * veto >= voted:
            self._fail(p, "vetoed", n)
        elif 3 * yes < 2 * voted:
            self._fail(p, "rejected", n)
            refund(p["proposer"], deposit)
        else:
            p["status"] = "passed" if p["kind"] == "text" else "signalling"
            refund(p["proposer"], deposit)

    # -- copy / persistence ---------------------------------------------------------------------------------------
    def fast_copy(self) -> "Governance":
        import copy as _copy
        g = Governance.__new__(Governance)
        g.proposals = {}
        for k, p in self.proposals.items():
            q = dict(p)
            q["votes"] = dict(p["votes"])
            q["tally"] = dict(p["tally"]) if p["tally"] else None
            q["snapshot"] = p["snapshot"]          # never mutated after the proposal is made
            g.proposals[k] = q
        g.features = {f: dict(s) for f, s in self.features.items()}
        g.cooldown = dict(self.cooldown)
        for k, v in self.__dict__.items():
            if k not in g.__dict__:
                g.__dict__[k] = _copy.deepcopy(v)
        return g

    def view(self) -> dict:
        """Consensus view (state hash): integers and text only."""
        return {
            "proposals": {k: _proposal_view(p) for k, p in sorted(self.proposals.items())},
            "features": {f: {"active": bool(s["active"]), "paused": bool(s["paused"])} for f, s in sorted(self.features.items())},
            "cooldown": {k: int(v) for k, v in sorted(self.cooldown.items())},
        }

    def to_dict(self) -> dict:
        return self.view()

    @classmethod
    def from_dict(cls, d: dict) -> "Governance":
        g = cls()
        d = d or {}
        for k, p in (d.get("proposals") or {}).items():
            if not isinstance(p, dict) or "kind" not in p:
                continue                              # a v1 proposal (pre-v5 snapshot): not part of the v5 state
            q = dict(p)
            q["votes"] = dict(p.get("votes", {}))
            q["tally"] = dict(p["tally"]) if p.get("tally") else None
            q["snapshot"] = {"ext": {v: {s: int(x) for s, x in row.items()} for v, row in p["snapshot"].get("ext", {}).items()},
                             "own": {v: int(x) for v, x in p["snapshot"].get("own", {}).items()}}
            g.proposals[k] = q
        for f, s in (d.get("features") or {}).items():
            if f in g.features:
                g.features[f] = {"active": bool(s.get("active")), "paused": bool(s.get("paused"))}
        g.cooldown = {k: int(v) for k, v in (d.get("cooldown") or {}).items()}
        return g


def _proposal_view(p: dict) -> dict:
    snap = p["snapshot"]
    return {
        "id": p["id"], "proposer": p["proposer"], "kind": p["kind"], "feature": p["feature"], "action": p["action"],
        "title": p["title"], "text": p["text"], "created": int(p["created"]), "vote_end": int(p["vote_end"]),
        "snapshot": {"ext": {v: {s: int(x) for s, x in sorted(row.items())} for v, row in sorted(snap.get("ext", {}).items())},
                     "own": {v: int(x) for v, x in sorted(snap.get("own", {}).items())}},
        "votes": {a: c for a, c in sorted(p["votes"].items())},
        "status": p["status"],
        "tally": None if not p["tally"] else {k: int(p["tally"][k]) for k in ("eligible", "yes", "no", "veto")},
        "signals": int(p["signals"]), "enact_at": int(p["enact_at"]),
    }


def _earliest(feature: str) -> int:
    return C.SHIELD_ACTIVATION_HEIGHT if feature == "shield" else C.SPOOL_ACTIVATION_HEIGHT


def feature_of(tx_type: str) -> Optional[str]:
    if tx_type in ("shield_deposit", "shield_withdraw"):
        return "shield"
    if tx_type in ("spool_deposit", "spool_withdraw", "spool_transfer"):
        return "spool"
    return None


def feature_problem(gov: "Governance", tx_type: str, block_index: int) -> Optional[str]:
    """Activation rule of a shield / staking-pool action in block `block_index` (None = allowed)."""
    f = feature_of(tx_type)
    if f is None:
        return None
    act = _earliest(f)
    if block_index < act:
        return f"{tx_type} is not active before block {act}"
    if C.FEATURE_GOVERNANCE:
        if not gov.feature_active(f):
            return f"{tx_type} is not active: the {f} feature has not been switched on by governance"
        if tx_type in ("shield_deposit", "spool_deposit") and gov.feature_paused(f):
            return f"{tx_type} is paused by governance (withdrawals stay open)"
    return None
