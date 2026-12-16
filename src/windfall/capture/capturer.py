"""DPI-aware screen capturer using mss with fail-closed Private-mode binding."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

from PIL import Image

from ..core.types import DisplayGeometry, Frame, WindowInfo
from ..os_win.displays import list_displays
from ..os_win.dpi import ensure_dpi_aware
from ..os_win.winlist import get_process_identity, list_windows
from .gate import ChangeGate, encode_jpeg
from .privacy_guard import mask_to_rects

Grabber = Callable[[tuple[int, int, int, int]], Image.Image]
WindowLookup = Callable[[int | None, str | None], list[WindowInfo]]
IdentityLookup = Callable[[int], tuple[str, int] | None]


class FrameRing:
    """Bounded thread-safe ring buffer of recent captured frames."""

    def __init__(self, capacity: int = 16) -> None:
        self.capacity = max(1, int(capacity))
        self._lock = threading.Lock()
        self._frames: deque[Frame] = deque(maxlen=self.capacity)

    def push(self, frame: Frame) -> None:
        with self._lock:
            self._frames.append(frame)

    def newest(self) -> Frame | None:
        with self._lock:
            return self._frames[-1] if self._frames else None

    def all(self) -> list[Frame]:
        with self._lock:
            return list(self._frames)


def _mss_grab(region: tuple[int, int, int, int]) -> Image.Image:
    ensure_dpi_aware()
    import mss

    left, top, width, height = region
    with mss.MSS() as sct:
        shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


class ScreenCapturer:
    """Captures full displays or Private-mode masked windows for a bound PID."""

    def __init__(
        self,
        *,
        max_edge: int = 1280,
        jpeg_quality: int = 75,
        grabber: Grabber | None = None,
        display_lister: Callable[[], list[DisplayGeometry]] | None = None,
        window_lister: WindowLookup | None = None,
        identity_lookup: IdentityLookup | None = None,
    ) -> None:
        self.max_edge = max_edge
        self.jpeg_quality = jpeg_quality
        self._grabber = grabber or _mss_grab
        self._list_displays = display_lister or list_displays
        self._list_windows = window_lister or (lambda pid, name: list_windows(pid=pid, process_name=name))
        self._identity_lookup = identity_lookup or get_process_identity
        self.gate = ChangeGate()
        self.ring = FrameRing()
        self._seq = 0
        self._bound_pid: int | None = None
        self._bound_creation_time: int | None = None

    def bind_private_target(self, process_name: str) -> tuple[int, int]:
        """Bind Private mode to the topmost running window's (pid, creation_time)."""
        wins = self._list_windows(None, process_name)
        if not wins:
            raise RuntimeError(f"No visible window found for process {process_name!r}")
        top = wins[0]
        self._bound_pid = top.pid
        self._bound_creation_time = top.creation_time
        return (top.pid, top.creation_time)

    def clear_private_binding(self) -> None:
        self._bound_pid = None
        self._bound_creation_time = None

    def _select_display(self, display_id: int | None) -> DisplayGeometry:
        displays = self._list_displays()
        if not displays:
            return DisplayGeometry(display_id=1, x=0, y=0, width=1920, height=1080, is_primary=True)
        if display_id is not None:
            for d in displays:
                if d.display_id == display_id:
                    return d
        for d in displays:
            if d.is_primary:
                return d
        return displays[0]

    def capture_once(
        self,
        *,
        display_id: int | None = None,
        target_process: str | None = None,
        force: bool = True,
    ) -> Frame | None:
        """Capture one frame; fails closed if Private-mode target disappears or PID is reused."""
        display = self._select_display(display_id)
        now = time.monotonic()

        target_pid: int | None = None
        if target_process:
            if self._bound_pid is None:
                self.bind_private_target(target_process)
            assert self._bound_pid is not None
            ident = self._identity_lookup(self._bound_pid)
            if ident is None or ident[1] != self._bound_creation_time:
                self.clear_private_binding()
                raise RuntimeError("Private-mode target process exited or PID was reused; capture halted")
            wins = self._list_windows(self._bound_pid, None)
            if not wins:
                raise RuntimeError("Private-mode target has no visible uncloaked window")
            target_pid = self._bound_pid
            img = self._grabber(display.rect)
            rects = [w.rect for w in wins]
            img = mask_to_rects(img, rects, origin=(display.x, display.y))
        else:
            img = self._grabber(display.rect)

        keep, changed, score = self.gate.check(img, now)
        if not keep and not force:
            return None

        jpeg, out_w, out_h = encode_jpeg(img, max_edge=self.max_edge, quality=self.jpeg_quality)
        self._seq += 1
        frame = Frame(
            jpeg=jpeg,
            width=out_w,
            height=out_h,
            timestamp=now,
            seq=self._seq,
            display_id=display.display_id,
            target_pid=target_pid,
            changed=changed,
            diff_score=score,
            meta={
                "display_x": display.x,
                "display_y": display.y,
                "source_width": display.width,
                "source_height": display.height,
            },
        )
        self.ring.push(frame)
        return frame
