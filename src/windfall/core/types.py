"""Core immutable/structured data models for Windfall."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Mode = Literal["auto", "dry-run", "background", "drive", "guide"]
VALID_MODES: frozenset[str] = frozenset({"auto", "dry-run", "background", "drive", "guide"})


@dataclass(frozen=True)
class DisplayGeometry:
    """Physical virtual-screen display geometry (DPI-aware pixels)."""

    display_id: int
    x: int
    y: int
    width: int
    height: int
    scale: float = 1.0
    is_primary: bool = False
    device_name: str = ""

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.width, self.height)


@dataclass(frozen=True)
class WindowInfo:
    """Metadata for a visible, uncloaked top-level Win32 window."""

    hwnd: int
    pid: int
    process_name: str
    title: str
    x: int
    y: int
    width: int
    height: int
    creation_time: int = 0
    is_foreground: bool = False

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.width, self.height)


@dataclass
class ElementNode:
    """UI Automation node exposed as #id in the observation table."""

    id: int
    role: str
    name: str = ""
    automation_id: str = ""
    class_name: str = ""
    ancestor_name: str = ""
    hwnd: int = 0
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    is_enabled: bool = True
    is_offscreen: bool = False
    is_password: bool = False
    has_focus: bool = False
    value: str | None = None
    patterns: tuple[str, ...] = ()
    runtime_id: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        # Security invariant: password fields must never expose or retain values.
        if self.is_password:
            self.value = None

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.width, self.height)

    def to_summary(self) -> dict[str, Any]:
        """Serialize safe element metadata for MCP/LLM consumption."""
        return {
            "id": self.id,
            "role": self.role,
            "name": self.name,
            "automation_id": self.automation_id,
            "ancestor_name": self.ancestor_name,
            "rect": [self.x, self.y, self.width, self.height],
            "is_enabled": self.is_enabled,
            "is_password": self.is_password,
            "has_focus": self.has_focus,
            "value": None if self.is_password else self.value,
            "patterns": list(self.patterns),
        }


@dataclass
class Frame:
    """Captured JPEG frame with metadata and capture timestamp."""

    jpeg: bytes
    width: int
    height: int
    timestamp: float
    seq: int = 0
    display_id: int | None = None
    target_pid: int | None = None
    changed: bool = True
    diff_score: float = 1.0
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecResult:
    """Result returned by an OSBackend command execution."""

    ok: bool
    via: str
    detail: str = ""
    error: str | None = None
    released: tuple[str, ...] = ()
    meta: dict[str, Any] = field(default_factory=dict)
