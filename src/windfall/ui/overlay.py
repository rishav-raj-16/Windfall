"""Transparent, click-through companion HUD with glowing target reticles and capture exclusion."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..core.commands import ActionCommand
from ..core.types import ElementNode, Mode
from ..os_win.dpi import exclude_window_from_capture

CompanionState = Literal[
    "Idle",
    "Listening",
    "Thinking",
    "Working",
    "Waiting",
    "Done",
    "Error",
    "Stopped",
]

_STATE_COLORS: dict[str, str] = {
    "Idle": "#64748b",
    "Listening": "#38bdf8",
    "Thinking": "#a855f7",
    "Working": "#10b981",
    "Waiting": "#f59e0b",
    "Done": "#10b981",
    "Error": "#ef4444",
    "Stopped": "#dc2626",
}


@dataclass(frozen=True)
class OverlayAnnotation:
    """Visual marker drawn on the transparent overlay (never intercepts mouse input)."""

    kind: Literal["point", "box"]
    x: int
    y: int
    width: int = 0
    height: int = 0
    label: str = ""
    color: str = "#38bdf8"
    ttl_s: float = 0.0
    created_at: float = field(default_factory=time.monotonic)


def visual_for_command(
    cmd: ActionCommand,
    target: ElementNode | None,
    mode: Mode,
) -> tuple[OverlayAnnotation | None, str | None]:
    """Build an ``(OverlayAnnotation, caption)`` pair for an executed command."""
    v = cmd.verb
    a = cmd.args
    if v == "say":
        return None, str(a.get("text", "")).strip() or None

    guide_ttl = 0.0 if mode == "guide" else 2.2
    live_col = "#38bdf8" if mode in {"dry-run", "guide"} else "#10b981"

    if v == "point":
        return (
            OverlayAnnotation(
                "point",
                int(a["x"]),
                int(a["y"]),
                label=str(a.get("label", "")),
                color="#38bdf8",
                ttl_s=guide_ttl,
            ),
            None,
        )
    if v == "el_point":
        el: ElementNode = target or a["element"]
        lbl = str(a.get("label", "")).strip() or (el.name or f"#{el.id} {el.role}")
        return (
            OverlayAnnotation(
                "box",
                el.x,
                el.y,
                max(16, el.width),
                max(16, el.height),
                label=lbl,
                color="#38bdf8",
                ttl_s=guide_ttl,
            ),
            None,
        )
    if v in {"el_press", "el_type", "el_focus"}:
        el = target or a["element"]
        tag = f"#{el.id} {el.name or el.role}".strip()
        return (
            OverlayAnnotation(
                "box",
                el.x,
                el.y,
                max(16, el.width),
                max(16, el.height),
                label=tag[:48],
                color=live_col,
                ttl_s=1.8,
            ),
            None,
        )
    if v in {"click", "double", "move"}:
        lbl = "Double Click" if v == "double" else ("Move" if v == "move" else "Click")
        return (
            OverlayAnnotation(
                "point",
                int(a["x"]),
                int(a["y"]),
                label=f"{lbl} ({a['x']}, {a['y']})",
                color=live_col,
                ttl_s=1.6,
            ),
            None,
        )
    if v == "drag":
        return (
            OverlayAnnotation(
                "point",
                int(a["x2"]),
                int(a["y2"]),
                label=f"Drag -> ({a['x2']}, {a['y2']})",
                color="#f59e0b",
                ttl_s=1.8,
            ),
            None,
        )
    return None, None


class CompanionOverlay(QWidget):
    """Frameless click-through HUD displaying Windfall state, captions, and target marks."""

    def __init__(self, geometry: QRect | None = None, parent=None) -> None:
        super().__init__(parent)
        self.state: CompanionState = "Idle"
        self.message: str = ""
        self.caption: str = ""
        self._caption_expires_at: float = 0.0
        self.annotations: list[OverlayAnnotation] = []
        self._affinity_applied = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        if geometry is not None:
            self.setGeometry(geometry)
        else:
            self.resize(1280, 720)

        self._prune_timer = QTimer(self)
        self._prune_timer.setInterval(180)
        self._prune_timer.timeout.connect(self._prune_expired)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._affinity_applied:
            try:
                exclude_window_from_capture(int(self.winId()), exclude=True)
                self._affinity_applied = True
            except Exception:
                pass

    def set_status(self, state: CompanionState, message: str = "") -> None:
        self.state = state
        self.message = message
        self.update()

    def show_caption(self, text: str, *, ttl_s: float = 4.0) -> None:
        self.caption = text.strip()
        self._caption_expires_at = time.monotonic() + max(0.5, float(ttl_s))
        if not self._prune_timer.isActive():
            self._prune_timer.start()
        self.update()

    def add_annotation(self, ann: OverlayAnnotation) -> None:
        self.annotations.append(ann)
        if len(self.annotations) > 24:
            self.annotations = self.annotations[-24:]
        if ann.ttl_s > 0 and not self._prune_timer.isActive():
            self._prune_timer.start()
        self.update()

    def clear_annotations(self) -> None:
        self.annotations.clear()
        self.caption = ""
        self._caption_expires_at = 0.0
        self._prune_timer.stop()
        self.update()

    def _prune_expired(self) -> None:
        now = time.monotonic()
        changed = False
        kept = [a for a in self.annotations if a.ttl_s <= 0 or (now - a.created_at) < a.ttl_s]
        if len(kept) != len(self.annotations):
            self.annotations = kept
            changed = True
        if self.caption and now >= self._caption_expires_at:
            self.caption = ""
            changed = True
        has_transient = any(a.ttl_s > 0 for a in self.annotations) or bool(self.caption)
        if not has_transient:
            self._prune_timer.stop()
        if changed:
            self.update()

    def _draw_pill_label(
        self,
        painter: QPainter,
        text: str,
        anchor_x: int,
        anchor_y: int,
        accent: QColor,
    ) -> None:
        font = QFont("Segoe UI", 9, QFont.Weight.Bold)
        painter.setFont(font)
        fm = QFontMetrics(font)
        tw = min(360, fm.horizontalAdvance(text) + 22)
        th = 26
        px = max(10, min(self.width() - tw - 10, anchor_x))
        py = anchor_y - th - 10
        if py < 56:
            py = min(self.height() - th - 10, anchor_y + 18)
        rect = QRect(px, py, tw, th)
        painter.setPen(QPen(accent, 1.4))
        painter.setBrush(QColor(11, 17, 32, 232))
        painter.drawRoundedRect(rect, 8, 8)
        painter.setPen(QColor("#f8fafc"))
        painter.drawText(
            rect.adjusted(10, 0, -10, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            fm.elidedText(text, Qt.TextElideMode.ElideRight, tw - 20),
        )

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1. Top-right Glass Status Pill
        accent = QColor(_STATE_COLORS.get(self.state, "#38bdf8"))
        badge_text = f"Windfall · {self.state}" + (f" — {self.message}" if self.message else "")
        font_hud = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        painter.setFont(font_hud)
        fm_hud = QFontMetrics(font_hud)
        badge_w = min(480, max(168, fm_hud.horizontalAdvance(badge_text) + 46))
        badge_rect = QRect(max(12, self.width() - badge_w - 18), 16, badge_w, 34)

        painter.setPen(QPen(accent, 1.6))
        painter.setBrush(QColor(11, 17, 32, 228))
        painter.drawRoundedRect(badge_rect, 17, 17)

        halo = QColor(accent.red(), accent.green(), accent.blue(), 75)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(badge_rect.left() + 10, badge_rect.top() + 9, 16, 16)
        painter.setBrush(accent)
        painter.drawEllipse(badge_rect.left() + 14, badge_rect.top() + 13, 8, 8)

        painter.setPen(QColor("#f8fafc"))
        text_rect = badge_rect.adjusted(32, 0, -12, 0)
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            fm_hud.elidedText(badge_text, Qt.TextElideMode.ElideRight, text_rect.width()),
        )

        # 2. Floating 'say' Caption Banner
        if self.caption:
            cap_font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
            painter.setFont(cap_font)
            fm_cap = QFontMetrics(cap_font)
            cap_w = min(640, max(220, fm_cap.horizontalAdvance(self.caption) + 36))
            cap_rect = QRect((self.width() - cap_w) // 2, 60, cap_w, 36)
            painter.setPen(QPen(QColor("#38bdf8"), 1.5))
            painter.setBrush(QColor(11, 17, 32, 236))
            painter.drawRoundedRect(cap_rect, 12, 12)
            painter.setPen(QColor("#e0f2fe"))
            painter.drawText(
                cap_rect.adjusted(14, 0, -14, 0),
                Qt.AlignmentFlag.AlignCenter,
                fm_cap.elidedText(self.caption, Qt.TextElideMode.ElideRight, cap_w - 28),
            )

        # 3. Target Reticles & UIA Bounding Boxes
        ox = self.geometry().left()
        oy = self.geometry().top()
        for ann in self.annotations:
            col = QColor(ann.color)
            lx = ann.x - ox
            ly = ann.y - oy
            if ann.kind == "box" and ann.width > 0 and ann.height > 0:
                # Outer soft glow + crisp inner rounded rectangle
                painter.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 95), 5.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(lx - 1, ly - 1, ann.width + 2, ann.height + 2, 8, 8)

                painter.setPen(QPen(col, 2.2))
                painter.setBrush(QColor(col.red(), col.green(), col.blue(), 36))
                painter.drawRoundedRect(lx, ly, ann.width, ann.height, 7, 7)
                if ann.label:
                    self._draw_pill_label(painter, ann.label, lx, ly, col)
            else:
                # Glowing outer halo + crisp reticle ring + center dot
                painter.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 85), 4.0))
                painter.setBrush(QColor(col.red(), col.green(), col.blue(), 32))
                painter.drawEllipse(lx - 18, ly - 18, 36, 36)

                painter.setPen(QPen(col, 2.2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(lx - 11, ly - 11, 22, 22)

                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(col)
                painter.drawEllipse(lx - 3, ly - 3, 6, 6)
                if ann.label:
                    self._draw_pill_label(painter, ann.label, lx + 12, ly, col)
        painter.end()
