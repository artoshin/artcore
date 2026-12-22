"""Launcher icons from the logo.  icons.py logo.png RESDIR"""
import sys

from PIL import Image

logo = Image.open(sys.argv[1]).convert("RGBA")
res = sys.argv[2]
logo.resize((192, 192), Image.LANCZOS).save(f"{res}/mipmap-xxxhdpi/ic_launcher.png")
fg = Image.new("RGBA", (432, 432), (0, 0, 0, 0))              # 108 dp; launchers keep at least the middle 66 dp
k = logo.resize((276, 276), Image.LANCZOS)
fg.paste(k, (78, 78), k)
fg.save(f"{res}/drawable-xxxhdpi/icon_fg.png")
