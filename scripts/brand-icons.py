"""アプリのマーク（frontend/src/components/Logo.tsx と同じ形）から、public の icon-*.png を作る。

    python scripts/brand-icons.py        Pillow が要る
"""
from pathlib import Path

from PIL import Image, ImageDraw

SHAPES = [("#1772ff", [(320, 127), (528, 127), (528, 326), (487, 368), (487, 169), (277, 169)]),
          ("#55b2ff", [(273, 192), (467, 192), (467, 360), (430, 398), (430, 232), (233, 232)]),
          ("#0d58d8", [(233, 232), (267, 232), (267, 386), (430, 386), (430, 398), (408, 420), (233, 420)]),
          ("#6eeace", [(318, 248), (416, 248), (416, 340), (380, 377), (380, 287), (279, 287)])]
GROUND, BOX, CENTER = "#0a1530", 444, (380.5, 273.5)
OUT = Path(__file__).resolve().parents[1] / "frontend" / "public"


def draw(size: int, *, full: bool) -> Image.Image:
    """full = 端まで地の色で塗る（端末が角を切り抜く。マークは安全な範囲へ縮める）。"""
    big = size * 4
    scale = big / BOX * (0.86 if full else 1)
    image = Image.new("RGBA", (big, big), GROUND if full else (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    if not full:
        pen.rounded_rectangle((0, 0, big - 1, big - 1), radius=big * 98 / BOX, fill=GROUND)
    for color, points in SHAPES:
        pen.polygon([((x - CENTER[0]) * scale + big / 2, (y - CENTER[1]) * scale + big / 2) for x, y in points], fill=color)
    return image.resize((size, size), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    for name, size, full in (("icon-192", 192, False), ("icon-512", 512, False), ("icon-maskable-512", 512, True)):
        draw(size, full=full).save(OUT / f"{name}.png", optimize=True)
