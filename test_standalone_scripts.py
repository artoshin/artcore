"""The standalone tools are run as SCRIPTS (python3 artcoin/validator/standalone.py ...): from any directory, with no PYTHONPATH.
(A regression: the banner import failed with "No module named 'artcoin'" when run this way.)"""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.mark.parametrize("script", ["artcoin/validator/standalone.py", "artcoin/miner/standalone.py", "cli.py",
                                    "tools/testnet_check.py", "tools/seed_check.py", "local_testnet/local_testnet.py"])
def test_script_starts_from_another_directory_without_pythonpath(script, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    r = subprocess.run([sys.executable, os.path.join(HERE, script), "--help"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, (script, r.stderr[-600:])
    assert "ModuleNotFoundError" not in r.stderr + r.stdout


def test_validator_tool_prints_the_attest_banner(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    r = subprocess.run([sys.executable, os.path.join(HERE, "artcoin/validator/standalone.py"), "--help"], cwd=tmp_path, env=env,
                       capture_output=True, text=True, timeout=60)
    assert "ArtCoin Attest" in r.stdout
