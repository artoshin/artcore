"""artcoin.network: bitcoin.org-style static site. python3 build.py -> public/"""
import os, sys, shutil, hashlib, colorsys, html
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from legal_items import ITEMS as LEGAL_ITEMS
OUT = "public"
GITHUB = "https://github.com/artoshin/artcore"
# the release this site links to: the repo's VERSION file (v1.0, v1.01, ...)
_here = os.path.dirname(os.path.abspath(__file__))
_vf = next((f for f in (os.path.join(_here, "VERSION"), os.path.join(_here, "..", "..", "VERSION")) if os.path.exists(f)), None)
VER = open(_vf).read().strip() if _vf else "v1.0"
RELEASES = GITHUB + "/releases/latest"
REL = f"{GITHUB}/releases/download/{VER}"
DL = {"node": f"{REL}/artcoin-node-{VER}.zip", "miner": f"{REL}/artcoin-miner-{VER}.zip",
      "extension": f"{REL}/artcoin-wallet-extension-{VER}.zip", "sums": f"{REL}/SHA256SUMS", "paper": f"{REL}/artcoin.pdf"}
EXPLORER = "https://artcoinexplorer.vercel.app"            # later: https://testnet.artcoin.network
WALLET_WEB = EXPLORER + "/wallet"
NETWORK = EXPLORER + "/network"
DOCS = GITHUB + "#readme"                                  # later: https://docs.artcoin.network
SEED = "149.28.21.138"                                     # later: seed1.artcoin.network

LOGO = '<svg viewBox="0 0 860 860" aria-hidden="true"><circle cx="430" cy="430" r="429" fill="#FFB400"/><circle cx="430" cy="430" r="387.5" fill="#fff"/><circle cx="430" cy="430" r="351" fill="#FFB400"/><path fill="#fff" fill-rule="evenodd" d="M391.5,179.5L470.5,178.5L576.5,373.5L668.5,374.5L668.5,421.5L604.5,421.5L623.5,457.5L710.5,457.5L710.5,503.5L647.5,505.5L702.5,610.5L609.5,609.5L549.5,503.5L315.5,503.5L255.5,610.5L162.5,610.5L216.5,505.5L151.5,503.5L149.5,458.5L242.5,456.5L261.5,422.5L191.5,421.5L191.5,374.5L285.5,374.5ZM356.5,420.5L508.5,420.5L527.5,457.5L337.5,457.5ZM431.5,274.5L484.5,372.5L379.5,372.5Z"/></svg>'

# simple line icons (24x24, stroke)
I = {
 "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 4-6 8-6s8 2 8 6"/>',
 "pick": '<path d="M14 4l6 6M3 21l9-9M15 3c-4 0-7 2-9 5 3-1 6-1 9 1 2 3 2 6 1 9 3-2 5-5 5-9"/>',
 "code": '<path d="M8 6l-6 6 6 6M16 6l6 6-6 6M14 4l-4 16"/>',
 "bolt": '<path d="M13 2L4 14h7l-1 8 9-12h-7z"/>',
 "globe": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"/>',
 "art": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h6V3M9 15h6V9M15 21v-6h6"/>',
 "lock": '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 018 0v4"/>',
 "shield": '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
 "vote": '<path d="M4 13l3 3 7-7M4 21h16"/><rect x="14" y="3" width="7" height="7" rx="1"/>',
 "server": '<rect x="3" y="4" width="18" height="7" rx="1.5"/><rect x="3" y="13" width="18" height="7" rx="1.5"/><path d="M7 7.5h.01M7 16.5h.01"/>',
 "wallet": '<path d="M3 7h16a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2V6a2 2 0 012-2h12"/><path d="M16 13h2"/>',
 "book": '<path d="M4 4h7a3 3 0 013 3v13a2 2 0 00-2-2H4zM20 4h-6M20 4v14h-6"/>',
 "people": '<circle cx="9" cy="8" r="3.5"/><circle cx="17" cy="9" r="2.5"/><path d="M2 20c0-3.5 3-5.5 7-5.5s7 2 7 5.5M16 14.5c3 0 6 1.5 6 4.5"/>',
 "warn": '<path d="M12 3l10 18H2z"/><path d="M12 10v5M12 18h.01"/>',
 "dl": '<path d="M12 3v12M7 10l5 5 5-5M4 21h16"/>',
}
def icon(n, size=48): return f'<svg class="ico" width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">{I[n]}</svg>'

