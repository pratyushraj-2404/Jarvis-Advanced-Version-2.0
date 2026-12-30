"""
hud_overlay.py — Next-Gen Spider-Man E.V. Glassmorphism HUD UI (PyQt6).

Components:
  1. FloatingStatusPill      — Always-on-top draggable pill with animated pulsing
                               ring, live waveform, 1-line readout, Visor/Full toggle,
                               Kill Switch badge (Esc x2), and Smart Clipboard quick chips.
  2. CommandCenterDrawer     — Expandable tactical drawer (Ctrl+Space) with feed,
                               text command input, mini psutil telemetry gauges (CPU,
                               RAM, Battery), toggle switches (Voice, Vision, Dry-Run,
                               and SKILL.md plugins), and Kill Switch reset.
  3. VisionReticleOverlay    — Click-through full-screen transparent overlay drawing
                               animated corner-bracket targeting reticles and dark-glass
                               tooltip pills over detected UI elements.
  4. SafetyApprovalCard      — Tier 2 in-HUD approval card with action details, reason,
                               coordinates, Approve (Y) / Deny (N) buttons, and auto-deny
                               countdown.
  5. EvToastBanner           — Non-intrusive HUD toast notification banner (briefing,
                               system spike alerts, scheduler events).
  6. EvHUDManager            — Thread-safe signal facade coordinating all widgets so
                               worker threads never touch Qt directly.
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from PyQt6.QtCore import (
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    pyqtSignal,
    QObject,
)
from PyQt6.QtGui import (
    QColor,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import ui_theme as T


# ── Custom Painted Widgets ───────────────────────────────────────────────────

class PulsingStatusRing(QWidget):
    """Animated circular E.V. pulsing status ring with rotating arc sweep."""

    def __init__(self, parent: Optional[QWidget] = None, size: int = 34):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._state = "IDLE"
        self._phase = 0.0
        self._audio = 0.0

    def set_state(self, state: str) -> None:
        self._state = (state or "IDLE").upper()
        self.update()

    def set_audio_level(self, level: float) -> None:
        self._audio = max(0.0, min(1.0, float(level)))

    def tick(self, dt: float = 0.04) -> None:
        speed = 2.6 if self._state in ("ANALYZING", "THINKING", "ACTING") else 1.5
        self._phase = (self._phase + dt * speed) % (math.pi * 2.0)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = T.get_state_palette(self._state)
        accent = T.hex_to_qcolor(pal.accent)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        base_r = min(self.width(), self.height()) / 2.0 - 4.0
        pulse = 0.5 + 0.5 * math.sin(self._phase * 2.0)

        # Ambient radial glow
        grad = QRadialGradient(cx, cy, base_r + 3.0)
        grad.setColorAt(0.0, T.hex_to_qcolor(pal.accent, int(90 + 60 * pulse)))
        grad.setColorAt(0.7, T.hex_to_qcolor(pal.accent, int(35 + 30 * self._audio)))
        grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawEllipse(QRectF(cx - base_r - 3, cy - base_r - 3, (base_r + 3) * 2, (base_r + 3) * 2))

        # Subtle outer track
        p.setPen(QPen(T.hex_to_qcolor(pal.accent, 60), 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(cx - base_r, cy - base_r, base_r * 2, base_r * 2))

        # Rotating tactical arc
        start_deg = int(math.degrees(self._phase) * 16)
        span_deg = int((110 + 55 * pulse) * 16)
        p.setPen(QPen(accent, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(QRectF(cx - base_r, cy - base_r, base_r * 2, base_r * 2), start_deg, span_deg)

        # Counter-rotating inner micro-arc
        inner_r = base_r * 0.62
        p.setPen(QPen(T.hex_to_qcolor(pal.accent, 180), 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(QRectF(cx - inner_r, cy - inner_r, inner_r * 2, inner_r * 2), -start_deg * 2, int(140 * 16))

        # Core dot
        core_r = 3.0 + pulse * 1.2 + self._audio * 2.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(accent)
        p.drawEllipse(QRectF(cx - core_r, cy - core_r, core_r * 2, core_r * 2))


class AudioWaveformBar(QWidget):
    """Compact live audio waveform reactive to mic/TTS levels."""

    def __init__(self, parent: Optional[QWidget] = None, bars: int = 10):
        super().__init__(parent)
        self._num_bars = bars
        self._level = 0.0
        self._state = "IDLE"
        self._phase = 0.0
        self.setFixedSize(44, 22)

    def set_state(self, state: str) -> None:
        self._state = (state or "IDLE").upper()

    def set_level(self, level: float) -> None:
        self._level = max(0.0, min(1.0, float(level)))

    def tick(self, dt: float = 0.04) -> None:
        self._phase += dt * 7.0
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = T.get_state_palette(self._state)
        color = T.hex_to_qcolor(pal.accent, 230)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)

        w, h = self.width(), self.height()
        gap = 2.0
        bar_w = max(2.0, (w - gap * (self._num_bars - 1)) / self._num_bars)
        active = self._level > 0.02 or self._state in ("LISTENING", "ACTING", "THINKING")
        amp_base = max(0.14, self._level) if active else 0.10

        for i in range(self._num_bars):
            env = math.sin((i + 0.5) / self._num_bars * math.pi)
            wave = 0.5 + 0.5 * math.sin(self._phase + i * 0.85)
            bh = max(3.0, (h - 4) * min(1.0, amp_base * (0.35 + 0.9 * wave) * (0.55 + 0.45 * env)))
            x = i * (bar_w + gap)
            y = (h - bh) / 2.0
            p.drawRoundedRect(QRectF(x, y, bar_w, bh), 1.4, 1.4)


class ToggleSwitch(QWidget):
    """Sleek pill-shaped glassmorphic toggle switch."""

    toggled = pyqtSignal(bool)

    def __init__(self, label: str, checked: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._label = label
        self._checked = bool(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(26)

        row = QHBoxLayout(self)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(8)
        self._lbl = QLabel(label)
        self._lbl.setFont(T.ev_font(9))
        self._lbl.setStyleSheet(f"color: {T.TEXT_PRIMARY}; background: transparent; border: none;")
        row.addWidget(self._lbl, 1)

        self._knob = _SwitchTrack(self._checked)
        row.addWidget(self._knob, 0, Qt.AlignmentFlag.AlignRight)

    def isChecked(self) -> bool:  # noqa: N802
        return self._checked

    def setChecked(self, value: bool, emit: bool = False) -> None:  # noqa: N802
        val = bool(value)
        if val == self._checked:
            return
        self._checked = val
        self._knob.set_checked(val)
        if emit:
            self.toggled.emit(val)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.setChecked(not self._checked, emit=True)
        super().mousePressEvent(event)


class _SwitchTrack(QWidget):
    def __init__(self, checked: bool = False):
        super().__init__()
        self._checked = checked
        self.setFixedSize(36, 18)

    def set_checked(self, checked: bool) -> None:
        self._checked = checked
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = T.hex_to_qcolor(T.CYAN_PRIMARY, 165) if self._checked else QColor(50, 65, 90, 190)
        border = T.hex_to_qcolor(T.CYAN_PRIMARY, 240) if self._checked else QColor(100, 120, 150, 140)
        p.setPen(QPen(border, 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 8.5, 8.5)
        kx = self.width() - 15.5 if self._checked else 2.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF") if self._checked else QColor("#CBD5E1"))
        p.drawEllipse(QRectF(kx, 2.5, 13.0, 13.0))


class MiniTelemetryGauge(QWidget):
    """Compact labeled progress bar for CPU / RAM / Battery."""

    def __init__(self, title: str, accent: str = T.CYAN_SOFT, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._accent = accent
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self._title = QLabel(title)
        self._title.setFont(T.ev_font(8, bold=True))
        self._title.setStyleSheet(f"color: {T.TEXT_SECONDARY};")
        self._value = QLabel("--%")
        self._value.setFont(T.ev_font(8, bold=True, mono=True))
        self._value.setStyleSheet(f"color: {accent};")
        top.addWidget(self._title)
        top.addStretch(1)
        top.addWidget(self._value)
        col.addLayout(top)

        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(6)
        self._update_color(accent)
        col.addWidget(self._bar)

    def _update_color(self, hex_color: str) -> None:
        self._value.setStyleSheet(f"color: {hex_color};")
        self._bar.setStyleSheet(f"""
            QProgressBar {{
                background-color: rgba(15, 23, 42, 220);
                border: 1px solid rgba(56, 189, 248, 55);
                border-radius: 3px;
            }}
            QProgressBar::chunk {{
                background-color: {hex_color};
                border-radius: 2px;
            }}
        """)

    def set_reading(self, percent: Optional[float], suffix: str = "%") -> None:
        if percent is None:
            self._bar.setValue(0)
            self._value.setText("N/A")
            self._update_color(T.TEXT_MUTED)
            return
        pct = max(0, min(100, int(round(percent))))
        self._bar.setValue(pct)
        self._value.setText(f"{pct}{suffix}")
        if pct >= 90 and self._title.text() != "BAT":
            self._update_color(T.CORAL_RED)
        elif pct <= 20 and self._title.text() == "BAT":
            self._update_color(T.CORAL_RED)
        elif pct >= 75 and self._title.text() != "BAT":
            self._update_color(T.AMBER)
        else:
            self._update_color(self._accent)


# ── Interactive On-Screen Vision Overlay ─────────────────────────────────────

@dataclass
class ReticleTarget:
    x: int
    y: int
    w: int = 120
    h: int = 44
    label: str = ""
    color: str = T.CYAN_PRIMARY
    confidence: Optional[float] = None


class VisionReticleOverlay(QWidget):
    """Click-through full-screen overlay drawing animated corner-bracket reticles."""

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._targets: list[ReticleTarget] = []
        self._phase = 0.0
        self._fit_screen()

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(40)
        self._anim_timer.timeout.connect(self._tick)

        self._auto_clear_timer = QTimer(self)
        self._auto_clear_timer.setSingleShot(True)
        self._auto_clear_timer.timeout.connect(self.clear_targets)

    def _fit_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())
        else:
            self.setGeometry(0, 0, 1280, 720)

    def _tick(self) -> None:
        self._phase = (self._phase + 0.12) % (math.pi * 2.0)
        self.update()

    def set_targets(self, targets: list[dict | ReticleTarget], duration_ms: int = 4000) -> None:
        parsed: list[ReticleTarget] = []
        for t in targets:
            if isinstance(t, ReticleTarget):
                parsed.append(t)
            elif isinstance(t, dict):
                parsed.append(ReticleTarget(
                    x=int(t.get("x", 0)),
                    y=int(t.get("y", 0)),
                    w=int(t.get("w", 120)),
                    h=int(t.get("h", 44)),
                    label=str(t.get("label", "")),
                    color=str(t.get("color", T.CYAN_PRIMARY)),
                    confidence=t.get("confidence"),
                ))
        self._targets = parsed
        self._fit_screen()
        if parsed:
            self.show()
            if not self._anim_timer.isActive():
                self._anim_timer.start()
            if duration_ms > 0:
                self._auto_clear_timer.start(duration_ms)
        else:
            self.clear_targets()
        self.update()

    def clear_targets(self) -> None:
        self._targets.clear()
        self._anim_timer.stop()
        self._auto_clear_timer.stop()
        self.hide()
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self._targets:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        breathe = 3.0 * math.sin(self._phase)

        for tgt in self._targets:
            col = T.hex_to_qcolor(tgt.color, 240)
            glow = T.hex_to_qcolor(tgt.color, 65)
            rx = tgt.x - tgt.w / 2.0 - breathe
            ry = tgt.y - tgt.h / 2.0 - breathe
            rw = tgt.w + breathe * 2.0
            rh = tgt.h + breathe * 2.0
            corner = max(10.0, min(20.0, min(rw, rh) * 0.32))

            # Subtle translucent highlight fill
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.hex_to_qcolor(tgt.color, 18))
            p.drawRoundedRect(QRectF(rx, ry, rw, rh), 6.0, 6.0)

            # Soft outer glow corners
            for pen_w, pen_col in ((4.5, glow), (2.0, col)):
                p.setPen(QPen(pen_col, pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.setBrush(Qt.BrushStyle.NoBrush)
                # Top-left
                p.drawLine(int(rx), int(ry), int(rx + corner), int(ry))
                p.drawLine(int(rx), int(ry), int(rx), int(ry + corner))
                # Top-right
                p.drawLine(int(rx + rw), int(ry), int(rx + rw - corner), int(ry))
                p.drawLine(int(rx + rw), int(ry), int(rx + rw), int(ry + corner))
                # Bottom-left
                p.drawLine(int(rx), int(ry + rh), int(rx + corner), int(ry + rh))
                p.drawLine(int(rx), int(ry + rh), int(rx), int(ry + rh - corner))
                # Bottom-right
                p.drawLine(int(rx + rw), int(ry + rh), int(rx + rw - corner), int(ry + rh))
                p.drawLine(int(rx + rw), int(ry + rh), int(rx + rw), int(ry + rh - corner))

            # Center crosshair dot
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QRectF(tgt.x - 2.5, tgt.y - 2.5, 5.0, 5.0))

            # Floating dark-glass tooltip pill
            if tgt.label:
                text = tgt.label
                if tgt.confidence is not None:
                    text += f"  {int(tgt.confidence * 100)}%"
                f = T.ev_font(9, bold=True)
                p.setFont(f)
                fm = p.fontMetrics()
                tw = fm.horizontalAdvance(text) + 18
                th = 24
                tx = max(6.0, min(self.width() - tw - 6.0, rx))
                ty = ry - th - 6.0 if ry > th + 10 else ry + rh + 6.0

                path = QPainterPath()
                path.addRoundedRect(QRectF(tx, ty, tw, th), 10.0, 10.0)
                p.setBrush(QColor(8, 13, 23, 232))
                p.setPen(QPen(col, 1.0))
                p.drawPath(path)

                p.setPen(QColor(T.TEXT_PRIMARY))
                p.drawText(QRectF(tx + 9, ty, tw - 18, th), Qt.AlignmentFlag.AlignVCenter, text)


# ── In-HUD Safety Approval Card (Tier 2) ─────────────────────────────────────

class SafetyApprovalCard(QWidget):
    """Floating Tier 2 approval card with Y/N buttons and auto-deny countdown."""

    resolved = pyqtSignal(str, bool)

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(360)

        self._request_id = ""
        self._remaining = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        self._card = QFrame()
        self._card.setObjectName("evApprovalCard")
        self._card.setStyleSheet(T.approval_card_stylesheet())
        outer.addWidget(self._card)

        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        self._badge = QLabel("⚠ TIER 2 APPROVAL")
        self._badge.setFont(T.ev_font(9, bold=True))
        self._badge.setStyleSheet(f"color: {T.CORAL_RED};")
        self._countdown_lbl = QLabel("Auto-deny: 15s")
        self._countdown_lbl.setFont(T.ev_font(8, bold=True, mono=True))
        self._countdown_lbl.setStyleSheet(f"color: {T.AMBER};")
        hdr.addWidget(self._badge)
        hdr.addStretch(1)
        hdr.addWidget(self._countdown_lbl)
        lay.addLayout(hdr)

        self._action_lbl = QLabel("Action: —")
        self._action_lbl.setFont(T.ev_font(10, bold=True))
        self._action_lbl.setWordWrap(True)
        lay.addWidget(self._action_lbl)

        self._reason_lbl = QLabel("Reason: —")
        self._reason_lbl.setFont(T.ev_font(9))
        self._reason_lbl.setStyleSheet(f"color: {T.TEXT_SECONDARY};")
        self._reason_lbl.setWordWrap(True)
        lay.addWidget(self._reason_lbl)

        self._coords_lbl = QLabel("Target: —")
        self._coords_lbl.setFont(T.ev_font(8, mono=True))
        self._coords_lbl.setStyleSheet(f"color: {T.CYAN_SOFT};")
        lay.addWidget(self._coords_lbl)

        btns = QHBoxLayout()
        self._deny_btn = QPushButton("Deny (N)")
        self._deny_btn.setObjectName("evDenyBtn")
        self._deny_btn.clicked.connect(lambda: self._finish(False))
        self._approve_btn = QPushButton("Approve (Y)")
        self._approve_btn.setObjectName("evApproveBtn")
        self._approve_btn.clicked.connect(lambda: self._finish(True))
        btns.addStretch(1)
        btns.addWidget(self._deny_btn)
        btns.addWidget(self._approve_btn)
        lay.addLayout(btns)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_tick)

        QShortcut(QKeySequence("Y"), self, activated=lambda: self._finish(True))
        QShortcut(QKeySequence("N"), self, activated=lambda: self._finish(False))

    def present(self, request_id: str, action: str, reason: str, coords: str,
                timeout_s: int = 15, risk_label: str = "TIER 2") -> None:
        self._request_id = request_id
        self._remaining = max(3, int(timeout_s))
        self._badge.setText(f"⚠ {risk_label.upper()} APPROVAL")
        self._action_lbl.setText(f"Action: {action}")
        self._reason_lbl.setText(f"Reason: {reason}")
        self._coords_lbl.setText(f"Target: {coords}")
        self._countdown_lbl.setText(f"Auto-deny: {self._remaining}s")
        self.adjustSize()

        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.right() - self.width() - 24, geo.top() + 86)

        self.show()
        self.raise_()
        self._timer.start()

    def _on_tick(self) -> None:
        self._remaining -= 1
        self._countdown_lbl.setText(f"Auto-deny: {max(0, self._remaining)}s")
        if self._remaining <= 0:
            self._finish(False)

    def _finish(self, approved: bool) -> None:
        self._timer.stop()
        rid = self._request_id
        self._request_id = ""
        self.hide()
        if rid:
            self.resolved.emit(rid, approved)


# ── Concierge Booking Summary Card (Tier 3 Payment Lock) ─────────────────────

class BookingSummaryCard(QWidget):
    """Sleek HUD summary card shown once a food cart or cab ride is staged."""

    finish_manually_clicked = pyqtSignal(str)  # checkout URL / provider label

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(385)
        self._checkout_url = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        self._card = QFrame()
        self._card.setObjectName("evBookingCard")
        self._card.setStyleSheet(T.booking_card_stylesheet())
        outer.addWidget(self._card)

        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        self._title_lbl = QLabel("CONCIERGE • STAGED FOR CHECKOUT")
        self._title_lbl.setFont(T.ev_font(9, bold=True))
        self._title_lbl.setStyleSheet(f"color: {T.EMERALD};")
        self._mode_lbl = QLabel("DRY-RUN")
        self._mode_lbl.setFont(T.ev_font(8, bold=True, mono=True))
        self._mode_lbl.setStyleSheet(f"color: {T.AMBER};")
        hdr.addWidget(self._title_lbl)
        hdr.addStretch(1)
        hdr.addWidget(self._mode_lbl)
        lay.addLayout(hdr)

        # Key details grid
        self._provider_lbl = QLabel("Provider: —")
        self._provider_lbl.setFont(T.ev_font(10, bold=True))
        self._item_lbl = QLabel("Item / Ride Tier: —")
        self._item_lbl.setFont(T.ev_font(9))
        self._item_lbl.setWordWrap(True)
        self._route_lbl = QLabel("")
        self._route_lbl.setFont(T.ev_font(8))
        self._route_lbl.setStyleSheet(f"color: {T.TEXT_SECONDARY};")
        self._route_lbl.setWordWrap(True)
        lay.addWidget(self._provider_lbl)
        lay.addWidget(self._item_lbl)
        lay.addWidget(self._route_lbl)

        # Fare + ETA highlight row
        metrics = QHBoxLayout()
        self._fare_lbl = QLabel("₹0")
        self._fare_lbl.setFont(T.ev_font(14, bold=True, mono=True))
        self._fare_lbl.setStyleSheet(f"color: {T.CYAN_PRIMARY};")
        self._eta_lbl = QLabel("ETA: —")
        self._eta_lbl.setFont(T.ev_font(10, bold=True))
        self._eta_lbl.setStyleSheet(f"color: {T.EMERALD};")
        metrics.addWidget(self._fare_lbl)
        metrics.addStretch(1)
        metrics.addWidget(self._eta_lbl)
        lay.addLayout(metrics)

        # Comparison preview
        self._comp_box = QFrame()
        self._comp_box.setObjectName("evBookingComparison")
        comp_lay = QVBoxLayout(self._comp_box)
        comp_lay.setContentsMargins(8, 6, 8, 6)
        self._comp_lbl = QLabel("")
        self._comp_lbl.setFont(T.ev_font(8, mono=True))
        self._comp_lbl.setStyleSheet(f"color: {T.TEXT_SECONDARY};")
        self._comp_lbl.setWordWrap(True)
        comp_lay.addWidget(self._comp_lbl)
        lay.addWidget(self._comp_box)

        # Tier 3 Payment & Booking Firewall strip
        lock_strip = QFrame()
        lock_strip.setObjectName("evBookingLockStrip")
        lock_lay = QHBoxLayout(lock_strip)
        lock_lay.setContentsMargins(8, 5, 8, 5)
        lock_txt = QLabel("TIER 3 HARD LOCK: UPI, OTP, Payment & Final Confirm Blocked")
        lock_txt.setFont(T.ev_font(8, bold=True))
        lock_txt.setStyleSheet(f"color: {T.CORAL_SOFT};")
        lock_txt.setWordWrap(True)
        lock_lay.addWidget(lock_txt)
        lay.addWidget(lock_strip)

        # Action buttons
        btns = QHBoxLayout()
        dismiss_btn = QPushButton("Dismiss")
        dismiss_btn.setObjectName("evDismissBtn")
        dismiss_btn.clicked.connect(self.hide)
        self._checkout_btn = QPushButton("Finish Checkout Manually")
        self._checkout_btn.setObjectName("evCheckoutBtn")
        self._checkout_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._checkout_btn.clicked.connect(self._on_finish_manually)
        btns.addWidget(dismiss_btn)
        btns.addStretch(1)
        btns.addWidget(self._checkout_btn)
        lay.addLayout(btns)

    def present(self, summary: dict) -> None:
        provider = str(summary.get("provider", "Provider"))
        item_or_tier = str(summary.get("item_or_tier", "Selection"))
        fare_inr = summary.get("estimated_fare_inr", 0)
        eta = str(summary.get("eta", "N/A"))
        route = str(summary.get("route", ""))
        comparisons = list(summary.get("comparisons") or [])
        dry_run = bool(summary.get("dry_run", True))
        self._checkout_url = str(summary.get("checkout_url", "") or "")
        category = str(summary.get("category", "BOOKING")).upper()

        self._title_lbl.setText(f"{category} • STAGED FOR CHECKOUT")
        self._mode_lbl.setText("DRY-RUN" if dry_run else "LIVE BROWSER PAUSED")
        self._provider_lbl.setText(f"Provider: {provider}")
        self._item_lbl.setText(f"Item / Tier: {item_or_tier}")
        self._route_lbl.setText(route)
        self._route_lbl.setVisible(bool(route))
        self._fare_lbl.setText(f"Est. ₹{fare_inr}")
        self._eta_lbl.setText(f"ETA: {eta}")

        if comparisons:
            lines = []
            for row in comparisons[:4]:
                p_name = row.get("provider", "?")
                label = row.get("label", "")
                price = row.get("fare_inr", "?")
                r_eta = row.get("eta", "")
                extra = f" • {row['extra']}" if row.get("extra") else ""
                lines.append(f"• {p_name} ({label}): ₹{price} | {r_eta}{extra}")
            self._comp_lbl.setText("\n".join(lines))
            self._comp_box.setVisible(True)
        else:
            self._comp_box.setVisible(False)

        self.adjustSize()
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.right() - self.width() - 24, geo.top() + 86)

        self.show()
        self.raise_()

    def _on_finish_manually(self) -> None:
        self.finish_manually_clicked.emit(self._checkout_url)
        self.hide()


# ── HUD Toast Banner ─────────────────────────────────────────────────────────

class EvToastBanner(QWidget):
    """Non-blocking glass toast notification for briefings, scheduler, & alerts."""

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedWidth(350)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        self._frame = QFrame()
        self._frame.setObjectName("evToast")
        self._frame.setStyleSheet(T.toast_stylesheet(T.CYAN_PRIMARY))
        outer.addWidget(self._frame)

        lay = QVBoxLayout(self._frame)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        self._title_lbl = QLabel("E.V. BRIEFING")
        self._title_lbl.setFont(T.ev_font(9, bold=True))
        self._title_lbl.setStyleSheet(f"color: {T.CYAN_PRIMARY};")
        close_btn = QPushButton("×")
        close_btn.setFixedSize(20, 20)
        close_btn.setStyleSheet(
            f"background: transparent; border: none; color: {T.TEXT_SECONDARY}; font-size: 14px;"
        )
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(self._title_lbl)
        hdr.addStretch(1)
        hdr.addWidget(close_btn)
        lay.addLayout(hdr)

        self._body_lbl = QLabel("")
        self._body_lbl.setFont(T.ev_font(9))
        self._body_lbl.setStyleSheet(f"color: {T.TEXT_PRIMARY};")
        self._body_lbl.setWordWrap(True)
        lay.addWidget(self._body_lbl)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)

        self._fade = QPropertyAnimation(self, b"windowOpacity")
        self._fade.setDuration(240)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)

    def show_toast(self, title: str, message: str, accent: str = T.CYAN_PRIMARY,
                   duration_ms: int = 6500) -> None:
        self._frame.setStyleSheet(T.toast_stylesheet(accent))
        self._title_lbl.setStyleSheet(f"color: {accent};")
        self._title_lbl.setText(title.upper())
        self._body_lbl.setText(message)
        self.adjustSize()

        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.right() - self.width() - 24, geo.bottom() - self.height() - 24)

        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self._fade.stop()
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()
        self._hide_timer.start(duration_ms)


# ── Floating Compact Status Pill ─────────────────────────────────────────────

class FloatingStatusPill(QWidget):
    """Draggable always-on-top compact pill with pulsing ring, waveform, and quick actions."""

    drawer_requested = pyqtSignal()
    visor_toggled = pyqtSignal(bool)
    kill_clicked = pyqtSignal()
    clipboard_action_chosen = pyqtSignal(str, str)  # (action, text)

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._drag_pos: Optional[QPoint] = None
        self._visor_mode = False
        self._clip_text = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        self._pill = QFrame()
        self._pill.setObjectName("evPill")
        self._pill.setStyleSheet(T.pill_stylesheet(T.CYAN_PRIMARY, 24))
        outer.addWidget(self._pill)

        row = QHBoxLayout(self._pill)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(8)

        self.ring = PulsingStatusRing(size=34)
        row.addWidget(self.ring)

        self.waveform = AudioWaveformBar(bars=10)
        row.addWidget(self.waveform)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(0)
        self._state_lbl = QLabel("E.V. READY")
        self._state_lbl.setFont(T.ev_font(8, bold=True))
        self._state_lbl.setStyleSheet(f"color: {T.CYAN_PRIMARY};")
        self._status_lbl = QLabel("All systems nominal • Ctrl+Space")
        self._status_lbl.setFont(T.ev_font(9))
        self._status_lbl.setStyleSheet(f"color: {T.TEXT_PRIMARY};")
        self._status_lbl.setMaximumWidth(250)
        text_col.addWidget(self._state_lbl)
        text_col.addWidget(self._status_lbl)
        row.addLayout(text_col, 1)

        self._kill_badge = QPushButton("Esc×2")
        self._kill_badge.setToolTip("Double-Escape Kill Switch — click to stop all agent loops")
        self._kill_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self._kill_badge.setStyleSheet(f"""
            QPushButton {{
                background-color: rgba(255, 82, 82, 42);
                border: 1px solid {T.CORAL_RED};
                border-radius: 9px;
                color: #FCA5A5;
                font-size: 9px;
                font-weight: 700;
                padding: 3px 7px;
            }}
            QPushButton:hover {{ background-color: rgba(255, 82, 82, 85); }}
        """)
        self._kill_badge.clicked.connect(self.kill_clicked.emit)
        row.addWidget(self._kill_badge)

        self._visor_btn = QPushButton("V")
        self._visor_btn.setToolTip("Toggle Minimal Visor / Full HUD Mode")
        self._visor_btn.setFixedSize(24, 24)
        self._visor_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._visor_btn.setStyleSheet(T.chip_button_css(T.CYAN_SOFT))
        self._visor_btn.clicked.connect(self._toggle_visor)
        row.addWidget(self._visor_btn)

        self._expand_btn = QPushButton("▾")
        self._expand_btn.setToolTip("Toggle Command Center Drawer (Ctrl+Space)")
        self._expand_btn.setFixedSize(24, 24)
        self._expand_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._expand_btn.setStyleSheet(T.chip_button_css(T.CYAN_PRIMARY))
        self._expand_btn.clicked.connect(self.drawer_requested.emit)
        row.addWidget(self._expand_btn)

        # Smart Clipboard Quick Action bar (hidden until Ctrl+Shift+E triggers)
        self._clip_bar = QFrame()
        self._clip_bar.setObjectName("evPill")
        self._clip_bar.setStyleSheet(T.pill_stylesheet(T.CYAN_SOFT, 14))
        clip_row = QHBoxLayout(self._clip_bar)
        clip_row.setContentsMargins(10, 6, 10, 6)
        clip_row.setSpacing(6)
        self._clip_preview = QLabel("Clipboard:")
        self._clip_preview.setFont(T.ev_font(8, bold=True))
        self._clip_preview.setStyleSheet(f"color: {T.CYAN_SOFT};")
        clip_row.addWidget(self._clip_preview)
        for label in ("Explain", "Fix Error", "Summarize", "Translate"):
            btn = QPushButton(label)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(T.chip_button_css(T.CYAN_PRIMARY))
            btn.clicked.connect(lambda _=False, a=label: self._emit_clip_action(a))
            clip_row.addWidget(btn)
        x_btn = QPushButton("×")
        x_btn.setFixedSize(20, 20)
        x_btn.setStyleSheet(f"background: transparent; border: none; color: {T.TEXT_SECONDARY};")
        x_btn.clicked.connect(self._clip_bar.hide)
        clip_row.addWidget(x_btn)
        self._clip_bar.hide()
        outer.addWidget(self._clip_bar)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(40)
        self._anim_timer.timeout.connect(self._tick)
        self._anim_timer.start()

        self._fade = QPropertyAnimation(self, b"windowOpacity")
        self._fade.setDuration(220)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._place_default()

    def _place_default(self) -> None:
        self.adjustSize()
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.center().x() - self.width() // 2, geo.top() + 18)

    def _tick(self) -> None:
        self.ring.tick(0.04)
        self.waveform.tick(0.04)

    def _toggle_visor(self) -> None:
        self.set_visor_mode(not self._visor_mode)
        self.visor_toggled.emit(self._visor_mode)

    def set_visor_mode(self, minimal: bool) -> None:
        self._visor_mode = bool(minimal)
        self.waveform.setVisible(not self._visor_mode)
        self._status_lbl.setVisible(not self._visor_mode)
        self._kill_badge.setVisible(not self._visor_mode)
        self._visor_btn.setText("F" if self._visor_mode else "V")
        self.adjustSize()

    def is_visor_mode(self) -> bool:
        return self._visor_mode

    def set_state(self, state: str, status_text: str = "") -> None:
        pal = T.get_state_palette(state)
        self._pill.setStyleSheet(T.pill_stylesheet(pal.accent, 24))
        self._state_lbl.setText(pal.label)
        self._state_lbl.setStyleSheet(f"color: {pal.accent};")
        self.ring.set_state(pal.name)
        self.waveform.set_state(pal.name)
        if status_text:
            clean = status_text.replace("\n", " ").strip()
            self._status_lbl.setText(clean[:46] + ("…" if len(clean) > 46 else ""))

    def set_audio_level(self, level: float) -> None:
        self.ring.set_audio_level(level)
        self.waveform.set_level(level)

    def show_clipboard_actions(self, text: str) -> None:
        self._clip_text = text or ""
        snippet = self._clip_text.replace("\n", " ").strip()[:24]
        self._clip_preview.setText(f'"{snippet}…"' if len(self._clip_text) > 24 else f'"{snippet}"')
        self._clip_bar.show()
        self.adjustSize()

    def _emit_clip_action(self, action: str) -> None:
        self._clip_bar.hide()
        self.adjustSize()
        self.clipboard_action_chosen.emit(action, self._clip_text)

    def fade_in(self) -> None:
        self.setWindowOpacity(0.0)
        self.show()
        self._fade.stop()
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()

    # Smooth dragging
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_pos = None
        super().mouseReleaseEvent(event)


# ── Expandable Command Center Drawer ─────────────────────────────────────────

class CommandCenterDrawer(QWidget):
    """Glassmorphic tactical drawer toggled via Ctrl+Space or pill button."""

    command_submitted = pyqtSignal(str)
    voice_toggled = pyqtSignal(bool)
    vision_toggled = pyqtSignal(bool)
    dry_run_toggled = pyqtSignal(bool)
    skill_toggled = pyqtSignal(str, bool)
    kill_triggered = pyqtSignal()
    kill_reset = pyqtSignal()

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(440)
        self._target_height = 510
        self._skill_switches: dict[str, ToggleSwitch] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        self._root = QFrame()
        self._root.setObjectName("evDrawer")
        self._root.setStyleSheet(T.drawer_stylesheet(T.CYAN_PRIMARY))
        outer.addWidget(self._root)

        lay = QVBoxLayout(self._root)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("JARVIS ADVANCED  •  E.V. COMMAND CENTER")
        title.setFont(T.ev_font(9, bold=True))
        title.setStyleSheet(f"color: {T.CYAN_PRIMARY}; letter-spacing: 1px;")
        self._kill_btn = QPushButton("KILL SWITCH (Esc×2)")
        self._kill_btn.setObjectName("evKillBadge")
        self._kill_btn.clicked.connect(self.kill_triggered.emit)
        hdr.addWidget(title)
        hdr.addStretch(1)
        hdr.addWidget(self._kill_btn)
        lay.addLayout(hdr)

        # Telemetry bar (CPU / RAM / Battery)
        tel_box = QFrame()
        tel_box.setObjectName("evSubPanel")
        tel_lay = QHBoxLayout(tel_box)
        tel_lay.setContentsMargins(10, 8, 10, 8)
        tel_lay.setSpacing(12)
        self.cpu_gauge = MiniTelemetryGauge("CPU", T.CYAN_PRIMARY)
        self.ram_gauge = MiniTelemetryGauge("RAM", T.VIOLET)
        self.bat_gauge = MiniTelemetryGauge("BAT", T.EMERALD)
        tel_lay.addWidget(self.cpu_gauge)
        tel_lay.addWidget(self.ram_gauge)
        tel_lay.addWidget(self.bat_gauge)
        lay.addWidget(tel_box)

        # Tactical feed
        self._feed = QTextEdit()
        self._feed.setObjectName("evFeed")
        self._feed.setReadOnly(True)
        self._feed.setMinimumHeight(145)
        lay.addWidget(self._feed, 1)

        # Input row
        inp_row = QHBoxLayout()
        inp_row.setSpacing(6)
        self._input = QLineEdit()
        self._input.setObjectName("evInput")
        self._input.setPlaceholderText("Command, RAG query, or task… (Enter)")
        self._input.returnPressed.connect(self._send)
        send_btn = QPushButton("Send")
        send_btn.setObjectName("evAccentBtn")
        send_btn.clicked.connect(self._send)
        inp_row.addWidget(self._input, 1)
        inp_row.addWidget(send_btn)
        lay.addLayout(inp_row)

        # Toggle switches panel (Core + SKILL.md plugins)
        sw_box = QFrame()
        sw_box.setObjectName("evSubPanel")
        sw_lay = QVBoxLayout(sw_box)
        sw_lay.setContentsMargins(10, 8, 10, 8)
        sw_lay.setSpacing(4)

        sec_lbl = QLabel("SUBSYSTEMS & SKILL.MD PLUGINS")
        sec_lbl.setFont(T.ev_font(8, bold=True))
        sec_lbl.setStyleSheet(f"color: {T.TEXT_SECONDARY};")
        sw_lay.addWidget(sec_lbl)

        self.voice_switch = ToggleSwitch("Voice Loop (faster-whisper + Kokoro)", True)
        self.voice_switch.toggled.connect(self.voice_toggled.emit)
        self.vision_switch = ToggleSwitch("Screen Vision (Skydive 1280×720)", True)
        self.vision_switch.toggled.connect(self.vision_toggled.emit)
        self.dry_run_switch = ToggleSwitch("Dry-Run Safe Mode (no real clicks)", True)
        self.dry_run_switch.toggled.connect(self.dry_run_toggled.emit)
        sw_lay.addWidget(self.voice_switch)
        sw_lay.addWidget(self.vision_switch)
        sw_lay.addWidget(self.dry_run_switch)

        # Dynamic skills container
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(92)
        self._skills_host = QWidget()
        self._skills_host.setStyleSheet("background: transparent;")
        self._skills_layout = QVBoxLayout(self._skills_host)
        self._skills_layout.setContentsMargins(0, 2, 0, 2)
        self._skills_layout.setSpacing(2)
        self._skills_layout.addStretch(1)
        scroll.setWidget(self._skills_host)
        sw_lay.addWidget(scroll)
        lay.addWidget(sw_box)

        # Bottom utility bar
        foot = QHBoxLayout()
        self._reset_btn = QPushButton("Reset Kill Switch")
        self._reset_btn.clicked.connect(self.kill_reset.emit)
        hint = QLabel("Ctrl+Space toggle  •  Ctrl+Shift+E clipboard")
        hint.setFont(T.ev_font(8))
        hint.setStyleSheet(f"color: {T.TEXT_MUTED};")
        foot.addWidget(self._reset_btn)
        foot.addStretch(1)
        foot.addWidget(hint)
        lay.addLayout(foot)

        self._anim = QPropertyAnimation(self, b"windowOpacity")
        self._anim.setDuration(200)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.resize(440, self._target_height)

    def _send(self) -> None:
        text = self._input.text().strip()
        if not text:
            return
        self._input.clear()
        self.append_feed("YOU", text, T.CYAN_SOFT)
        self.command_submitted.emit(text)

    def set_state(self, state: str) -> None:
        pal = T.get_state_palette(state)
        self._root.setStyleSheet(T.drawer_stylesheet(pal.accent))

    def append_feed(self, tag: str, message: str, color: str = T.TEXT_PRIMARY) -> None:
        stamp = time.strftime("%H:%M:%S")
        safe = (
            str(message)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\n", "<br>")
        )
        self._feed.append(
            f'<span style="color:{T.TEXT_MUTED};">[{stamp}]</span> '
            f'<b style="color:{color};">{tag}:</b> '
            f'<span style="color:{T.TEXT_PRIMARY};">{safe}</span>'
        )
        sb = self._feed.verticalScrollBar()
        sb.setValue(sb.maximum())

    def update_telemetry(self, cpu: Optional[float], ram: Optional[float],
                         battery: Optional[float]) -> None:
        self.cpu_gauge.set_reading(cpu)
        self.ram_gauge.set_reading(ram)
        self.bat_gauge.set_reading(battery)

    def set_skills(self, skills: list[dict]) -> None:
        """Populate SKILL.md plugin toggle switches."""
        while self._skills_layout.count() > 0:
            item = self._skills_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._skill_switches.clear()

        for skill in skills:
            name = str(skill.get("name", "unknown"))
            desc = str(skill.get("description", ""))
            enabled = bool(skill.get("enabled", True))
            sw = ToggleSwitch(f"Skill: {name}", checked=enabled)
            if desc:
                sw.setToolTip(desc)
            sw.toggled.connect(lambda val, n=name: self.skill_toggled.emit(n, val))
            self._skill_switches[name] = sw
            self._skills_layout.addWidget(sw)
        self._skills_layout.addStretch(1)

    def toggle_near(self, anchor_rect: QRect) -> bool:
        if self.isVisible():
            self.hide()
            return False
        self.show_near(anchor_rect)
        return True

    def show_near(self, anchor_rect: QRect) -> None:
        screen = QGuiApplication.primaryScreen()
        x = anchor_rect.center().x() - self.width() // 2
        y = anchor_rect.bottom() + 6
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 10, min(geo.right() - self.width() - 10, x))
            if y + self._target_height > geo.bottom() - 10:
                y = max(geo.top() + 10, anchor_rect.top() - self._target_height - 6)
        self.setGeometry(x, y, self.width(), self._target_height)
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self.activateWindow()
        self._input.setFocus()
        self._anim.stop()
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()


# ── Thread-Safe HUD Facade ───────────────────────────────────────────────────

class EvHUDManager(QObject):
    """Thread-safe controller bridging background agents to the PyQt6 E.V. HUD."""

    _state_sig = pyqtSignal(str, str)
    _feed_sig = pyqtSignal(str, str, str)
    _audio_sig = pyqtSignal(float)
    _telemetry_sig = pyqtSignal(object, object, object)
    _targets_sig = pyqtSignal(object, int)
    _clear_targets_sig = pyqtSignal()
    _toast_sig = pyqtSignal(str, str, str, int)
    _clipboard_sig = pyqtSignal(str)
    _skills_sig = pyqtSignal(object)
    _approval_sig = pyqtSignal(str, str, str, str, int, str)
    _booking_sig = pyqtSignal(object)
    _drawer_toggle_sig = pyqtSignal()
    _visor_sig = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.pill = FloatingStatusPill()
        self.drawer = CommandCenterDrawer()
        self.reticle = VisionReticleOverlay()
        self.approval_card = SafetyApprovalCard()
        self.booking_card = BookingSummaryCard()
        self.toast = EvToastBanner()

        self._approval_lock = threading.Lock()
        self._pending_approvals: dict[str, tuple[threading.Event, list[bool]]] = {}
        self._seq = 0

        # Callbacks set by main.py / ev_core.py
        self.on_command: Optional[Callable[[str], None]] = None
        self.on_voice_toggle: Optional[Callable[[bool], None]] = None
        self.on_vision_toggle: Optional[Callable[[bool], None]] = None
        self.on_dry_run_toggle: Optional[Callable[[bool], None]] = None
        self.on_skill_toggle: Optional[Callable[[str, bool], None]] = None
        self.on_clipboard_action: Optional[Callable[[str, str], None]] = None
        self.on_finish_checkout: Optional[Callable[[str], None]] = None
        self.on_kill: Optional[Callable[[], None]] = None
        self.on_kill_reset: Optional[Callable[[], None]] = None

        # Connect thread-safe signals
        self._state_sig.connect(self._on_state)
        self._feed_sig.connect(self.drawer.append_feed)
        self._audio_sig.connect(self.pill.set_audio_level)
        self._telemetry_sig.connect(self.drawer.update_telemetry)
        self._targets_sig.connect(self.reticle.set_targets)
        self._clear_targets_sig.connect(self.reticle.clear_targets)
        self._toast_sig.connect(self.toast.show_toast)
        self._clipboard_sig.connect(self._on_clipboard)
        self._skills_sig.connect(self.drawer.set_skills)
        self._approval_sig.connect(self.approval_card.present)
        self._booking_sig.connect(self.booking_card.present)
        self._drawer_toggle_sig.connect(self._toggle_drawer)
        self._visor_sig.connect(self.pill.set_visor_mode)

        # Wire UI events back to callbacks
        self.pill.drawer_requested.connect(self._toggle_drawer)
        self.pill.kill_clicked.connect(self._handle_kill)
        self.pill.clipboard_action_chosen.connect(self._handle_clip_action)
        self.drawer.command_submitted.connect(lambda txt: self.on_command and self.on_command(txt))
        self.drawer.voice_toggled.connect(lambda v: self.on_voice_toggle and self.on_voice_toggle(v))
        self.drawer.vision_toggled.connect(lambda v: self.on_vision_toggle and self.on_vision_toggle(v))
        self.drawer.dry_run_toggled.connect(lambda v: self.on_dry_run_toggle and self.on_dry_run_toggle(v))
        self.drawer.skill_toggled.connect(lambda n, v: self.on_skill_toggle and self.on_skill_toggle(n, v))
        self.drawer.kill_triggered.connect(self._handle_kill)
        self.drawer.kill_reset.connect(self._handle_kill_reset)
        self.approval_card.resolved.connect(self._on_approval_resolved)
        self.booking_card.finish_manually_clicked.connect(self._handle_finish_checkout)

        # Local Ctrl+Space shortcut when pill/drawer has focus
        for w in (self.pill, self.drawer):
            QShortcut(QKeySequence("Ctrl+Space"), w, activated=self._toggle_drawer)

    # ── Lifecycle ────────────────────────────────────────────────────────────
    def show(self) -> None:
        self.pill.fade_in()

    def close_all(self) -> None:
        self.reticle.clear_targets()
        self.approval_card.hide()
        self.booking_card.hide()
        self.toast.hide()
        self.drawer.hide()
        self.pill.hide()

    def _handle_finish_checkout(self, url: str) -> None:
        self.log("CONCIERGE", f"Handing checkout over to operator ({url or 'active browser tab'}).", T.EMERALD)
        if self.on_finish_checkout:
            threading.Thread(target=self.on_finish_checkout, args=(url,), daemon=True).start()

    # ── Internal Slots ───────────────────────────────────────────────────────
    def _on_state(self, state: str, status_text: str) -> None:
        self.pill.set_state(state, status_text)
        self.drawer.set_state(state)

    def _on_clipboard(self, text: str) -> None:
        self.pill.show_clipboard_actions(text)
        self.drawer.append_feed("CLIP", f"Captured {len(text)} chars — pick action in pill.", T.CYAN_SOFT)

    def _toggle_drawer(self) -> None:
        self.drawer.toggle_near(self.pill.geometry())

    def _handle_kill(self) -> None:
        self.set_state("BLOCKED", "KILL SWITCH ENGAGED (Esc×2)")
        self.log("KILL", "Double-Escape kill switch triggered. Halting agent loops.", T.CORAL_RED)
        if self.on_kill:
            self.on_kill()

    def _handle_kill_reset(self) -> None:
        self.set_state("IDLE", "Kill switch reset — ready")
        self.log("SYS", "Kill switch reset. E.V. standing by.", T.EMERALD)
        if self.on_kill_reset:
            self.on_kill_reset()

    def _handle_clip_action(self, action: str, text: str) -> None:
        self.log("CLIP", f"Action selected: {action}", T.CYAN_PRIMARY)
        if self.on_clipboard_action:
            threading.Thread(
                target=self.on_clipboard_action,
                args=(action, text),
                daemon=True,
            ).start()

    def _on_approval_resolved(self, request_id: str, approved: bool) -> None:
        with self._approval_lock:
            entry = self._pending_approvals.pop(request_id, None)
        if entry is not None:
            evt, box = entry
            box[0] = approved
            evt.set()
        tag = "APPROVED" if approved else "DENIED"
        col = T.EMERALD if approved else T.CORAL_RED
        self.log("SAFE", f"Action {tag} by operator.", col)
        self.set_state("ACTING" if approved else "IDLE", f"Action {tag.lower()}")

    # ── Thread-Safe Public API ───────────────────────────────────────────────
    def set_state(self, state: str, status_text: str = "") -> None:
        self._state_sig.emit(state, status_text)

    def log(self, tag: str, message: str, color: str = T.TEXT_PRIMARY) -> None:
        self._feed_sig.emit(tag, message, color)

    def set_audio_level(self, level: float) -> None:
        self._audio_sig.emit(float(level))

    def update_telemetry(self, cpu: Optional[float], ram: Optional[float],
                         battery: Optional[float]) -> None:
        self._telemetry_sig.emit(cpu, ram, battery)

    def show_targets(self, targets: list[dict | ReticleTarget], duration_ms: int = 4000) -> None:
        self._targets_sig.emit(targets, duration_ms)

    def clear_targets(self) -> None:
        self._clear_targets_sig.emit()

    def show_toast(self, title: str, message: str, accent: str = T.CYAN_PRIMARY,
                   duration_ms: int = 6500) -> None:
        self._toast_sig.emit(title, message, accent, duration_ms)

    def show_clipboard_actions(self, text: str) -> None:
        self._clipboard_sig.emit(text)

    def set_skills(self, skills: list[dict]) -> None:
        self._skills_sig.emit(list(skills))

    def toggle_drawer(self) -> None:
        self._drawer_toggle_sig.emit()

    def set_visor_mode(self, minimal: bool) -> None:
        self._visor_sig.emit(bool(minimal))

    def show_booking_summary(self, summary: dict) -> None:
        """Thread-safe: display the Concierge Booking Summary Card (Tier 3 lock)."""
        self.set_state("AWAITING_APPROVAL", f"Checkout ready: {summary.get('provider', 'Concierge')}")
        self._booking_sig.emit(dict(summary))

    def request_approval(self, action: str, reason: str, coords: str = "N/A",
                         timeout_s: int = 15, risk_label: str = "TIER 2") -> bool:
        """Block the calling WORKER thread until operator clicks Approve/Deny or timeout."""
        if QApplication.instance() and threading.current_thread() is threading.main_thread():
            # Never deadlock the Qt GUI thread if invoked synchronously in tests.
            return False

        with self._approval_lock:
            self._seq += 1
            rid = f"req-{self._seq}"
            evt = threading.Event()
            box = [False]
            self._pending_approvals[rid] = (evt, box)

        self.set_state("AWAITING_APPROVAL", f"Confirm: {action[:32]}")
        self._approval_sig.emit(rid, action, reason, coords, timeout_s, risk_label)
        evt.wait(timeout=timeout_s + 2)
        with self._approval_lock:
            self._pending_approvals.pop(rid, None)
        return box[0]
