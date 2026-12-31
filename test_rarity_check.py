"""tools/rarity_check.py: reads a live node's chain, recomputes each rarity, and notices a wrong one."""
import os
import sys
import threading

from werkzeug.serving import make_server

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
import rarity_check as R  # noqa: E402
from artcoin.core.regtest import mine_instant  # noqa: E402
from artcoin.network.node import create_node  # noqa: E402
from test_assets import Env  # noqa: E402


def test_rarities_of_a_live_chain(capsys):
    e = Env()
    for _ in range(130):
        e.bc.submit_block(mine_instant(e.bc, e.miner.address))
    out = create_node([e.bc], set(), e.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    for lim in list(app.extensions.get("limiter", [])):
        lim.enabled = False
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert R.main(["--node", f"http://127.0.0.1:{srv.server_port}"]) == 0
        text = capsys.readouterr().out
        assert f"{e.bc.height} ArtNFTs" in text and "(0 missing)" in text
        nft = e.bc.chain[7].nft
        nft["rarity"] = "Mythic" if nft["rarity"] != "Mythic" else "Common"
        assert R.main(["--node", f"http://127.0.0.1:{srv.server_port}"]) >= 1
        assert "[FAIL] every rarity follows from its block hash [7]" in capsys.readouterr().out
    finally:
        srv.shutdown()
    print(text)
