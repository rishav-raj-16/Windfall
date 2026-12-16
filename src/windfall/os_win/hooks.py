"""Listen-only WH_KEYBOARD_LL and WH_MOUSE_LL monitor for double-Esc kill switch."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable

from ..safety.killswitch import KillSwitch
from .dpi import WINDFALL_EVENT_TAG

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_ESCAPE = 0x1B
VK_SPACE = 0x20

WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_MOUSEHWHEEL = 0x020E

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t

_MOUSE_EVENTS: dict[int, str] = {
    WM_MOUSEMOVE: "mouse_move",
    WM_LBUTTONDOWN: "mouse_down",
    WM_RBUTTONDOWN: "mouse_down",
    WM_MBUTTONDOWN: "mouse_down",
    WM_XBUTTONDOWN: "mouse_down",
    WM_MOUSEWHEEL: "scroll",
    WM_MOUSEHWHEEL: "scroll",
}


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


_HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


def parse_keyboard_hook_event(wparam: int, vk_code: int, extra_info: int) -> tuple[str, int, bool] | None:
    """Parse a low-level keyboard hook event into (kind, vk_code, tagged) or None."""
    if wparam not in (WM_KEYDOWN, WM_SYSKEYDOWN):
        return None
    return ("key_down", int(vk_code), int(extra_info) == WINDFALL_EVENT_TAG)


def parse_mouse_hook_event(wparam: int, extra_info: int) -> tuple[str, bool] | None:
    """Parse a low-level mouse hook event into (kind, tagged) or None."""
    kind = _MOUSE_EVENTS.get(int(wparam))
    if kind is None:
        return None
    return (kind, int(extra_info) == WINDFALL_EVENT_TAG)


class GlobalInputMonitor:
    """Background Win32 hook thread feeding Esc x2, Ctrl+Shift+Space summon, and user takeover."""

    def __init__(
        self,
        killswitch: KillSwitch,
        on_user_takeover: Callable[[str], None] | None = None,
        on_hotkey_summon: Callable[[], None] | None = None,
        *,
        mouse_takeover_px: int = 80,
    ) -> None:
        self.killswitch = killswitch
        self.on_user_takeover = on_user_takeover
        self.on_hotkey_summon = on_hotkey_summon
        self.mouse_takeover_px = max(12, int(mouse_takeover_px))
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._anchor_pt: tuple[int, int] | None = None
        self._last_summon_t: float = 0.0
        self.error: str | None = None

    def reset_mouse_anchor(self) -> None:
        """Reset mouse travel anchor when starting a live drive-mode session."""
        self._anchor_pt = None

    def start(self, timeout_s: float = 2.0) -> bool:
        if sys.platform != "win32":
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._ready.clear()
        self.error = None
        self._thread = threading.Thread(target=self._run, name="windfall-ll-hooks", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=timeout_s)
        return self.error is None

    def stop(self) -> None:
        if sys.platform != "win32" or self._thread is None:
            return
        if self._thread_id is not None:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(timeout=2.0)
        self._thread = None
        self._thread_id = None

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HANDLE
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = ctypes.c_int
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.PeekMessageW.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HANDLE

        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        def _kb_proc(n_code: int, wparam: int, lparam: int) -> int:
            if n_code >= 0:
                try:
                    info = KBDLLHOOKSTRUCT.from_address(int(lparam))
                    parsed = parse_keyboard_hook_event(int(wparam), int(info.vkCode), int(info.dwExtraInfo))
                    if parsed is not None:
                        _, vk, tagged = parsed
                        if not tagged:
                            if vk == VK_ESCAPE:
                                self.killswitch.on_escape(time.monotonic())
                            elif (
                                vk == VK_SPACE
                                and self.on_hotkey_summon is not None
                                and (user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
                                and (user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
                            ):
                                now_t = time.monotonic()
                                if (now_t - self._last_summon_t) >= 0.35:
                                    self._last_summon_t = now_t
                                    self.on_hotkey_summon()
                            elif self.on_user_takeover is not None and vk not in {
                                VK_SHIFT,
                                VK_CONTROL,
                                0xA0,
                                0xA1,
                                0xA2,
                                0xA3,
                            }:
                                self.on_user_takeover("keyboard")
                except Exception:
                    pass
            return int(user32.CallNextHookEx(None, n_code, wparam, lparam))

        def _ms_proc(n_code: int, wparam: int, lparam: int) -> int:
            if n_code >= 0:
                try:
                    info = MSLLHOOKSTRUCT.from_address(int(lparam))
                    parsed = parse_mouse_hook_event(int(wparam), int(info.dwExtraInfo))
                    if parsed is not None:
                        kind, tagged = parsed
                        if tagged:
                            self._anchor_pt = (int(info.pt.x), int(info.pt.y))
                        elif self.on_user_takeover is not None:
                            if kind == "mouse_move":
                                cur = (int(info.pt.x), int(info.pt.y))
                                if self._anchor_pt is None:
                                    self._anchor_pt = cur
                                else:
                                    dx = abs(cur[0] - self._anchor_pt[0])
                                    dy = abs(cur[1] - self._anchor_pt[1])
                                    if (dx + dy) >= self.mouse_takeover_px:
                                        self._anchor_pt = cur
                                        self.on_user_takeover("mouse_move")
                            else:
                                self.on_user_takeover(kind)
                except Exception:
                    pass
            return int(user32.CallNextHookEx(None, n_code, wparam, lparam))

        kb_cb = _HOOKPROC(_kb_proc)
        ms_cb = _HOOKPROC(_ms_proc)
        hmod = kernel32.GetModuleHandleW(None)
        hk_kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_cb, hmod, 0)
        if not hk_kb:
            self.error = f"SetWindowsHookExW(WH_KEYBOARD_LL) failed ({ctypes.get_last_error()})"
            self._ready.set()
            return
        hk_ms = user32.SetWindowsHookExW(WH_MOUSE_LL, ms_cb, hmod, 0)
        if not hk_ms:
            err = ctypes.get_last_error()
            user32.UnhookWindowsHookEx(hk_kb)
            self.error = f"SetWindowsHookExW(WH_MOUSE_LL) failed ({err})"
            self._ready.set()
            return

        self._thread_id = int(kernel32.GetCurrentThreadId())
        self._ready.set()
        try:
            while True:
                res = int(user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if res == 0:
                    break
                if res == -1:
                    self.killswitch.trigger("Global input hook loop failed")
                    break
        finally:
            user32.UnhookWindowsHookEx(hk_kb)
            user32.UnhookWindowsHookEx(hk_ms)
