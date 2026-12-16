"""Tests for ChangeGate, ScreenCapturer, and Private-mode masking."""

from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from windfall.capture.capturer import ScreenCapturer
from windfall.capture.gate import ChangeGate
from windfall.capture.privacy_guard import lit_outside_rects
from windfall.core.types import DisplayGeometry, WindowInfo


def test_change_gate_skips_identical_frames_until_heartbeat() -> None:
    gate = ChangeGate(min_diff=0.01, heartbeat_s=5.0)
    img = Image.new("RGB", (320, 180), (40, 80, 120))

    assert gate.check(img, 0.0)[:2] == (True, True)
    assert gate.check(img, 1.0)[:2] == (False, False)
    assert gate.check(img, 5.1) == (True, False, 0.0)

    changed_img = Image.new("RGB", (320, 180), (240, 240, 240))
    keep, changed, score = gate.check(changed_img, 5.5)
    assert keep and changed and score > 0.2


def test_private_mode_masks_outside_target_windows_and_fails_closed() -> None:
    display = DisplayGeometry(display_id=1, x=0, y=0, width=400, height=300, is_primary=True)

    def fake_grab(_region):
        im = Image.new("RGB", (400, 300), (220, 220, 220))  # bright desktop background
        draw = ImageDraw.Draw(im)
        draw.rectangle((50, 50, 200, 150), fill=(255, 255, 255))
        return im

    alive = {"ok": True, "ctime": 12345}

    def fake_windows(pid, name):
        if not alive["ok"]:
            return []
        return [
            WindowInfo(
                hwnd=999,
                pid=42,
                process_name="notepad.exe",
                title="Untitled - Notepad",
                x=50,
                y=50,
                width=151,
                height=101,
                creation_time=12345,
            )
        ]

    def fake_identity(pid):
        if not alive["ok"]:
            return None
        return ("notepad.exe", alive["ctime"])

    cap = ScreenCapturer(
        grabber=fake_grab,
        display_lister=lambda: [display],
        window_lister=fake_windows,
        identity_lookup=fake_identity,
    )

    frame = cap.capture_once(target_process="notepad")
    assert frame is not None
    assert frame.target_pid == 42
    leaked = lit_outside_rects(frame.jpeg, [(50, 50, 151, 101)], origin=(0, 0), pad=6)
    assert leaked == 0.0

    # Simulate PID reuse -> must fail closed
    alive["ctime"] = 99999
    with pytest.raises(RuntimeError, match="reused"):
        cap.capture_once(target_process="notepad")
