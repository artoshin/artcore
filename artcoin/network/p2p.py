"""
ArtCoin -- P2P Protocol
A simplified version of Bitcoin's message-based protocol.

Message types:
  version    -> start a handshake
  verack     -> acknowledge a handshake
  getblocks  -> request a list of blocks
  inv        -> announce a block/tx exists
  getdata    -> fetch a specific block/tx
  block      -> send a block
  tx         -> send a transaction
  ping/pong  -> check the connection is alive
  getpeers   -> request a peer list
  peers      -> send a peer list
  reject     -> reject a message
"""

import functools, json, socket, threading, time, hashlib, os, random
from typing import List, Callable, Optional, Dict

PROTOCOL_VERSION = 3                # authenticated handshake (network/auth.py); v2 peers are refused ("version too old")
MAGIC            = b"ART2"          # 4-byte network magic marker
MAX_MSG_SIZE     = 4 * 1024 * 1024  # 4 MB
PING_INTERVAL    = 60               # seconds
IDLE_LIMIT       = 3 * PING_INTERVAL + 10   # nothing received for this long: the link is dead, drop it
OUTQ_MAX_BYTES   = 16 * 1024 * 1024  # a peer that lets this much of our outbound data pile up is too slow: drop it
SERVE_AHEAD      = 4 * 1024 * 1024   # blocks are read and queued only while less than this waits to be sent to the peer ...
SERVE_WAIT       = 60                # ... which has this many seconds to take some of it (it asked for blocks and does not read)
# Messages per minute from one peer. Before its handshake: MSG_LIMIT, then disconnected. After it: relay messages (tx, inv,
# ilock, attest, peers) past RELAY_SOFT_LIMIT are IGNORED for the rest of the minute (logged once); the link is dropped
# only past FLOOD_LIMIT. Testnet 3, 19 December: one hard limit of 1,000 dropped the seed's link under a spam test (a few
# thousand relayed transactions and ilocks a minute, then the ilock pool sent on every reconnect) -- silently, for minutes,
# and the two halves of the network mined apart.
MSG_LIMIT        = 1_000
RELAY_SOFT_LIMIT = 20_000
FLOOD_LIMIT      = 100_000
RELAY_CMDS       = frozenset({"tx", "inv", "ilock", "attest", "peers", "getpeers", "peercc"})


def _keepalive(sock) -> None:
    """TCP keepalive (60 s idle, 20 s apart, 3 probes): the kernel also notices a link a router silently dropped."""
    import socket as _s
    try:
        sock.setsockopt(_s.SOL_SOCKET, _s.SO_KEEPALIVE, 1)
        for opt, val in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 20), ("TCP_KEEPCNT", 3)):
            if hasattr(_s, opt):
                sock.setsockopt(_s.IPPROTO_TCP, getattr(_s, opt), val)
    except OSError:
        pass
CONNECT_TIMEOUT  = 10
MAINTAIN_SECS    = 5.0     # peer-maintenance tick: redial seeds / fill free slots / gossip / persist
TARGET_PEERS     = 8       # try to keep at least this many connections
MAX_KNOWN_PEERS  = 1000


def parse_addr(a):
    """'host:port' -> (host, port) or None if it is not a plausible peer address.

    Strict ASCII: the host is printable ASCII without spaces, the port is ASCII digits 1..65535.
    Before, `"a:\u00b2"` raised ValueError (str.isdigit() is true, int() fails), Arabic-Indic digits
    were accepted as a port and any Unicode host was accepted -- behaviour another implementation
    could not reproduce without CPython's Unicode tables."""
    if not isinstance(a, str) or not a.isascii() or a.count(":") != 1 or len(a) > 100:
        return None
    host, port = a.split(":")
    if not host or not all("!" <= c <= "~" for c in host):
        return None
    if not port or not all("0" <= c <= "9" for c in port) or not (0 < int(port) < 65536):
        return None
    return host, int(port)


def msg_checksum(payload: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]


def encode_msg(command: str, payload: dict) -> bytes:
    """
    Bitcoin wire format:
    [4 magic][12 command][4 length][4 checksum][payload]
    """
    cmd_bytes = command.encode().ljust(12, b'\x00')[:12]
    body      = json.dumps(payload, separators=(',', ':')).encode()
    length    = len(body).to_bytes(4, 'little')
    checksum  = msg_checksum(body)
    return MAGIC + cmd_bytes + length + checksum + body


def decode_msg(data: bytes) -> Optional[tuple]:
    """(command, payload) or None"""
    if len(data) < 24: return None
    if data[:4] != MAGIC: return None
    cmd_raw = data[4:16].rstrip(b'\x00').decode('ascii', errors='ignore')
    length  = int.from_bytes(data[16:20], 'little')
    # Enforce size: reject any payload larger than MAX_MSG_SIZE
    if length > MAX_MSG_SIZE:
        return None
    chk_exp = data[20:24]
    body    = data[24:24 + length]
    if len(body) < length: return None
    if msg_checksum(body) != chk_exp: return None
    try:
        return cmd_raw, json.loads(body.decode())
    except Exception:
        return None



def _forged_attestation(msg: str) -> bool:
    """True when an attestation was refused because it is forged (bad signature / key), which no honest node relays.
    "does not match the block at that height", "not active", "outside the window", "duplicate" only mean the peer is on
    another branch or a little ahead or behind us -- normal during a short fork, never a reason to penalize: penalizing
    it made a node ban its only seed after three competing blocks and stop syncing."""
    m = (msg or "").lower()
    return "signature" in m or m.startswith("invalid public key") or m.startswith("public key does not match")


