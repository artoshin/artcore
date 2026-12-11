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
                now = time.time()
                for peer in list(peers):
                    # a batch whose last block never came would hold `sync_until` for ever: no fork search would
                    # ever run again for this peer (p2p._on_block searches only when no batch is in flight)
                    if getattr(peer, "sync_until", None) is not None and now - getattr(peer, "_sync_since", now) > 60:
                        peer.sync_until = None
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
    FORK_SEARCH_SECS = 60

    def __init__(self, chain_ref: list, p2p, solo: bool):
        self.chain_ref = chain_ref
        self.p2p = p2p
        self.solo = solo
        self._last_h = chain_ref[0].height
        self._last_progress = time.time()
        self._searched = False          # a deep fork search was asked for in the current stall
        self._warned = False

    def check(self):
        """(ready, reason): reason says why mining waits ("" when ready)."""
        h = self.chain_ref[0].height
        now = time.time()
        if h != self._last_h:
            self._last_h, self._last_progress = h, now
            self._searched = self._warned = False
        best, n = self.p2p.best_peer_height() if self.p2p is not None else (-1, 0)
        if n == 0:
            return (True, "") if self.solo else (False, "waiting for a peer to sync from")
        if best <= h:
            return True, ""
        if now - self._last_progress > self.STALL_SECS:
            # Testnet regression (block 219, two miners found a block in the same second): the node kept its own
            # block, its peers' heavier branch never connected and after every stall it mined one more block of its
            # own, so the fork only grew. Before giving up on the peers, ask them for their branch from far below
            # our tip (the deepest fork we can still adopt) and wait FORK_SEARCH_SECS for it.
            search = getattr(self.p2p, "request_fork_search", None)
            if search is not None and not self._searched:
                self._searched = True
                why = search()
                print(f"  ⚠  no block from peers for {self.STALL_SECS} s although one announced block {best} "
                      f"(we are at {h}): asking for their branch from block {max(0, h - 480)}"
                      + (f"; last refusal: {why}" if why else ""), flush=True)
                self._last_progress = now - self.STALL_SECS + self.FORK_SEARCH_SECS
                return False, f"searching for a fork: block {h} of {best}"
            if not self._warned:
                self._warned = True
                print(f"  ⚠  peers announce block {best} but none of their blocks connect to ours ({h}): mining on "
                      f"our own chain. Check `curl localhost:<port>/block/<height>` against a peer; restart if it persists.",
                      flush=True)
            return True, ""
        return False, f"syncing: block {h} of {best}"
