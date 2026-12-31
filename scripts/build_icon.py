"""Build the OceanDive icon assets from the generated master artwork.

The generator's PNG is opaque black outside the rounded tile and carries a watermark in that black
corner, so a rounded-rect alpha mask is applied before the multi-size Windows .ico is written.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
TILE_BOX = (4, 4, 1019, 1018)
CORNER_RADIUS = 220
EDGE_INSET = 2
ICO_SIZES = (256, 128, 64, 48, 32, 16)
SUPERSAMPLE = 4


def _rounded_alpha(size: tuple[int, int]) -> Image.Image:
    width, height = size
    left, top, right, bottom = TILE_BOX
    box = [
        (left + EDGE_INSET) * SUPERSAMPLE,
        (top + EDGE_INSET) * SUPERSAMPLE,
        (right - EDGE_INSET) * SUPERSAMPLE,
        (bottom - EDGE_INSET) * SUPERSAMPLE,
    ]
    big = Image.new("L", (width * SUPERSAMPLE, height * SUPERSAMPLE), 0)
    ImageDraw.Draw(big).rounded_rectangle(box, radius=(CORNER_RADIUS - EDGE_INSET) * SUPERSAMPLE, fill=255)
    return big.resize(size, Image.LANCZOS)


def main(source: str) -> int:
    src = Path(source)
    im = Image.open(src).convert("RGBA")
    im.putalpha(_rounded_alpha(im.size))

    assets = ROOT / "assets"
    assets.mkdir(exist_ok=True)
    png_path = assets / "oceandive_icon.png"
    ico_path = assets / "oceandive.ico"

    im.resize((512, 512), Image.LANCZOS).save(png_path)
    im.save(ico_path, format="ICO", sizes=[(s, s) for s in ICO_SIZES])

    with Image.open(ico_path) as check:
        print(f"{png_path} 512x512")
        print(f"{ico_path} sizes={sorted(check.info.get('sizes', []))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