def pixel_svg(seed, hue=38, sat=.75, cell=10, rounded=12):
    ext = hashlib.sha256(seed.encode()).hexdigest()
    while len(ext) < 256: ext += hashlib.sha256(ext.encode()).hexdigest()
    rects = []
    for i in range(16):
        for j in range(16):
            v = int(ext[i*16+j], 16)
            l = (6+v*9.5 if v <= 8 else 70-(v-9)*10 if v < 15 else 94)/100
            r, g, b = colorsys.hls_to_rgb(hue/360, l, sat)
            rects.append(f'<rect x="{j*cell}" y="{i*cell}" width="{cell}" height="{cell}" fill="#{int(r*255):02x}{int(g*255):02x}{int(b*255):02x}"/>')
    s = 16*cell
    return f'<svg class="pix" viewBox="0 0 {s} {s}" shape-rendering="crispEdges"><clipPath id="c{seed}"><rect width="{s}" height="{s}" rx="{rounded}"/></clipPath><g clip-path="url(#c{seed})">{"".join(rects)}</g></svg>'

NAV = [
 ("Introduction", [("Individuals", "individuals.html"), ("Miners", "miners.html"), ("Developers", "developers.html"),
                   ("Getting started", "getting-started.html"), ("How it works", "how-it-works.html"),
                   ("You need to know", "you-need-to-know.html"), ("White paper", "/artcoin.pdf")]),
 ("Resources", [("Resources", "resources.html"), ("Vocabulary", "vocabulary.html"), ("Explorer", EXPLORER),
                ("Documentation", DOCS), ("Download", "download.html")]),
 ("Participate", [("Choose your wallet", "choose-your-wallet.html"), ("Mine ArtCoin", "mining.html"),
                  ("Running a full node", "full-node.html"), ("Become a validator", "validators.html"),
                  ("Governance", "governance.html"), ("Development", "development.html")]),
 ("FAQ", "faq.html"),
]
FOOT = [
 ("Introduction", [("Individuals", "individuals.html"), ("Miners", "miners.html"), ("Developers", "developers.html"), ("Getting started", "getting-started.html"), ("How it works", "how-it-works.html"), ("White paper", "/artcoin.pdf")]),
 ("Resources", [("Resources", "resources.html"), ("Vocabulary", "vocabulary.html"), ("Explorer", EXPLORER), ("Network map", NETWORK), ("Documentation", DOCS), ("Download", "download.html")]),
 ("Participate", [("Choose your wallet", "choose-your-wallet.html"), ("Mine ArtCoin", "mining.html"), ("Running a full node", "full-node.html"), ("Become a validator", "validators.html"), ("Governance", "governance.html"), ("Development", "development.html")]),
 ("Other", [("FAQ", "faq.html"), ("You need to know", "you-need-to-know.html"), ("Avoid scams", "you-need-to-know.html#scams"), ("GitHub", GITHUB), ("Network status", EXPLORER), ("Legal and risks", "/legal")]),
]

def nav_html(cur):
    out = []
    for name, sub in NAV:
        if isinstance(sub, str):
            out.append(f'<li><a href="{sub}" class="top{" on" if cur == sub else ""}">{name}</a></li>')
        else:
            on = any(h == cur for _, h in sub)
            items = "".join(f'<a href="{h}">{t}</a>' for t, h in sub)
            out.append(f'<li class="dd"><button class="top{" on" if on else ""}">{name} <span class="car">▾</span></button><div class="menu">{items}</div></li>')
    return "".join(out)

def page(fname, title, body, desc=""):
    foot = "".join(f'<div><h4>{h}</h4>' + "".join(f'<a href="{u}">{t}</a>' for t, u in links) + '</div>' for h, links in FOOT)
    doc = f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<meta name="description" content="{html.escape(desc or "ArtCoin is an innovative payment network and a new kind of money, where every block is a work of art.")}">
<meta name="theme-color" content="#FFB400">
<link rel="icon" href="/favicon.ico"><link rel="icon" type="image/svg+xml" href="/logo.svg">
<meta property="og:title" content="{html.escape(title)}"><meta property="og:image" content="https://artcoin.network/og.png"><meta name="twitter:card" content="summary_large_image">
<link rel="stylesheet" href="/style.css">
</head>
<body>
<header class="hdr"><div class="wrap hrow">
  <a class="logo" href="/">{LOGO}<span>ArtCoin</span></a>
  <button class="burger" aria-label="Menu">☰</button>
  <nav><ul>{nav_html(fname)}</ul></nav>
</div></header>
<main>
{body}
</main>
<footer class="ftr"><div class="wrap">
  <div class="fcols">{foot}</div>
  <p class="flegal">ArtCoin is under active development. Not investment advice. Check your local laws before mining or using ArtCoin. <a href="/legal">Legal and risks</a></p>
  <div class="fbot"><a class="logo small" href="/">{LOGO}<span>ArtCoin</span></a><span>© ArtCoin Project · Released under the MIT license · Testnet coins have no value</span></div>