class PeerConnection:
    """A connection to one peer"""

    def __init__(self, sock: socket.socket, addr: tuple,
                 on_message: Callable, on_disconnect: Callable, autostart: bool = True):
        self.sock         = sock
        self.addr         = addr
        self.on_message   = on_message
        self.on_disconnect= on_disconnect
        self.connected    = True
        self.version      = 0
        self.handshaked   = False
        self.last_ping    = time.time()
        self._buf         = b""
        self._lock        = threading.Lock()
        self.outbound     = False     # True = we dialed it
        self.listen_addr  = None      # "host:port" where THAT node's P2P server listens (not the socket's ephemeral port)
        self.node_id      = None      # the peer's node id (sha256 of its identity key): self-/duplicate-connection detection
        self.pubkey       = None      # its identity public key, once it has proven it holds it
        self.my_nonce     = None      # handshake bookkeeping (network/auth.py)
        self.their_nonce  = None
        self.their_pub    = None
        self.authenticated = False
        self.misbehavior_score = 0    # peer scoring (Sybil/spam protection)
        # Per-peer rate limiting: 1000 msg/min
        self._msg_count   = 0
        self._msg_window  = time.time()
        self._MSG_LIMIT   = MSG_LIMIT
        self._relay_dropped = 0       # relay messages ignored this minute (over RELAY_SOFT_LIMIT)
        self.close_reason  = None     # why the link closed (logged by P2PNetwork._on_disconnect)
        # Initial-sync bookkeeping: `expected_blocks` = blocks we asked this peer
        # for (getdata) and have not received yet. Solicited blocks are NOT
        # counted against the 1000 msg/min flood limit (otherwise a fast sync of
        # >1000 blocks/min would get the serving peer disconnected); unsolicited
        # blocks still are. `sync_until` = highest height of the batch in flight.
        self.expected_blocks = 0
        self.sync_until      = None
        # highest block this peer has announced (version/verack height, inv, a block it sent us); -1 = unknown.
        # The node's MiningGate does not mine while a peer is ahead (network/sync.py).
        self.best_height     = -1
        self.last_recv       = time.time()
        # Outbound queue, written by this peer's own writer thread (start()). send() only queues, so a thread that holds
        # the chain lock (a REST request relaying an ilock or an attestation, the miner announcing a block) never waits
        # for the network. It used to call sendall() itself: on testnet 3 a node stopped answering under a flood when
        # sendall() to a slow peer blocked while it held the chain lock, and every other request waited behind it.
        self._outq        = []
        self._out_bytes   = 0
        self._out_cv      = threading.Condition()
        self._writer      = None
        if autostart:
            self.start()

    def start(self):
        """Start the reader / ping threads. P2PNetwork registers the peer BEFORE calling this:
        a thread that ran first could handle `version`, drop the link and try to unregister it
        before it was registered, leaving a dead entry in `peers` forever."""
        self._writer = threading.Thread(target=self._write_loop, daemon=True)
        self._writer.start()
        threading.Thread(target=self._recv_loop, daemon=True).start()
        threading.Thread(target=self._ping_loop, daemon=True).start()

    def send(self, command: str, payload: dict) -> bool:
        """Queue a message for this peer (never blocks on the network once the peer is started). A peer that does not read
        and lets more than OUTQ_MAX_BYTES pile up is dropped."""
        try:
            data = encode_msg(command, payload)
        except Exception:
            return False
        if self._writer is None:                      # not started (tests, the handshake of a peer built by hand)
            try:
                with self._lock:
                    self.sock.sendall(data)
                return True
            except Exception as e:
                self._disconnect(f"send failed: {type(e).__name__}")
                return False
        with self._out_cv:
            if not self.connected:
                return False
            if self._out_bytes + len(data) > OUTQ_MAX_BYTES:
                overflow = True
                self._outq, self._out_bytes = [], 0          # (closing would first try to send all of it: seconds in the caller's thread)
                self.close_reason = self.close_reason or f"too slow: over {OUTQ_MAX_BYTES >> 20} MB waiting to be sent"
            else:
                overflow = False
                self._outq.append(data)
                self._out_bytes += len(data)
                self._out_cv.notify()
        if overflow:
            self._disconnect()
            return False
        return True

    def wait_for_room(self) -> bool:
        """Before one more block goes to a peer that is downloading: wait until it has taken what is queued. Only its own
        receive thread waits. 42 peers that asked for blocks and never read them used to fill 2.7 GB of memory."""
        end, left = time.time() + SERVE_WAIT, None
        while self.connected and self._out_bytes > SERVE_AHEAD:
            if left is None or self._out_bytes < left:
                left, self.last_recv = self._out_bytes, time.time()      # it takes data: slow, but alive
                end = time.time() + SERVE_WAIT
            if time.time() > end:
                self.close_reason = self.close_reason or f"asked for blocks and took nothing for {SERVE_WAIT} s"
                self._disconnect()
                return False
            time.sleep(0.05)
        return self.connected

    def _write_loop(self):
        while True:
            with self._out_cv:
                while self.connected and not self._outq:
                    self._out_cv.wait(1.0)
                if not self.connected:
                    return
            with self._lock:                           # take the item only while holding the socket: a closing
                with self._out_cv:                     # flush (_flush_pending) then waits for it instead of losing it
                    if not self._outq:
                        continue
                    data = self._outq.pop(0)
                    self._out_bytes -= len(data)
                try:
                    self.sock.sendall(data)
                except Exception as e:
                    ok, err = False, f"send failed: {type(e).__name__}: {e}"
                else:
                    ok = True
            if not ok:
                if self.connected:
                    self._disconnect(err)
                return

    def _recv_loop(self):
        while self.connected:
            try:
                chunk = self.sock.recv(65536)
                if not chunk:
                    self._disconnect("closed by the peer"); return
                self.last_recv = time.time()
                self._buf += chunk
                # If the buffer exceeds 2x MAX_MSG_SIZE, treat it as a hostile peer and disconnect
                if len(self._buf) > MAX_MSG_SIZE * 2:
                    self._disconnect("oversized message"); return
                self._process_buf()
            except Exception as e:
                if self.connected:
                    self._disconnect(f"{type(e).__name__}: {e}")
                return

    def _process_buf(self):
        while len(self._buf) >= 24:
            if self._buf[:4] != MAGIC:
                # Resynchronise on the next magic. (this used to drop ONE byte per loop turn, copying the
                # whole buffer each time -- quadratic: 64 KB of junk cost ~0.1 s of CPU with the GIL held.)
                i = self._buf.find(MAGIC)
                self._buf = self._buf[i:] if i >= 0 else self._buf[-3:]   # keep a possible partial magic
                continue
            length = int.from_bytes(self._buf[16:20], 'little')
            total  = 24 + length
            if len(self._buf) < total: break
            result = decode_msg(self._buf[:total])
            self._buf = self._buf[total:]
            if result:
                cmd, payload = result
                if cmd == "block" and self.expected_blocks > 0:
                    # Solicited block (we requested it) -- not rate limited.
                    self.expected_blocks -= 1
                else:
                    now = time.time()
                    if now - self._msg_window > 60:
                        if self._relay_dropped:
                            print(f"[P2P] {self.addr[0]}:{self.addr[1]}: ignored {self._relay_dropped} relay messages over "
                                  f"{RELAY_SOFT_LIMIT}/min", flush=True)
                        self._msg_count, self._msg_window, self._relay_dropped = 0, now, 0
                    self._msg_count += 1
                    if not self.handshaked:
                        if self._msg_count > self._MSG_LIMIT:
                            self._disconnect(f"over {self._MSG_LIMIT} messages a minute before its handshake"); return
                    elif self._msg_count > FLOOD_LIMIT:
                        self._disconnect(f"flood: over {FLOOD_LIMIT} messages a minute"); return
                    elif self._msg_count > RELAY_SOFT_LIMIT and cmd in RELAY_CMDS:
                        self._relay_dropped += 1          # a busy peer: skip its relays, keep the link (blocks still pass)
                        continue
                self.on_message(self, cmd, payload)

    def _ping_loop(self):
        while self.connected:
            time.sleep(PING_INTERVAL)
            if not self.connected:
                return
            # A peer that sent nothing (not even the pong to our last ping) for IDLE_LIMIT is a dead link: a home router
            # or NAT that dropped the TCP mapping leaves both ends "connected" for ever. Testnet: the seed kept such a
            # link with a stale "block 499" for minutes, waited for blocks that never came and then mined a fork.
            if time.time() - getattr(self, "last_recv", time.time()) > IDLE_LIMIT:
                self._disconnect(f"nothing received for {IDLE_LIMIT} s (dead link)")
                return
            self.send("ping", {"nonce": int(time.time())})

    def _disconnect(self, reason: str = ""):
        if self.close_reason is None:
            self.close_reason = reason or "closed"
        self.connected = False
        self._flush_pending()
        try: self.sock.shutdown(socket.SHUT_RDWR)
        except Exception: pass
        try: self.sock.close()
        except Exception: pass
        self.on_disconnect(self)

    def _flush_pending(self):
        """On closing: what was queued just before (a `reject` telling the peer why) still goes out, briefly."""
        cv, pending = getattr(self, "_out_cv", None), []
        if cv is not None:
            with cv:
                pending, self._outq, self._out_bytes = self._outq, [], 0
                cv.notify_all()
        if pending and threading.current_thread() is not getattr(self, "_writer", None) and self._lock.acquire(timeout=2):
            try:
                self.sock.settimeout(2)
                for d in pending:
                    self.sock.sendall(d)
            except Exception:
                pass
            finally:
                self._lock.release()

    def force_close(self):
        """
        Forcibly close this connection from the outside (another thread, e.g.
        a ban/kick admin action). `sock.close()` alone is not
        enough -- on Unix, when another thread is blocked in `recv()`,
        `close()` alone sometimes does not immediately wake that blocked
        call (due to the fd reference-count model). Calling
        `shutdown(SHUT_RDWR)` first reliably wakes a blocked recv() with
        0 bytes returned.
        """
        self.close_reason = self.close_reason or "closed by this node"
        self.connected = False
        self._flush_pending()
        try: self.sock.shutdown(socket.SHUT_RDWR)
        except Exception: pass
        try: self.sock.close()
        except Exception: pass

    def __repr__(self):
        return f"Peer({self.addr[0]}:{self.addr[1]})"


