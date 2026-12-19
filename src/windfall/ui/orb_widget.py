"""60 FPS audio-reactive Living Voice Orb and Mini Equalizer Waveform widgets."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

_ORB_PALETTES: dict[str, tuple[str, str]] = {
    "Idle": ("#38bdf8", "#6366f1"),
    "Listening": ("#00e5ff", "#38bdf8"),
    "Thinking": ("#a855f7", "#00e5ff"),
    "Working": ("#10b981", "#38bdf8"),
    "Speaking": ("#22d3ee", "#a855f7"),
    "Waiting": ("#f59e0b", "#fbbf24"),
    "Done": ("#10b981", "#34d399"),
    "Error": ("#ef4444", "#fb7185"),
    "Stopped": ("#ef4444", "#f97316"),
}


class LivingOrbWidget(QWidget):
    """Organic glowing voice & state orb inspired by ambient desktop AI companions."""

    clicked = Signal()

    def __init__(self, diameter: int = 42, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(diameter, diameter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Click to speak or toggle voice")
        self._state: str = "Idle"
        self._target_level: float = 0.0
        self._smooth_level: float = 0.0
        self._phase: float = 0.0

        self._timer = QTimer(self)
        self._timer.setInterval(66)  # 15 FPS idle breathing; 16 ms (60 FPS) when active
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    @property
    def state(self) -> str:
        return self._state

    def set_state(self, state: str) -> None:
        self._state = state if state in _ORB_PALETTES else "Idle"
        fast = self._state != "Idle" or self._smooth_level > 0.02
        target_ms = 16 if fast else 66
        if self._timer.interval() != target_ms:
            self._timer.setInterval(target_ms)
        self.update()

    def set_audio_level(self, level: float) -> None:
        self._target_level = max(0.0, min(1.0, float(level)))
        if self._target_level > 0.02 and self._timer.interval() != 16:
            self._timer.setInterval(16)

    def _tick(self) -> None:
        speed = 0.09 if self._state != "Idle" else 0.035
        if self._state == "Thinking":
            speed = 0.14
        self._phase = (self._phase + speed) % (math.tau * 8.0)

        # Synthesize vocal cadence amplitude while TTS is speaking
        effective_target = self._target_level
        if self._state == "Speaking":
            effective_target = max(
                effective_target,
                0.35 + 0.45 * abs(math.sin(self._phase * 2.1)) * abs(math.cos(self._phase * 1.3)),
            )
        elif self._state in {"Thinking", "Working"}:
            effective_target = max(effective_target, 0.22 + 0.15 * math.sin(self._phase * 1.6))

        self._smooth_level += (effective_target - self._smooth_level) * 0.34
        self._target_level *= 0.85

        if self._state == "Idle" and self._smooth_level < 0.015 and self._timer.interval() != 66:
            self._timer.setInterval(66)
        self.update()

    def _harmonic_path(
        self,
        cx: float,
        cy: float,
        base_r: float,
        amp: float,
        freq_a: int,
        freq_b: int,
        phase_offset: float,
    ) -> QPainterPath:
        pts: list[QPointF] = []
        steps = 40
        for i in range(steps):
            theta = (i / steps) * math.tau
            wave = (
                math.sin(freq_a * theta + self._phase + phase_offset) * 0.6
                + math.cos(freq_b * theta - self._phase * 1.3 + phase_offset) * 0.4
            )
            r = base_r * (1.0 + amp * wave)
            pts.append(QPointF(cx + r * math.cos(theta), cy + r * math.sin(theta)))

        path = QPainterPath()
        if not pts:
            return path
        mid0 = QPointF((pts[-1].x() + pts[0].x()) * 0.5, (pts[-1].y() + pts[0].y()) * 0.5)
        path.moveTo(mid0)
        for i in range(steps):
            curr = pts[i]
            nxt = pts[(i + 1) % steps]
            mid = QPointF((curr.x() + nxt.x()) * 0.5, (curr.y() + nxt.y()) * 0.5)
            path.quadTo(curr, mid)
        path.closeSubpath()
        return path

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        cx, cy = w * 0.5, h * 0.5
        max_r = min(w, h) * 0.48

        primary_hex, secondary_hex = _ORB_PALETTES.get(self._state, _ORB_PALETTES["Idle"])
        c1 = QColor(primary_hex)
        c2 = QColor(secondary_hex)

        breath = 0.5 + 0.5 * math.sin(self._phase)
        energy = min(1.0, self._smooth_level)

        # 1. Outer Atmospheric Halo
        halo_r = max_r * (0.86 + 0.14 * energy + 0.04 * breath)
        halo = QRadialGradient(QPointF(cx, cy), halo_r)
        alpha_outer = int(80 + 135 * energy + (25 * breath if self._state != "Idle" else 0))
        halo.setColorAt(0.0, QColor(c1.red(), c1.green(), c1.blue(), min(240, alpha_outer)))
        halo.setColorAt(0.62, QColor(c2.red(), c2.green(), c2.blue(), min(140, alpha_outer // 2)))
        halo.setColorAt(1.0, QColor(c2.red(), c2.green(), c2.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

        # 2. Organic Harmonic Plasma Lobes
        wave_amp = 0.04 + 0.17 * energy + (0.05 if self._state in {"Thinking", "Speaking"} else 0.0)
        core_r = max_r * (0.50 + 0.14 * energy + 0.03 * breath)

        lobe_back = self._harmonic_path(cx, cy, core_r * 1.12, wave_amp, 3, 4, 1.1)
        p.setBrush(QColor(c2.red(), c2.green(), c2.blue(), 125))
        p.drawPath(lobe_back)

        lobe_mid = self._harmonic_path(cx, cy, core_r * 1.03, wave_amp * 0.85, 4, 3, 2.4)
        p.setBrush(QColor(c1.red(), c1.green(), c1.blue(), 175))
        p.setPen(QPen(QColor(255, 255, 255, 70), 1.0))
        p.drawPath(lobe_mid)

        # 3. Luminous 3D Specular Core
        spec_offset = core_r * 0.24
        core_grad = QRadialGradient(
            QPointF(cx - spec_offset * math.cos(self._phase * 0.5), cy - spec_offset),
            core_r,
        )
        core_grad.setColorAt(0.0, QColor(255, 255, 255, 238))
        core_grad.setColorAt(0.42, QColor(c1.red(), c1.green(), c1.blue(), 235))
        core_grad.setColorAt(1.0, QColor(c2.red(), c2.green(), c2.blue(), 220))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(core_grad)
        p.drawEllipse(QPointF(cx, cy), core_r * 0.84, core_r * 0.84)
        p.end()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class MiniWaveformWidget(QWidget):
    """11-bar fluid audio waveform equalizer rendered inside the floating Skydive pill."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(64, 24)
        self._state: str = "Idle"
        self._level: float = 0.0
        self._smooth: float = 0.0
        self._phase: float = 0.0

        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_state(self, state: str) -> None:
        self._state = state
        self.update()

    def set_audio_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))

    def _tick(self) -> None:
        self._phase = (self._phase + 0.25) % (math.tau * 4.0)
        target = self._level
        if self._state == "Speaking":
            target = max(target, 0.4 + 0.45 * abs(math.sin(self._phase * 1.3)))
        elif self._state in {"Thinking", "Working"}:
            target = max(target, 0.22)
        self._smooth += (target - self._smooth) * 0.38
        self._level *= 0.82
        self.update()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        primary_hex, _ = _ORB_PALETTES.get(self._state, _ORB_PALETTES["Idle"])
        col = QColor(primary_hex)

        bars = 9
        bar_w = 3.2
        gap = 3.6
        total_w = bars * bar_w + (bars - 1) * gap
        start_x = (self.width() - total_w) * 0.5
        mid_y = self.height() * 0.5
        max_h = self.height() - 4.0

        p.setPen(Qt.PenStyle.NoPen)
        for i in range(bars):
            center_weight = 1.0 - abs(i - (bars - 1) * 0.5) / (bars * 0.55)
            ripple = 0.55 + 0.45 * math.sin(self._phase + i * 0.72)
            if self._state == "Idle" and self._smooth < 0.03:
                h = 3.4
                alpha = 95
            else:
                h = max(3.4, max_h * min(1.0, (0.12 + self._smooth * 1.05) * center_weight * ripple))
                alpha = 225
            c = QColor(col.red(), col.green(), col.blue(), alpha)
            p.setBrush(c)
            x = start_x + i * (bar_w + gap)
            p.drawRoundedRect(QRectF(x, mid_y - h * 0.5, bar_w, h), 1.6, 1.6)
        p.end()
