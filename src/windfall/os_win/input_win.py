"""Windows SendInput execution engine with WINDFALL_EVENT_TAG and HeldState tracking."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes

from .displays import cursor_position, virtual_screen_bounds
from .dpi import WINDFALL_EVENT_TAG, ensure_dpi_aware

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


VK_MAP: dict[str, int] = {
    **{ch: ord(ch.upper()) for ch in "abcdefghijklmnopqrstuvwxyz"},
    **{ch: ord(ch) for ch in "0123456789"},
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
    "=": 0xBB,
    "-": 0xBD,
    "[": 0xDB,
    "]": 0xDD,
    "'": 0xDE,
    ";": 0xBA,
    "\\": 0xDC,
    ",": 0xBC,
    "/": 0xBF,
    ".": 0xBE,
    "`": 0xC0,
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "shift": 0xA0,
    "rshift": 0xA1,
    "ctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0xA4,
    "ralt": 0xA5,
    "win": 0x5B,
    "rwin": 0x5C,
    "apps": 0x5D,
    "capslock": 0x14,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "printscreen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "mute": 0xAD,
    "volumedown": 0xAE,
    "volumeup": 0xAF,
}

EXTENDED_VKS: frozenset[int] = frozenset(
    {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0xA3, 0xA5}
)

_MODIFIER_VK_GROUPS: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("shift", (0xA0, 0xA1)),
    ("ctrl", (0xA2, 0xA3)),
    ("alt", (0xA4, 0xA5)),
    ("win", (0x5B, 0x5C)),
)


def normalize_virtual_coords(
    x: float,
    y: float,
    vx: int,
    vy: int,
    vw: int,
    vh: int,
) -> tuple[int, int]:
    """Map physical virtual-screen pixels to SendInput 0..65535 normalized space."""

    def _axis(val: float, origin: int, span: int) -> int:
        if span <= 1:
            return 0
        scaled = round((val - origin) * 65535.0 / (span - 1))
        return max(0, min(65535, int(scaled)))

    return _axis(x, vx, vw), _axis(y, vy, vh)


class HeldState:
    """Tracks keys and mouse buttons held by Windfall so abort/exit always releases them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: list[str] = []
        self._buttons: list[str] = []

    def hold_key(self, key: str) -> None:
        with self._lock:
            if key not in self._keys:
                self._keys.append(key)

    def release_key(self, key: str) -> None:
        with self._lock:
            if key in self._keys:
                self._keys.remove(key)

    def hold_button(self, button: str) -> None:
        with self._lock:
            if button not in self._buttons:
                self._buttons.append(button)

    def release_button(self, button: str) -> None:
        with self._lock:
            if button in self._buttons:
                self._buttons.remove(button)

    def snapshot(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        with self._lock:
            return tuple(self._keys), tuple(self._buttons)

    def release_plan(self) -> tuple[list[str], list[str]]:
        """Return (buttons_to_release, keys_to_release_LIFO) and clear state."""
        with self._lock:
            buttons = list(reversed(self._buttons))
            keys = list(reversed(self._keys))
            self._buttons.clear()
            self._keys.clear()
            return buttons, keys

    def clear(self) -> None:
        with self._lock:
            self._keys.clear()
            self._buttons.clear()


def _mouse_record(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    rec = INPUT()
    rec.type = INPUT_MOUSE
    rec.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, WINDFALL_EVENT_TAG)
    return rec


def _key_record(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    rec = INPUT()
    rec.type = INPUT_KEYBOARD
    rec.ki = KEYBDINPUT(vk, scan, flags, 0, WINDFALL_EVENT_TAG)
    return rec


class Win32InputExecutor:
    """Executes foreground mouse/keyboard commands via Win32 SendInput."""

    def __init__(self, *, smooth: bool = False, glide_ms: int = 125) -> None:
        self.held = HeldState()
        self.smooth = bool(smooth)
        self.glide_ms = max(0, int(glide_ms))

    def _send(self, records: list[INPUT]) -> int:
        if not records:
            return 0
        if sys.platform != "win32":
            return len(records)
        ensure_dpi_aware()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        arr = (INPUT * len(records))(*records)
        sent = int(user32.SendInput(len(records), arr, ctypes.sizeof(INPUT)))
        if sent != len(records):
            err = ctypes.get_last_error()
            raise OSError(err, f"SendInput injected {sent}/{len(records)} records")
        return sent

    def user_holds_modifier(self) -> bool:
        """Return True if the physical user is holding a modifier not held by Windfall."""
        if sys.platform != "win32":
            return False
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        held_keys, _ = self.held.snapshot()
        held_set = {k.lstrip("r") for k in held_keys}
        for name, vks in _MODIFIER_VK_GROUPS:
            if name in held_set:
                continue
            for vk in vks:
                if user32.GetAsyncKeyState(vk) & 0x8000:
                    return True
        return False

    def _move_record(self, x: int, y: int) -> INPUT:
        vx, vy, vw, vh = virtual_screen_bounds()
        nx, ny = normalize_virtual_coords(x, y, vx, vy, vw, vh)
        return _mouse_record(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)

    def glide_to(self, x: int, y: int) -> None:
        """Smoothly animate physical cursor movement with cubic ease-out when ``smooth`` is True."""
        if not self.smooth or self.glide_ms <= 0 or sys.platform != "win32":
            self._send([self._move_record(x, y)])
            return
        try:
            sx, sy = cursor_position()
        except Exception:
            self._send([self._move_record(x, y)])
            return
        dist = abs(x - sx) + abs(y - sy)
        if dist < 18:
            self._send([self._move_record(x, y)])
            return
        steps = min(10, max(4, dist // 90))
        step_sleep = (self.glide_ms / 1000.0) / steps
        for i in range(1, steps + 1):
            t = i / steps
            eased = 1.0 - (1.0 - t) ** 3
            ix = round(sx + (x - sx) * eased)
            iy = round(sy + (y - sy) * eased)
            self._send([self._move_record(ix, iy)])
            if i < steps:
                time.sleep(step_sleep)

    def move(self, x: int, y: int) -> None:
        self.glide_to(x, y)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        down_flag, up_flag = {
            "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
            "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
            "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        }[button]
        if self.smooth:
            self.glide_to(x, y)
            records: list[INPUT] = []
        else:
            records = [self._move_record(x, y)]
        for _ in range(max(1, clicks)):
            records.append(_mouse_record(down_flag))
            records.append(_mouse_record(up_flag))
        self._send(records)

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        if self.smooth:
            self.glide_to(x1, y1)
            self._send([_mouse_record(MOUSEEVENTF_LEFTDOWN)])
        else:
            self._send([self._move_record(x1, y1), _mouse_record(MOUSEEVENTF_LEFTDOWN)])
        self.held.hold_button("left")
        try:
            time.sleep(0.03)
            if self.smooth:
                self.glide_to(x2, y2)
                self._send([_mouse_record(MOUSEEVENTF_LEFTUP)])
            else:
                self._send([self._move_record(x2, y2), _mouse_record(MOUSEEVENTF_LEFTUP)])
        finally:
            self.held.release_button("left")

    def scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        records = [self._move_record(x, y)]
        if dy:
            records.append(_mouse_record(MOUSEEVENTF_WHEEL, data=int(dy * WHEEL_DELTA)))
        if dx:
            records.append(_mouse_record(MOUSEEVENTF_HWHEEL, data=int(dx * WHEEL_DELTA)))
        self._send(records)

    def _vk_for_key(self, key: str) -> int:
        if key in VK_MAP:
            return VK_MAP[key]
        if len(key) == 1 and sys.platform == "win32":
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            hkl = user32.GetKeyboardLayout(0)
            res = int(user32.VkKeyScanExW(ctypes.c_wchar(key), hkl))
            if res != -1:
                return res & 0xFF
        raise ValueError(f"No virtual-key mapping for {key!r}")

    def press(self, keys: list[str]) -> None:
        if self.user_holds_modifier():
            raise RuntimeError("Refused key press while user holds a physical modifier key")
        vks = [self._vk_for_key(k) for k in keys]
        records: list[INPUT] = []
        for vk in vks:
            flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
            records.append(_key_record(vk=vk, flags=flags))
        for vk in reversed(vks):
            flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
            records.append(_key_record(vk=vk, flags=flags))
        self._send(records)

    def hold_key(self, key: str) -> None:
        vk = self._vk_for_key(key)
        flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        self._send([_key_record(vk=vk, flags=flags)])
        self.held.hold_key(key)

    def release_key(self, key: str) -> None:
        vk = self._vk_for_key(key)
        flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
        self._send([_key_record(vk=vk, flags=flags)])
        self.held.release_key(key)

    def hold_mouse(self, button: str = "left") -> None:
        down_flag = {
            "left": MOUSEEVENTF_LEFTDOWN,
            "right": MOUSEEVENTF_RIGHTDOWN,
            "middle": MOUSEEVENTF_MIDDLEDOWN,
        }[button]
        self._send([_mouse_record(down_flag)])
        self.held.hold_button(button)

    def release_mouse(self, button: str = "left") -> None:
        up_flag = {
            "left": MOUSEEVENTF_LEFTUP,
            "right": MOUSEEVENTF_RIGHTUP,
            "middle": MOUSEEVENTF_MIDDLEUP,
        }[button]
        self._send([_mouse_record(up_flag)])
        self.held.release_button(button)

    def type_text(self, text: str) -> None:
        if self.user_holds_modifier():
            raise RuntimeError("Refused typing while user holds a physical modifier key")
        records: list[INPUT] = []
        for ch in text:
            if ch == "\n":
                records.append(_key_record(vk=0x0D))
                records.append(_key_record(vk=0x0D, flags=KEYEVENTF_KEYUP))
                continue
            if ch == "\t":
                records.append(_key_record(vk=0x09))
                records.append(_key_record(vk=0x09, flags=KEYEVENTF_KEYUP))
                continue
            encoded = ch.encode("utf-16-le")
            for idx in range(0, len(encoded), 2):
                unit = int.from_bytes(encoded[idx : idx + 2], "little")
                records.append(_key_record(scan=unit, flags=KEYEVENTF_UNICODE))
                records.append(_key_record(scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        self._send(records)

    def release_all(self) -> tuple[str, ...]:
        """Release every key and mouse button currently held by Windfall."""
        buttons, keys = self.held.release_plan()
        records: list[INPUT] = []
        released: list[str] = []
        up_map = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}
        for btn in buttons:
            if btn in up_map:
                records.append(_mouse_record(up_map[btn]))
                released.append(f"mouse:{btn}")
        for key in keys:
            try:
                vk = self._vk_for_key(key)
                flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
                records.append(_key_record(vk=vk, flags=flags))
                released.append(f"key:{key}")
            except Exception:
                pass
        if records:
            try:
                self._send(records)
            except Exception:
                pass
        return tuple(released)
