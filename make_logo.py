"""assets/logo.png ni qayta yaratish: python make_logo.py"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

S = 1024
img = Image.new("RGB", (S, S))
px = img.load()
for y in range(S):
    for x in range(S):
        t = (x + y) / (2 * S)
        px[x, y] = (int(20 + 50 * t), int(24 + 30 * t), int(60 + 120 * t))
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle((0, 0, S, S), 200, fill=255)
out = Image.new("RGBA", (S, S))
out.paste(img, (0, 0), mask)
d = ImageDraw.Draw(out)

def font(sz):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf"):
        try:
            return ImageFont.truetype(p, sz)
        except OSError:
            pass
    return ImageFont.load_default()

# film ramka
d.rounded_rectangle((170, 230, 854, 620), 50, outline=(255, 255, 255, 235), width=22)
for i in range(6):
    x = 215 + i * 105
    d.rounded_rectangle((x, 255, x + 48, 290), 8, fill=(255, 255, 255, 200))
    d.rounded_rectangle((x, 560, x + 48, 595), 8, fill=(255, 255, 255, 200))
# play
d.polygon([(440, 340), (440, 510), (590, 425)], fill=(255, 196, 61, 255))
# subtitr chiziqlari
d.rounded_rectangle((300, 660, 724, 692), 16, fill=(255, 255, 255, 230))
d.rounded_rectangle((380, 712, 644, 744), 16, fill=(255, 255, 255, 160))
# SRT yozuvi
f = font(150)
w = d.textlength("SRT", font=f)
d.text(((S - w) / 2, 790), "SRT", font=f, fill=(255, 196, 61, 255))
Path("assets").mkdir(exist_ok=True)
out.save("assets/logo.png")
print("logo tayyor")
