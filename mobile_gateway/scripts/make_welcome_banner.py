"""Rebuild app/assets/zera-welcome.png (the WhatsApp welcome banner) from the Scheme's own artwork.

    python scripts/make_welcome_banner.py LOGO.webp BACKGROUND.webp

Both files come from https://zeracovenantscheme.org/ (zera-logo.webp, art/canopy.webp). Needs Pillow.
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

logo_path, bg_path = sys.argv[1:3]
W, H = 1200, 630
bg = Image.open(bg_path).convert("RGB")
bg = bg.resize((W, round(bg.height * W / bg.width)), Image.LANCZOS)
top = 40
bg = bg.crop((0, top, W, top + H))
card_w, card_h = 760, 500
cx, cy = (W - card_w) // 2, (H - card_h) // 2
shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
ImageDraw.Draw(shadow).rounded_rectangle((cx, cy + 10, cx + card_w, cy + card_h + 10), 36, fill=(0, 0, 0, 90))
canvas = Image.alpha_composite(bg.convert("RGBA"), shadow)
d = ImageDraw.Draw(canvas)
d.rounded_rectangle((cx, cy, cx + card_w, cy + card_h), 36, fill=(255, 255, 255, 255))
logo = Image.open(logo_path).convert("RGBA")
lh = 330
lw = round(logo.width * lh / logo.height)
canvas.alpha_composite(logo.resize((lw, lh), Image.LANCZOS), ((W - lw) // 2, cy + 28))
font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Georgia Bold.ttf", 46)
text = "Save. Invest. Build."
tw = d.textlength(text, font=font)
d.text(((W - tw) / 2, cy + 380), text, font=font, fill=(0, 123, 73, 255))
out = Path(__file__).resolve().parent.parent / "app" / "assets" / "zera-welcome.png"
canvas.convert("RGB").save(out, optimize=True)
print("wrote", out, canvas.size)
