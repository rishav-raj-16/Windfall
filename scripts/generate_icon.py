"""Generate multi-resolution glowing Windfall orb icon (assets/windfall.ico)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter


def build_icon(dest: Path) -> Path:
    """Render a 256x256 iridescent glowing Windfall orb and save multi-size .ico."""
    size = 256
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # 1. Rounded obsidian-glass squircle base
    base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(base)
    bd.rounded_rectangle(
        (14, 14, size - 14, size - 14),
        radius=58,
        fill=(10, 15, 30, 255),
        outline=(0, 229, 255, 165),
        width=5,
    )
    canvas = Image.alpha_composite(canvas, base)

    # 2. Outer blurred violet-cyan aura
    aura = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ad = ImageDraw.Draw(aura)
    ad.ellipse((40, 44, size - 48, size - 40), fill=(168, 85, 247, 170))
    ad.ellipse((50, 40, size - 40, size - 48), fill=(0, 229, 255, 200))
    aura = aura.filter(ImageFilter.GaussianBlur(radius=22))
    canvas = Image.alpha_composite(canvas, aura)

    # 3. Inner plasma rings
    ring = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring)
    rd.ellipse((62, 62, size - 62, size - 62), fill=(14, 165, 233, 235))
    rd.ellipse((74, 70, size - 70, size - 74), fill=(0, 229, 255, 245))
    ring = ring.filter(ImageFilter.GaussianBlur(radius=4))
    canvas = Image.alpha_composite(canvas, ring)

    # 4. Luminous specular highlight core
    core = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    cd = ImageDraw.Draw(core)
    cd.ellipse((86, 82, size - 86, size - 90), fill=(224, 247, 255, 245))
    cd.ellipse((98, 92, 134, 126), fill=(255, 255, 255, 255))
    core = core.filter(ImageFilter.GaussianBlur(radius=2))
    canvas = Image.alpha_composite(canvas, core)

    dest.parent.mkdir(parents=True, exist_ok=True)
    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    canvas.save(dest, format="ICO", sizes=ico_sizes)
    return dest


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    out = build_icon(root / "assets" / "windfall.ico")
    print(f"Generated icon: {out}")
