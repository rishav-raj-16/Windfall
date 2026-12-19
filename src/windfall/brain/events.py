"""UI-agnostic real-time agent event stream (foundation for minimal UI & future Skydive orb UI)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Literal

AgentState = Literal[
    "Idle",
    "Listening",
    "Thinking",
    "Working",
    "Speaking",
    "Waiting",
    "Done",
    "Error",
    "Stopped",
]

AgentEventKind = Literal[
    "state",
    "mic_level",
    "transcript",
    "cursor_target",
    "step",
    "reply",
    "error",
]


@dataclass(frozen=True)
class AgentEvent:
    """Immutable real-time event emitted by Windfall's execution & voice engine."""

    kind: AgentEventKind
    state: AgentState = "Idle"
    text: str = ""
    mic_level: float = 0.0
    cursor_xy: tuple[int, int] | None = None
    ok: bool = True
    via: str = ""
    timestamp: float = field(default_factory=time.monotonic)


class AgentEventBus:
    """Thread-safe pub/sub bus decoupling the Windows computer-use engine from any UI shell."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[Callable[[AgentEvent], None]] = []

    def subscribe(self, callback: Callable[[AgentEvent], None]) -> Callable[[], None]:
        """Register an event listener and return an unsubscribe callable."""
        with self._lock:
            self._subscribers.append(callback)

        def _unsub() -> None:
            with self._lock:
                if callback in self._subscribers:
                    self._subscribers.remove(callback)

        return _unsub

    def emit(self, event: AgentEvent) -> None:
        """Broadcast ``event`` to all active subscribers."""
        with self._lock:
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(event)
            except Exception:
                pass
