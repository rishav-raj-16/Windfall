"""Windows DPI awareness, event tagging, and elevation helpers."""

from __future__ import annotations

import ctypes
import sys

# Tagged in dwExtraInfo on all SendInput calls so WH_KEYBOARD_LL/WH_MOUSE_LL
# can distinguish Windfall's synthetic input from physical user input.
WINDFALL_EVENT_TAG = 0x57494E44  # "WIND"

_DPI_INITIALIZED = False


def ensure_dpi_aware() -> bool:
    """Enable PER_MONITOR_AWARE_V2 once so Win32, UIA, and mss share physical pixels."""
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED:
        return True
    if sys.platform != "win32":
        return False

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)
    if set_context is not None:
        set_context.argtypes = [ctypes.c_void_p]
        set_context.restype = ctypes.c_bool
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
        if set_context(ctypes.c_void_p(-4)):
            _DPI_INITIALIZED = True
            return True

    # Fallback for older Windows 10 builds or hosts where DPI mode is already locked
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        per_monitor_aware = 2
        hr = shcore.SetProcessDpiAwareness(per_monitor_aware)
        if hr == 0:
            _DPI_INITIALIZED = True
            return True
        current = ctypes.c_int()
        hr_get = shcore.GetProcessDpiAwareness(None, ctypes.byref(current))
        if hr_get == 0 and current.value == per_monitor_aware:
            _DPI_INITIALIZED = True
            return True
    except OSError:
        pass

    return False


def is_process_elevated() -> bool:
    """Return True if the current Windows process has Administrator privileges."""
    if sys.platform != "win32":
        return False
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011


def exclude_window_from_capture(hwnd: int, *, exclude: bool = True) -> bool:
    """Hide a Windfall UI/overlay HWND from screen captures so it never occludes AI vision."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        affinity = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
        return bool(user32.SetWindowDisplayAffinity(ctypes.c_void_p(int(hwnd)), affinity))
    except Exception:
        return False
