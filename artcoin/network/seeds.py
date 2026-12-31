"""Seed (bootstrap) nodes.

A new node needs the address of ONE running node; the network is healthy only if 2-3 always-on seeds on different hosts / providers
are up (deploy/SEEDS.md). Seeds are listed as `host[:port]` (the REST port; the P2P port is REST + 1000), in this order of precedence:

  1. `--peer` on the command line (handled by cli.py),
  2. the environment variable ARTCOIN_SEEDS  (comma separated),
  3. the file `seeds.txt` in the node's data dir, or the path in ARTCOIN_SEEDS_FILE  (one per line, `#` starts a comment),
  4. the built-in lists below (fill them in before the mainnet release: they are the project's own seeds).

`MIN_SEEDS` is the number of always-on seeds mainnet needs; a mainnet node started with fewer prints a warning.
"""
import os
from typing import Iterable, List, Optional

from ..core.constants import DEFAULT_PORT, TESTNET_PORT

MIN_SEEDS = 2          # a single seed is a single point of failure; 3 on different providers is the target

# The project's own always-on seeds: node1 is the mainnet node (P2P port 6000), seed1 the testnet node (6001). Add seeds run by
# other people on other providers as they appear: with one seed, a new node cannot join while it is down.
MAINNET_SEEDS: List[str] = ["node1.artcoin.network:5000"]
TESTNET_SEEDS: List[str] = []


def normalize(entry: str, default_port: int) -> Optional[str]:
    """`host`, `host:port`, `http://host:port/` -> `host:port` (None for an empty or malformed entry)."""
    e = (entry or "").strip()
    if not e or e.startswith("#"):
        return None
    for prefix in ("https://", "http://"):
        if e.startswith(prefix):
            e = e[len(prefix):]
    e = e.split("/")[0].strip()
    host, sep, port = e.rpartition(":")
    if not sep:
        host, port = e, str(default_port)
    if not host or not port.isdigit() or not (0 < int(port) < 65536):
        return None
    if any(c in host for c in " \t\"'<>\\"):
        return None
    return f"{host.lower()}:{int(port)}"


def _read_file(path: str) -> List[str]:
    try:
        with open(path, encoding="utf-8") as f:
            return [ln.split("#", 1)[0] for ln in f.read().splitlines()]
    except OSError:
        return []


def load_seeds(testnet: bool, data_dir: Optional[str] = None, environ=None, extra: Iterable[str] = ()) -> List[str]:
    """All configured seeds (normalised `host:port`, no duplicates, order kept)."""
    env = os.environ if environ is None else environ
    default_port = TESTNET_PORT if testnet else DEFAULT_PORT
    raw: List[str] = list(extra)
    raw += [s for s in (env.get("ARTCOIN_SEEDS") or "").split(",")]
    path = env.get("ARTCOIN_SEEDS_FILE") or (os.path.join(data_dir, "seeds.txt") if data_dir else "")
    if path:
        raw += _read_file(path)
    raw += TESTNET_SEEDS if testnet else MAINNET_SEEDS
    seen, out = set(), []
    for r in raw:
        n = normalize(r, default_port)
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def seed_warning(seeds: List[str], testnet: bool) -> Optional[str]:
    """A message for the operator when mainnet has fewer seeds than MIN_SEEDS (None when all is well or on testnet)."""
    if testnet or len(seeds) >= MIN_SEEDS:
        return None
    return (f"only {len(seeds)} seed(s) configured, mainnet needs at least {MIN_SEEDS} always-on seeds "
            f"on different hosts (ARTCOIN_SEEDS, seeds.txt or --peer; see deploy/SEEDS.md)")


def evaluate(results: List[dict], min_healthy: int = MIN_SEEDS, max_lag: int = 3) -> dict:
    """Judge probe results [{seed, ok, height, genesis, error}]: the network is fine when at least `min_healthy` seeds answer,
    all on the same genesis (= the same chain) and within `max_lag` blocks of the best height."""
    up = [r for r in results if r.get("ok")]
    problems = []
    if len(up) < min_healthy:
        problems.append(f"only {len(up)} seed(s) up, need {min_healthy}")
    if len({r.get("genesis") for r in up}) > 1:
        problems.append("seeds disagree on the genesis block: not the same chain")
    if up:
        best = max(r["height"] for r in up)
        for r in up:
            if best - r["height"] > max_lag:
                problems.append(f"{r['seed']} is {best - r['height']} blocks behind")
    return {"healthy": len(up), "total": len(results), "problems": problems, "ok": not problems}


def probe(seed: str, scheme: str = "http", timeout: float = 5.0) -> dict:
    """Ask one seed's REST API for its height and genesis hash (public endpoints /stats and /block/0)."""
    import json
    import urllib.request
    base = seed if "://" in seed else f"{scheme}://{seed}"
    res = {"seed": seed, "ok": False, "height": -1, "genesis": None, "error": None}
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/stats", timeout=timeout) as r:
            res["height"] = int(json.loads(r.read())["height"])
        with urllib.request.urlopen(base.rstrip("/") + "/block/0", timeout=timeout) as r:
            res["genesis"] = json.loads(r.read()).get("hash")
        res["ok"] = res["genesis"] is not None
    except Exception as e:               # any failure = the seed is not usable
        res["error"] = f"{type(e).__name__}: {e}"
    return res
