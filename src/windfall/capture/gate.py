"""Change-gated JPEG encoding to avoid redundant frame transmission."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageChops


def encode_jpeg(img: Image.Image, *, max_edge: int = 1280, quality: int = 75) -> tuple[bytes, int, int]:
    """Downscale ``img`` if larger than ``max_edge`` and encode as RGB JPEG."""
    working = img.convert("RGB") if img.mode != "RGB" else img
    w, h = working.size
    longest = max(w, h)
    if longest > max_edge and longest > 0:
        scale = max_edge / float(longest)
        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        working = working.resize(new_size, Image.Resampling.LANCZOS)
    buf = BytesIO()
    working.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), working.width, working.height


class ChangeGate:
    """Suppresses duplicate frames while emitting periodic heartbeats."""

    def __init__(self, *, min_diff: float = 0.004, heartbeat_s: float = 5.0) -> None:
        self.min_diff = float(min_diff)
        self.heartbeat_s = float(heartbeat_s)
        self._last_thumb: Image.Image | None = None
        self._last_kept_t: float | None = None

    def check(self, img: Image.Image, timestamp: float) -> tuple[bool, bool, float]:
        """Return (keep, changed, diff_score) for ``img`` at ``timestamp``."""
        thumb = img.convert("L").resize((96, 54), Image.Resampling.BILINEAR)
        if self._last_thumb is None:
            self._last_thumb = thumb
            self._last_kept_t = timestamp
            return True, True, 1.0

        diff = ImageChops.difference(self._last_thumb, thumb)
        hist = diff.histogram()
        # Mean absolute pixel delta normalized to [0.0, 1.0]
        total_px = thumb.width * thumb.height
        weighted = sum(i * count for i, count in enumerate(hist))
        score = weighted / max(1.0, total_px * 255.0)

        changed = score >= self.min_diff
        heartbeat_due = (
            self._last_kept_t is None or (timestamp - self._last_kept_t) >= self.heartbeat_s
        )
        if changed or heartbeat_due:
            self._last_thumb = thumb
            self._last_kept_t = timestamp
            return True, changed, round(score, 4)

        return False, False, round(score, 4)
