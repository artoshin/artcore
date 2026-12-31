#!/usr/bin/env python3
"""Set the genesis message of a network everywhere it is written, before that network starts.

  python3 tools/set_genesis_memo.py mainnet "<message>"        (or: testnet "ArtCoin testnet 5")
  python3 tools/set_genesis_memo.py --sync                     only rewrite the chain ids from the messages in the code

The message is part of the genesis block, so it decides the genesis hash and the chain id. They are written in constants.py,
artcoin-rs params.rs, the wallet, the SDK, the documentation and the pinned tests; one forgotten place is a wallet that refuses
the real network. NEVER run this for a network that has started. Afterwards: rebuild the Rust node, the SDK
(`npm run build` in apps/sdk) and the wallet (`make.sh`), and run the tests."""
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIN_FILES = ["wallet/artcoin-wallet.html", "apps/sdk/src/client.js", "docs/developers/wallet-connect.md", "test_wallet_privacy_js.py",
             "test_wallet_phrase_import_e2e.py", "test_v1_decisions.py"]
CONSTANTS, PARAMS_RS = "artcoin/core/constants.py", "artcoin-rs/consensus/src/params.rs"


def _read(p):
    return open(os.path.join(ROOT, p), encoding="utf-8").read()


def _write(p, s):
    with open(os.path.join(ROOT, p), "w", encoding="utf-8") as f:
        f.write(s)


def _replace_line(path, pattern, line):
    s, n = re.subn(pattern, lambda _m: line, _read(path), flags=re.M)
    if n != 1:
        raise SystemExit(f"{path}: {pattern} found {n} times, expected once; nothing more was changed")
    _write(path, s)


def genesis():
    """{network: genesis hash} of the code as it is on disk now (a fresh process: the constants are read at import)."""
    code = ("import json,sys; sys.path.insert(0, %r)\nfrom artcoin.core.blockchain import Blockchain\n"
            "print(json.dumps({n: Blockchain(testnet=n == 'testnet').chain[0].hash for n in ('mainnet', 'testnet')}))" % ROOT)
    with tempfile.TemporaryDirectory() as fresh:         # not the cached bytecode: "testnet 4" -> "testnet 5" in the same second
        env = {**os.environ, "PYTHONPYCACHEPREFIX": fresh}   # leaves size and time of constants.py as they were
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=ROOT, env=env).stdout
    return json.loads(out.strip().splitlines()[-1])


def sync():
    g = genesis()
    ids = {"main": g["mainnet"][:12] + "main", "test": g["testnet"][:12] + "test"}
    for p in PIN_FILES:
        old = s = _read(p)
        for kind, new in ids.items():
            olds = set(re.findall(r"\b[0-9a-f]{12}%s\b" % kind, s)) - {"1ca3d6ff2f35test", new}      # (the first testnet's id is history)
            for o in olds:
                s = s.replace(o, new)
        if p == "test_v1_decisions.py":
            s = re.sub(r'^MAINNET_GENESIS = "[0-9a-f]{64}"', f'MAINNET_GENESIS = "{g["mainnet"]}"', s, flags=re.M)
        if s != old:
            _write(p, s)
            print("updated", p)
    print("mainnet", ids["main"], g["mainnet"])
    print("testnet", ids["test"], g["testnet"])


def main(argv):
    if argv == ["--sync"]:
        return sync()
    if len(argv) != 2 or argv[0] not in ("mainnet", "testnet"):
        raise SystemExit(__doc__)
    net, memo = argv[0].upper(), argv[1]
    if not memo.isascii() or not memo.isprintable() or any(c in memo for c in "\"'\\"):
        raise SystemExit("the message must be printable ASCII without quotes or backslashes (Python and Rust must hash the same bytes)")
    q = f"'{memo}'" if net == "MAINNET" else f'"{memo}"'
    _replace_line(CONSTANTS, rf"^{net}_GENESIS_MEMO  = .*$", f"{net}_GENESIS_MEMO  = {q}")
    _replace_line(PARAMS_RS, rf"^pub const {net}_GENESIS_MEMO: &str = .*$", f'pub const {net}_GENESIS_MEMO: &str = "{memo}";')
    sync()


if __name__ == "__main__":
    main(sys.argv[1:])
