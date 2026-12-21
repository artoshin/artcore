"""ArtCoin — Persistent storage (Step 3: reliability hardening)

Why SQLite instead of LevelDB/RocksDB
--------------------------------------
The original plan (see the reliability roadmap) called for LevelDB or
RocksDB, matching what Bitcoin Core itself uses. In practice both require a
compiled C/C++ extension: `plyvel` (LevelDB) ships Linux-only wheels on
PyPI, and `python-rocksdb` has no Windows/macOS wheels at all -- a
significant fraction of users would simply fail to `pip install` this
project. SQLite is in the Python standard library on every platform,
requires no compiler, and with WAL (write-ahead log) mode gives the same
practical guarantee that actually matters here: a crash or power loss
mid-write cannot corrupt previously-committed data. For a project this
size, "storage that reliably installs and never corrupts on crash" beats
"the exact same database engine Bitcoin Core happens to use."

What this actually fixes
-------------------------
Before this module, `Blockchain.save()` re-serialized the ENTIRE chain
(every block, every transaction, ever) into one JSON file on every single
save call -- an O(chain length) write, repeated over and over, whose cost
only grows as the chain grows. `Blockchain.load()` had the same problem in
reverse: `json.load()` of a potentially huge file, then rebuilding every
in-memory structure from it.

ChainStore separates two things that Bitcoin Core also keeps separate:
- `blocks` table: append-only block store. Each new block is ONE INSERT --
  O(1) per block, not O(chain length).
- `meta` table: a single "chainstate" snapshot (current UTXO set, validator
  registry, NFTs, etc.) that is overwritten in place each time it's saved.
  Its size scales with *active state* (accounts, validators, NFTs), not
  with how many blocks have ever existed -- so it stays small and fast to
  write even after millions of blocks.
"""

import hashlib
import hmac
import json, sqlite3, os, threading, functools
from typing import Optional, Iterator, Tuple

from .models import Block


def _locked(fn):
    """Serialise access to the shared connection (node mines, serves HTTP and
    handles P2P in different threads)."""
    @functools.wraps(fn)
    def wrapper(self, *a, **k):
        with self._lock:
            return fn(self, *a, **k)
    return wrapper


class SnapshotCorrupt(Exception):
    """The stored chainstate snapshot failed its integrity check; rebuild it by replaying the blocks."""


