"""Build the web version of the wallet app (the explorer's /wallet page) from the built extension in dist/.
It is the same app as the extension popup: popup.html + popup.js + core.js, in a page of its own. The full wallet
(validator tools, private notes, marketplace, backups) stays available as /wallet-full.

    python3 build_web.py dist OUT      ->  OUT/wallet.html  and  OUT/w/... (scripts, styles, icon)
"""
import os
import re
import shutil
import sys

SRC, OUT = sys.argv[1], sys.argv[2]
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self' https: http://localhost:* http://127.0.0.1:*; base-uri 'none'; form-action 'none'")

html = open(os.path.join(SRC, "popup.html"), encoding="utf-8").read()
scripts = re.findall(r'<script src="([^"]+)"></script>', html)
html = re.sub(r'<script src="([^"]+)"></script>', lambda m: f'<script src="/w/{m.group(1)}"></script>', html)
html = html.replace('href="popup.css"', 'href="/w/popup.css"').replace('src="icons/', 'src="/w/icons/')
html = html.replace('<meta name="viewport" content="width=360">',
                    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
                    f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
                    '<meta name="referrer" content="no-referrer">\n'
                    '<link rel="icon" href="/favicon.ico">')
assert "<script>" not in html and not re.search(r'\son[a-z]+="', html), "inline script or handler: the page's CSP would block it"
os.makedirs(os.path.join(OUT, "w", "js"), exist_ok=True)
os.makedirs(os.path.join(OUT, "w", "icons"), exist_ok=True)
for s in scripts:
    shutil.copy(os.path.join(SRC, s), os.path.join(OUT, "w", s))
shutil.copy(os.path.join(SRC, "popup.css"), os.path.join(OUT, "w", "popup.css"))
shutil.copy(os.path.join(SRC, "icons", "128.png"), os.path.join(OUT, "w", "icons", "128.png"))
open(os.path.join(OUT, "wallet.html"), "w", encoding="utf-8").write(html)
print("web wallet:", os.path.join(OUT, "wallet.html"), "+", len(scripts), "scripts in", os.path.join(OUT, "w"))
