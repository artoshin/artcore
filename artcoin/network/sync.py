"""ArtCoin -- Headers-first sync protocol"""

import threading, time
from typing import List

from ..core import constants as C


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


def report_sync(chain_ref, p2p, say=print, wait=time.sleep, every=30):
    """For a node that does not mine (a mining one says it itself): how far the download is, and once when it is done."""
    said, last = "", 0.0
    while True:
        try:
            h = chain_ref[0].height
            best, n = p2p.best_peer_height()
            if n == 0:
                state, line = "alone", "waiting for a peer"
            elif best > h + 1:
                state, line = "behind", f"Syncing: block {h:,} of {best:,}"
            else:
                state, line = "synced", f"Synced: block {h:,}"
            if state != said or (state == "behind" and time.time() - last >= every):
                say(f"  {line}", flush=True)
                said, last = state, time.time()
        except Exception:
            pass
        if wait(5):
            return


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
        reject) no longer holds mining back -- unless that peer is more than FALLBACK_GAP blocks ahead AND our own tip
        is older than OLD_TIP_BLOCKS block times. Then we are the node that is behind (switched off for a while), the
        peer is only slow, and mining our own branch would race ahead at ASERT's eased difficulty and fork deeper than
        MAX_REORG_DEPTH within minutes (testnet, block 52671: the seed ran out of memory and sent nothing for minutes;
        a node that had been off overnight mined 5,900 blocks of its own). A liar cannot make our tip old, so a node
        whose tip is recent still falls back as before.
    """

    STALL_SECS = 180
    FORK_SEARCH_SECS = 60
    FALLBACK_GAP = 6            # more than this many blocks behind a peer: never mine our own branch with an old tip
    IGNORE_SECS = 1800          # after giving up on the peers once: no new peer with an invented height stops mining for this long
    CATCH_UP_BLOCKS = 10        # ... unless this many blocks from peers were accepted meanwhile: then a real download has begun
    HOLD_ROUNDS = 2             # with an old tip: rounds a peer that is not one of our configured seeds is waited for
    OLD_TIP_BLOCKS = 30         # "old" = more than 30 block times (5 min on testnet, 5 h on mainnet)

    def __init__(self, chain_ref: list, p2p, solo: bool):
        self.chain_ref = chain_ref
        self.p2p = p2p
        self.solo = solo
        self._last_h = chain_ref[0].height
        self._last_progress = time.time()
        self._searched = False          # a deep fork search was asked for in the current stall
        self._warned = False
        self._held = 0                  # rounds spent waiting with an old tip
        self._gave_up = None            # (when, blocks accepted from peers until then): claims are ignored for IGNORE_SECS

    def _tip_age(self):
        try:
            # block 0 is stamped 1970: until block 1 the age counts from the launch, or one peer with an invented height stopped
            # every miner at the start of the network, longer than LAUNCH_WINDOW
            return time.time() - max(float(self.chain_ref[0].chain[-1].timestamp), float(C.LAUNCH_TIMESTAMP or 0))
        except Exception:
            return 0.0

    def opens_in(self):
        """Seconds until block 1 may be mined (0: the network has started). A block found earlier is refused by every node."""
        if self.chain_ref[0].height > 0 or not C.LAUNCH_TIMESTAMP:
            return 0
        return max(0, int(C.LAUNCH_TIMESTAMP) - int(time.time()))

    @staticmethod
    def opens_text(secs):
        d, h, m = secs // 86400, secs % 86400 // 3600, secs % 3600 // 60
        return "mining opens in " + (f"{d} d {h} h" if d else f"{h} h {m} min" if h else f"{m} min" if m else f"{secs} s")

    def check(self):
        """(ready, reason): reason says why mining waits ("" when ready)."""
        early = self.opens_in()
        if early:
            return False, self.opens_text(early)
        h = self.chain_ref[0].height
        now = time.time()
        if h != self._last_h:
            self._last_h, self._last_progress = h, now
            self._searched = self._warned = False
            self._held = 0
        best, n = self.p2p.best_peer_height() if self.p2p is not None else (-1, 0)
        if n == 0:
            return (True, "") if self.solo else (False, "waiting for a peer to sync from")
        if best <= h:
            return True, ""
        taken = getattr(self.p2p, "peer_blocks", 0)
        if self._gave_up and (now - self._gave_up[0] > self.IGNORE_SECS or taken - self._gave_up[1] >= self.CATCH_UP_BLOCKS):
            self._gave_up, self._last_progress = None, now
        if self._gave_up:
            return True, ""
        if now - self._last_progress > self.STALL_SECS:
            # Testnet regression (block 219, two miners found a block in the same second): the node kept its own
            # block, its peers' heavier branch never connected and after every stall it mined one more block of its
            # own, so the fork only grew. Before giving up on the peers, ask them for their branch from far below
            # our tip (the deepest fork we can still adopt) and wait FORK_SEARCH_SECS for it.
            why = ""
            search = getattr(self.p2p, "request_fork_search", None)
            if search is not None and not self._searched:
                self._searched = True
                why = search()
                print(f"  ⚠  no block from peers for {self.STALL_SECS} s although one announced block {best} "
                      f"(we are at {h}): asking for their branch from block {max(0, h - 480)}"
                      + (f"; last refusal: {why}" if why else ""), flush=True)
                self._last_progress = now - self.STALL_SECS + self.FORK_SEARCH_SECS
                return False, f"searching for a fork: block {h} of {best}"
            gap, age = best - h, self._tip_age()
            if gap > self.FALLBACK_GAP and age > self.OLD_TIP_BLOCKS * C.BLOCK_TIME:
                self._held += 1
                if self._held > self.HOLD_ROUNDS and hasattr(self.p2p, "void_claims"):
                    self.p2p.void_claims(h, seeds_too=False)     # a stranger who sends nothing cannot hold an old tip for ever
                if self._held == 1:
                    print(f"  ⚠  peers announce block {best}, we are at {h} ({gap} behind) with a tip {age / 60:.0f} min "
                          f"old: NOT mining our own branch (it would fork past the finality depth); waiting for "
                          f"their blocks", flush=True)
                self._last_progress, self._searched = now, False      # ask for their branch again in STALL_SECS
                return False, f"waiting for peers: block {h} of {best}"
            if not self._warned:
                self._warned = True
                print(f"  ⚠  peers announce block {best} but none of their blocks connect to ours ({h}): mining on "
                      f"our own chain. Check `curl localhost:<port>/block/<height>` against a peer; restart if it persists.",
                      flush=True)
            void = getattr(self.p2p, "void_claims", None)     # do not wait for the same peers again after every block
            if void is not None:
                void(h)
            self._gave_up = (now, taken)
            return True, ""
        return False, f"syncing: block {h} of {best}"
