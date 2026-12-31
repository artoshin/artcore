"""tools/stress_spam.py report: a test that passed while ChainLock stalled after the spam and the seed had lost its link
(testnet 3, 19 December) now watches after the drain and compares the nodes' tips."""
import json
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "tools"))
import stress_spam as SS                                         # noqa: E402


def _run(tmp_path, samples, users):
    st = SS.SpamStress.__new__(SS.SpamStress)
    st.a = types.SimpleNamespace(node="http://localhost:5001", count=3, attacker="pay")
    st.out, st.wallets = str(tmp_path), []
    st.state = {"spam": {"samples": samples, "users": users, "doubles": [], "answers": {"accepted": 10}, "accepted": 10,
                         "fees_paid": 1000, "spam_seconds": 600, "drain_seconds": 15, "drain_blocks": 2, "drained": True,
                         "settle_seconds": 900}}
    st.ph_report()
    return {c["name"].split(" (")[0]: c for c in json.load(open(tmp_path / "report.json"))["checks"]}


def _s(t, lag, gap, phase):
    return {"t": t, "answer_s": 0.2, "no_answer": 0, "height": 100, "mempool": 10, "fill_pct": 50.0 if phase == "spam" else 1.0,
            "min_mult": 2, "medium_fee": 1, "cl_lag": lag, "tips": "", "tip_gap": gap, "phase": phase,
            "spam": int(phase == "spam")}


def test_a_stall_after_the_spam_and_a_split_fail(tmp_path):
    S = [_s(1, 6, 0, "spam"), _s(2, 19, 0, "spam"), _s(3, 9, 16, "drain"), _s(4, 53, 37, "after"), _s(5, 6, 0, "after")]
    U = [{"t": 1, "fee": 1, "mult": 1, "ok": True, "why": "", "block_after_s": 20, "dropped": 0, "spam": 1, "hash": "a"},
         {"t": 2, "fee": 1, "mult": 1, "ok": True, "why": "", "block_after_s": None, "dropped": 1, "spam": 1, "hash": "b"}]
    c = _run(tmp_path, S, U)
    assert not c["ChainLock kept up"]["ok"] and "max lag 53" in c["ChainLock kept up"]["detail"]
    assert not c["the nodes stayed together"]["ok"] and "largest gap 37" in c["the nodes stayed together"]["detail"]
    assert c["every accepted ordinary payment reached a block"]["ok"]                  # the dropped one was reported
    assert "1 dropped" in c["every accepted ordinary payment reached a block"]["detail"]


def test_a_good_run_passes(tmp_path):
    S = [_s(1, 6, 0, "spam"), _s(2, 12, 5, "spam"), _s(3, 9, -1, "spam"), _s(4, 7, 0, "after")]
    U = [{"t": 1, "fee": 1, "mult": 1, "ok": True, "why": "", "block_after_s": 20, "dropped": 0, "spam": 1, "hash": "a"}]
    c = _run(tmp_path, S, U)
    assert all(x["ok"] for x in c.values()), c
