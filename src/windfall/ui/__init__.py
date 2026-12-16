"""PySide6 desktop UI package for Windfall (tray, popover, overlay, confirmation pill)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..core.config import WindfallConfig


def is_ui_available() -> tuple[bool, str]:
    """Check whether PySide6 is installed and importable."""
    try:
        import PySide6  # noqa: F401

        return True, "PySide6 ready"
    except Exception:
        return False, "optional extra not installed (pip install -e '.[ui]')"


def launch_ui(config: WindfallConfig | None = None) -> int:
    """Launch the Windfall system tray application."""
    ok, msg = is_ui_available()
    if not ok:
        raise RuntimeError(f"Cannot launch desktop UI: {msg}")
    from .app import launch_ui as _launch

    return _launch(config)


__all__ = ["is_ui_available", "launch_ui"]
