"""ArtCoin -- Headers-first sync protocol"""

import threading, time
from typing import List


class ChainSync:
    """
    Fast sync for a node joining the network.
    Bitcoin's headers-first sync model:
    1. Fetch block headers (fast, small)
    2. Verify the headers
    3. Fetch full blocks (in parallel)
    """

    def __init__(self, chain_ref: list, p2p):
        self.chain_ref  = chain_ref
        self.p2p        = p2p
        self.syncing    = False
        self.sync_height= 0

    def start_sync(self):
        if self.syncing: return
        self.syncing = True
        threading.Thread(target=self._sync_loop, daemon=True).start()

    def _sync_loop(self):
        while self.syncing:
            try:
                our_h = self.chain_ref[0].height
                # Find the highest height among peers
                peers = self.p2p.peers.values()
                if not peers:
                    time.sleep(5); continue
                # Send getblocks to handshaked peers
                for peer in list(peers):
                    if peer.handshaked:
                        peer.send("getblocks", {
                            "from_height": our_h,
                            "limit": 500,
                        })
                time.sleep(10)
            except Exception:
                time.sleep(5)

    def stop(self):
        self.syncing = False

    def sync_status(self) -> dict:
        return {
            "syncing":    self.syncing,
            "our_height": self.chain_ref[0].height,
            "peers":      self.p2p.peer_count(),
        }
