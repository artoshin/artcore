"""The REST rate limiter's in-memory store ("artmem://").

limits' MemoryStorage (5.x) starts a 0.01 s threading.Timer after nearly every request to sweep expired keys, and the
sweep reads `self.expirations[key]` while request threads change it. On the testnet seed (19-20 December) that meant one
short-lived thread per request (numbered past 12,000) and, under a spam test, `KeyError: 'LIMITER/...'` from the sweep.
This store keeps the same counters but sweeps from ONE daemon thread every second, removing keys with pop(key, None) under
the key's lock, so a sweep can never fail on a key a request just removed.
"""
import threading
import time

from limits.storage.memory import MemoryStorage

SWEEP_SECONDS = 1.0


class ArtMemoryStorage(MemoryStorage):
    STORAGE_SCHEME = ["artmem"]

    def __init__(self, uri=None, wrap_exceptions=False, **options):
        self._sweeper_stop = threading.Event()
        super().__init__(uri, wrap_exceptions=wrap_exceptions, **options)   # (its first one-shot timer runs our sweep)
        self._sweeper = threading.Thread(target=self._sweep_loop, name="ratelimit-sweeper", daemon=True)
        self._sweeper.start()

    # MemoryStorage's private hooks (name-mangled): no timer per request, and a sweep that tolerates concurrent changes
    def _MemoryStorage__schedule_expiry(self):
        return None

    def _MemoryStorage__expire_events(self):
        self.sweep()

    def sweep(self) -> None:
        now = time.time()
        for key in list(self.events.keys()):
            lock = self.locks[key]
            with lock:
                ev = self.events.get(key)
                if ev:
                    ev = [e for e in ev if e.expiry > now]
                    if ev:
                        self.events[key] = ev
                    else:
                        self.events.pop(key, None)
                elif key in self.events:
                    self.events.pop(key, None)
        for key, exp in list(self.expirations.items()):
            if exp <= now:
                with self.locks[key]:
                    if self.expirations.get(key, now + 1) <= now:
                        self.storage.pop(key, None)
                        self.expirations.pop(key, None)
        for key in [k for k in list(self.locks.keys()) if k not in self.expirations and k not in self.events]:
            self.locks.pop(key, None)

    def _sweep_loop(self):
        while not self._sweeper_stop.wait(SWEEP_SECONDS):
            try:
                self.sweep()
            except Exception as e:                         # never let the one sweeper die
                print(f"  rate limiter sweep: {type(e).__name__}: {e}", flush=True)

