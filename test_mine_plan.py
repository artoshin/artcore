"""deploy/mine_plan.py: the miner works through a list of addresses."""
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "deploy"))
import mine_plan as M  # noqa: E402
from artcoin.wallet.wallet import Wallet  # noqa: E402

A, B, D = (Wallet(x).address for x in "abd")


def test_the_plan_is_checked():
    text = f"# comment\n{A} until-block 1000\n\n{B} artnfts 22   # val2\n{D} forever\n"
    assert M.parse(text) == [(A, "until-block", 1000), (B, "artnfts", 22), (D, "forever", 0)]
    typo = A[:-1] + ("0" if A[-1] != "0" else "1")
    for bad in ("", "# only a comment", f"{typo} forever", f"{A} until-block 5", f"{A} forever\n{B} forever", f"{A} artnfts x\n{B} forever",
                f"{A} artnfts 0\n{B} forever", f"{A} until 5\n{B} forever", f"{A} artnfts 2\n{A} artnfts 2\n{B} forever"):
        with pytest.raises(ValueError):
            M.parse(bad)


def test_a_finished_step_stays_finished():
    steps = M.parse(f"{A} until-block 1000\n{B} artnfts 22\n{D} forever")
    state = {"height": 999, "nft_count": 0}
    ask = lambda path: state
    done = set()

    def step():
        s, new = M.current(steps, done, ask)
        done.update(M.key(x) for x in new)
        return s[0]
    assert step() == A
    state["height"] = 1000; assert step() == B
    state["nft_count"] = 21; assert step() == B
    state["nft_count"] = 22; assert step() == D
    state.update(nft_count=2, height=3)                       # 20 went into the registration, a short reorganisation
    assert step() == D


def test_the_server_scripts_are_valid_shell():
    for f in ("lib_server.sh", "server_public.sh", "server_private.sh", "artcoin-admin"):
        p = os.path.join(ROOT, "deploy", f)
        assert subprocess.run(["bash", "-n", p]).returncode == 0
        if f != "lib_server.sh": assert os.access(p, os.X_OK), f