</div></footer>
<script src="/site.js"></script>
</body>
</html>'''
    open(os.path.join(OUT, fname), "w", encoding="utf-8").write(doc)

def head(title, sub=""):
    return f'<section class="phead"><div class="wrap"><h1>{title}</h1>{f"<p>{sub}</p>" if sub else ""}</div></section>'

def cards(items, cols=3):
    return f'<div class="cards c{cols}">' + "".join(
        f'<div class="card">{icon(ic)}<h3>{t}</h3><p>{p}</p>{f"<a class=more href={l}>Learn more</a>" if l else ""}</div>' for ic, t, p, l in items) + '</div>'

RISK_KEYS = ("Legal and regulatory risk.", "Self-custody.", "Testnet.")
def riskbox():
    d = dict(LEGAL_ITEMS)
    return ('<div class="riskbox"><h3>Before you download</h3><ul>' +
            "".join(f'<li><b>{k}</b> {d[k]}</li>' for k in RISK_KEYS) +
            '</ul><p>Read the full <a href="/legal">legal notice and risk factors</a>.</p></div>')

def prose(*blocks): return '<section class="prose"><div class="wrap narrow">' + "".join(blocks) + '</div></section>'

os.makedirs(OUT, exist_ok=True)
for f in ["artcoin.pdf", "favicon.ico", "logo.svg", "og.png"]:
    shutil.copy(os.path.join("assets", f), OUT)
shutil.copy("style.css", OUT); shutil.copy("site.js", OUT); shutil.copy("vercel.json", OUT)

# ---------------- home ----------------
page("index.html", "ArtCoin - Work becomes art, art becomes value", f'''
<section class="hero"><div class="wrap">
  <h1>ArtCoin is an innovative payment network and a new kind of money, where every block is a work of art.</h1>
  <div class="btns"><a class="btn" href="getting-started.html">Get started with ArtCoin</a><a class="btn" href="choose-your-wallet.html">Choose your wallet</a><a class="btn" href="mining.html">Mine ArtCoin</a></div>
</div></section>
<section class="what"><div class="wrap">
  <h2>What is ArtCoin?</h2>
  <div class="gallery">{"".join(f'<figure>{pixel_svg(s, h, .10 if c == "Common" else .75)}<figcaption>{c}</figcaption></figure>' for s, h, c in [("b101",205,"Common"),("b102",150,"Uncommon"),("b103",210,"Rare"),("b104",265,"Epic"),("b105",38,"Legendary"),("b106",285,"Mythic")])}</div>
  <p class="cap">Every block mined on the ArtCoin network paints one of these: a unique 16×16 artwork, owned by the miner who found it.</p>
  <h3 class="center">Get a quick overview for</h3>
  {cards([("user","Individuals","Send and receive ART, collect ArtNFTs, and stake with validators.","individuals.html"),
          ("pick","Miners","Turn computing power into ART and art, with one command on any computer.","miners.html"),
          ("code","Developers","An open protocol with a REST API, Python and Rust nodes, and native assets.","developers.html")])}
</div></section>
<section class="gs"><div class="wrap">
  <h2>Get started with ArtCoin</h2>
  <p class="lead">ArtCoin uses peer-to-peer technology to operate with no central authority or banks; managing transactions and the issuing of ART is carried out collectively by the network. ArtCoin is open source; its design is public, nobody owns or controls ArtCoin and everyone can <a href="governance.html">take part</a>. Through many of its unique properties, ArtCoin allows exciting uses that could not be covered by any previous payment system.</p>
  {cards([("bolt","Fast peer-to-peer transactions","Payments go directly from person to person, confirmed in the next block and final after a ChainLock.",None),
          ("art","Every block is a work of art","Proof of Art-Work scores each block's picture. Rarity is decided by the artwork itself, not by anyone.",None),
          ("globe","Worldwide and ownerless","No company, no pre-mine and no team allocation. 21 million ART, the same rules for everyone.",None)])}
  <div class="center"><a class="btn" href="getting-started.html">Get started with ArtCoin</a></div>
