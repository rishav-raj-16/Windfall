"""Screen capture, change gating, and Private-mode window masking."""

from .capturer import FrameRing, ScreenCapturer
from .gate import ChangeGate, encode_jpeg
from .privacy_guard import lit_outside_rects, mask_to_rects

__all__ = [
    "ChangeGate",
    "FrameRing",
    "ScreenCapturer",
    "encode_jpeg",
    "lit_outside_rects",
    "mask_to_rects",
]
