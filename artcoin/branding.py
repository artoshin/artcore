"""Official ArtCoin brand: colours, the two currency symbols and the terminal logo (used by the node, miner and attest/validator tools).

Colours : Gold #F5A900, Black #000000, White #FFFFFF.
Symbols : ₳ (ART, the coin)  and  α (artoshi, the loose unit; 1 ₳ = 100,000,000 α).
The logo files live in artcoin/assets/ (logo.svg, logo.png, logo-128.png, logo-256.png, favicon.ico, favicon.png).
Nothing here is consensus: it only affects what is printed / shown.
"""
import os
import sys

GOLD  = "#F5A900"
BLACK = "#000000"
WHITE = "#FFFFFF"
GOLD_RGB = (0xF5, 0xA9, 0x00)

ART_SYMBOL     = "\u20b3"     # ₳
ARTOSHI_SYMBOL = "\u03b1"     # α
TICKER         = "ART"
SMALL_UNIT     = "artoshi"

ASSETS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")

LOGO_ART = r"""                ▄▄▄▄▄▄▄▄▄▄▄▄
           ▄▄████▀▀▀▀▀▀▀▀▀▀████▄▄
        ▄▄██▀▀  ▄▄▄▄████▄▄▄▄  ▀▀██▄▄
      ▄██▀  ▄▄████████████████▄▄ ▀▀██▄
    ▄██▀  ▄█████████▀▀▀▀█████████▄  ▀██
   ▄██  ▄██████████      ██████████▄ ▀██▄
  ▄██  ███████████        ███████████  ██▄
 ▄██  ███████████    ▄▄    ███████████  ██▄
 ██  ███████████    ▄██▄    ███████████  ██
▄██ ▄█████▀▀▀▀▀     ▀▀▀▀     ▀▀▀▀▀█████▄ ██▄
███ ██████                        ██████ ███
███ ████▀▀▀▀▀     ▀▀▀▀▀▀▀▀▀    ▀▀▀▀▀████ ███
▀██ ▀███                            ███▀ ███
 ██  █████▀    ▄█████████████    ▀█████  ██
 ▀██ ▀███▀    ▄███████████████    ▀███▀ ██▀
  ▀██ ▀██▄▄▄▄▄█████████████████▄▄▄▄██▀ ███
   ▀██  ▀██████████████████████████▀  ██▀
    ▀██▄  ▀██████████████████████▀  ▄██▀
      ▀██▄▄ ▀▀████████████████▀▀ ▄▄██▀
        ▀███▄▄  ▀▀▀▀▀██▀▀▀▀▀  ▄▄██▀▀
           ▀▀████▄▄▄▄▄▄▄▄▄▄████▀▀
                ▀▀▀▀▀██▀▀▀▀▀"""


def _color_ok() -> bool:
    return sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def gold(text: str) -> str:
    """`text` in the brand gold (24-bit ANSI) when stdout is a colour terminal, else unchanged."""
    if not _color_ok():
        return text
    r, g, b = GOLD_RGB
    return f"\033[38;2;{r};{g};{b}m{text}\033[0m"


def logo(compact: bool = False) -> str:
    """The coin as terminal art (gold), or the one-line mark `₳ ArtCoin` when `compact`."""
    if compact:
        return gold(f"{ART_SYMBOL} ArtCoin")
    return "\n".join("    " + gold(line) for line in LOGO_ART.split("\n"))


def print_banner(role: str = "", testnet: bool = False, tagline: str = "Work becomes art, art becomes value") -> None:
    """Print the official logo with the role of this program: "Node", "Miner" or "Attest"."""
    net = "  [TESTNET]" if testnet else ""
    from artcoin.version import VERSION
    title = f"ArtCoin {role}".strip() + f" {VERSION}"
    print()
    print(logo())
    print()
    print("    " + gold(f"{ART_SYMBOL}  {title}{net}"))
    print(f"    {tagline}")
    print(f"    {ART_SYMBOL} = ART  \u00b7  {ARTOSHI_SYMBOL} = artoshi (1 {ART_SYMBOL} = 100,000,000 {ARTOSHI_SYMBOL})")
    print()


def logo_path(name: str = "logo.svg") -> str:
    return os.path.join(ASSETS_DIR, name)