</div></section>''')

# ---------------- audience pages ----------------
page("individuals.html", "ArtCoin for individuals", head("ArtCoin for individuals", "ArtCoin is the simplest way to own money and art that nobody can take from you.") + prose(
 '<h2>Your money, your keys</h2><p>Your ArtCoin wallet creates its keys on your own device. Nobody else can move your ART, freeze it, or reverse a payment you received. You only need to keep your 12-word recovery phrase safe.</p>',
 '<h2>Collect art, not just coins</h2><p>Every block creates one ArtNFT. You can receive them, send them, and later trade them on the native marketplace. Rare ones (Epic, Legendary, Mythic) are worth more to validators, who lock them to raise their weight.</p>',
 '<h2>Earn by staking</h2><p>Hold ART? Stake it with a validator. Validators share half of every block reward, and pass part of it on to the people who stake with them. You can unstake at any time; it is returned after a short unbonding period.</p>',
 '<h2>Low fees, no middlemen</h2><p>Fees are a few thousand artoshi (a tiny fraction of one ART) and go to the miner who includes your payment. There is no bank or card network in between.</p>',
 '<div class="center"><a class="btn" href="choose-your-wallet.html">Choose your wallet</a></div>'))
page("miners.html", "ArtCoin for miners", head("ArtCoin for miners", "Every block you find pays 50 ART and paints an artwork that is yours.") + prose(
 '<h2>Fair from block zero</h2><p>There is no pre-mine. Everyone starts at the same moment with the same rules. Difficulty follows the ASERT rule, so one block arrives roughly every ten minutes whatever the total hash power.</p>',
 '<h2>Any computer can start</h2><p>The miner is a small Python program. It connects to any public node, asks for a block template, searches for a valid hash, and sends the block back. Your share of blocks follows your share of the network\'s hash power.</p>',
 '<h2>The reward</h2><ul><li><b>50 ART</b> per block, halving every 210,000 blocks, up to 21 million ART in total.</li><li><b>One ArtNFT</b> per block, with a rarity from Common to Mythic.</li><li>The transaction fees of the block.</li><li>Newly mined ART can be spent after 100 blocks.</li></ul>',
 '<div class="center"><a class="btn" href="mining.html">Start mining</a></div>'))
page("developers.html", "ArtCoin for developers", head("ArtCoin for developers", "An open protocol you can read, run and build on.") + prose(
 '<h2>Two independent implementations</h2><p>The reference node is written in Python; a Rust implementation of the consensus rules is checked against it with shared test vectors. Every consensus rule uses integer math so that all nodes agree to the last artoshi.</p>',
 '<h2>A simple REST API</h2><p>Every node serves JSON over HTTP: <code>/stats</code>, <code>/chain</code>, <code>/block/&lt;height&gt;</code>, <code>/address/&lt;address&gt;</code>, <code>/fee</code>, <code>/tx/receive</code> and more. Transactions are signed on the client with secp256k1, so wallets never send keys to a node.</p>',
 '<h2>Native assets</h2><p>From block 105,000 the protocol itself supports tokens, NFT collections, fixed-price listings, auctions, an order book and liquidity pools, with no smart-contract layer to audit.</p>',
 f'<div class="center"><a class="btn" href="{DOCS}">Read the documentation</a> <a class="btn ghost" href="{GITHUB}">Source on GitHub</a></div>'))

# ---------------- getting started ----------------
steps = [("book","Inform yourself","ArtCoin is different from what you know and use every day. Before you start, read <a href='you-need-to-know.html'>what you need to know</a> to use it safely."),
         ("wallet","Choose your wallet","A wallet keeps your keys and lets you send and receive ART. Install the browser extension or use the web wallet. <a href='choose-your-wallet.html'>Choose your wallet</a>."),
         ("pick","Get ART","Mine it yourself, or ask someone to send you some. On the testnet, ART is free and has no value. <a href='mining.html'>Mine ArtCoin</a>."),
         ("bolt","Spend or stake","Send ART to anyone in the world, collect ArtNFTs, or stake with a validator to earn rewards."),
         ("lock","Secure your wallet","Write down your recovery phrase, choose a strong password, and keep backups offline. Nobody can restore a lost phrase for you.")]
page("getting-started.html", "Getting started - ArtCoin", head("Getting started with ArtCoin", "Using ArtCoin to pay and get paid is easy and accessible to everyone.") +
 '<section class="steps"><div class="wrap narrow">' + "".join(f'<div class="step"><div class="num">{i+1}</div><div>{icon(ic,36)}<h2>{t}</h2><p>{p}</p></div></div>' for i, (ic, t, p) in enumerate(steps)) + '</div></section>')

# ---------------- how it works ----------------
page("how-it-works.html", "How does ArtCoin work? - ArtCoin", head("How does ArtCoin work?", "This is a question that often causes confusion. Here is a quick explanation.") + prose(
 '<h2>The basics for a new user</h2><p>As a new user, you can get started with ArtCoin without understanding the technical details. Once you have installed a wallet, it shows an address. You can share it with others so they can pay you, or receive ArtNFTs. Each address can be used as often as you like, and nobody needs your permission to create one.</p>',
 '<h2>Balances: the block chain</h2><p>The block chain is a shared public ledger on which the entire network relies. All confirmed transactions are included in it, so wallets can calculate their spendable balance and new transactions can be checked. Its integrity and order are enforced with cryptography and with proof of work.</p>',
 '<h2>Transactions: private keys</h2><p>A transaction is a transfer of value between addresses that is included in the block chain. Wallets keep a secret piece of data, the private key, used to sign transactions. The signature proves that the transaction came from the owner of the address and prevents anyone from changing it once issued.</p>',
 '<h2>Processing: mining</h2><p>Mining is a distributed consensus system that confirms waiting transactions by including them in the block chain. Miners search for a block hash below a target with SHA-256. The ASERT rule adjusts the target so that blocks keep a ten-minute pace.</p>',
 '<h2>Proof of Art-Work</h2><p>The winning block hash is expanded into a 16×16 grid with 16 shades. The protocol scores the picture for <b>symmetry</b>, <b>entropy</b>, <b>balance</b> and <b>harmony</b>, using integer math only. The score sets the rarity of the block\'s ArtNFT:</p>'
 '<table class="tbl"><tr><th>Rarity</th><th>Share of blocks</th><th>Validator boost</th></tr><tr><td>Mythic</td><td>0.1%</td><td>+50%</td></tr><tr><td>Legendary</td><td>0.9%</td><td>+40%</td></tr><tr><td>Epic</td><td>5%</td><td>+35%</td></tr><tr><td>Rare</td><td>14%</td><td>+25%</td></tr><tr><td>Uncommon</td><td>30%</td><td>+15%</td></tr><tr><td>Common</td><td>50%</td><td>+5%</td></tr></table>',
 '<h2>Finality: validators and ChainLocks</h2><p>Validators stake ART, burn 10 ArtNFTs and lock 10 more to join. They sign every block they see. When validators holding two thirds of the lock weight have signed a block, it is sealed by a ChainLock and can no longer be replaced. Independently of ChainLocks, no node ever accepts a fork that goes back more than 144 blocks. Validators who sign two different blocks at the same height lose part of their stake and their locked NFTs.</p>',
 '<h2>Changes: governance</h2><p>Some features, such as the shield pool and private staking, are switched on by governance. A proposal needs a 100 ART deposit; holders of staked ART vote yes, no or veto; a quorum and a two-thirds majority are required; then miners must signal for it in 75% of blocks in a window before it takes effect. Withdrawals are never stopped by any vote.</p>',
 '<h2>Supply</h2><p>The block reward starts at 50 ART and halves every 210,000 blocks, for a maximum of 21 million ART. One ART is 100,000,000 artoshi (α).</p>',
 '<div class="center"><a class="btn" href="/artcoin.pdf">Read the white paper</a></div>'))

# ---------------- you need to know ----------------
warns = [("Use ArtCoin with care","ArtCoin is experimental software. Only use amounts you can afford to lose while it matures."),
         ("Payments are irreversible","A transaction cannot be reversed. It can only be refunded by the person receiving the funds. Check every address before you send."),
         ("Your recovery phrase is your money","Anyone with your 12 words can take your ART. If you lose them and your device, the coins are gone. Write them on paper; never type them into a website or send them to anyone."),
         ("ArtCoin is not anonymous","Every transaction is public and permanently stored. Addresses are not linked to names, but activity can be traced."),
         ("Testnet coins have no value","The public testnet exists for testing. Its ART can be reset at any time and must never be sold or bought."),
         ("ArtCoin is still experimental","The software is new and under active development. New features are added and bugs are fixed over time.")]
page("you-need-to-know.html", "Some things you need to know - ArtCoin", head("Some things you need to know", "If you intend to use ArtCoin, there are some things you should know first.") +
 '<section class="steps"><div class="wrap narrow">' + "".join(f'<div class="step warn">{icon("warn",30)}<div><h2>{t}</h2><p>{p}</p></div></div>' for t, p in warns) +
 '<div class="step warn" id="scams">' + icon("shield",30) + '<div><h2>Avoid scams</h2><p>ArtCoin has no company, no support desk and no official token sale. Nobody from the project will contact you first, ask for your recovery phrase, or promise returns. Download software only from the links on this site and verify the checksums.</p></div></div></div></section>')

# ---------------- wallets ----------------
wal = [("wallet","Browser extension","For Chrome, Brave and Edge. Create or import a wallet, send and receive ART and ArtNFTs. Keys never leave your browser.",DL["extension"],"Download"),
       ("globe","Web wallet","Nothing to install. The full wallet with staking, assets and privacy features, running in your browser.",WALLET_WEB,"Open web wallet"),
       ("code","Command line","The wallet in the node package, for servers and scripts. Create wallets, send ART and NFTs, rotate keys.",DL["node"],"Download the node")]
page("choose-your-wallet.html", "Choose your wallet - ArtCoin", head("Choose your ArtCoin wallet", "Your wallet is your interface to the ArtCoin network, like your online bank account.") +
 '<section><div class="wrap"><div class="cards c3">' + "".join(f'<div class="card">{icon(ic)}<h3>{t}</h3><p>{p}</p><a class="btn sm" href="{l}">{b}</a></div>' for ic, t, p, l, b in wal) + '</div>'
 '<p class="note">Every ArtCoin wallet uses the same recovery phrase format, so you can move between them at any time.</p></div></section>')

# ---------------- mining ----------------
page("mining.html", "Mine ArtCoin - ArtCoin", head("Mine ArtCoin", "Find blocks, earn ART, collect the art your blocks paint.") + prose(
 '<h2>1. Install</h2><p>You need Python 3.10 or newer. Download the miner package, unzip it and install its three dependencies:</p>'
 f'<pre>unzip artcoin-miner-{VER}.zip &amp;&amp; cd artcoin-miner-{VER}\npython3 -m venv .venv &amp;&amp; source .venv/bin/activate\npip install -r requirements.txt</pre>',
 f'<h2>2. Create a wallet and start</h2><pre>python miner.py --new --wallet my_wallet.json --node http://{SEED}\npython miner.py --wallet my_wallet.json --node http://{SEED} --workers 4</pre>'
 '<p>The first command prints your address and a 12-word recovery phrase: write it down. <code>--workers</code> is the number of CPU cores to use.</p>',
 '<h2>3. Watch your blocks</h2><p>Each block you find appears in the miner output and on the <a href="'+EXPLORER+'">explorer</a> under your address, together with its ArtNFT.</p>',
 '<h2>Run your own node</h2><p>Mining against your own <a href="full-node.html">full node</a> means you check every block yourself and do not depend on anyone else\'s server.</p>',
 riskbox(), f'<div class="center"><a class="btn" href="{DL["miner"]}">Download the miner</a></div>'))

# ---------------- full node / validators / governance / development ----------------
page("full-node.html", "Running a full node - ArtCoin", head("Running a full node", "Support the network and verify every block yourself.") + prose(
 '<h2>What is a full node?</h2><p>A full node downloads every block and checks it against all consensus rules. It relays blocks and transactions to other nodes and serves the REST API used by wallets and explorers. Running one makes the network stronger and gives you full independence.</p>',
 '<h2>Minimum requirements</h2><ul><li>1 CPU core, 1 GB RAM (2 GB recommended), a few GB of disk.</li><li>Python 3.10+, Linux, macOS or Windows.</li><li>An always-on internet connection. Open TCP port 6001 for incoming peers (testnet).</li></ul>',
 f'<h2>Start</h2><pre>unzip artcoin-node-{VER}.zip &amp;&amp; cd artcoin-node-{VER}\npython3 -m venv .venv &amp;&amp; source .venv/bin/activate\npip install -r requirements.txt\npython cli.py node --testnet --peer {SEED}:5001</pre>'
 '<p>Add <code>--payout &lt;your address&gt;</code> to mine with the node, or <code>--no-mine</code> to only relay and verify.</p>',
 f'<div class="center"><a class="btn" href="{DL["node"]}">Download the node</a> <a class="btn ghost" href="{GITHUB}/blob/main/artcoin/README.md">Node documentation</a></div>'))
page("validators.html", "Become a validator - ArtCoin", head("Become a validator", "Sign blocks, seal ChainLocks, and share half of every block reward.") + prose(
 '<h2>Requirements</h2><ul><li>A running full node.</li><li>20 ArtNFTs: 10 are burned at registration and 10 are locked while you validate.</li><li>The stake for the current era (1,024 ART in era 0 on mainnet; 10 ART on the testnet) and a 10 ART registration burn.</li></ul>',
 '<h2>Register and attest</h2><p>The validator tools are part of the node package. In the node\'s folder:</p><pre>python -m artcoin.validator.standalone register --wallet wallet.json --node http://localhost:5001 --name mynode\npython -m artcoin.validator.standalone attest --wallet wallet.json --node http://localhost:5001</pre>'
 '<p>A new validator becomes active 100 blocks after registering. The attester keeps a guard file next to your wallet that prevents it from ever signing two blocks at the same height. Never delete it.</p>',
 '<h2>Rewards and weight</h2><p>Validators share half of each block reward. Your weight grows with your stake, your uptime (at least 80% of each 144-block epoch) and the rarity of your locked ArtNFTs. People who stake with you receive part of your rewards.</p>',
 '<h2>Penalties</h2><p>Signing two different blocks at the same height is provable. It costs 10% of your own stake and the locked ArtNFTs.</p>',
 f'<div class="center"><a class="btn" href="{DL["node"]}">Download the node</a> <a class="btn ghost" href="{GITHUB}/blob/main/artcoin/validator/README.md">Validator guide</a></div>'))
page("governance.html", "Governance - ArtCoin", head("Governance", "ArtCoin has no owner. Changes are decided by the people who run it.") + prose(
 '<h2>Who decides</h2><p>Holders vote with their staked ART, through their validator or on their own; a holder\'s own vote overrides their validator\'s. Miners then confirm a passed proposal by signalling for it in their blocks.</p>',
 '<h2>The process</h2><ol><li><b>Propose</b>: anyone with a 100 ART deposit. The deposit is returned unless the proposal misses quorum or is vetoed.</li><li><b>Vote</b>: about four weeks; yes, no or veto. Passing needs a 40% quorum and two thirds of the votes; one third of veto votes stops it.</li><li><b>Signal</b>: miners must signal in 75% of the blocks of a window.</li><li><b>Enact</b>: the change takes effect about a month after voting ends.</li></ol>',
 '<h2>What governance can and cannot do</h2><p>Governance can switch the shield pool and private staking on or pause new deposits, from block 210,000 at the earliest. It cannot create ART, take funds, or stop withdrawals. Native assets switch on at block 105,000 by a fixed rule that no vote can change.</p>'))
page("development.html", "Development - ArtCoin", head("Development", "ArtCoin is free software. Anyone can review, test and improve it.") + prose(
 f'<h2>Source code</h2><p>All code is on <a href="{GITHUB}">GitHub</a>: the Python node, the Rust consensus implementation, the miner, the validator tools, the wallets and the explorer. Over a thousand tests and shared golden vectors keep the implementations in agreement.</p>',
 '<h2>How to help</h2><ul><li>Run a testnet node and report what breaks.</li><li>Review consensus code and test vectors.</li><li>Translate this site, the wallet or the white paper.</li><li>Improve documentation and tutorials.</li></ul>',
 '<h2>Responsible disclosure</h2><p>If you find a security issue, do not open a public issue. Use GitHub\'s private vulnerability reporting on the repository.</p>'))

# ---------------- resources / vocabulary / download / faq ----------------
res = [("globe","Explorer","Browse blocks, transactions, addresses, ArtNFTs, validators and assets.",EXPLORER),
       ("book","Documentation","Node, miner and validator guides, specifications and the REST API.",DOCS),
       ("globe","Network map","Live nodes, miners and validators around the world, block by block.",NETWORK),
       ("code","Source code","Every component of ArtCoin, open source under the MIT license.",GITHUB),
       ("dl","Downloads","Wallet extension, node, miner and validator packages.","download.html"),
       ("art","White paper","The complete design of ArtCoin.","/artcoin.pdf"),
       ("people","Community","Questions, ideas and bug reports on GitHub.",GITHUB + "/issues")]
page("resources.html", "Resources - ArtCoin", head("Resources", "Useful links for users, miners and developers.") +
 '<section><div class="wrap"><div class="cards c3">' + "".join(f'<a class="card link" href="{l}">{icon(ic)}<h3>{t}</h3><p>{p}</p></a>' for ic, t, p, l in res) + '</div></div></section>')
vocab = [("Address","A string beginning with ART1 that people use to send you ART and ArtNFTs. It ends with a checksum that catches typing mistakes."),
 ("Artoshi (α)","The smallest unit of ART. 1 ART = 100,000,000 artoshi."),
 ("ArtNFT","The artwork created by each block. It records the block, the miner, its art score and its rarity."),
 ("Art score","The integer score of a block's picture, from symmetry, entropy, balance and harmony. It decides the rarity."),
 ("ASERT","The difficulty rule. It moves the target smoothly so that blocks keep a ten-minute pace."),
 ("Block","A batch of transactions with a proof of work, linked to the previous block. Each block also paints one ArtNFT."),
 ("ChainLock","A seal on a block signed by validators holding two thirds of the lock weight. A chain-locked block cannot be replaced."),
 ("Confirmation","A transaction is confirmed once it is in a block. Each further block adds one more confirmation."),
 ("Era","A period of the chain that sets the validator stake and gently shifts NFT rarity."),
 ("Full node","A program that checks every block against the rules and relays them to others."),
 ("Mining","Searching for a valid block hash. The miner who finds it earns the block reward and the block's ArtNFT."),
 ("Recovery phrase","12 or 24 words from which your wallet's private key is derived. Whoever has them controls the wallet."),
 ("Staking","Locking ART with a validator to share in validator rewards."),
 ("Testnet","A separate network for testing, whose coins have no value."),
 ("Validator","A node that stakes ART, locks ArtNFTs and signs blocks, earning half of each block reward.")]
page("vocabulary.html", "Vocabulary - ArtCoin", head("Vocabulary") + '<section class="prose"><div class="wrap narrow"><dl class="vocab">' + "".join(f'<dt>{t}</dt><dd>{d}</dd>' for t, d in vocab) + '</dl></div></section>')
dls = [("server","Full node",f"artcoin-node-{VER}.zip","Linux · macOS · Windows · Python 3.10+","Validates and stores the chain, mines, serves the explorer and the web wallet, and includes the validator tools.",DL["node"]),
       ("pick","Miner",f"artcoin-miner-{VER}.zip","Any computer · Python 3.10+","One file. Mines against any node, yours or a public one.",DL["miner"]),
       ("wallet","Wallet extension",f"artcoin-wallet-extension-{VER}.zip","Chrome · Brave · Edge","Create or import a wallet, send and receive ART and ArtNFTs.",DL["extension"])]
page("download.html", "Download - ArtCoin", head("Download ArtCoin", f"Latest version: {VER}. Built from the public repository.") +
 '<section><div class="wrap">' + riskbox() + '<div class="cards c3">' + "".join(f'<div class="card">{icon(ic)}<h3>{t}</h3><p class="mono small">{f}</p><p class="small">{o}</p><p>{d}</p><a class="btn sm" href="{u}">Download</a></div>' for ic, t, f, o, d, u in dls) + '</div>'
 f'<p class="note"><a href="{DL["paper"]}">White paper (PDF)</a> · <a href="{DL["sums"]}">SHA256SUMS</a> · <a href="{RELEASES}">All release files</a> · <a href="{GITHUB}">Source code</a></p>'
 '<div class="prose"><div class="wrap narrow">'
 '<h2>Install the wallet extension</h2><ol><li>Download and unzip <code>' + f"artcoin-wallet-extension-{VER}.zip" + '</code>.</li><li>Open <code>chrome://extensions</code> and switch on <b>Developer mode</b>.</li><li>Click <b>Load unpacked</b> and choose the unzipped folder.</li><li>Pin ArtCoin Wallet from the puzzle-piece menu.</li></ol>'
 '<h2>Verify your download</h2><p>Download <code>SHA256SUMS</code> into the same folder as the files, then check that they match:</p><pre>sha256sum -c SHA256SUMS --ignore-missing</pre><p>On macOS use <code>shasum -a 256 -c SHA256SUMS</code>. If a file does not match, do not use it.</p>'
 f'<h2>Build from source</h2><p>Clone the <a href="{GITHUB}">repository</a> and follow <code>TESTING.md</code>. The packages are built with <code>python3 tools/build_packages.py</code>; every release is produced from a tagged commit.</p>'
 f'<h2>Older versions</h2><p>All releases are listed on <a href="{GITHUB}/releases">GitHub</a>, with their changes in <code>CHANGELOG.md</code>.</p></div></div></div></section>')

faq = [("General", [("What is ArtCoin?","ArtCoin is a digital currency and payment network in which every block also creates a unique artwork. It is run by its users, with no company or central server."),
                    ("Who created ArtCoin?","ArtCoin is an open-source project. It has no owner: nobody can change its rules alone, and protocol changes go through on-chain governance."),
                    ("Who controls the ArtCoin network?","Nobody. Just as nobody owns the technology behind email, the network is maintained by the people who run nodes, mine and validate.")]),
       ("Economy", [("How are ART created?","Only by mining. Each block creates 50 ART, halving every 210,000 blocks, up to 21 million ART. There was no pre-mine."),
                    ("What determines an ArtNFT's rarity?","Its own picture. The block hash becomes a 16×16 image, and the protocol's art score sets one of six rarities. Nobody can choose it."),
                    ("Can I earn ART without mining?","Yes: by staking with a validator, by running a validator yourself, or by being paid in ART.")]),
       ("Transactions", [("How long does a payment take?","It is usually confirmed in the next block, about ten minutes on mainnet, and becomes final once a ChainLock seals it."),
                         ("How much are fees?","A few thousand artoshi for a normal transfer, paid to the miner. Wallets suggest a fee for the speed you choose."),
                         ("What if I send to a wrong address?","Addresses contain a checksum, so typos are caught. A payment to a valid but wrong address cannot be reversed.")]),
       ("Security", [("Is ArtCoin secure?","Its consensus rules are tested with over a thousand tests and two implementations. Your own security depends on keeping your recovery phrase safe."),
                     ("What happens if I lose my wallet?","If you have your recovery phrase, you can restore it in any ArtCoin wallet. Without it, the funds are lost.")])]
page("faq.html", "FAQ - ArtCoin", head("Frequently Asked Questions") + '<section class="prose"><div class="wrap narrow">' + "".join(
 f'<h2>{sec}</h2>' + "".join(f'<details><summary>{q}</summary><p>{a}</p></details>' for q, a in qs) for sec, qs in faq) + '</div></section>')

# 404
page("legal.html", "Legal notice and risk factors - ArtCoin", head("Legal notice and risk factors", "Please read this before you download, mine or use ArtCoin.") + prose(
 '<p>The ArtCoin website, white paper and software are provided for information only. They are not investment, financial, legal or tax advice, and nothing on this site is an offer to sell, or a solicitation to buy, ART or any other asset.</p>',
 '<ol class="legal">' + "".join(f'<li><b>{t}</b> {d}</li>' for t, d in LEGAL_ITEMS if t not in ("Network risk.", "Concentration risk.", "Privacy risk.")) + '</ol>',
 '<h2>Protocol risks</h2><p>Risks specific to the protocol, such as network, concentration and privacy risks, are described in section 22 of the <a href="/artcoin.pdf">white paper</a>.</p>',
 '<h2>License</h2><p>The software is released under the MIT license. It is provided as is, without warranty of any kind, express or implied. In no event shall the authors or copyright holders be liable for any claim, damages or other liability arising from the software or its use.</p>',
 '<p>By downloading, running or using the software you accept these risks.</p>'), "Legal notice and risk factors for ArtCoin.")

page("404.html", "Page not found - ArtCoin", head("Page not found", "The page you are looking for does not exist.") + '<section><div class="wrap center"><a class="btn" href="/">Go to the home page</a></div></section>')
print(sorted(os.listdir(OUT)))
