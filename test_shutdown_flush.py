"""A clean stop writes the chainstate snapshot (node._flush_on_exit, registered with atexit by create_node), so the next
start replays no blocks; and the REST rate limiter's store sweeps from one thread without failing on removed keys."""
import threading
import time

from artcoin.network import node as N


class _BC:
    def __init__(self):
        self._lock = threading.RLock()
        self.height = 7
        self.flushed = 0

    def flush_state(self):
        self.flushed += 1


def test_flush_on_exit_writes_the_snapshot(capsys):
    bc = _BC()
    N._flush_on_exit([bc])
    assert bc.flushed == 1 and "snapshot written at block #7" in capsys.readouterr().out


def test_flush_on_exit_never_hangs_on_a_busy_chain(monkeypatch, capsys):
    bc = _BC()
    held = threading.Event()
    threading.Thread(target=lambda: (bc._lock.acquire(), held.set(), time.sleep(2)), daemon=True).start()
    held.wait()
    real = bc._lock.acquire
    monkeypatch.setattr(bc, "_lock", type("L", (), {"acquire": lambda self, timeout=None: real(timeout=0.2),
                                                    "release": lambda self: None})())
    N._flush_on_exit([bc])
    assert bc.flushed == 0 and "chain busy" in capsys.readouterr().out


def test_rate_limit_store_sweeps_without_a_thread_per_request():
    from limits import parse
    from limits.storage import storage_from_string
    from limits.strategies import FixedWindowRateLimiter, MovingWindowRateLimiter
    import artcoin.network.ratelimit_storage  # noqa: F401  (registers "artmem://", as node.py does)
    s = storage_from_string("artmem://")
    assert type(s).__name__ == "ArtMemoryStorage"
    lim = parse("5 per 1 second")
    L = FixedWindowRateLimiter(s)
    assert [L.hit(lim, "a") for _ in range(7)] == [True] * 5 + [False] * 2
    before = threading.active_count()
    errors = []

    def hammer(i):
        try:
            for j in range(2000):
                L.hit(lim, f"k{i}-{j % 40}")
                if j % 100 == 0:
                    s.sweep()                       # sweeps racing with requests: never a KeyError
        except Exception as e:
            errors.append(e)
    ts = [threading.Thread(target=hammer, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
    assert threading.active_count() <= before + 1           # no timer thread per request
    time.sleep(2.3)
    assert not s.storage and not s.expirations               # expired keys are gone
    assert L.hit(lim, "a")
    M = MovingWindowRateLimiter(s)
    assert [M.hit(lim, "m") for _ in range(6)] == [True] * 5 + [False]
    time.sleep(2.3)
    assert "LIMITER" not in str(s.events) and not s.events
