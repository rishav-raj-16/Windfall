"""Ambient screen-edge glow, 60 FPS AI Ghost Cursor (trail + ripples), and target overlay."""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Literal

from PySide6.QtCore import QPointF, QRect, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from ..core.commands import ActionCommand
from ..core.types import ElementNode, Mode
from ..os_win.dpi import exclude_window_from_capture

CompanionState = Literal[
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

_STATE_COLORS: dict[str, str] = {
    "Idle": "#38bdf8",
    "Listening": "#00e5ff",
    "Thinking": "#a855f7",
    "Working": "#10b981",
    "Speaking": "#22d3ee",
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
    color: str = "#00e5ff"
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
    live_col = "#00e5ff" if mode in {"dry-run", "guide"} else "#10b981"

    if v == "point":
        return (
            OverlayAnnotation(
                "point",
                int(a["x"]),
                int(a["y"]),
                label=str(a.get("label", "")),
                color="#00e5ff",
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
                color="#00e5ff",
                ttl_s=guide_ttl,
            ),
            None,
        )
    if v in {"el_press", "el_type", "el_focus"}:
        el = target or a["element"]
        verb_lbl = "Typing" if v == "el_type" else ("Focusing" if v == "el_focus" else "Clicking")
        tag = f"{verb_lbl} {el.name or el.role}".strip()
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
        lbl = "Double-clicking" if v == "double" else ("Moving" if v == "move" else "Clicking")
        return (
            OverlayAnnotation(
                "point",
                int(a["x"]),
                int(a["y"]),
                label=lbl,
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
                label="Dragging",
                color="#f59e0b",
                ttl_s=1.8,
            ),
            None,
        )
    return None, None


class CompanionOverlay(QWidget):
    """Click-through Skydive screen layer: ambient bezel glow, AI Ghost Cursor, and callouts."""

    def __init__(self, geometry: QRect | None = None, parent=None) -> None:
        super().__init__(parent)
        self.state: CompanionState = "Idle"
        self.message: str = ""
        self.caption: str = ""
        self._caption_expires_at: float = 0.0
        self.annotations: list[OverlayAnnotation] = []
        self._affinity_applied = False
        self._phase: float = 0.0

        # 60 FPS AI Ghost Cursor & Click Ripples
        self._cursor_xy: tuple[float, float] | None = None
        self._cursor_target: tuple[float, float] | None = None
        self._cursor_label: str = ""
        self._cursor_color: str = "#00e5ff"
        self._cursor_expires_at: float = 0.0
        self._trail: deque[tuple[float, float]] = deque(maxlen=10)
        self._ripples: list[tuple[float, float, float, str]] = []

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

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)  # 60 FPS smooth cursor glide & bezel breathing
        self._anim_timer.timeout.connect(self._tick_frame)

    def _ensure_animating(self) -> None:
        if not self._anim_timer.isActive():
            self._anim_timer.start()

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
        if state not in {"Idle", "Done", "Stopped"}:
            self._ensure_animating()
        self.update()

    def move_ghost_cursor(
        self,
        screen_x: int,
        screen_y: int,
        *,
        label: str = "",
        color: str = "#10b981",
        ripple: bool = True,
        ttl_s: float = 2.4,
    ) -> None:
        """Animate the dedicated on-screen AI Ghost Cursor to ``(screen_x, screen_y)``."""
        ox = self.geometry().left()
        oy = self.geometry().top()
        tx = float(screen_x - ox)
        ty = float(screen_y - oy)
        if self._cursor_xy is None:
            self._cursor_xy = (tx, ty)
        self._cursor_target = (tx, ty)
        self._cursor_label = label
        self._cursor_color = color
        now = time.monotonic()
        self._cursor_expires_at = now + max(0.6, float(ttl_s))
        if ripple:
            self._ripples.append((tx, ty, now, color))
        self._ensure_animating()
        self.update()

    def show_caption(self, text: str, *, ttl_s: float = 4.0) -> None:
        self.caption = text.strip()
        self._caption_expires_at = time.monotonic() + max(0.5, float(ttl_s))
        self._ensure_animating()
        self.update()

    def add_annotation(self, ann: OverlayAnnotation) -> None:
        self.annotations.append(ann)
        if len(self.annotations) > 24:
            self.annotations = self.annotations[-24:]
        cx = ann.x + (ann.width // 2 if ann.kind == "box" else 0)
        cy = ann.y + (ann.height // 2 if ann.kind == "box" else 0)
        self.move_ghost_cursor(cx, cy, label=ann.label, color=ann.color, ripple=True)
        self._ensure_animating()
        self.update()

    def clear_annotations(self) -> None:
        self.annotations.clear()
        self.caption = ""
        self._caption_expires_at = 0.0
        self._cursor_xy = None
        self._cursor_target = None
        self._trail.clear()
        self._ripples.clear()
        if self.state in {"Idle", "Done", "Stopped"}:
            self._anim_timer.stop()
        self.update()

    def _tick_frame(self) -> None:
        now = time.monotonic()
        self._phase = (self._phase + 0.08) % (math.tau * 4.0)

        # Update Ghost Cursor interpolation & comet trail
        if self._cursor_xy is not None and self._cursor_target is not None:
            if now >= self._cursor_expires_at:
                self._cursor_xy = None
                self._cursor_target = None
                self._trail.clear()
            else:
                cx, cy = self._cursor_xy
                tx, ty = self._cursor_target
                nx = cx + (tx - cx) * 0.30
                ny = cy + (ty - cy) * 0.30
                if abs(nx - cx) + abs(ny - cy) > 0.8:
                    self._trail.append((cx, cy))
                self._cursor_xy = (nx, ny)

        # Prune expired ripples, captions, and transient annotations
        self._ripples = [r for r in self._ripples if (now - r[2]) < 0.60]
        self.annotations = [
            a for a in self.annotations if a.ttl_s <= 0 or (now - a.created_at) < a.ttl_s
        ]
        if self.caption and now >= self._caption_expires_at:
            self.caption = ""

        bezel_active = self.state in {"Listening", "Thinking", "Working", "Speaking", "Waiting"}
        has_transient = (
            bezel_active
            or self._cursor_xy is not None
            or bool(self._ripples)
            or bool(self.caption)
            or any(a.ttl_s > 0 for a in self.annotations)
        )
        if not has_transient:
            self._anim_timer.stop()
        self.update()

    def _draw_bezel_glow(self, painter: QPainter) -> None:
        if self.state not in {"Listening", "Thinking", "Working", "Speaking", "Waiting"}:
            return
        col = QColor(_STATE_COLORS.get(self.state, "#00e5ff"))
        breath = 0.65 + 0.35 * math.sin(self._phase)
        edge_alpha = int(58 * breath)
        band = 18
        w = self.width()
        h = self.height()

        edge_col = QColor(col.red(), col.green(), col.blue(), edge_alpha)
        clear_col = QColor(col.red(), col.green(), col.blue(), 0)

        painter.setPen(Qt.PenStyle.NoPen)

        # Top edge
        g_top = QLinearGradient(0, 0, 0, band)
        g_top.setColorAt(0.0, edge_col)
        g_top.setColorAt(1.0, clear_col)
        painter.setBrush(g_top)
        painter.drawRect(0, 0, w, band)

        # Bottom edge
        g_bot = QLinearGradient(0, h, 0, h - band)
        g_bot.setColorAt(0.0, edge_col)
        g_bot.setColorAt(1.0, clear_col)
        painter.setBrush(g_bot)
        painter.drawRect(0, h - band, w, band)

        # Left edge
        g_left = QLinearGradient(0, 0, band, 0)
        g_left.setColorAt(0.0, edge_col)
        g_left.setColorAt(1.0, clear_col)
        painter.setBrush(g_left)
        painter.drawRect(0, 0, band, h)

        # Right edge
        g_right = QLinearGradient(w, 0, w - band, 0)
        g_right.setColorAt(0.0, edge_col)
        g_right.setColorAt(1.0, clear_col)
        painter.setBrush(g_right)
        painter.drawRect(w - band, 0, band, h)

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
        tw = min(340, fm.horizontalAdvance(text) + 22)
        th = 26
        px = max(12, min(self.width() - tw - 12, anchor_x))
        py = anchor_y + 18
        if py + th > self.height() - 16:
            py = max(16, anchor_y - th - 12)
        rect = QRect(px, py, tw, th)
        painter.setPen(QPen(accent, 1.4))
        painter.setBrush(QColor(8, 13, 26, 234))
        painter.drawRoundedRect(rect, 10, 10)
        painter.setPen(QColor("#f8fafc"))
        painter.drawText(
            rect.adjusted(11, 0, -11, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            fm.elidedText(text, Qt.TextElideMode.ElideRight, tw - 22),
        )

    def _draw_ghost_cursor(self, painter: QPainter, now: float) -> None:
        # 1. Click Ripples
        for rx, ry, t0, hex_col in self._ripples:
            prog = min(1.0, max(0.0, (now - t0) / 0.60))
            rad = 6.0 + 34.0 * (1.0 - (1.0 - prog) ** 2)
            rc = QColor(hex_col)
            alpha = int(215 * (1.0 - prog))
            painter.setPen(QPen(QColor(rc.red(), rc.green(), rc.blue(), alpha), 2.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(rx, ry), rad, rad)

        if self._cursor_xy is None:
            return

        cx, cy = self._cursor_xy
        col = QColor(self._cursor_color)

        # 2. Comet Trail
        n_trail = len(self._trail)
        for idx, (tx, ty) in enumerate(self._trail):
            frac = (idx + 1) / (n_trail + 1)
            r = 2.0 + 3.5 * frac
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(col.red(), col.green(), col.blue(), int(130 * frac)))
            painter.drawEllipse(QPointF(tx, ty), r, r)

        # 3. Radial Cursor Aura + Crisp Glowing Vector Arrow
        aura = QRadialGradient(QPointF(cx + 4, cy + 6), 22.0)
        aura.setColorAt(0.0, QColor(col.red(), col.green(), col.blue(), 125))
        aura.setColorAt(1.0, QColor(col.red(), col.green(), col.blue(), 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(aura)
        painter.drawEllipse(QPointF(cx + 4, cy + 6), 22.0, 22.0)

        arrow = QPainterPath()
        arrow.moveTo(cx, cy)
        arrow.lineTo(cx + 2.0, cy + 19.0)
        arrow.lineTo(cx + 7.2, cy + 14.2)
        arrow.lineTo(cx + 14.5, cy + 15.5)
        arrow.closeSubpath()

        painter.setPen(QPen(QColor("#ffffff"), 1.6))
        painter.setBrush(col)
        painter.drawPath(arrow)

        if self._cursor_label:
            self._draw_pill_label(painter, self._cursor_label, int(cx + 16), int(cy), col)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        now = time.monotonic()

        # 1. Ambient Screen-Edge Diffusion Glow
        self._draw_bezel_glow(painter)

        # 2. Floating 'say' Caption Banner (below the Top-Center Skydive Pill)
        if self.caption:
            cap_font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
            painter.setFont(cap_font)
            fm_cap = QFontMetrics(cap_font)
            cap_w = min(640, max(220, fm_cap.horizontalAdvance(self.caption) + 38))
            cap_rect = QRect((self.width() - cap_w) // 2, 92, cap_w, 36)
            painter.setPen(QPen(QColor("#00e5ff"), 1.5))
            painter.setBrush(QColor(8, 13, 26, 236))
            painter.drawRoundedRect(cap_rect, 18, 18)
            painter.setPen(QColor("#e0f2fe"))
            painter.drawText(
                cap_rect.adjusted(14, 0, -14, 0),
                Qt.AlignmentFlag.AlignCenter,
                fm_cap.elidedText(self.caption, Qt.TextElideMode.ElideRight, cap_w - 28),
            )

        # 3. Target Bounding Boxes & Guide Reticles
        ox = self.geometry().left()
        oy = self.geometry().top()
        for ann in self.annotations:
            col = QColor(ann.color)
            lx = ann.x - ox
            ly = ann.y - oy
            if ann.kind == "box" and ann.width > 0 and ann.height > 0:
                painter.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 95), 4.5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(lx - 1, ly - 1, ann.width + 2, ann.height + 2, 8, 8)

                painter.setPen(QPen(col, 2.0))
                painter.setBrush(QColor(col.red(), col.green(), col.blue(), 28))
                painter.drawRoundedRect(lx, ly, ann.width, ann.height, 7, 7)
            else:
                painter.setPen(QPen(col, 2.0))
                painter.setBrush(QColor(col.red(), col.green(), col.blue(), 28))
                painter.drawEllipse(lx - 12, ly - 12, 24, 24)

        # 4. Dedicated 60 FPS AI Ghost Cursor, Trail & Ripples
        self._draw_ghost_cursor(painter, now)
        painter.end()
