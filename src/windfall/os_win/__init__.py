"""Native Windows OS engine: DPI, displays, window list, UIA, SendInput, and hooks."""

from .backend import DryRunBackend, OSBackend, WindowsOSBackend
from .displays import cursor_position, list_displays, virtual_screen_bounds
from .dpi import WINDFALL_EVENT_TAG, ensure_dpi_aware, is_process_elevated
from .hooks import GlobalInputMonitor, parse_keyboard_hook_event, parse_mouse_hook_event
from .input_win import EXTENDED_VKS, VK_MAP, HeldState, Win32InputExecutor, normalize_virtual_coords
from .uia import UIAInspector, build_element_nodes, should_skip_element
from .winlist import foreground_window, get_process_identity, list_windows

__all__ = [
    "DryRunBackend",
    "EXTENDED_VKS",
    "GlobalInputMonitor",
    "HeldState",
    "OSBackend",
    "UIAInspector",
    "VK_MAP",
    "WINDFALL_EVENT_TAG",
    "Win32InputExecutor",
    "WindowsOSBackend",
    "build_element_nodes",
    "cursor_position",
    "ensure_dpi_aware",
    "foreground_window",
    "get_process_identity",
    "is_process_elevated",
    "list_displays",
    "list_windows",
    "normalize_virtual_coords",
    "parse_keyboard_hook_event",
    "parse_mouse_hook_event",
    "should_skip_element",
    "virtual_screen_bounds",
]
