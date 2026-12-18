"""Win32 top-level window enumeration and process identity helpers."""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

from ..core.types import WindowInfo
from .dpi import ensure_dpi_aware

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


def _filetime_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def get_process_identity(pid: int) -> tuple[str, int] | None:
    """Return (executable_name, creation_time_100ns) for an active PID, or None."""
    if sys.platform != "win32" or pid <= 0:
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        creation, exit_t, kernel_t, user_t = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
        if not kernel32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exit_t), ctypes.byref(kernel_t), ctypes.byref(user_t)
        ):
            return None
        # Exited processes have non-zero exit_time
        if _filetime_to_int(exit_t) != 0:
            return None

        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        name = ""
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            name = Path(buf.value).name
        return (name, _filetime_to_int(creation))
    finally:
        kernel32.CloseHandle(handle)


def _is_cloaked(dwmapi: ctypes.WinDLL, hwnd: int) -> bool:
    cloaked = ctypes.c_int(0)
    hr = dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd),
        DWMWA_CLOAKED,
        ctypes.byref(cloaked),
        ctypes.sizeof(cloaked),
    )
    return hr == 0 and cloaked.value != 0


def _window_bounds(
    user32: ctypes.WinDLL,
    dwmapi: ctypes.WinDLL,
    hwnd: int,
) -> tuple[int, int, int, int] | None:
    rect = wintypes.RECT()
    hr = dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd),
        DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(rect),
        ctypes.sizeof(rect),
    )
    if hr != 0 and not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return None
    w = int(rect.right - rect.left)
    h = int(rect.bottom - rect.top)
    if w <= 0 or h <= 0:
        return None
    return (int(rect.left), int(rect.top), w, h)


def foreground_window() -> WindowInfo | None:
    """Return WindowInfo for the current Win32 foreground window, if visible."""
    if sys.platform != "win32":
        return None
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return None
    for win in list_windows():
        if win.hwnd == hwnd:
            return win
    return None


_UWP_HOST_TITLES: dict[str, tuple[str, ...]] = {
    "calculator": ("calculator",),
    "calculatorapp": ("calculator",),
    "calc": ("calculator",),
    "settings": ("settings",),
    "systemsettings": ("settings",),
    "ms-settings:": ("settings",),
    "photos": ("photos",),
    "notepad": ("notepad",),
    "paint": ("paint",),
    "mspaint": ("paint",),
    "terminal": ("terminal", "powershell", "command prompt"),
    "windowsterminal": ("terminal", "powershell", "command prompt"),
    "wt": ("terminal", "powershell", "command prompt"),
    "explorer": ("file explorer",),
    "file explorer": ("file explorer",),
    "chrome": ("chrome",),
    "google chrome": ("chrome",),
    "edge": ("edge",),
    "msedge": ("edge",),
    "microsoft edge": ("edge",),
}


def _is_shell_chrome(win: WindowInfo) -> bool:
    """True for taskbar/desktop/overlay windows that are never the user's intended app target."""
    proc = win.process_name.lower()
    if proc == "explorer.exe" and win.title in {"", "Program Manager"}:
        return True
    if not win.title.strip() and win.width * win.height < 40_000:
        return True
    return proc in {"nvidia overlay.exe", "nvidia share.exe", "textinputhost.exe", "handy.exe"}


def active_target_window(*, exclude_self: bool = True) -> WindowInfo | None:
    """Return the active target window, skipping Windfall itself and desktop shell chrome."""
    self_pid = os.getpid() if exclude_self else None
    fg = foreground_window()
    if fg is not None and (self_pid is None or fg.pid != self_pid) and not _is_shell_chrome(fg):
        return fg
    for cand in list_windows(exclude_pid=self_pid):
        if not _is_shell_chrome(cand):
            return cand
    return fg


def find_app_window(
    query: str,
    *,
    windows: list[WindowInfo] | None = None,
    exclude_self: bool = True,
) -> WindowInfo | None:
    """Locate a visible application window by friendly name, process name, or window title."""
    q = query.strip().lower().removesuffix(".exe")
    if not q:
        return None
    self_pid = os.getpid() if exclude_self else None
    pool = windows if windows is not None else list_windows(exclude_pid=self_pid)
    title_hints = _UWP_HOST_TITLES.get(q, (q,))

    for win in pool:
        if _is_shell_chrome(win):
            continue
        if self_pid is not None and win.pid == self_pid:
            continue
        proc = win.process_name.lower().removesuffix(".exe")
        title_low = win.title.strip().lower()
        if proc == q or (len(q) >= 4 and q in proc):
            return win
        if any(h and (title_low == h or h in title_low) for h in title_hints):
            return win
    return None


def focus_window(hwnd: int) -> bool:
    """Restore (if minimized) and bring ``hwnd`` to the Win32 foreground."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        h = wintypes.HWND(int(hwnd))
        if user32.IsIconic(h):
            user32.ShowWindow(h, 9)  # SW_RESTORE
        return bool(user32.SetForegroundWindow(h))
    except Exception:
        return False


def list_windows(
    *,
    pid: int | None = None,
    process_name: str | None = None,
    exclude_pid: int | None = None,
) -> list[WindowInfo]:
    """Enumerate visible, non-minimized, non-cloaked top-level windows in Z-order."""
    if sys.platform != "win32":
        return []
    ensure_dpi_aware()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

    user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int

    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    target_proc_norm = process_name.strip().lower().removesuffix(".exe") if process_name else None
    id_cache: dict[int, tuple[str, int] | None] = {}
    windows: list[WindowInfo] = []

    def _collect(hwnd_raw, _lparam):
        hwnd = int(hwnd_raw)
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        if _is_cloaked(dwmapi, hwnd):
            return True

        win_pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
        wpid = int(win_pid.value)
        if pid is not None and wpid != pid:
            return True
        if exclude_pid is not None and wpid == exclude_pid:
            return True

        bounds = _window_bounds(user32, dwmapi, hwnd)
        if bounds is None:
            return True

        if wpid not in id_cache:
            id_cache[wpid] = get_process_identity(wpid)
        ident = id_cache[wpid]
        if ident is None:
            return True
        proc_name, creation_time = ident

        title_len = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if title_len > 0:
            buf = ctypes.create_unicode_buffer(title_len + 1)
            user32.GetWindowTextW(hwnd, buf, title_len + 1)
            title = buf.value

        if target_proc_norm is not None:
            norm = proc_name.lower().removesuffix(".exe")
            title_low = title.strip().lower()
            uwp_titles = _UWP_HOST_TITLES.get(target_proc_norm, (target_proc_norm,))
            is_uwp_match = norm == "applicationframehost" and any(
                t and t in title_low for t in uwp_titles
            )
            if norm != target_proc_norm and target_proc_norm not in norm and not is_uwp_match:
                return True

        x, y, w, h = bounds
        windows.append(
            WindowInfo(
                hwnd=hwnd,
                pid=wpid,
                process_name=proc_name,
                title=title,
                x=x,
                y=y,
                width=w,
                height=h,
                creation_time=creation_time,
                is_foreground=(hwnd == fg_hwnd),
            )
        )
        return True

    cb = _WNDENUMPROC(_collect)
    user32.EnumWindows(cb, 0)
    return windows
