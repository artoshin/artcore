"""The web wallet's page for the app: app.js first, and a policy without plain-http nodes.  pack_web.py wallet.html app.js PROFILE OUTDIR"""
import json
import os
import re
import sys

src, app, profile, out = sys.argv[1:]
html = open(src, encoding="utf-8").read()
assert html.count("connect-src 'self' https: http://localhost:* http://127.0.0.1:*") == 1
html = html.replace("connect-src 'self' https: http://localhost:* http://127.0.0.1:*", "connect-src https:")
html = html.replace('<link rel="icon" href="/favicon.ico">', "")
html, n = re.subn(r'<script src="', '<script src="/w/jsqr.js"></script>\n<script src="/w/app.js"></script>\n<script src="', html, count=1)
assert n == 1
open(f"{out}/wallet.html", "w", encoding="utf-8").write(html)
js = open(app, encoding="utf-8").read()
assert js.count("testnetOnly: true") == 1
if profile == "release":
    js = js.replace("testnetOnly: true", "testnetOnly: false")
version = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "wallet-extension", "static", "manifest.json")))["version"]
assert js.count("'VERSION'") == 1
js = js.replace("'VERSION'", f"'{version}'")
open(f"{out}/w/app.js", "w", encoding="utf-8").write(js)