class P2PNetwork:
    """
    ArtCoin P2P network manager.
    Bitcoin's peer discovery + message relay model.
    """

    # DNS seed nodes: ONLY domains the project controls. A name in this list that someone else can register points every
    # new node at the hosts of their choice (an eclipse of fresh nodes): seed.artcoin.org was listed and is not ours.
    DNS_SEEDS: list = ["node1.artcoin.network"]

    # Testnet seed nodes
    TESTNET_SEEDS = [
        "seed1.artcoin.network",
    ]

    # peer misbehavior scoring (same principle as Bitcoin Core's
    # DoS score) -- one simple form of Sybil/eclipse attack is flooding the
    # network with invalid blocks/tx to burn other honest peers'
    # bandwidth/CPU. An IP address whose score exceeds the threshold gets
    # banned for a set duration.
    BAN_THRESHOLD = 100
    BAN_DURATION  = 24 * 3600   # 24 hours

    def __init__(self, host: str, port: int,
                 chain_ref: list,
                 testnet: bool = False,
                 max_peers: int = 50):
        self.host      = host
        self.port      = port
        self.chain_ref = chain_ref
        self.testnet   = testnet
        self.max_peers = max_peers
        self.peers:    Dict[str, PeerConnection] = {}
        self.peer_blocks = 0             # blocks from peers that this node accepted (MiningGate)
        # known_peers holds LISTENING addresses ("host:p2p_port") only -- never a connection's
        # ephemeral source port, which is useless for dialing back. seeds = the ones we were
        # told to keep connected to (--peer / ARTCOIN_PEERS): they are redialled forever.
        self.known_peers: set = set()
        self.seeds: set = set()
        self._seed_ips: set = set()              # the addresses those names (and the DNS seeds) led to
        from .auth import NodeIdentity
        self.identity  = NodeIdentity()          # replaced by the node's persistent key via load_identity()
        self.node_id   = self.identity.node_id
        self.peers_file: Optional[str] = None
        self._self_addrs: set = set()
        self._addr_node: dict = {}       # address we dialed -> the authenticated node that answered there
        self._fails: Dict[str, tuple] = {}   # addr -> (failures, next_try_time)
        self._maintain_thread = None
        self._stop_maintain = threading.Event()
        self._last_gossip = 0.0
        self._wake = threading.Event()
        self._known_saved: frozenset = frozenset()
        self._last_save = 0.0
        self.banned: Dict[str, float] = {}   # ip -> ban expiry unix time
        # Network map (network/geo.py): every few minutes a node tells its peers the COUNTRIES of its own peers -- country
        # codes only, never an address -- so a public node can draw which countries the network connects. `geo_country`
        # is set by the node (GeoTracker.country); without a GeoIP database nothing is sent.
        self.geo_country = None
        self.peer_ccs: Dict[str, tuple] = {}  # peer key -> (country codes it reported, time)
        self._cc_sent = 0.0
        self._lock     = threading.Lock()
        self._handlers: Dict[str, Callable] = {}
        self._setup_handlers()
        self._server   = None

    MAX_INBOUND_PER_IP = 3

    @staticmethod
    def _ip_key(ip: str) -> str:
        """One key per host: an ISP gives an IPv6 customer a /64 .. /48 (a /48 is 65,536 networks), so every address inside a /48 counts as the same peer."""
        import ipaddress
        try:
            a = ipaddress.ip_address(ip)
            if getattr(a, "ipv4_mapped", None):
                return str(a.ipv4_mapped)
            if a.version == 6:
                return str(ipaddress.ip_network(f"{a}/48", strict=False).network_address)
        except ValueError:
            pass
        return ip

    @staticmethod
    def _is_local_ip(ip: str) -> bool:
        """Loopback, RFC 1918, link-local and IPv6 unique-local addresses: local networks and test setups, not limited per IP.
        (An explicit list, because the Rust node must give the same answer.)"""
        import ipaddress
        try:
            a = ipaddress.ip_address(ip)
            if getattr(a, "ipv4_mapped", None):
                a = a.ipv4_mapped
            if a.version == 4:
                return a.is_loopback or a.is_link_local or any(a in ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
            return a.is_loopback or a in ipaddress.ip_network("fc00::/7") or a in ipaddress.ip_network("fe80::/10")
        except ValueError:
            return False

    @classmethod
    def _is_local_host(cls, host: str) -> bool:
        """A gossiped host that is a local address (an IP of a private / loopback / link-local range, or localhost)."""
        h = (host or "").strip("[]").lower()
        if h in ("localhost", "localhost.localdomain") or h.endswith(".localhost") or h.endswith(".local"):
            return True
        import ipaddress
        try:
            a = ipaddress.ip_address(h)
        except ValueError:
            # the legacy IPv4 spellings the resolver accepts ("127.1", "2130706433", "0x7f.0.0.1"): what they dial
            import socket as _socket
            try:
                h = _socket.inet_ntoa(_socket.inet_aton(h))
                a = ipaddress.ip_address(h)
            except (OSError, ValueError):
                return False                     # a real host name: checked again once resolved (_dial)
        if getattr(a, "ipv4_mapped", None):
            a = a.ipv4_mapped
        # an explicit rule, the same in the Rust node (proto.rs is_local_host)
        return cls._is_local_ip(h) or a.is_unspecified or a.is_multicast or (a.version == 4 and int(a) >> 28 == 0xF)

    def _is_banned(self, ip: str) -> bool:
        until = self.banned.get(ip)
        if until is None:
            return False
        if time.time() >= until:
            del self.banned[ip]   # ban has expired
            return False
        return True

    def _penalize(self, peer: "PeerConnection", points: int, reason: str):
        """
        Add points to a peer that sent an invalid/hostile message. Once the
        threshold is crossed, close the connection and ban the IP for a
        set duration.
        """
        peer.misbehavior_score += points
        if os.environ.get("ARTCOIN_P2P_DEBUG"):
            print(f"[P2P] +{points} to {peer.addr[0]}:{peer.addr[1]} ({peer.misbehavior_score}/{self.BAN_THRESHOLD}): {reason}", flush=True)
        if peer.misbehavior_score >= self.BAN_THRESHOLD:
            print(f"[P2P] BANNED {peer.addr[0]} for {self.BAN_DURATION//3600}h: {reason}", flush=True)
            ip = peer.addr[0]
            self.banned[ip] = time.time() + self.BAN_DURATION
            peer.force_close()
            with self._lock:
                self.peers.pop(f"{peer.addr[0]}:{peer.addr[1]}", None)

    # ── Message handlers ──────────────────────────────────────
    def _setup_handlers(self):
        self._handlers = {
            "version":   self._on_version,
            "verack":    self._on_verack,
            "auth":      self._on_auth,
            "getblocks": self._on_getblocks,
            "inv":       self._on_inv,
            "getdata":   self._on_getdata,
            "block":     self._on_block,
            "tx":        self._on_tx,
            "attest":    self._on_attest,
            "ilock":     self._on_ilock,
            "ping":      self._on_ping,
            "pong":      lambda p, d: None,
            "getpeers":  self._on_getpeers,
            "peers":     self._on_peers,
            "peercc":    self._on_peercc,
        }

    # Messages a peer may send before the version / verack exchange has completed (audit: nothing else is processed
    # for a connection that has not identified itself, so an anonymous socket cannot feed us blocks, txs or inventory).
    # Peer authentication (network/auth.py). ALWAYS True in production. The protocol-engine conformance vectors (tools/gen_proto_vectors.py,
    # replayed by the Rust engine) switch it off so that they keep exercising the message handling with scripted peers that have no
    # keys; the authentication itself is covered by test_p2p_auth.py and the Python<->Rust interop test.
    REQUIRE_AUTH = True

    PRE_HANDSHAKE = ("version", "verack", "auth", "ping", "reject")

    FORK_LOOKBACK = 30          # first fork search: blocks below our tip
    FORK_LOOKBACK_MAX = 480     # doubled per unconnectable orphan up to this (> MAX_REORG_DEPTH, < the 500-block batch)

    def _on_message(self, peer: PeerConnection, cmd: str, data: dict):
        if not peer.handshaked and cmd not in self.PRE_HANDSHAKE:
            self._penalize(peer, 5, f"'{cmd}' before handshake")
            return
        handler = self._handlers.get(cmd)
        if handler:
            try: handler(peer, data)
            except Exception as e:
                if os.environ.get("ARTCOIN_P2P_DEBUG"):
                    print(f"[P2P] handler '{cmd}' failed: {type(e).__name__}: {e}", flush=True)
                peer.send("reject", {"cmd": cmd, "reason": str(e)})

    def _on_version(self, peer: PeerConnection, data: dict):
        from . import auth
        their_ver = data.get("version", 0)
        if their_ver < PROTOCOL_VERSION:
            peer.send("reject", {"reason": "version too old"})
            return
        if not self._same_chain(peer, data):
            return
        self._note_height(peer, data.get("height"))
        if not self.REQUIRE_AUTH:                             # conformance-vector mode only (see REQUIRE_AUTH)
            peer.version, peer.node_id = their_ver, data.get("node_id")
            if not self._identify(peer, data.get("addr")) or not self._dedupe(peer):
                return
            peer.send("verack", {"version": PROTOCOL_VERSION, "height": self.chain_ref[0].height, "chain_id": self.chain_ref[0].chain_id,
                                 "params_hash": self._params_hash(), "testnet": self.testnet, "user_agent": "ArtCoin/3.0", "node_id": self.node_id})
            self._send_attestation_pool(peer)
            self._send_ilock_pool(peer)
            peer.handshaked = True
            return
        nonce_i, pub_i = data.get("nonce"), data.get("pubkey")
        if not (auth.valid_nonce(nonce_i) and auth.valid_pubkey(pub_i) and data.get("node_id") == auth.node_id_of(pub_i)):
            peer.send("reject", {"reason": "bad identity"})
            self._drop(peer)
            return
        if peer.their_nonce is not None:                      # a second `version` on one connection
            self._penalize(peer, 20, "second version")
            return
        peer.version, peer.node_id = their_ver, data["node_id"]
        peer.their_nonce, peer.their_pub = nonce_i, pub_i
        if not self._identify(peer, data.get("addr")):
            return
        nonce_r = os.urandom(auth.NONCE_BYTES).hex()
        peer.my_nonce = nonce_r
        chain, params = self.chain_ref[0].chain_id, self._params_hash()
        sig = self.identity.sign(auth.digest("resp", chain, params, nonce_i, nonce_r, pub_i, self.identity.pubkey))
        peer.send("verack", {
            "version":   PROTOCOL_VERSION,
            "height":    self.chain_ref[0].height,
            "chain_id":  chain,
            "params_hash": params,
            "testnet":   self.testnet,
            "user_agent": "ArtCoin/3.0",
            "node_id":   self.node_id,
            "nonce":     nonce_r,
            "pubkey":    self.identity.pubkey,
            "sig":       sig,
        })
        # this side is `handshaked` only after the initiator proved its identity with `auth` (see _on_auth).

    def _on_auth(self, peer: PeerConnection, data: dict):
        """Responder side, last step: the initiator signs the same handshake (role "init")."""
        from . import auth
        if peer.authenticated or peer.outbound or not peer.my_nonce:
            self._penalize(peer, 20, "unexpected auth")
            return
        dig = auth.digest("init", self.chain_ref[0].chain_id, self._params_hash(), peer.their_nonce, peer.my_nonce,
                          peer.their_pub, self.identity.pubkey)
        if not auth.verify(peer.their_pub, dig, data.get("sig")):
            peer.send("reject", {"reason": "bad authentication"})
            self._drop(peer)
            return
        peer.pubkey, peer.authenticated = peer.their_pub, True
        if not self._dedupe(peer):
            return
        peer.handshaked = True
        self._send_attestation_pool(peer)
        self._send_ilock_pool(peer)

    def load_identity(self, path: Optional[str]):
        """Use the node's persistent identity key (created on first use): its node id survives restarts and IP changes."""
        from .auth import NodeIdentity
        self.identity = NodeIdentity.load_or_create(path)
        self.node_id = self.identity.node_id

    def _params_hash(self) -> str:
        """Hash of this node's consensus parameters ("" = the chain object does not announce one: not checked)."""
        return getattr(self.chain_ref[0], "params_hash", "") or ""

    def _same_chain(self, peer: PeerConnection, data: dict) -> bool:
        """ both ends must be on the same chain (genesis hash prefix + main/test). A node that still holds an
        older network's database, or a mainnet node dialling a testnet one, is told so and dropped at the handshake;
        a peer that sends no chain_id (older software) is treated as being on another chain."""
        # the consensus parameters must be identical too (LAUNCH_TIMESTAMP, activation heights, ...): a peer with other values
        # shares our genesis but not our rules, and following it would be a silent fork
        mine = self._params_hash()
        if data.get("chain_id") == self.chain_ref[0].chain_id and (not mine or data.get("params_hash") == mine):
            return True
        peer.send("reject", {"reason": "wrong chain"})
        self._drop(peer)
        return False

    def _on_verack(self, peer: PeerConnection, data: dict):
        from . import auth
        if not self._same_chain(peer, data):
            return
        if not self.REQUIRE_AUTH:                             # conformance-vector mode only (see REQUIRE_AUTH)
            if data.get("node_id") and not peer.node_id:
                peer.node_id = data.get("node_id")
                if not self._identify(peer, None) or not self._dedupe(peer):
                    return
            peer.handshaked = True
            return self._after_verack(peer, data)
        if not peer.outbound or not peer.my_nonce or peer.authenticated:   # only the side that sent `version` takes a verack
            self._penalize(peer, 20, "unexpected verack")
            return
        nonce_r, pub_r = data.get("nonce"), data.get("pubkey")
        if not (auth.valid_nonce(nonce_r) and auth.valid_pubkey(pub_r) and data.get("node_id") == auth.node_id_of(pub_r)):
            peer.send("reject", {"reason": "bad identity"})
            self._drop(peer)
            return
        chain, params = self.chain_ref[0].chain_id, self._params_hash()
        dig = auth.digest("resp", chain, params, peer.my_nonce, nonce_r, self.identity.pubkey, pub_r)
        if not auth.verify(pub_r, dig, data.get("sig")):
            peer.send("reject", {"reason": "bad authentication"})
            self._drop(peer)
            return
        peer.node_id, peer.pubkey, peer.authenticated = data["node_id"], pub_r, True
        if not self._identify(peer, None):
            return
        peer.send("auth", {"sig": self.identity.sign(auth.digest("init", chain, params, peer.my_nonce, nonce_r, self.identity.pubkey, pub_r))})
        if not self._dedupe(peer):
            return
        peer.handshaked = True
        self._after_verack(peer, data)

    def _after_verack(self, peer: PeerConnection, data: dict):
        # Compare the peer's chain height
        their_height = data.get("height", 0)
        our_height   = self.chain_ref[0].height
        print(f"[P2P] connected {'to' if peer.outbound else 'from'} {peer.listen_addr or peer.addr[0]} "
              f"(its height {their_height}, ours {our_height})", flush=True)
        self._note_height(peer, their_height)
        if their_height > our_height:
            # Start a headers-first sync
            peer.send("getblocks", {
                "from_height": our_height,
                "limit":       500,
            })
        # Exchange peer lists
        peer.send("getpeers", {})
        self._send_attestation_pool(peer)
        self._send_ilock_pool(peer)

    def _on_getblocks(self, peer: PeerConnection, data: dict):
        from_h = data.get("from_height", 0)
        limit  = min(data.get("limit", 500), 500)
        chain  = self.chain_ref[0]
        blocks = chain.chain[from_h: from_h + limit]
        # INV message -- list of block hashes
        inv = [{"type": "block", "hash": b.hash, "height": b.index}
               for b in blocks]
        peer.send("inv", {"items": inv})

    def _on_inv(self, peer: PeerConnection, data: dict):
        chain   = self.chain_ref[0]
        items   = data.get("items", [])
        needed  = []
        for item in items:
            if not isinstance(item, dict) or item.get("type") != "block" or not isinstance(item.get("height"), int):
                continue
            if item["type"] == "block":
                # Request the block we don't have
                h = item["height"]
                if h < 0 or h > len(chain.chain) + 600:      # a lying peer cannot make us expect blocks from the far future
                    continue
                self._note_height(peer, h)
                if h >= len(chain.chain) or (
                        item.get("hash") and chain.chain[h].hash != item["hash"]
                        and item["hash"] not in chain.side_blocks):
                    needed.append(item)       # new height, or a competing branch we lack
        if needed:
            # Request the whole announced batch (<= 500) in chunks of 50 (the
            # serving side answers at most 50 items per getdata). Previously only
            # the first 50 were requested, then we idled until the next 30 s
            # sync-loop tick (~100 blocks/min).
            needed = needed[:500]
            peer.expected_blocks = min(getattr(peer, "expected_blocks", 0) + len(needed), 1000)
            peer.sync_until = max(i["height"] for i in needed)
            peer._sync_since = time.time()
            for k in range(0, len(needed), 50):
                peer.send("getdata", {"items": needed[k:k + 50]})

    def _on_getdata(self, peer: PeerConnection, data: dict):
        chain = self.chain_ref[0]
        for item in data.get("items", [])[:50]:
            if item["type"] == "block":
                h = item.get("height", -1)
                if 0 <= h < len(chain.chain):
                    if hasattr(peer, "wait_for_room") and not peer.wait_for_room():
                        return
                    peer.send("block", {"block": chain.chain[h].to_dict()})
            elif item["type"] == "tx":
                tx_hash = item.get("hash", "")
                tx = chain.pending_tx.by_hash.get(tx_hash) if isinstance(tx_hash, str) else None
                if tx is not None:
                    peer.send("tx", {"tx": tx.to_dict()})

    def _on_block(self, peer: PeerConnection, data: dict):
        from ..core.models import Block
        try:
            block = Block.from_dict(data["block"])
        except Exception:
            self._penalize(peer, 20, "malformed block")
            return
        chain = self.chain_ref[0]
        if 0 <= block.index < len(chain.chain) and chain.chain[block.index].hash == block.hash:
            self._note_height(peer, block.index)
            # Already have this exact block (overlapping sync batches, or a
            # re-announce). That is not misbehavior -- resubmitting it would be
            # rejected ("timestamp went backwards") and wrongly penalized.
            return
        # read once: another thread can clear peer.sync_until while submit_block() runs (seed under memory pressure,
        # testnet block 52671: "'>=' not supported between 'int' and 'NoneType'" dropped the block handler)
        until = getattr(peer, "sync_until", None)
        solicited = until is not None
        try:
            ok, msg = chain.submit_block(block)
        except Exception:
            self._penalize(peer, 20, "block validation crashed")
            return
        if not ok:
            peer.last_refusal = f"block #{block.index}: {msg}"      # shown by the mining gate when sync stalls
        if ok:
            self.peer_blocks += 1
            if getattr(peer, "claims_voided", 0) < 3:        # (three times is enough: its announcements stay void)
                peer.claim_void = False
            self._note_height(peer, block.index)
            peer._fork_back = self.FORK_LOOKBACK            # back on a branch we can connect: next search starts shallow again
            # Blocks fetched during sync are not re-flooded to our other peers.
            if not solicited:
                self.broadcast_except("block", {"block": block.to_dict()}, peer)
            # Finished the in-flight batch -> immediately ask for the next one
            if solicited and chain.height >= until:
                peer.sync_until = None
                peer.send("getblocks", {"from_height": chain.height, "limit": 500})
        elif msg == "Orphan block":
            if solicited and block.index >= until:
                peer.sync_until = None
            # We lack the parent: this peer is probably on a competing branch.
            # Ask it for its blocks from a little before our tip so the whole
            # branch arrives; submit_block() then picks the branch with more work.
            # the look-back DOUBLES on every orphan that still cannot connect (30, 60, 120, 240, 480). A fixed 30 left
            # two nodes whose fork point lay more than 30 blocks back asking each other for the same 30 blocks for ever:
            # every answer was an orphan again, and the fork never resolved even far inside the reorg limit.
            now = time.time()
            if getattr(peer, "sync_until", None) is None and now - getattr(peer, "_fork_req", 0) > 5:
                peer._fork_req = now
                back = getattr(peer, "_fork_back", self.FORK_LOOKBACK)
                peer._fork_back = min(back * 2, self.FORK_LOOKBACK_MAX)
                if hasattr(peer, "send"):
                    peer.send("getblocks", {"from_height": max(0, chain.height - back), "limit": 500})
        elif msg != "Orphan block" and not msg.startswith("Block conflicts with an InstantLock"):
            # (a block against a lock we hold is kept aside: its miner may simply not have seen the lock yet)
            # An orphan is just ordinary network latency (out-of-order
            # arrival) -- not penalized. Only an ACTUALLY INVALID block
            # adds points (same principle as Bitcoin Core's DoS score).
            self._penalize(peer, 10, f"invalid block: {msg}")

    def _on_tx(self, peer: PeerConnection, data: dict):
        from ..core.models import Transaction
        try:
            tx = Transaction.from_dict(data["tx"])
        except Exception:
            self._penalize(peer, 10, "malformed tx")
            return
        try:
            ok, msg = self.chain_ref[0].add_transaction(tx)
        except Exception:
            self._penalize(peer, 10, "tx validation crashed")
            return
        if ok:
            self.broadcast_except("tx", {"tx": tx.to_dict()}, peer)
        elif _forged_attestation(msg):          # same test: bad signature / key only, never a fork disagreement
            # Forged/spoofed signature -- a genuinely hostile attempt
            self._penalize(peer, 15, f"invalid tx signature: {msg}")

    def _send_attestation_pool(self, peer: PeerConnection):
        """A peer that has just finished its handshake gets every attestation we hold (a few heights
        x a few validators). Without this an attestation sent while a link was down or half-open was
        lost to that node for good, and a freshly (re)connected node knew none of the current window."""
        try:
            pool = list(self.chain_ref[0].attestation_pool.values())[:300]
        except Exception:
            return
        for tx in pool:
            peer.send("attest", {"tx": tx.to_dict()})

    def _send_ilock_pool(self, peer: PeerConnection):
        """A peer that has just finished its handshake gets the ilocks we hold for unmined transactions (InstantLock)."""
        try:
            msgs = self.chain_ref[0].ilocks.messages(limit=5000)   # contested (sender, nonce) first: proofs depend on them
        except Exception:
            return
        for m in msgs:
            peer.send("ilock", {"ilock": m})

    def _on_ilock(self, peer: PeerConnection, data: dict):
        """A validator's InstantLock signature relayed by a peer (docs/31-instant-lock.md)."""
        m = data.get("ilock") if isinstance(data, dict) else None
        if not isinstance(m, dict):
            self._penalize(peer, 10, "malformed ilock")
            return
        try:
            ok, msg = self.chain_ref[0].add_ilock(m)
        except Exception:
            self._penalize(peer, 10, "ilock validation crashed")
            return
        if ok and msg == "new":
            self.broadcast_except("ilock", {"ilock": m}, peer)
        elif not ok and "signature" in msg.lower():
            self._penalize(peer, 15, f"invalid ilock signature: {msg}")

    def _on_attest(self, peer: PeerConnection, data: dict):
        """A validator's signed attestation relayed by a peer. Without this, an attestation sent
        to one node (REST /attest) reached only THAT node's pool: if it was down, or another node
        produced the next block, the validator was never credited for it."""
        from ..core.models import Transaction
        from ..core.blockchain import ATTEST_NEW
        try:
            tx = Transaction.from_dict(data["tx"])
        except Exception:
            self._penalize(peer, 10, "malformed attestation")
            return
        try:
            ok, msg = self.chain_ref[0].add_attestation(tx)
        except Exception:
            self._penalize(peer, 10, "attestation validation crashed")
            return
        if ok and msg == ATTEST_NEW:
            self.broadcast_except("attest", {"tx": tx.to_dict()}, peer)
        elif not ok and _forged_attestation(msg):
            self._penalize(peer, 15, f"invalid attestation signature: {msg}")

    def _on_ping(self, peer: PeerConnection, data: dict):
        peer.send("pong", {"nonce": data.get("nonce", 0)})

    def _on_getpeers(self, peer: PeerConnection, data: dict):
        with self._lock:
            known = [a for a in self.known_peers if a != peer.listen_addr and a not in self._self_addrs]
        random.shuffle(known)
        peer.send("peers", {"peers": known[:100]})

    @staticmethod
    @functools.lru_cache(maxsize=8192)       # (one `peers` message parsed 100,000 addresses again: over a second of CPU)
    def netgroup(addr: str) -> str:
        """The network an address belongs to (M1): /16 for IPv4, /32 for IPv6, the host name itself otherwise. Outbound
        connections go to different groups, and one group may hold only a bounded share of the address table, so one
        attacker who owns a block of addresses cannot fill the table or every outbound slot."""
        import ipaddress
        pa = parse_addr(addr) if isinstance(addr, str) else None
        host = pa[0] if pa else str(addr)
        try:
            ip = ipaddress.ip_address(host.strip("[]"))
            if getattr(ip, "ipv4_mapped", None):
                ip = ip.ipv4_mapped
            if ip.is_loopback or ip.is_private or ip.is_link_local:
                return str(addr)                 # local networks / test setups: every address is its own group
            if ip.version == 4:
                return str(ipaddress.ip_network(f"{ip}/16", strict=False))
            return str(ipaddress.ip_network(f"{ip}/32", strict=False))
        except ValueError:
            return host.lower()

    PEERS_PER_MIN = 10          # address lists taken from one peer in a minute (ours ask twice)
    MAX_PER_NETGROUP = 32       # addresses of one netgroup in the table

    def _learn(self, a: str) -> bool:
        """Add a gossiped address to the table (caller holds the lock). Below capacity this is the old rule (identical
        behaviour, protocol vectors unchanged). M1: a netgroup may hold at most MAX_PER_NETGROUP entries, and a FULL
        table no longer refuses everything new for ever (first come, first kept: an early flood of junk addresses used to lock
        every honest address out): a random entry that is not a seed and not connected is evicted, preferring ones that
        failed to answer."""
        if a in self.known_peers:
            return False
        grp = self.netgroup(a)
        if sum(1 for k in self.known_peers if self.netgroup(k) == grp) >= self.MAX_PER_NETGROUP:
            return False
        if len(self.known_peers) >= MAX_KNOWN_PEERS:
            busy = {p.listen_addr for p in self.peers.values() if p.listen_addr} | set(self.seeds)
            cands = [k for k in self.known_peers if k not in busy]
            if not cands:
                return False
            failed = [k for k in cands if self._fails.get(k, (0, 0))[0] > 0]
            victim = random.choice(failed or cands)
            self.known_peers.discard(victim)
            self._fails.pop(victim, None)
        self.known_peers.add(a)
        return True

    def _on_peers(self, peer: PeerConnection, data: dict):
        """Learn addresses. Connecting is left to the maintenance loop: dialing here would
        block this peer's receive thread for up to CONNECT_TIMEOUT per unreachable address."""
        added = False
        # a peer on the public internet may not hand us addresses of private networks or loopback: they are never its
        # neighbours, and each one counted as its own netgroup, so up to the table's size of fake 10.x / 192.168.x
        # addresses could be planted and dialed (probing the operator's local network). A peer on a local network (test
        # setups, a LAN of nodes) still may.
        src_local = self._is_local_ip(peer.addr[0]) if getattr(peer, "addr", None) else True
        now, seen = time.time(), getattr(peer, "_peers_msgs", (0.0, 0))      # at most PEERS_PER_MIN lists a minute from one peer
        seen = (now, 1) if now - seen[0] > 60 else (seen[0], seen[1] + 1)
        peer._peers_msgs = seen
        if seen[1] > self.PEERS_PER_MIN:
            return
        with self._lock:
            for a in (data.get("peers") or [])[:100]:
                pa = parse_addr(a)
                if not pa or a in self._self_addrs:
                    continue
                if not src_local and self._is_local_host(pa[0]):
                    continue
                added = self._learn(a) or added
        if added:
            self._wake.set()

    def _identify(self, peer: PeerConnection, advertised) -> bool:
        """Called once a peer's node_id (and, for inbound, its advertised port) is known.
        Returns False when the connection was dropped (a connection to ourselves, or a
        second connection to a node we are already connected to)."""
        nid = peer.node_id
        if nid and nid == self.node_id:                      # we dialed our own address
            pa = parse_addr(advertised) if isinstance(advertised, str) else None
            keys = {peer.listen_addr} if peer.listen_addr else set()
            if pa:                                            # inbound side: the address that was dialed
                keys.add(f"{peer.addr[0]}:{pa[1]}")
            with self._lock:
                for key in keys:
                    self._self_addrs.add(key); self.known_peers.discard(key); self.seeds.discard(key)
                twins = [o for o in self.peers.values() if o.listen_addr in keys]
            for o in twins + [peer]:
                self._drop(o)
            return False
        if not peer.outbound and advertised:                  # inbound: remember where it listens
            pa = parse_addr(str(advertised)) if isinstance(advertised, str) else None
            if pa:
                peer.listen_addr = f"{peer.addr[0]}:{pa[1]}"
                with self._lock:
                    if len(self.known_peers) < MAX_KNOWN_PEERS:
                        self.known_peers.add(peer.listen_addr)
        return True

    def _dedupe(self, peer: PeerConnection) -> bool:
        """Two links to the same (authenticated) node: both ends keep the link initiated by the node with the smaller id, so they never
        drop different ones. Only AUTHENTICATED peers count, so a peer that merely claims a node id cannot knock out the real one.
        Returns False when `peer` is the one that was dropped."""
        nid = peer.node_id
        if not nid:
            return True
        if peer.outbound and peer.listen_addr:
            with self._lock:
                for a in [a for a in self._addr_node if a not in self.known_peers and a not in self.seeds]:
                    del self._addr_node[a]                    # (bounded by the address table)
                self._addr_node[peer.listen_addr] = nid
        with self._lock:
            twin = next((o for o in self.peers.values()
                         if o is not peer and o.connected and (o.authenticated or not self.REQUIRE_AUTH) and o.node_id == nid), None)
        if twin is None:
            return True
        initiator = lambda p: self.node_id if p.outbound else nid
        loser = peer if initiator(peer) > initiator(twin) else twin
        self._drop(loser, "a second link to the same node")
        return loser is not peer

    def _drop(self, peer: PeerConnection, reason: str = "dropped by this node"):
        peer.close_reason = getattr(peer, "close_reason", None) or reason
        was = getattr(peer, "connected", False)
        peer.force_close()
        with self._lock:
            for k, v in list(self.peers.items()):
                if v is peer:
                    self.peers.pop(k, None)
        if was and getattr(peer, "handshaked", False):
            print(f"[P2P] closed the link to {getattr(peer, 'listen_addr', None) or peer.addr[0]}: {peer.close_reason}",
                  flush=True)

    def _on_disconnect(self, peer: PeerConnection):
        key = f"{peer.addr[0]}:{peer.addr[1]}"
        with self._lock:
            if self.peers.get(key) is peer:       # (a newer link may already use this key)
                self.peers.pop(key, None)
                self.peer_ccs.pop(key, None)
        if getattr(peer, "handshaked", False):    # every lost link is logged with its reason (testnet 3 lost one silently)
            print(f"[P2P] disconnected from {getattr(peer, 'listen_addr', None) or key} "
                  f"({'outbound' if getattr(peer, 'outbound', False) else 'inbound'}): "
                  f"{getattr(peer, 'close_reason', None) or 'closed'}", flush=True)
        self._wake.set()                          # redial a lost seed now, not at the next maintenance round

    # ── Network map: countries of the peers' peers (no addresses) ─────
    PEERCC_EVERY = 300          # seconds between two reports
    PEERCC_TTL   = 1800         # a report older than this is forgotten
    PEERCC_MAX   = 64           # country codes per report

    @staticmethod
    def _valid_cc(c) -> bool:
        return isinstance(c, str) and len(c) == 2 and c.isalpha() and c.isupper()

    def _on_peercc(self, peer: PeerConnection, data: dict):
        ccs = data.get("ccs")
        if not isinstance(ccs, list):
            return
        ccs = sorted({c for c in ccs[:self.PEERCC_MAX] if self._valid_cc(c)})
        with self._lock:
            self.peer_ccs[f"{peer.addr[0]}:{peer.addr[1]}"] = (ccs, time.time())

    def report_countries(self, force: bool = False):
        """Send the country codes of our connected peers to every peer (at most every PEERCC_EVERY seconds)."""
        now = time.time()
        if not self.geo_country or (not force and now - self._cc_sent < self.PEERCC_EVERY):
            return
        self._cc_sent = now
        with self._lock:
            peers = [p for p in self.peers.values() if p.connected and p.handshaked]
        ccs = set()
        for p in peers:
            try:
                c = self.geo_country(p.addr[0])
            except Exception:
                c = None
            if self._valid_cc(c):
                ccs.add(c)
        from .geo import MIN_COUNTRIES, MIN_PARTICIPANTS
        if not force and (len(ccs) < MIN_COUNTRIES or len(peers) < MIN_PARTICIPANTS):
            return                               # with a handful of peers a country is a person (the rule of /network/map)
        if not ccs:
            return
        for p in peers:
            p.send("peercc", {"ccs": sorted(ccs)[:self.PEERCC_MAX]})

    def country_edges(self) -> list:
        """[{a, b, n}]: country a (a peer of ours, as we see it) is connected to country b (as that peer reported)."""
        now = time.time()
        out: Dict[tuple, int] = {}
        with self._lock:
            for k in [k for k, (_, t) in self.peer_ccs.items() if now - t > self.PEERCC_TTL]:
                self.peer_ccs.pop(k, None)
            reports = [(self.peers.get(k), ccs) for k, (ccs, _) in self.peer_ccs.items()]
        for p, ccs in reports:
            if p is None or not self.geo_country:
                continue
            try:
                a = self.geo_country(p.addr[0])
            except Exception:
                a = None
            if not self._valid_cc(a):
                continue
            for b in ccs:
                if b != a:
                    key = tuple(sorted((a, b)))
                    out[key] = out.get(key, 0) + 1
        return [{"a": a, "b": b, "n": n} for (a, b), n in sorted(out.items())]

    # ── Server ────────────────────────────────────────────────
    def start_server(self):
        """Wait for incoming connections (and keep the peer set healthy in the background)"""
        self._stop_maintain.clear()
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind((self.host, self.port))
        self._server.listen(self.max_peers)
        threading.Thread(target=self._accept_loop, daemon=True).start()
        self.start_maintenance()
        print(f"P2P server: {self.host}:{self.port}")

    def stop_server(self):
        """Stop listening, stop dialing, drop every connection (a clean 'node down' for tests / shutdown)."""
        self._stop_maintain.set(); self._wake.set()
        try: self._server.shutdown(socket.SHUT_RDWR)      # wakes the blocked accept() so the port is really released
        except Exception: pass
        try: self._server.close()
        except Exception: pass
        for p in list(self.peers.values()):
            p.force_close()
        with self._lock:
            self.peers.clear()

    # -- peer maintenance -------------------------------------------------------------------
    def add_seed(self, host: str, port: int):
        """A peer we must stay connected to: redialled (with backoff) whenever the link is down."""
        key = f"{host}:{port}"
        with self._lock:
            self.seeds.add(key)
            self.known_peers.add(key)
        self._wake.set()

    def load_peers(self, path: Optional[str] = None):
        """Peers learned in earlier runs: a restarted node can rejoin even if its seeds are down."""
        path = path or self.peers_file
        if not path or not os.path.exists(path):
            return 0
        try:
            with open(path) as f:
                items = json.load(f).get("peers", [])
        except Exception:
            return 0
        n = 0
        with self._lock:
            for a in items[:MAX_KNOWN_PEERS]:
                if parse_addr(a) and a not in self._self_addrs:
                    self.known_peers.add(a); n += 1
        self._known_saved = frozenset(self.known_peers)
        return n

    def save_peers(self, path: Optional[str] = None):
        path = path or self.peers_file
        if not path:
            return
        with self._lock:
            items = sorted(a for a in self.known_peers if a not in self._self_addrs)[:200]
        try:
            tmp = path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"peers": items}, f)
            os.replace(tmp, path)
            self._known_saved = frozenset(items)
        except Exception:
            pass

    def start_maintenance(self):
        if self._maintain_thread and self._maintain_thread.is_alive():
            return
        self._stop_maintain.clear()
        self._maintain_thread = threading.Thread(target=self._maintain_loop, daemon=True)
        self._maintain_thread.start()

    def _connected_listen_addrs(self) -> set:
        """The addresses that need no dial now: those of our links, and the other addresses of the same nodes. A seed
        is dialed by name while the network gossips its IP address; without the second part the node dialed that IP
        again every few seconds, only to drop one of the two links to the same node each time."""
        with self._lock:
            live = [p for p in self.peers.values() if p.connected]
            ids = {p.node_id for p in live if p.node_id and (p.authenticated or not self.REQUIRE_AUTH)}
            return {p.listen_addr for p in live if p.listen_addr} | {a for a, n in self._addr_node.items() if n in ids}

    MAX_DIAL_FAILS = 6          # consecutive failed dials before a gossiped (non-seed) address is dropped

    def _backoff_ok(self, addr: str, now: float) -> bool:
        f = self._fails.get(addr)
        return f is None or now >= f[1]

    def _local_setup(self) -> bool:
        """A test network or a LAN of nodes, where local peers are normal: the node listens on a local address (not on all
        interfaces), or every configured seed is a local address."""
        host = str(self.host or "")
        if host not in ("", "0.0.0.0", "::") and self._is_local_host(host):
            return True
        return bool(self.seeds) and all(self._is_local_host((parse_addr(a) or ("", 0))[0]) for a in self.seeds)

    def _resolves_local(self, host: str) -> bool:
        """Does a gossiped host name lead to a local address once resolved (router.lan, 127.0.0.1.nip.io, ...)?"""
        import socket as _socket
        try:
            infos = _socket.getaddrinfo(host.strip("[]"), None, proto=_socket.IPPROTO_TCP)
        except OSError:
            return False
        return any(self._is_local_host(i[4][0]) for i in infos)

    def _dial(self, addr: str):
        pa = parse_addr(addr)
        if not pa:
            return
        # a learned (gossiped) address may not lead into a local network: a name or a legacy IP spelling can hide one
        # from the check made when it was learned. Seeds and --peer addresses are the operator's choice.
        if addr not in self.seeds and not self._local_setup() and \
                (self._is_local_host(pa[0]) or self._resolves_local(pa[0])):
            with self._lock:
                self.known_peers.discard(addr)
            return
        before = len(self.peers)
        ok = self._try_connect(pa[0], pa[1])
        n, _ = self._fails.get(addr, (0, 0))
        if ok:
            self._fails.pop(addr, None)
        elif addr not in self.seeds and n + 1 >= self.MAX_DIAL_FAILS:
            # M1: an address that never answers is forgotten (it used to stay in the table for ever)
            with self._lock:
                self.known_peers.discard(addr)
            self._fails.pop(addr, None)
        else:
            cap = 20 if addr in self.seeds else 120     # seeds are retried quickly: a returning node rejoins fast
            self._fails[addr] = (n + 1, time.time() + min(cap, MAINTAIN_SECS * (2 ** min(n, 5))))

    def _maintain_once(self):
        now = time.time()
        have = self._connected_listen_addrs()
        todo = [a for a in self.seeds if a not in have and a not in self._self_addrs and self._backoff_ok(a, now)]
        with self._lock:
            n_conn = sum(1 for p in self.peers.values() if p.connected)
            pool = [a for a in self.known_peers if a not in have and a not in self.seeds
                    and a not in self._self_addrs and self._backoff_ok(a, now)]
        if n_conn + len(todo) < TARGET_PEERS and pool:
            random.shuffle(pool)
            # M1: outbound diversity -- at most one new dial per netgroup, and none into a netgroup we already reach
            with self._lock:
                used = {self.netgroup(p.listen_addr or f"{p.addr[0]}:1") for p in self.peers.values() if p.connected and p.outbound}
            pick = []
            for a in pool:
                g = self.netgroup(a)
                if g in used:
                    continue
                used.add(g)
                pick.append(a)
            todo += pick[:max(1, min(3, TARGET_PEERS - n_conn - len(todo)))]
        threads = []
        for a in todo[:6]:
            t = threading.Thread(target=self._dial, args=(a,), daemon=True); t.start(); threads.append(t)
        for t in threads:
            t.join(CONNECT_TIMEOUT + 1)
        if now - self._last_gossip >= 30:                     # keep learning about the network
            self._last_gossip = now
            with self._lock:
                live = [p for p in self.peers.values() if p.connected and p.handshaked]
            for p in random.sample(live, min(2, len(live))):
                p.send("getpeers", {})
        self._save_ilocks(now)
        self._save_locked_txs(now)
        self._ask_locked()
        if self.peers_file and (now - self._last_save >= 30 or
                                (frozenset(self.known_peers) != self._known_saved and now - self._last_save >= 5)):
            self._last_save = now
            self.save_peers()

    def _ask_locked(self):
        """Ask the peers for payments that hold an InstantLock while this node had taken the losing side of the double
        spend (Blockchain._drop_lock_loser): then every mining node can put the locked one into a block."""
        with self._lock:
            if not any(getattr(p, "handshaked", False) for p in self.peers.values()):
                return                                   # nobody to ask yet: do not use up the tries
        want = self.chain_ref[0].locked_wanted()
        for k in range(0, len(want), 50):
            self.broadcast("getdata", {"items": [{"type": "tx", "hash": h} for h in want[k:k + 50]]})

    ilocks_file = None

    def _save_ilocks(self, now: float, force: bool = False):
        """Save the node's ilocks (Blockchain.save_ilocks) at most every 30 s, when they changed."""
        if not self.ilocks_file:
            return
        try:
            bc = self.chain_ref[0]
            ch = bc.ilocks.changes
            if force or (ch != getattr(self, "_ilocks_saved", None) and now - getattr(self, "_ilocks_saved_at", 0) >= 30):
                bc.save_ilocks(self.ilocks_file)
                self._ilocks_saved, self._ilocks_saved_at = ch, now
        except Exception as e:
            print(f"[P2P] could not save the ilocks: {type(e).__name__}: {e}", flush=True)

    locked_txs_file = None

    def _save_locked_txs(self, now: float, force: bool = False):
        """Save the waiting payments that hold an InstantLock (Blockchain.save_locked_txs) every 30 s at most, when they
        changed."""
        if not self.locked_txs_file:
            return
        try:
            bc = self.chain_ref[0]
            if not force and now - getattr(self, "_locked_txs_at", 0) < 30:
                return
            self._locked_txs_at = now
            with bc._lock:
                state = hash(frozenset(t.tx_hash() for t in bc.pending_tx if bc.is_ilocked(t)))
            if force or state != getattr(self, "_locked_txs_saved", None):
                bc.save_locked_txs(self.locked_txs_file)
                self._locked_txs_saved = state
        except Exception as e:
            print(f"[P2P] could not save the locked payments: {type(e).__name__}: {e}", flush=True)

    def _maintain_loop(self):
        while not self._stop_maintain.is_set():
            self._wake.wait(MAINTAIN_SECS)
            self._wake.clear()
            if self._stop_maintain.is_set():
                break
            try:
                self._maintain_once()
            except Exception:
                pass
            try:
                self.report_countries()
            except Exception:
                pass

    def _accept_loop(self):
        # Keep serving after a transient error (e.g. EMFILE "too many open files", or one bad
        # connection): the old loop `break`-ed on ANY exception, so a single hiccup silently
        # stopped the node from ever accepting inbound peers again.
        while not self._stop_maintain.is_set():
            try:
                sock, addr = self._server.accept()
            except OSError:
                if self._stop_maintain.is_set():
                    break
                time.sleep(0.2)
                continue
            try:
                sock.settimeout(30)
                _keepalive(sock)
                self._add_peer(sock, addr)
            except Exception:
                try: sock.close()
                except Exception: pass

    # ── Outbound connection ───────────────────────────────────
    def _try_connect(self, host: str, port: int) -> bool:
        key = f"{host}:{port}"
        with self._lock:
            if key in self.peers or len(self.peers) >= self.max_peers:
                return key in self.peers
            if key in self._self_addrs:
                return False
        if key in self._connected_listen_addrs():
            return True
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(CONNECT_TIMEOUT)
            sock.connect((host, port))
            sock.settimeout(None)
            _keepalive(sock)
        except Exception:
            return False
        if key in self.seeds:
            try: self._seed_ips.add(sock.getpeername()[0])
            except Exception: pass
        try:
            peer = self._add_peer(sock, (host, port), outbound=True, listen=key)
            if not peer:
                return False
            # Start the handshake
            peer.my_nonce = os.urandom(16).hex()
            peer.send("version", {
                "nonce":    peer.my_nonce,
                "pubkey":   self.identity.pubkey,
                "version":  PROTOCOL_VERSION,
                "height":   self.chain_ref[0].height,
                "chain_id": self.chain_ref[0].chain_id,
                "params_hash": self._params_hash(),
                # a private node (ARTCOIN_PRIVATE_NODE=1: nobody can reach it) does not say where it listens: the address of the
                # validators' server was handed to every stranger who asked a public node for peers
                "addr":     "" if os.environ.get("ARTCOIN_PRIVATE_NODE") == "1" else f"{self.host}:{self.port}",
                "testnet":  self.testnet,
                "services": ["full_node"],
                "node_id":  self.node_id,
            })
            return True
        except Exception:
            return False

    def _add_peer(self, sock: socket.socket, addr: tuple,
                  outbound: bool = False, listen: Optional[str] = None) -> Optional[PeerConnection]:
        key = f"{addr[0]}:{addr[1]}"
        if self._is_banned(addr[0]):
            sock.close(); return None
        with self._lock:
            if len(self.peers) >= self.max_peers:
                sock.close(); return None
            if not outbound:
                # eclipse resistance (audit): outbound slots are never taken by inbound sockets, and one IP address
                # (other than a loopback / private one: local test networks) holds only a few connections
                inbound = [p for p in self.peers.values() if not p.outbound]
                reserved = min(8, self.max_peers // 4)
                if len(inbound) >= self.max_peers - reserved:
                    sock.close(); return None
                if not self._is_local_ip(addr[0]) and sum(1 for p in inbound if self._ip_key(p.addr[0]) == self._ip_key(addr[0])) >= self.MAX_INBOUND_PER_IP:
                    sock.close(); return None
        peer = PeerConnection(sock, addr, self._on_message, self._on_disconnect, autostart=False)
        peer.outbound    = outbound
        peer.listen_addr = listen                 # inbound: filled in from its `version` message
        with self._lock:
            self.peers[key] = peer
            if listen:
                self.known_peers.add(listen)      # (an inbound socket's ephemeral port is NOT recorded)
        peer.start()                              # only now may it process messages / disconnect
        return peer

    # ── Public API ────────────────────────────────────────────
    def connect(self, host: str, port: int):
        return self._try_connect(host, port)

    def connect_many(self, addrs: List[str]):
        for addr in addrs:
            parts = addr.split(":")
            if len(parts) == 2:
                self._try_connect(parts[0], int(parts[1]))

    def broadcast(self, command: str, payload: dict):
        with self._lock:
            peers = list(self.peers.values())
        for p in peers:
            if p.handshaked:
                p.send(command, payload)

    def broadcast_except(self, command: str, payload: dict,
                         exclude: PeerConnection):
        with self._lock:
            peers = list(self.peers.values())
        for p in peers:
            if p.handshaked and p is not exclude:
                p.send(command, payload)

    def broadcast_block(self, block):
        self.broadcast("block", {"block": block.to_dict()})

    def broadcast_attestation(self, tx):
        self.broadcast("attest", {"tx": tx.to_dict()})

    def broadcast_ilock(self, m: dict):
        self.broadcast("ilock", {"ilock": m})

    def broadcast_tx(self, tx):
        self.broadcast("tx", {"tx": tx.to_dict()})

    def discover_peers_dns(self):
        """Find peers from the DNS seeds"""
        seeds = self.TESTNET_SEEDS if self.testnet else self.DNS_SEEDS
        for seed in seeds:
            try:
                import socket as _s
                addrs = _s.getaddrinfo(seed, self.port)
                for addr in addrs[:3]:
                    self._seed_ips.add(addr[4][0])
                    self._try_connect(addr[4][0], self.port)
            except Exception:
                pass

    @staticmethod
    def _note_height(peer, h):
        if isinstance(h, int) and not isinstance(h, bool) and h > getattr(peer, "best_height", -1):
            peer.best_height = h

    def request_fork_search(self) -> str:
        """Ask every peer that announced a higher block than ours for its blocks from FORK_LOOKBACK_MAX below our tip
        (MiningGate calls this when sync has stalled: a competing branch whose fork point we never asked for).
        Returns the last refusal reason one of those peers' blocks got ("" if none)."""
        chain = self.chain_ref[0]
        with self._lock:
            ahead = [p for p in self.peers.values() if p.connected and p.handshaked
                     and getattr(p, "best_height", -1) > chain.height]
        why = ""
        for p in ahead:
            p.sync_until = None
            p._fork_back = self.FORK_LOOKBACK
            p._fork_req = time.time()
            why = why or getattr(p, "last_refusal", "")
            try:
                p.send("getblocks", {"from_height": max(0, chain.height - self.FORK_LOOKBACK_MAX), "limit": 500})
            except Exception:
                pass
        return why

    def best_peer_height(self):
        """(highest block announced by a connected, handshaked peer, number of such peers); (-1, 0) with none."""
        with self._lock:
            now = time.time()
            live = [p for p in self.peers.values() if p.connected and p.handshaked
                    and now - getattr(p, "last_recv", now) <= IDLE_LIMIT]          # a silent link holds nothing back
        return max((getattr(p, "best_height", -1) for p in live if not getattr(p, "claim_void", False)), default=-1), len(live)

    def void_claims(self, height: int, seeds_too: bool = True):
        """The peers that announced a block above `height` and never sent one that connects (MiningGate): what they announce
        no longer counts, until a block of theirs is accepted. seeds_too=False spares the peers this node was started with."""
        with self._lock:
            for p in self.peers.values():
                if getattr(p, "best_height", -1) <= height or getattr(p, "claim_void", False):
                    continue
                if not seeds_too and (getattr(p, "listen_addr", None) in self.seeds or
                                      (getattr(p, "addr", None) or ("",))[0] in self._seed_ips):
                    continue                             # (a seed may be connected by its address, not its name, or have dialed us)
                p.claim_void, p.best_height = True, height
                p.claims_voided = getattr(p, "claims_voided", 0) + 1

    def peer_count(self) -> int:
        with self._lock:
            return sum(1 for p in self.peers.values() if p.connected)

    def get_peer_info(self) -> List[dict]:
        with self._lock:
            peers = list(self.peers.values())
        return [{"addr": f"{p.addr[0]}:{p.addr[1]}",
                 "listen_addr": p.listen_addr, "outbound": p.outbound, "node_id": p.node_id,
                 "handshaked": p.handshaked,
                 "version": p.version,
                 "connected": p.connected,
                 "misbehavior_score": p.misbehavior_score} for p in peers]

    def get_banned(self) -> Dict[str, float]:
        now = time.time()
        return {ip: until - now for ip, until in self.banned.items() if until > now}
