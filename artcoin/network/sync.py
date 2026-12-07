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


class MiningGate:
    """Decides whether this node may mine now (the node's own miner and /mine/candidate for external miners).

    A node that mines before it has the network's chain builds its own branch: from an empty database it starts at
    genesis, whose timestamp is far in the past, so ASERT drops the difficulty to the floor and the node finds
    hundreds of easy blocks in minutes. Once that branch forks deeper than MAX_REORG_DEPTH the node can never return
    to the real chain. So:

      * with peers connected, mine only when no peer has announced a higher block than our tip;
      * with no peer connected, mine only if the node was started without any peer or seed (the first node of a
        new network, a local test); otherwise wait for a peer;
      * a peer that announces a higher block but sends nothing for STALL_SECS (it lies, or it is on a branch we
        reject) no longer holds mining back.
    """

    STALL_SECS = 180

    def __init__(self, chain_ref: list, p2p, solo: bool):
        self.chain_ref = chain_ref
        self.p2p = p2p
        self.solo = solo
        self._last_h = chain_ref[0].height
        self._last_progress = time.time()

    def check(self):
        """(ready, reason): reason says why mining waits ("" when ready)."""
        h = self.chain_ref[0].height
        now = time.time()
        if h != self._last_h:
            self._last_h, self._last_progress = h, now
        best, n = self.p2p.best_peer_height() if self.p2p is not None else (-1, 0)
        if n == 0:
            return (True, "") if self.solo else (False, "waiting for a peer to sync from")
        if best <= h:
            return True, ""
        if now - self._last_progress > self.STALL_SECS:
            return True, ""
        return False, f"syncing: block {h} of {best}"