class ChainStore:
    """SQLite-backed persistent storage for the block store + chainstate."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        is_new = not os.path.exists(db_path) or os.path.getsize(db_path) == 0
        self._lock = threading.RLock()
        # check_same_thread=False + our own lock: one connection shared by the
        # mining thread, the Flask threads and the P2P threads.
        self.conn = sqlite3.connect(db_path, isolation_level=None,
                                    check_same_thread=False)
        # WAL: crash-safe (previously committed data survives a crash mid-write),
        # and lets a read (e.g. explorer) run concurrently with a write (miner).
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()
        self._key_exposed = False
        self._mac_key = self._load_or_create_key()
        if self._key_exposed:
            with self.conn:
                self.conn.execute("DELETE FROM meta WHERE key = 'chainstate_mac'")

    def _load_or_create_key(self) -> bytes:
        """Secret that authenticates the chainstate snapshot, kept in a file BESIDE the database (mode 600), never in it:
        someone who can only edit the database cannot forge a snapshot. In-memory databases get a throw-away key."""
        if self.db_path == ":memory:" or not self.db_path:
            return os.urandom(32)
        path = self.db_path + ".key"
        try:
            with open(path, "rb") as f:
                key = f.read()
            if len(key) == 32:
                if os.stat(path).st_mode & 0o077:
                    # other users could read it, so it proves nothing any more: replace it (the snapshot it vouched for is
                    # discarded below and re-authenticated by a full replay of the blocks)
                    print(f"  WARNING: {path} was accessible to other users: a NEW key is created and the chainstate snapshot "
                          f"will be re-verified by replaying every block")
                    self._key_exposed = True
                    raise FileNotFoundError
                return key
        except FileNotFoundError:
            pass
        key = os.urandom(32)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)                              # (an existing file keeps its old mode through O_CREAT)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        return key

    def _mac(self, height: int, text: str) -> str:
        return hmac.new(self._mac_key, f"{height}|".encode() + text.encode(), hashlib.sha256).hexdigest()

    def _init_schema(self):
        with self.conn:
            self.conn.executescript("""
                CREATE TABLE IF NOT EXISTS blocks (
                    height INTEGER PRIMARY KEY,
                    hash   TEXT UNIQUE NOT NULL,
                    data   TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_blocks_hash ON blocks(hash);
                CREATE TABLE IF NOT EXISTS meta (
                    key   TEXT PRIMARY KEY,
                    value TEXT
                );
                CREATE TABLE IF NOT EXISTS anchors (
                    height INTEGER PRIMARY KEY,
                    hash   TEXT NOT NULL,
                    data   TEXT NOT NULL,
                    mac    TEXT NOT NULL
                );
            """)

    # -- Block store (append-only) -----------------------------------------

    @_locked
    def append_block(self, block: Block):
        """Add one block -- O(1), never rewrites the whole chain."""
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO blocks (height, hash, data) VALUES (?, ?, ?)",
                (block.index, block.hash, json.dumps(block.to_dict())))

    @_locked
    def get_block(self, height: int) -> Optional[Block]:
        row = self.conn.execute(
            "SELECT data FROM blocks WHERE height = ?", (height,)).fetchone()
        return Block.from_dict(json.loads(row[0])) if row else None

    @_locked
    def get_block_by_hash(self, block_hash: str) -> Optional[Block]:
        row = self.conn.execute(
            "SELECT data FROM blocks WHERE hash = ?", (block_hash,)).fetchone()
        return Block.from_dict(json.loads(row[0])) if row else None

    @_locked
    def tip_height(self) -> int:
        row = self.conn.execute("SELECT MAX(height) FROM blocks").fetchone()
        return row[0] if row and row[0] is not None else -1

    def genesis_hash(self) -> Optional[str]:
        """Hash of the stored block 0, or None for an empty database (a database may only be opened by the chain it holds)."""
        row = self.conn.execute("SELECT hash FROM blocks WHERE height = 0").fetchone()
        return row[0] if row else None

    def iter_blocks(self, start: int = 0) -> Iterator[Block]:
        """Streams blocks in batches of 500 (never loads them all into memory;
        the connection lock is only held while a batch is fetched)."""
        h = start
        while True:
            with self._lock:
                rows = self.conn.execute(
                    "SELECT height, data FROM blocks WHERE height >= ? "
                    "ORDER BY height ASC LIMIT 500", (h,)).fetchall()
            if not rows:
                return
            for _, data in rows:
                yield Block.from_dict(json.loads(data))
            h = rows[-1][0] + 1

    @_locked
    def truncate_from(self, height: int):
        """During a reorg, removes blocks from `height` onward."""
        with self.conn:
            self.conn.execute("DELETE FROM blocks WHERE height >= ?", (height,))

    def _prune_backups(self, keep: int) -> None:
        """Keep the LARGEST <db>.bad-* copy for ever (the first failure copies the whole chain; later copies are of a database that was
        already cut, so a few repeated failures must never delete the only complete one) plus the newest `keep - 1`."""
        import glob
        files = glob.glob(self.db_path + ".bad-*")
        if len(files) <= keep:
            return
        largest = max(files, key=lambda f: (os.path.getsize(f), f))
        newest = sorted((f for f in files if f != largest), reverse=True)[:keep - 1]
        for f in files:
            if f != largest and f not in newest:
                try:
                    os.remove(f)
                except OSError:
                    pass

    @_locked
    def quarantine_from(self, height: int) -> str:
        """Like truncate_from, but a copy of the WHOLE database is kept first (<db>.bad-<unix time>): a failed replay may be
        a changed constant or a wrong clock, and it must never silently destroy the only copy of the chain."""
        import time
        backup = f"{self.db_path}.bad-{int(time.time())}"
        if self.db_path != ":memory:" and self.db_path:
            dst = sqlite3.connect(backup)
            try:
                self.conn.backup(dst)
            except (sqlite3.Error, OSError) as e:
                dst.close()
                try:
                    os.remove(backup)
                except OSError:
                    pass
                # never cut a chain that could not be saved first (typically: the disk is full)
                raise RuntimeError(f"cannot back up {self.db_path} before cutting it at block {height} ({e}); "
                                   f"free disk space or move the database, then start again") from e
            finally:
                try:
                    dst.close()
                except sqlite3.Error:
                    pass
            self._prune_backups(keep=3)
        self.truncate_from(height)
        return backup

    @_locked
    def block_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) FROM blocks").fetchone()
        return row[0] if row else 0

    # -- Chainstate snapshot (compact, overwritten in place) ---------------

    @_locked
    def save_state_snapshot(self, height: int, state: dict):
        """
        Save the current chainstate (UTXO, registry, NFT, etc.).
        Its size scales with the active state's size -- not with the chain's
        history length -- so this write stays fast even as block count grows.
        """
        text = json.dumps(state)
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('chainstate', ?)",
                (text,))
            # HMAC (height + exact stored text) under the node's secret: a snapshot that was damaged OR edited on disk is
            # detected at load time. Without the key file nobody can produce a valid one.
            self.conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('chainstate_mac', ?)",
                (self._mac(height, text),))
            self.conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('chainstate_height', ?)",
                (str(height),))

    @_locked
    def load_state_snapshot(self) -> Optional[Tuple[int, dict]]:
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key = 'chainstate'").fetchone()
        h_row = self.conn.execute(
            "SELECT value FROM meta WHERE key = 'chainstate_height'").fetchone()
        if not row or not h_row:
            return None
        m_row = self.conn.execute(
            "SELECT value FROM meta WHERE key = 'chainstate_mac'").fetchone()
        # No MAC row / a MAC that does not match = not trusted (that includes a database written before MACs existed, and
        # one copied without its .key file): the state is rebuilt by replaying the blocks, once.
        if not m_row or not hmac.compare_digest(self._mac(int(h_row[0]), row[0]), m_row[0]):
            raise SnapshotCorrupt("chainstate snapshot is not authenticated (missing, edited, damaged or foreign)")
        return int(h_row[0]), json.loads(row[0])

    # -- Reorg anchors (state copies a reorganisation starts from) ---------

    @_locked
    def save_anchors(self, anchors) -> None:
        """Make the stored anchors exactly `anchors` [(height, block hash, state json)]: rows not in it are deleted, new ones
        written. Kept on disk so a node that was just restarted still has them: without them its first reorg replayed the
        whole chain from genesis under the node lock (testnet, block 34,99x: the node stopped answering for minutes)."""
        want = {int(h): (hsh, data) for h, hsh, data in anchors}
        have = {int(h): hsh for h, hsh in self.conn.execute("SELECT height, hash FROM anchors")}
        with self.conn:
            for h, hsh in have.items():
                if h not in want or want[h][0] != hsh:
                    self.conn.execute("DELETE FROM anchors WHERE height = ?", (h,))
            for h, (hsh, data) in want.items():
                if have.get(h) != hsh and data is not None:      # None: the anchor's state lives only on disk already
                    self.conn.execute("INSERT OR REPLACE INTO anchors (height, hash, data, mac) VALUES (?, ?, ?, ?)",
                                      (h, hsh, data, self._mac(h, hsh + "|" + data)))

    @_locked
    def load_anchors(self) -> list:
        """The stored anchors whose MAC checks out, lowest first (an edited or foreign one is skipped, never trusted)."""
        out = []
        for h, hsh, data, mac in self.conn.execute("SELECT height, hash, data, mac FROM anchors ORDER BY height"):
            if hmac.compare_digest(self._mac(int(h), hsh + "|" + data), mac):
                out.append((int(h), hsh, data))
        return out

    @_locked
    def anchor_heads(self) -> list:
        """(height, block hash) of every stored anchor, lowest first, WITHOUT reading their states (3 x 70 MB on testnet).
        A state is checked against its MAC when it is read (load_anchor)."""
        return [(int(h), hsh) for h, hsh in self.conn.execute("SELECT height, hash FROM anchors ORDER BY height")]

    @_locked
    def load_anchor(self, height: int, block_hash: str):
        """The state json of one stored anchor, or None (missing, another block, or a MAC that does not check out)."""
        row = self.conn.execute("SELECT hash, data, mac FROM anchors WHERE height = ?", (int(height),)).fetchone()
        if not row or row[0] != block_hash:
            return None
        hsh, data, mac = row
        return data if hmac.compare_digest(self._mac(int(height), hsh + "|" + data), mac) else None

    @_locked
    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
