"""Thread-safe double-Esc kill switch for emergency desktop automation abort."""

from __future__ import annotations

import threading
import time
from typing import Callable


class KillSwitch:
    """Halts all execution when Esc is pressed twice within ``window_s`` seconds."""

    def __init__(self, window_s: float = 1.0) -> None:
        self.window_s = float(window_s)
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._last_esc: float | None = None
        self._reason: str | None = None
        self._listeners: list[Callable[[str], None]] = []
        self._single_esc_listeners: list[Callable[[], None]] = []

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()

    @property
    def reason(self) -> str | None:
        with self._lock:
            return self._reason

    def add_listener(self, callback: Callable[[str], None]) -> None:
        """Register a callback invoked when the kill switch triggers."""
        with self._lock:
            self._listeners.append(callback)

    def add_single_escape_listener(self, callback: Callable[[], None]) -> None:
        """Register a callback invoked on the first Esc press (used to clear screen overlays)."""
        with self._lock:
            self._single_esc_listeners.append(callback)

    def on_escape(self, ts: float | None = None) -> bool:
        """Record an Esc key-down timestamp; returns True if double-Esc triggers stop."""
        now = time.monotonic() if ts is None else float(ts)
        single_listeners: list[Callable[[], None]] = []
        listeners: list[Callable[[str], None]] = []
        triggered = False
        with self._lock:
            if self._last_esc is not None and 0.0 <= (now - self._last_esc) <= self.window_s:
                self._last_esc = None
                triggered = True
                if not self._stopped.is_set():
                    self._reason = "Esc pressed twice"
                    self._stopped.set()
                    listeners = list(self._listeners)
            else:
                self._last_esc = now
                single_listeners = list(self._single_esc_listeners)

        if not triggered:
            for scb in single_listeners:
                try:
                    scb()
                except Exception:
                    pass
            return False

        for cb in listeners:
            try:
                cb("Esc pressed twice")
            except Exception:
                pass
        return True

    def trigger(self, reason: str = "Emergency stop") -> None:
        """Immediately latch the kill switch with the given reason."""
        with self._lock:
            if self._stopped.is_set():
                return
            self._reason = reason
            self._stopped.set()
            listeners = list(self._listeners)

        for cb in listeners:
            try:
                cb(reason)
            except Exception:
                pass

    def reset(self) -> None:
        """Clear the latched stop state so a new session can run."""
        with self._lock:
            self._stopped.clear()
            self._last_esc = None
            self._reason = None
