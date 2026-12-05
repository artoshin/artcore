"""Official brand: colours, symbols, logo files and the explorer route that serves them."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin import Blockchain
from artcoin import branding
from artcoin.core.units import fmt_art, fmt_artoshi
from artcoin.explorer.server import create_explorer


def test_palette_and_symbols():
    assert (branding.GOLD, branding.BLACK, branding.WHITE) == ("#F5A900", "#000000", "#FFFFFF")
    assert branding.ART_SYMBOL == "₳" and branding.ARTOSHI_SYMBOL == "α"
    assert fmt_art(150_000_000) == "₳ 1.50000000 ART" and fmt_artoshi(150_000_000) == "150,000,000 α"


def test_logo_files_exist_and_banner_names_the_role(capsys):
    for n in ("logo.svg", "logo.png", "logo-128.png", "logo-256.png", "favicon.png", "favicon.ico"):
        assert os.path.getsize(branding.logo_path(n)) > 500
    assert 'fill="#FFB400"' in open(branding.logo_path("logo.svg")).read()
    for role in ("Node", "Miner", "Attest"):
        branding.print_banner(role)
        assert f"ArtCoin {role}" in capsys.readouterr().out


def test_explorer_serves_only_the_whitelisted_brand_files():
    c = create_explorer([Blockchain(testnet=True)]).test_client()
    r = c.get("/brand/logo.svg")
    assert r.status_code == 200 and r.mimetype == "image/svg+xml"
    assert c.get("/brand/favicon.ico").status_code == 200
    assert c.get("/brand/../branding.py").status_code == 404 and c.get("/brand/secret.txt").status_code == 404
    assert b'aria-label="ArtCoin"' in c.get("/").data     # the logo is inlined in the page
