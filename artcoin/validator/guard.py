"""Attestation guard (v4, docs/27-chainlocks.md): a validator must NEVER sign two different blocks at the same height.

Since v4 such a pair is slashing evidence (`validator_slash`): 10 % of the validator's own stake is burned, its locked NFTs are
burned and it can never register again. The danger is real for an honest node: after a reorganisation the block at a height it
already attested is a different one, and a naive attest loop would sign it too. Every signer (the node's attest loop, the
standalone validator CLI) therefore goes through this guard, which remembers what was signed, per validator, ON DISK
(a restart must not forget it), and refuses to sign a different hash at a height already signed.

The file is small: only the last KEEP heights are kept (older heights can no longer be attested: the attestation window is
ATTEST_WINDOW blocks).

InstantLock (rules v12, docs/31-instant-lock.md) adds a second promise kept in the same file under "_ilocks": for each
(sender, nonce) the one transaction this validator locked. Signing another transaction for it, or attesting a block that
contradicts it, is slashable, so both are refused here.
"""
import json
import os
import tempfile
import threading
from typing import Dict, Optional

KEEP = 4096
ILOCK_KEEP = 300          # blocks an ilock promise is remembered (its lifetime is MAX_REORG_DEPTH = 144)


class AttestGuard:
    def __init__(self, path: Optional[str] = None):
        self.path = path
        self._lock = threading.Lock()
        self.signed: Dict[str, Dict[int, str]] = {}      # validator -> {height: block hash}
        self.ilocks: Dict[str, Dict[str, dict]] = {}     # validator -> {"sender:nonce": {"tx": hash, "h": height}}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    raw = json.load(f)
                il = raw.pop("_ilocks", {})
                self.ilocks = {v: {k: {"tx": str(e["tx"]), "h": int(e["h"]), **({"void": True} if e.get("void") else {})}
                                    for k, e in d.items()} for v, d in il.items()}
                self.signed = {v: {int(h): str(x) for h, x in d.items()} for v, d in raw.items()}
            except (OSError, ValueError, AttributeError):
                # an unreadable guard file must not be silently replaced by an empty one: that would forget what was signed
                raise RuntimeError(f"attestation guard file {path} is unreadable: fix or remove it by hand "
                                   f"(removing it can lead to a slashable double signature after a reorganisation)")

    def check(self, validator: str, height: int, block_hash: str) -> bool:
        """True if signing (validator, height, block_hash) is safe: never signed at that height, or signed exactly this hash."""
        with self._lock:
            prev = self.signed.get(validator, {}).get(int(height))
            return prev is None or prev == block_hash

    def record(self, validator: str, height: int, block_hash: str) -> bool:
        """Remember a signature BEFORE it leaves the process. False (and nothing recorded) if it would be a double signature."""
        with self._lock:
            d = self.signed.setdefault(validator, {})
            prev = d.get(int(height))
            if prev is not None and prev != block_hash:
                return False
            if prev is None:
                d[int(height)] = block_hash
                if len(d) > KEEP:
                    for h in sorted(d)[: len(d) - KEEP]:
                        del d[h]
                self._save()
            return True

    # -- InstantLock ---------------------------------------------------------------------------------------------
    def record_ilock(self, validator: str, sender: str, nonce: int, txh: str, height: int) -> bool:
        """Remember an ilock BEFORE it leaves the process. False if another transaction was locked for (sender, nonce)."""
        with self._lock:
            d = self.ilocks.setdefault(validator, {})
            k = f"{sender}:{int(nonce)}"
            prev = d.get(k)
            if prev is not None:
                return prev["tx"] == txh
            d[k] = {"tx": txh, "h": int(height)}
            for kk in [kk for kk, e in d.items() if e["h"] < int(height) - ILOCK_KEEP]:
                del d[kk]
            self._save()
            return True

    def record_ilocks(self, validator: str, items, height: int) -> list:
        """record_ilock for many [(sender, nonce, tx)] with ONE write of the file (it was one fsync'd rewrite per ilock,
        which under a flood left the validator writing files instead of locking payments). Returns the items allowed."""
        with self._lock:
            d = self.ilocks.setdefault(validator, {})
            ok, changed = [], False
            for sender, nonce, txh in items:
                k = f"{sender}:{int(nonce)}"
                prev = d.get(k)
                if prev is not None:
                    if prev["tx"] == txh:
                        ok.append((sender, nonce, txh))
                    continue
                d[k] = {"tx": txh, "h": int(height)}
                ok.append((sender, nonce, txh))
                changed = True
            if changed:
                for kk in [kk for kk, e in d.items() if e["h"] < int(height) - ILOCK_KEEP]:
                    del d[kk]
                self._save()
            return ok

    def mark_void(self, validator: str, sender: str, nonce: int) -> None:
        """A promise that can no longer have become a lock (rules v13): it no longer keeps this validator from attesting.
        It stays recorded, so the validator still never locks another transaction for that nonce."""
        with self._lock:
            e = self.ilocks.get(validator, {}).get(f"{sender}:{int(nonce)}")
            if e is not None and not e.get("void"):
                e["void"] = True
                self._save()

    def locked_by(self, validator: str) -> Dict[tuple, dict]:
        """{(sender, nonce): {"tx", "h"}} this validator has locked (recent ones), without the void promises."""
        with self._lock:
            out = {}
            for k, e in self.ilocks.get(validator, {}).items():
                if e.get("void"):
                    continue
                snd, _, n = k.rpartition(":")
                out[(snd, int(n))] = dict(e)
            return out

    def _save(self) -> None:
        if not self.path:
            return
        d = os.path.dirname(os.path.abspath(self.path)) or "."
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                out = {v: {str(h): x for h, x in sorted(m.items())} for v, m in self.signed.items()}
                if self.ilocks:
                    out["_ilocks"] = self.ilocks
                json.dump(out, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
