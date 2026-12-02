"""Generates assets/icon.png and assets/icon.ico (run once; the results are committed)."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parent.parent / "assets"
OUT.mkdir(exist_ok=True)
S = 1024


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def build() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # rounded dark tile with a soft vertical gradient
    tile = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    grad = Image.new("RGB", (S, S))
    gd = ImageDraw.Draw(grad)
    for y in range(S):
        gd.line([(0, y), (S, y)], fill=lerp((22, 28, 52), (8, 10, 22), y / S))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((24, 24, S - 24, S - 24), radius=210, fill=255)
    tile.paste(grad, (0, 0), mask)
    img.alpha_composite(tile)
    # gauge ring, 270 degrees, cyan -> violet
    box = (170, 170, S - 170, S - 170)
    track = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(track).arc(box, 135, 405, fill=(255, 255, 255, 40), width=92)
    img.alpha_composite(track)
    steps = 90
    for i in range(steps):
        a0 = 135 + 270 * 0.78 * i / steps
        a1 = 135 + 270 * 0.78 * (i + 1) / steps + 1.2
        col = lerp((0, 229, 255), (124, 77, 255), i / steps) + (255,)
        seg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(seg).arc(box, a0, a1, fill=col, width=92)
        img.alpha_composite(seg)
    # centre "screen" bars
    d = ImageDraw.Draw(img)
    for i, w in enumerate((250, 190, 120)):
        y = 400 + i * 78
        d.rounded_rectangle((S / 2 - w / 2, y, S / 2 + w / 2, y + 46), radius=23,
                            fill=(255, 255, 255, 235 - i * 45))
    glow = img.filter(ImageFilter.GaussianBlur(10))
    return Image.alpha_composite(glow, img)


if __name__ == "__main__":
    icon = build()
    icon.resize((256, 256), Image.Resampling.LANCZOS).save(OUT / "icon.png")
    icon.save(OUT / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote", OUT)
