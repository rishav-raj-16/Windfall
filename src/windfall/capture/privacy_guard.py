"""Private-mode window masking and pixel-leak verification."""

from __future__ import annotations

from io import BytesIO
from typing import Sequence

from PIL import Image, ImageChops, ImageDraw

_LIT_THRESHOLD = 24


def mask_to_rects(
    img: Image.Image,
    rects: Sequence[tuple[int, int, int, int]],
    *,
    origin: tuple[int, int] = (0, 0),
) -> Image.Image:
    """Black out every pixel outside the union of ``rects`` (x, y, w, h)."""
    ox, oy = origin
    base = Image.new("RGB", img.size, (0, 0, 0))
    if not rects:
        return base

    mask = Image.new("L", img.size, 0)
    draw = ImageDraw.Draw(mask)
    for x, y, w, h in rects:
        if w <= 0 or h <= 0:
            continue
        x0 = x - ox
        y0 = y - oy
        x1 = x0 + w - 1
        y1 = y0 + h - 1
        draw.rectangle((x0, y0, x1, y1), fill=255)

    rgb = img.convert("RGB") if img.mode != "RGB" else img
    base.paste(rgb, mask=mask)
    return base


def lit_outside_rects(
    jpeg: bytes,
    rects: Sequence[tuple[int, int, int, int]],
    *,
    origin: tuple[int, int] = (0, 0),
    pad: int = 6,
) -> float:
    """Measure fraction of lit pixels outside ``rects`` (expanded by ``pad`` for JPEG bleed)."""
    with Image.open(BytesIO(jpeg)) as im:
        gray = im.convert("L")
    ox, oy = origin
    outside_mask = Image.new("L", gray.size, 255)
    draw = ImageDraw.Draw(outside_mask)
    for x, y, w, h in rects:
        if w <= 0 or h <= 0:
            continue
        x0 = (x - ox) - pad
        y0 = (y - oy) - pad
        x1 = (x - ox) + w + pad
        y1 = (y - oy) + h + pad
        draw.rectangle((x0, y0, x1, y1), fill=0)

    outside_pixels = outside_mask.histogram()[255]
    if outside_pixels <= 0:
        return 0.0
    lit = gray.point(lambda p: 255 if p > _LIT_THRESHOLD else 0)
    leaked = ImageChops.multiply(lit, outside_mask).histogram()[255]
    return leaked / float(outside_pixels)
