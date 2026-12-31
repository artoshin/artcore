"""The version of this program, and the daily look whether a newer one is out. Not consensus."""
import json
import os
import threading
import time

# -- release check (the same lines in artcoin/version.py and artcoin/miner/standalone.py) ----------------------------
VERSION = "1.01"
VERSION_URL = "https://artcoin.network/version.json"
RELEASES = "https://github.com/artoshin/artcore/releases"


def release_notice(data, network, height=0, version=VERSION):
    """What to tell somebody who runs `version`: (required, text), or None when it is current. `data` is version.json:
    {"mainnet": {"latest": "1.02", "required": "1.02", "required_from_block": 10000}, "testnet": {...}}. Only numbers are
    taken from it, never a text, a link or a command, so whoever controlled the file could not make this program say or do
    anything else than "there is version x"."""
    import re

    def num(v):
        return tuple(int(x) for x in v.split(".")) if isinstance(v, str) and re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}", v) else None
    d = data.get(network) if isinstance(data, dict) else None
    if not isinstance(d, dict):
        return None
    mine, latest, need, block = num(version), num(d.get("latest")), num(d.get("required")), d.get("required_from_block")
    if need and need > mine and type(block) is int and 0 < block < 10 ** 9:
        if height < block:
            return True, f"UPDATE REQUIRED before block {block:,}: install version {d['required']} (this is {version}). {RELEASES}"
        return True, f"UPDATE REQUIRED: from block {block:,} on the network follows version {d['required']} (this is {version}). {RELEASES}"
    if latest and latest > mine:
        return False, f"Version {d['latest']} is out (this is {version}). {RELEASES}"
    return None


def watch_releases(network, height, say=print, every=86_400, remind=3_600, wait=time.sleep, get=None):
    """Once a day: read version.json and show the notice. A required update is repeated every hour. Nothing is downloaded or
    installed, nothing is sent; without an answer nothing happens. ARTCOIN_NO_UPDATE_CHECK=1 switches it off."""
    if os.environ.get("ARTCOIN_NO_UPDATE_CHECK") == "1":
        return None

    def fetch():
        import requests
        r = requests.get(VERSION_URL, timeout=10, stream=True)
        return json.loads(r.raw.read(4096, decode_content=True)) if r.status_code == 200 else None

    def loop():
        data, asked = None, None
        while True:
            fresh = asked is None or time.time() - asked >= every
            try:
                if fresh:
                    asked = time.time()
                    data = (get or fetch)() or data
                note = release_notice(data, network, height())
                if note and (note[0] or fresh):
                    say(f"\n  \033[1;{'91' if note[0] else '93'}m{note[1]}\033[0m\n")
            except Exception:
                pass
            if wait(remind):
                return
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t
# -- end of the release check ------------------------------------------------------------------------------------------
