# /// script
# requires-python = ">=3.12"
# dependencies = ["pillow>=10", "numpy>=1.26"]
# ///
"""Draw Vigie's brand icon and logo (custom_components/vigie_alarm/brand/).

    cd tools && uv run vigie_icon.py            # writes the four PNGs
    uv run vigie_icon.py --out /tmp/x            # somewhere else, to compare

A lookout's field of view seen from above: the mast is the ring at the vertex of the V, the lit wedge
between the two bars is what it watches, and a rose dot in the corner is the alert. Same navy tile as
climate_cruise_pid and ambiance. Drawn at 3x and scaled down.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

S = 1536                       # drawing size; the outputs are 256 and 512
K = S / 512                    # coordinates below are on a 512 grid
BG = (31, 78, 121)
CREAM, AMBER, ROSE = (255, 236, 190), (255, 166, 64), (255, 96, 110)
BRAND = Path(__file__).resolve().parent.parent / "custom_components" / "vigie_alarm" / "brand"

APEX = (256, 392)              # the mast, seen from above: the V's vertex
HALF = 26                      # half-angle of the field of view, degrees
BAR = 240                      # length of the V's bars
DOT = (78, 82)                 # the alert


def disc(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fill) -> None:
    d.ellipse([(cx - r) * K, (cy - r) * K, (cx + r) * K, (cy + r) * K], fill=fill)


def line(d: ImageDraw.ImageDraw, a, b, color, w: float) -> None:
    p = [(a[0] * K, a[1] * K), (b[0] * K, b[1] * K)]
    d.line(p, fill=color, width=round(w * K))
    for x, y in p:  # round caps
        r = w * K / 2
        d.ellipse([x - r, y - r, x + r, y + r], fill=color)


def wedge(im: Image.Image, length: float, alpha: int) -> None:
    """The lit field of view, fading with distance from the mast."""
    ax, ay = APEX[0] * K, APEX[1] * K
    yy, xx = np.mgrid[0:S, 0:S]
    ang, dist = np.arctan2(yy - ay, xx - ax), np.hypot(xx - ax, yy - ay) / (length * K)
    lo, hi = math.radians(-90 - HALF), math.radians(-90 + HALF)
    a = np.where((ang >= lo) & (ang <= hi) & (dist <= 1), alpha * np.clip(1 - dist, 0, 1) ** 1.3, 0)
    a = a * np.clip(np.minimum(ang - lo, hi - ang) / math.radians(4), 0, 1)  # soft edges
    layer = Image.new("RGBA", (S, S), CREAM + (0,))
    layer.putalpha(Image.fromarray(np.clip(a, 0, 255).astype("uint8")))
    im.alpha_composite(layer)


def draw() -> Image.Image:
    im = Image.new("RGBA", (S, S), BG + (255,))
    wedge(im, 310, 150)
    d = ImageDraw.Draw(im)
    tip = BAR * math.sin(math.radians(HALF)), BAR * math.cos(math.radians(HALF))
    for sign in (-1, 1):
        line(d, APEX, (APEX[0] + sign * tip[0], APEX[1] - tip[1]), CREAM + (255,), 30)
    disc(d, *APEX, 40, CREAM + (255,))                        # the mast's ring…
    disc(d, *APEX, 28, BG + (255,))
    disc(d, *APEX, 20, AMBER + (255,))                        # …and its lamp
    halo = Image.new("RGBA", (S, S), (0, 0, 0, 0))            # the alert and its glow
    disc(ImageDraw.Draw(halo), *DOT, 41, ROSE + (220,))
    im.alpha_composite(halo.filter(ImageFilter.GaussianBlur(31 * K)))
    d = ImageDraw.Draw(im)
    disc(d, *DOT, 39, BG + (255,))
    disc(d, *DOT, 32, ROSE + (255,))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=round(110 * K), fill=255)
    im.putalpha(mask)
    return im


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=BRAND)
    out = ap.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    im = draw()
    for name, size in (("icon.png", 256), ("icon@2x.png", 512), ("logo.png", 256), ("logo@2x.png", 512)):
        im.resize((size, size), Image.LANCZOS).save(out / name, optimize=True)
        print(out / name)


if __name__ == "__main__":
    main()
