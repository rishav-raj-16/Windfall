"""Multi-monitor enumeration, virtual screen bounds, and cursor position via Win32."""

from __future__ import annotations

import ctypes
import re
import sys
from ctypes import wintypes

from ..core.types import DisplayGeometry
from .dpi import ensure_dpi_aware

MONITORINFOF_PRIMARY = 0x00000001
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HMONITOR,
    wintypes.HDC,
    ctypes.POINTER(wintypes.RECT),
    wintypes.LPARAM,
)


def _extract_display_id(device_name: str, fallback: int) -> int:
    match = re.search(r"(\d+)$", device_name or "")
    return int(match.group(1)) if match else fallback


def list_displays() -> list[DisplayGeometry]:
    """Enumerate active monitors in physical virtual-screen coordinates."""
    if sys.platform != "win32":
        return []
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.EnumDisplayMonitors.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        _MONITORENUMPROC,
        wintypes.LPARAM,
    ]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL

    displays: list[DisplayGeometry] = []

    def _collect(hmonitor, _hdc, _rect, _lparam):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if not user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            return True
        r = info.rcMonitor
        displays.append(
            DisplayGeometry(
                display_id=_extract_display_id(info.szDevice, len(displays) + 1),
                x=int(r.left),
                y=int(r.top),
                width=int(r.right - r.left),
                height=int(r.bottom - r.top),
                scale=1.0,
                is_primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
                device_name=str(info.szDevice),
            )
        )
        return True

    cb = _MONITORENUMPROC(_collect)
    if not user32.EnumDisplayMonitors(None, None, cb, 0):
        raise OSError(ctypes.get_last_error(), "EnumDisplayMonitors failed")

    displays.sort(key=lambda d: (not d.is_primary, d.x, d.y))
    return displays


def virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the combined Windows virtual desktop."""
    if sys.platform != "win32":
        return (0, 0, 1920, 1080)
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    left = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    top = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    width = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    height = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    return (left, top, width, height)


def cursor_position() -> tuple[int, int]:
    """Return the current physical cursor position (x, y)."""
    if sys.platform != "win32":
        return (0, 0)
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    pt = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        raise OSError(ctypes.get_last_error(), "GetCursorPos failed")
    return (int(pt.x), int(pt.y))
