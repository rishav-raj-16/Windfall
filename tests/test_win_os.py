"""Offline unit tests for Windows OS engine primitives (coords, HeldState, hooks, UIA scrub, backend)."""

from __future__ import annotations

from ctypes import wintypes

from windfall.core.commands import parse_command
from windfall.os_win.backend import WindowsOSBackend, resolve_windows_app
from windfall.os_win.dpi import WINDFALL_EVENT_TAG
from windfall.os_win.hooks import (
    VK_ESCAPE,
    WM_KEYDOWN,
    WM_KEYUP,
    WM_LBUTTONDOWN,
    WM_MOUSEMOVE,
    parse_keyboard_hook_event,
    parse_mouse_hook_event,
)
from windfall.os_win.input_win import HeldState, normalize_virtual_coords
from windfall.os_win.uia import _rect_from_uia_bounds, build_element_nodes, should_skip_element
from windfall.safety.killswitch import KillSwitch


def test_virtual_coordinate_normalization_handles_negative_secondary_monitors() -> None:
    # Secondary 1920x1080 monitor to the left of primary -> virtual origin (-1920, 0), size (3840, 1080)
    assert normalize_virtual_coords(-1920, 0, -1920, 0, 3840, 1080) == (0, 0)
    assert normalize_virtual_coords(1919, 1079, -1920, 0, 3840, 1080) == (65535, 65535)


def test_held_state_tracks_and_releases_lifo() -> None:
    held = HeldState()
    held.hold_key("ctrl")
    held.hold_key("shift")
    held.hold_button("left")
    buttons, keys = held.release_plan()
    assert buttons == ["left"]
    assert keys == ["shift", "ctrl"]
    assert held.snapshot() == ((), ())


def test_hook_parsers_distinguish_tagged_agent_input() -> None:
    assert parse_keyboard_hook_event(WM_KEYUP, VK_ESCAPE, 0) is None
    assert parse_keyboard_hook_event(WM_KEYDOWN, VK_ESCAPE, 0) == ("key_down", VK_ESCAPE, False)
    assert parse_keyboard_hook_event(WM_KEYDOWN, VK_ESCAPE, WINDFALL_EVENT_TAG) == (
        "key_down",
        VK_ESCAPE,
        True,
    )
    assert parse_mouse_hook_event(WM_MOUSEMOVE, 0) == ("mouse_move", False)
    assert parse_mouse_hook_event(WM_LBUTTONDOWN, WINDFALL_EVENT_TAG) == ("mouse_down", True)


def test_uia_rect_handles_win32_rect_and_tuples() -> None:
    r = wintypes.RECT(10, 20, 110, 70)
    assert _rect_from_uia_bounds(r) == (10, 20, 100, 50)
    assert _rect_from_uia_bounds((10.2, 20.4, 100.0, 50.0)) == (10, 20, 100, 50)
    assert _rect_from_uia_bounds(wintypes.RECT(10, 20, 10, 70)) == (0, 0, 0, 0)


def test_uia_node_builder_filters_offscreen_and_scrubs_passwords() -> None:
    assert should_skip_element(True, (0, 0, 100, 20)) is True
    assert should_skip_element(False, (0, 0, 0, 20)) is True
    nodes = build_element_nodes(
        [
            {"role": "text", "name": "", "rect": (0, 0, 10, 10)},  # unnamed non-interactive skipped
            {"role": "button", "name": "OK", "rect": (10, 10, 80, 30), "patterns": ("Invoke",)},
            {
                "role": "edit",
                "name": "Password",
                "rect": (10, 50, 120, 30),
                "is_password": True,
                "value": "hunter2",
            },
        ]
    )
    assert len(nodes) == 2
    assert nodes[0].id == 1 and nodes[0].name == "OK"
    assert nodes[1].id == 2 and nodes[1].is_password is True and nodes[1].value is None


def test_windows_backend_enforces_dry_run_guide_and_killswitch() -> None:
    ks = KillSwitch()
    backend = WindowsOSBackend(ks)

    r_dry = backend.execute(parse_command("click 10 20"), mode="dry-run")  # type: ignore[arg-type]
    assert r_dry.ok and r_dry.via == "dry-run"

    r_guide = backend.execute(parse_command("click 10 20"), mode="guide")  # type: ignore[arg-type]
    assert not r_guide.ok and r_guide.via == "guide"

    r_bg_raw = backend.execute(parse_command("click 10 20"), mode="background")  # type: ignore[arg-type]
    assert not r_bg_raw.ok and "element" in (r_bg_raw.error or "").lower()

    ks.trigger("test stop")
    r_stopped = backend.execute(parse_command("wait 10"), mode="drive")  # type: ignore[arg-type]
    assert not r_stopped.ok and r_stopped.via == "killswitch"


def test_resolve_windows_app_aliases() -> None:
    assert resolve_windows_app("Calculator") == "calc"
    assert resolve_windows_app("Settings") == "ms-settings:"
    assert resolve_windows_app("custom.exe") == "custom.exe"
