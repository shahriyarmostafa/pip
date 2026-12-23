"""Apple-grade fluid 60-120fps translucent PySide6 (Qt 6) Dynamic Island HUD for Open Skydive."""

from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse

from PySide6.QtCore import (
    QPoint,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QConicalGradient,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QMovie,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from open_skydive.ui.bridge import AVATAR_STATES, HudBridge

_STATE_COLORS: dict[str, tuple[float, float, float, float]] = {
    "idle": (255, 255, 255, 58),
    "listening": (56, 189, 248, 235),
    "thinking": (167, 139, 250, 235),
    "acting": (52, 211, 153, 235),
    "confirm": (251, 191, 36, 240),
    "done": (52, 211, 153, 245),
    "blocked": (245, 158, 11, 235),
    "error": (251, 113, 133, 240),
}

_CARD_ACCENTS: dict[str, tuple[int, int, int, int]] = {
    "neutral": (255, 255, 255, 42),
    "cyan": (56, 189, 248, 128),
    "emerald": (52, 211, 153, 140),
    "amber": (251, 191, 36, 150),
    "rose": (251, 113, 133, 142),
}

_HUD_QSS = """
QLabel {
    color: rgba(245, 247, 255, 245);
    font-family: "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif;
    font-size: 12px;
    background: transparent;
}
QLabel#titleMuted {
    color: rgba(176, 188, 212, 190);
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.7px;
}
QLabel#muted {
    color: rgba(176, 188, 212, 195);
    font-size: 11px;
}
QLabel#badgeCyan {
    color: #7dd3fc;
    background-color: rgba(56, 189, 248, 38);
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 600;
}
QLabel#badgeEmerald {
    color: #6ee7b7;
    background-color: rgba(52, 211, 153, 38);
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 600;
}
QLabel#badgeAmber {
    color: #fcd34d;
    background-color: rgba(251, 191, 36, 40);
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 600;
}
QLabel#badgeRose {
    color: #fda4af;
    background-color: rgba(251, 113, 133, 40);
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 600;
}
QPushButton {
    background-color: rgba(255, 255, 255, 20);
    color: rgba(244, 247, 255, 240);
    border: 1px solid rgba(255, 255, 255, 30);
    border-radius: 9px;
    padding: 5px 12px;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 11px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: rgba(255, 255, 255, 34);
    border-color: rgba(255, 255, 255, 48);
}
QPushButton:pressed {
    background-color: rgba(255, 255, 255, 14);
}
QPushButton#amberBtn {
    background-color: #fbbf24;
    color: #161104;
    border: none;
}
QPushButton#amberBtn:hover {
    background-color: #fcd34d;
}
QPushButton#amberBtn:pressed {
    background-color: #f59e0b;
}
QPushButton#ghostLink {
    background: transparent;
    border: none;
    color: rgba(190, 202, 224, 215);
    padding: 3px 8px;
    border-radius: 7px;
}
QPushButton#ghostLink:hover {
    color: #ffffff;
    background-color: rgba(255, 255, 255, 20);
}
QPushButton#dangerLink {
    background: transparent;
    border: none;
    color: #fb7185;
    padding: 3px 8px;
    border-radius: 7px;
}
QPushButton#dangerLink:hover {
    background-color: rgba(251, 113, 133, 30);
}
QPushButton#tabActive {
    background-color: rgba(255, 255, 255, 28);
    border: 1px solid rgba(255, 255, 255, 22);
    color: #ffffff;
    border-radius: 7px;
    padding: 3px 9px;
}
QPushButton#tabInactive {
    background: transparent;
    border: 1px solid transparent;
    color: rgba(176, 188, 212, 195);
    border-radius: 7px;
    padding: 3px 9px;
}
QPushButton#tabInactive:hover {
    color: #ffffff;
    background-color: rgba(255, 255, 255, 14);
}
QScrollArea {
    background: transparent;
    border: none;
}
QScrollBar:vertical {
    background: transparent;
    width: 5px;
    margin: 2px 0;
}
QScrollBar::handle:vertical {
    background: rgba(255, 255, 255, 52);
    border-radius: 2.5px;
    min-height: 20px;
}
QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0;
}
"""


class Spring:
    """Critically damped / under-damped spring using Apple's (damping, response) parameters."""

    def __init__(
        self,
        value: float = 0.0,
        damping: float = 1.0,
        response: float = 0.30,
        precision: float = 0.002,
    ) -> None:
        self.value = float(value)
        self.target = float(value)
        self.velocity = 0.0
        self.damping = float(damping)
        self.response = max(0.05, float(response))
        self.precision = float(precision)

    def set_target(self, target: float) -> None:
        self.target = float(target)

    def snap(self, value: float) -> None:
        self.value = float(value)
        self.target = float(value)
        self.velocity = 0.0

    def settled(self) -> bool:
        return (
            abs(self.target - self.value) <= self.precision
            and abs(self.velocity) <= self.precision * 4.0
        )

    def step(self, dt: float) -> bool:
        """Advance spring by dt seconds (sub-stepped for stability). Returns True if still active."""
        if self.settled():
            self.value = self.target
            self.velocity = 0.0
            return False
        omega = (2.0 * math.pi) / self.response
        stiffness = omega * omega
        c = 2.0 * self.damping * omega
        # Sub-step to guarantee numerical stability even on a brief frame hitch.
        remaining = min(0.05, max(0.0, dt))
        sub_dt = 1.0 / 240.0
        while remaining > 0.0:
            h = min(sub_dt, remaining)
            accel = stiffness * (self.target - self.value) - c * self.velocity
            self.velocity += accel * h
            self.value += self.velocity * h
            remaining -= h
        if self.settled():
            self.value = self.target
            self.velocity = 0.0
            return False
        return True


class FrameClock:
    """Single shared 120Hz PreciseTimer that sleeps automatically at 0% CPU when idle."""

    def __init__(self, parent: QWidget | None = None) -> None:
        self._callbacks: list[Callable[[float], bool]] = []
        self._last = time.perf_counter()
        self._timer = QTimer(parent)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._tick)

    def wake(self, callback: Callable[[float], bool]) -> None:
        if callback not in self._callbacks:
            self._callbacks.append(callback)
        if not self._timer.isActive():
            self._last = time.perf_counter()
            self._timer.start()

    def stop_all(self) -> None:
        self._callbacks.clear()
        self._timer.stop()

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(0.05, max(0.001, now - self._last))
        self._last = now
        alive: list[Callable[[float], bool]] = []
        for cb in list(self._callbacks):
            if cb(dt):
                alive.append(cb)
        self._callbacks = alive
        if not self._callbacks:
            self._timer.stop()


def _lerp_color(cur: list[float], tgt: tuple[float, float, float, float], k: float) -> bool:
    moving = False
    for i in range(4):
        diff = tgt[i] - cur[i]
        if abs(diff) > 0.4:
            cur[i] += diff * k
            moving = True
        else:
            cur[i] = tgt[i]
    return moving


def _paint_ambient_shadow(
    painter: QPainter,
    rect: QRectF,
    radius: float,
    circle: bool = False,
) -> None:
    """Soft multi-layer obsidian shadow drawn inside the window's transparent padding."""
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    layers = (
        (10.0, 5.0, 18),
        (6.0, 3.0, 28),
        (3.0, 1.5, 42),
    )
    for spread, dy, alpha in layers:
        srect = rect.adjusted(-spread, -spread + dy, spread, spread + dy)
        painter.setBrush(QColor(0, 0, 0, alpha))
        if circle:
            painter.drawEllipse(srect)
        else:
            painter.drawRoundedRect(srect, radius + spread, radius + spread)
    painter.restore()


def _uri_to_path(uri_or_path: str | None) -> Path | None:
    if not uri_or_path:
        return None
    if uri_or_path.startswith("file://"):
        parsed = urlparse(uri_or_path)
        raw = unquote(parsed.path)
        if len(raw) >= 3 and raw[0] == "/" and raw[2] == ":":
            raw = raw[1:]
        return Path(raw)
    return Path(uri_or_path)


def _crop_square_pixmap(pixmap: QPixmap, size: int) -> QPixmap:
    if pixmap.isNull():
        return pixmap
    w, h = pixmap.width(), pixmap.height()
    side = min(w, h)
    x = (w - side) // 2
    y = max(0, (h - side) // 3)
    return pixmap.copy(x, y, side, side).scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )


class VectorIconButton(QWidget):
    """SF-Symbol-style crisp vector icon button with instant spring press & hover feedback."""

    clicked = Signal()
    pressed = Signal()
    released = Signal()

    def __init__(
        self,
        icon_name: str,
        clock: FrameClock,
        tooltip: str = "",
        checkable: bool = False,
        size: int = 26,
        accent: str = "#38bdf8",
        filled_bg: QColor | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._icon = icon_name
        self._clock = clock
        self._checkable = checkable
        self._checked = False
        self._hovered = False
        self._down = False
        self._accent = QColor(accent)
        self._filled_bg = filled_bg
        self._scale = Spring(1.0, damping=0.82, response=0.16, precision=0.002)
        self._hover = Spring(0.0, damping=1.0, response=0.14, precision=0.01)

        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)

    def set_icon(self, icon_name: str) -> None:
        if self._icon != icon_name:
            self._icon = icon_name
            self.update()

    def setChecked(self, checked: bool) -> None:
        self._checked = bool(checked)
        self.update()

    def isChecked(self) -> bool:
        return self._checked

    def _animate(self, dt: float) -> bool:
        a = self._scale.step(dt)
        b = self._hover.step(dt)
        self.update()
        return a or b

    def _wake(self) -> None:
        self._clock.wake(self._animate)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._hover.set_target(1.0)
        self._wake()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._hover.set_target(0.0)
        if self._down:
            self._down = False
            self._scale.set_target(1.0)
            self.released.emit()
        self._wake()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._down = True
            self._scale.set_target(0.86)
            self._wake()
            self.pressed.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._down:
            self._down = False
            self._scale.set_target(1.0)
            self._wake()
            self.released.emit()
            if self.rect().contains(event.position().toPoint()):
                if self._checkable:
                    self._checked = not self._checked
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        p.translate(cx, cy)
        p.scale(self._scale.value, self._scale.value)
        p.translate(-cx, -cy)

        # Circular pill backing.
        bg_rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        if self._filled_bg is not None:
            col = QColor(self._filled_bg)
            col.setAlpha(min(255, int(col.alpha() + self._hover.value * 24)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(bg_rect)
        elif self._checked:
            col = QColor(self._accent)
            col.setAlpha(int(48 + self._hover.value * 24))
            p.setPen(QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 110), 1.0))
            p.setBrush(col)
            p.drawEllipse(bg_rect)
        elif self._hover.value > 0.01:
            p.setPen(Qt.PenStyle.NoPen)
            if self._icon == "close":
                p.setBrush(QColor(251, 113, 133, int(48 * self._hover.value)))
            else:
                p.setBrush(QColor(255, 255, 255, int(28 * self._hover.value)))
            p.drawEllipse(bg_rect)

        # Icon stroke color.
        if self._filled_bg is not None:
            fg = QColor("#ffffff")
        elif self._checked:
            fg = self._accent.lighter(120)
        elif self._icon == "close" and self._hover.value > 0.05:
            t = self._hover.value
            fg = QColor(
                int(232 + (253 - 232) * t),
                int(238 + (164 - 238) * t),
                int(250 + (175 - 250) * t),
                int(195 + 60 * t),
            )
        else:
            alpha = int(195 + self._hover.value * 55)
            fg = QColor(232, 238, 250, alpha)

        pen = QPen(fg, 1.65, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

        # Normalized 24x24 icon space centered in button.
        s = min(self.width(), self.height()) * 0.56
        p.translate(cx - s / 2.0, cy - s / 2.0)
        p.scale(s / 24.0, s / 24.0)

        name = self._icon
        if name == "mic":
            p.drawRoundedRect(QRectF(9, 3, 6, 11), 3, 3)
            p.drawArc(QRectF(5, 8, 14, 10), 180 * 16, 180 * 16)
            p.drawLine(QPointF(12, 18), QPointF(12, 21))
            p.drawLine(QPointF(9, 21), QPointF(15, 21))
        elif name == "send":
            p.drawLine(QPointF(12, 18), QPointF(12, 6))
            p.drawLine(QPointF(7, 11), QPointF(12, 6))
            p.drawLine(QPointF(17, 11), QPointF(12, 6))
        elif name == "stop":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#fb7185"))
            p.drawRoundedRect(QRectF(7, 7, 10, 10), 2.4, 2.4)
        elif name == "text_only":
            p.drawRoundedRect(QRectF(4, 4, 16, 16), 3.5, 3.5)
            p.drawLine(QPointF(8.5, 9), QPointF(15.5, 9))
            p.drawLine(QPointF(12, 9), QPointF(12, 16))
        elif name == "speaker":
            poly = QPainterPath()
            poly.moveTo(4, 9)
            poly.lineTo(8, 9)
            poly.lineTo(13, 5)
            poly.lineTo(13, 19)
            poly.lineTo(8, 15)
            poly.lineTo(4, 15)
            poly.closeSubpath()
            p.drawPath(poly)
            p.drawArc(QRectF(14, 8, 5, 8), -55 * 16, 110 * 16)
            p.drawArc(QRectF(15.5, 5.5, 7, 13), -55 * 16, 110 * 16)
        elif name == "muted":
            poly = QPainterPath()
            poly.moveTo(4, 9)
            poly.lineTo(8, 9)
            poly.lineTo(13, 5)
            poly.lineTo(13, 19)
            poly.lineTo(8, 15)
            poly.lineTo(4, 15)
            poly.closeSubpath()
            p.drawPath(poly)
            p.drawLine(QPointF(16.5, 9.5), QPointF(21.5, 14.5))
            p.drawLine(QPointF(21.5, 9.5), QPointF(16.5, 14.5))
        elif name == "close":
            p.drawLine(QPointF(7, 7), QPointF(17, 17))
            p.drawLine(QPointF(17, 7), QPointF(7, 17))
        elif name == "sliders":
            p.drawLine(QPointF(4, 7), QPointF(20, 7))
            p.drawLine(QPointF(4, 12), QPointF(20, 12))
            p.drawLine(QPointF(4, 17), QPointF(20, 17))
            p.setBrush(QColor(18, 22, 32, 255))
            p.drawEllipse(QPointF(9, 7), 2.1, 2.1)
            p.drawEllipse(QPointF(15, 12), 2.1, 2.1)
            p.drawEllipse(QPointF(10, 17), 2.1, 2.1)


class AvatarOrbWidget(QWidget):
    """Rock-steady 64x64 widget (56px circular orb + ambient shadow) with 180ms crossfade & QMovie."""

    clicked = Signal()

    def __init__(self, clock: FrameClock, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._clock = clock
        self.setFixedSize(64, 64)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Click to swap avatar")

        self._state = "idle"
        self._assets: dict[str, str | None] = {}
        self._pix_cache: dict[str, QPixmap] = {}
        self._current_key: str | None = None
        self._current_pix: QPixmap | None = None
        self._prev_pix: QPixmap | None = None
        self._movie: QMovie | None = None

        self._fade = Spring(1.0, damping=1.0, response=0.22, precision=0.005)
        self._scale = Spring(1.0, damping=0.85, response=0.18, precision=0.002)
        self._rim = list(_STATE_COLORS["idle"])
        self._rim_target = _STATE_COLORS["idle"]

    def _animate(self, dt: float) -> bool:
        a = self._fade.step(dt)
        b = self._scale.step(dt)
        k = 1.0 - math.exp(-dt * 14.0)
        c = _lerp_color(self._rim, self._rim_target, k)
        self.update()
        return a or b or c

    def _wake(self) -> None:
        self._clock.wake(self._animate)

    def set_assets(self, assets: dict[str, str | None]) -> None:
        self._assets = dict(assets)
        self._pix_cache.clear()
        self._stop_movie()
        self._current_key = None
        self.set_state(self._state)

    def _stop_movie(self) -> None:
        if self._movie is not None:
            self._movie.stop()
            self._movie.deleteLater()
            self._movie = None

    def set_state(self, state: str) -> None:
        self._state = state
        self._rim_target = _STATE_COLORS.get(state, _STATE_COLORS["idle"])
        self._wake()

        lookup = state if state in AVATAR_STATES else "idle"
        uri = self._assets.get(lookup) or self._assets.get("idle")
        if uri == self._current_key:
            return
        self._current_key = uri

        if self._movie is not None:
            cur = self._movie.currentPixmap()
            if not cur.isNull():
                self._prev_pix = _crop_square_pixmap(cur, 128)
        elif self._current_pix is not None:
            self._prev_pix = self._current_pix

        self._stop_movie()
        self._current_pix = None

        path = _uri_to_path(uri)
        if path is not None and path.is_file():
            if path.suffix.lower() in (".webp", ".gif"):
                movie = QMovie(str(path))
                if movie.isValid() and movie.frameCount() != 1:
                    movie.setCacheMode(QMovie.CacheMode.CacheAll)
                    movie.frameChanged.connect(self.update)
                    movie.start()
                    self._movie = movie
                else:
                    movie.deleteLater()
            if self._movie is None:
                pix = self._pix_cache.get(str(path))
                if pix is None:
                    raw = QPixmap(str(path))
                    if not raw.isNull():
                        pix = _crop_square_pixmap(raw, 128)
                        self._pix_cache[str(path)] = pix
                self._current_pix = pix

        if self._prev_pix is not None:
            self._fade.snap(0.0)
            self._fade.set_target(1.0)
        else:
            self._fade.snap(1.0)
        self._wake()

    def current_icon(self) -> QIcon:
        pix = self._current_pix
        if pix is None and self._movie is not None:
            pix = self._movie.currentPixmap()
        if pix is not None and not pix.isNull():
            return QIcon(pix)
        return QIcon()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._scale.set_target(0.93)
            self._wake()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._scale.set_target(1.0)
            self._wake()
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        cx, cy = self.width() / 2.0, self.height() / 2.0
        orb = QRectF(cx - 26.0, cy - 26.0, 52.0, 52.0)

        p.translate(cx, cy)
        p.scale(self._scale.value, self._scale.value)
        p.translate(-cx, -cy)

        _paint_ambient_shadow(p, orb, 26.0, circle=True)

        # Subtle state-colored rim ring (rock-steady, smooth RGBA transition).
        rim_col = QColor(int(self._rim[0]), int(self._rim[1]), int(self._rim[2]), int(self._rim[3]))
        grad = QLinearGradient(orb.topLeft(), orb.bottomRight())
        grad.setColorAt(0.0, rim_col)
        grad.setColorAt(1.0, QColor(255, 255, 255, 42))
        p.setPen(QPen(grad, 2.0))
        p.setBrush(QColor(15, 18, 28, 248))
        p.drawEllipse(orb)

        inner = orb.adjusted(2.0, 2.0, -2.0, -2.0)
        clip = QPainterPath()
        clip.addEllipse(inner)
        p.save()
        p.setClipPath(clip)

        if self._prev_pix is not None and self._fade.value < 0.995:
            p.setOpacity(max(0.0, 1.0 - self._fade.value))
            p.drawPixmap(inner.toRect(), self._prev_pix)

        active_pix = None
        if self._movie is not None:
            frame = self._movie.currentPixmap()
            if not frame.isNull():
                active_pix = _crop_square_pixmap(frame, 128)
        else:
            active_pix = self._current_pix

        if active_pix is not None and not active_pix.isNull():
            p.setOpacity(min(1.0, max(0.0, self._fade.value)))
            p.drawPixmap(inner.toRect(), active_pix)
        else:
            p.setOpacity(1.0)
            p.setPen(QColor("#e2e8f0"))
            p.drawText(inner, Qt.AlignmentFlag.AlignCenter, "AI")
        p.restore()

        # Subtle top glass reflection arc.
        spec = QRadialGradient(orb.center().x() - 10, orb.top() + 8, 26)
        spec.setColorAt(0.0, QColor(255, 255, 255, 42))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(spec)
        p.drawEllipse(inner)

        # Crisp corner status dot.
        dot_rect = QRectF(orb.right() - 11.0, orb.bottom() - 11.0, 10.0, 10.0)
        p.setPen(QPen(QColor(14, 17, 24, 248), 2.0))
        dot_fill = rim_col if self._state != "idle" else QColor(148, 163, 184, 225)
        p.setBrush(dot_fill)
        p.drawEllipse(dot_rect)


class WaveformWidget(QWidget):
    """Real-dt exponentially smoothed 60-120fps cyan audio waveform driven by live mic RMS."""

    def __init__(
        self,
        clock: FrameClock,
        level_provider: Callable[[], float] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._clock = clock
        self._level_provider = level_provider
        self._active = False
        self._phase = 0.0
        self._bars = [4.0] * 14

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._clock.wake(self._animate)

    def _animate(self, dt: float) -> bool:
        if not self._active:
            return False
        self._phase += dt * 7.2
        k = 1.0 - math.exp(-dt * 16.0)
        lvl = 0.5
        if self._level_provider is not None:
            try:
                lvl = max(0.0, min(1.0, float(self._level_provider())))
            except Exception:
                lvl = 0.5
        amp = 0.28 + 0.72 * lvl
        for i in range(len(self._bars)):
            wave = (
                abs(math.sin(self._phase + i * 0.54)) * 9.5
                + abs(math.cos(self._phase * 0.68 - i * 0.34)) * 4.5
            )
            tgt = 4.2 + wave * amp
            self._bars[i] += (min(19.0, tgt) - self._bars[i]) * k
        self.update()
        return True

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        gap = 3.0
        bw = 3.2
        start_x = 4.0
        cy = self.height() / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        for i, h in enumerate(self._bars):
            x = start_x + i * (bw + gap)
            p.setBrush(QColor("#67e8f9") if i % 3 == 0 else QColor("#38bdf8"))
            p.drawRoundedRect(QRectF(x, cy - h / 2.0, bw, h), 1.6, 1.6)
        tx = start_x + len(self._bars) * (bw + gap) + 8.0
        p.setPen(QColor("#bae6fd"))
        p.drawText(
            QRectF(tx, 0, max(20.0, self.width() - tx - 4.0), self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            "Listening…",
        )


class PillBarWidget(QWidget):
    """Apple dark obsidian glass capsule (392x42px) with real-dt conic sweep & 1:1 anchored drag."""

    def __init__(self, clock: FrameClock, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._clock = clock
        self.setFixedSize(408, 56)  # 392x42 pill + soft ambient shadow margin
        self._state = "idle"
        self._angle = 0.0
        self._rim = list(_STATE_COLORS["idle"])
        self._rim_target = _STATE_COLORS["idle"]
        self._spin_opacity = Spring(0.0, damping=1.0, response=0.22, precision=0.005)
        self._dragging = False
        self._drag_offset = QPoint()

    def set_state(self, state: str) -> None:
        self._state = state
        self._rim_target = _STATE_COLORS.get(state, _STATE_COLORS["idle"])
        self._spin_opacity.set_target(1.0 if state == "thinking" else 0.0)
        self._clock.wake(self._animate)

    def _animate(self, dt: float) -> bool:
        k = 1.0 - math.exp(-dt * 14.0)
        c = _lerp_color(self._rim, self._rim_target, k)
        s = self._spin_opacity.step(dt)
        spinning = self._state == "thinking" or self._spin_opacity.value > 0.01
        if spinning:
            self._angle = (self._angle + dt * 165.0) % 360.0
        self.update()
        return c or s or spinning

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_offset = event.globalPosition().toPoint() - self.window().frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self.window().move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        outer = QRectF(8.0, 7.0, self.width() - 16.0, self.height() - 14.0)
        radius = outer.height() / 2.0

        _paint_ambient_shadow(p, outer, radius)

        # Dark obsidian glass vertical gradient.
        fill = QLinearGradient(outer.topLeft(), outer.bottomLeft())
        fill.setColorAt(0.0, QColor(24, 28, 39, 238))
        fill.setColorAt(1.0, QColor(12, 14, 21, 246))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(outer, radius, radius)

        # Base smooth state-colored rim.
        rim_col = QColor(int(self._rim[0]), int(self._rim[1]), int(self._rim[2]), int(self._rim[3]))
        p.setPen(QPen(rim_col, 1.35))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(outer, radius, radius)

        # Smoothly faded iridescent QConicalGradient sweep while Thinking.
        if self._spin_opacity.value > 0.01:
            p.save()
            p.setOpacity(min(1.0, self._spin_opacity.value))
            conic = QConicalGradient(outer.center(), -self._angle)
            conic.setColorAt(0.0, QColor(56, 189, 248, 0))
            conic.setColorAt(0.20, QColor(56, 189, 248, 245))
            conic.setColorAt(0.38, QColor(167, 139, 250, 255))
            conic.setColorAt(0.56, QColor(244, 114, 182, 235))
            conic.setColorAt(0.76, QColor(56, 189, 248, 0))
            conic.setColorAt(1.0, QColor(56, 189, 248, 0))
            p.setPen(QPen(conic, 1.85))
            p.drawRoundedRect(outer, radius, radius)
            p.restore()

        # Subtle bright Apple top specular sheen inside the capsule.
        spec = QLinearGradient(outer.topLeft(), QPointF(outer.left(), outer.top() + 12))
        spec.setColorAt(0.0, QColor(255, 255, 255, 42))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(QPen(spec, 1.0))
        p.drawRoundedRect(outer.adjusted(1.0, 1.0, -1.0, -1.0), radius - 1.0, radius - 1.0)


class GlassCard(QFrame):
    """Dark obsidian glass card with crisp specular edge and soft ambient shadow."""

    def __init__(self, accent: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._accent = accent
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_accent(self, accent: str) -> None:
        self._accent = accent
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(8.0, 3.0, self.width() - 16.0, self.height() - 12.0)
        radius = 15.0

        _paint_ambient_shadow(p, rect, radius)

        fill = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        fill.setColorAt(0.0, QColor(22, 25, 36, 240))
        fill.setColorAt(1.0, QColor(13, 15, 23, 248))
        r, g, b, a = _CARD_ACCENTS.get(self._accent, _CARD_ACCENTS["neutral"])
        p.setPen(QPen(QColor(r, g, b, a), 1.15))
        p.setBrush(fill)
        p.drawRoundedRect(rect, radius, radius)

        spec = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + 14))
        spec.setColorAt(0.0, QColor(255, 255, 255, 36))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(QPen(spec, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), radius - 1.0, radius - 1.0)


class SpringDrawer(QWidget):
    """Interruptible critically damped downward sheet animating height smoothly (no teleport)."""

    def __init__(
        self,
        card: GlassCard,
        clock: FrameClock,
        on_resize: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._card = card
        self._clock = clock
        self._on_resize = on_resize
        self._open = False
        self._height = Spring(0.0, damping=1.0, response=0.22, precision=0.5)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(card)

        self.setFixedWidth(478)
        self.setMaximumHeight(0)
        self.hide()

    def is_open(self) -> bool:
        return self._open

    def set_open(self, opened: bool, immediate: bool = False) -> None:
        self._open = bool(opened)
        target_h = float(self._target_height()) if self._open else 0.0
        if immediate:
            self._height.snap(target_h)
            self.setMaximumHeight(int(round(target_h)))
            self.setVisible(self._open)
            self._on_resize()
            return
        if self._open:
            self.show()
        self._height.set_target(target_h)
        self._clock.wake(self._animate)

    def _target_height(self) -> int:
        self._card.layout().activate()
        return max(1, self._card.sizeHint().height())

    def refresh_height(self) -> None:
        if self._open:
            self._height.set_target(float(self._target_height()))
            self._clock.wake(self._animate)

    def _animate(self, dt: float) -> bool:
        if self._open:
            self._height.set_target(float(self._target_height()))
        active = self._height.step(dt)
        h = max(0, int(round(self._height.value)))
        self.setMaximumHeight(h)
        if not self._open and not active:
            self.hide()
        self._on_resize()
        return active


class SkydiveHudWindow(QWidget):
    """Apple Dynamic Island-style frameless, truly transparent, 120Hz spring Qt 6 HUD."""

    event_received = Signal(dict)

    def __init__(self, app_container: Any) -> None:
        super().__init__()
        self._app = app_container
        self._bridge: HudBridge = app_container.bridge
        self._state = "idle"
        self._drawer_open = False
        self._active_tab = "log"
        self._log_items: list[tuple[str, str]] = []
        self._dashboard: Any = None
        self._clock = FrameClock(self)

        self.setWindowTitle("Open Skydive")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet(_HUD_QSS)

        self.event_received.connect(self._handle_event)
        self._bridge.set_event_sink(self.event_received.emit)

        init = self._bridge.get_initial_state()
        self._active_avatar = init["active_avatar"]
        self._count = int(init["count"])
        self._limit = int(init["limit"])
        self._text_only = bool(init["text_only"])
        self._muted = bool(init["muted"])

        self._build_ui(init)
        self._setup_tray()
        self._position_top_center()
        if (
            init.get("auto_listen")
            and init.get("voice_available")
            and os.environ.get("QT_QPA_PLATFORM") != "offscreen"
        ):
            res = self._bridge.start_auto_listen()
            if res.get("ok"):
                self.mic_btn.setChecked(True)

    def _relayout(self) -> None:
        # Fixed transparent canvas: never resize the Win32 layered HWND during animation.
        pass

    def _build_ui(self, init: dict[str, Any]) -> None:
        self.setFixedSize(494, 420)
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 4, 8, 6)
        root.setSpacing(2)

        # Top row: Rock-steady Avatar Orb + Obsidian Glass Pill
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(2)
        top_row.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

        self.avatar = AvatarOrbWidget(self._clock)
        self.avatar.set_assets(init["avatars"])
        self.avatar.clicked.connect(self._toggle_picker)
        top_row.addWidget(self.avatar)

        self.pill = PillBarWidget(self._clock)
        pill_layout = QHBoxLayout(self.pill)
        pill_layout.setContentsMargins(18, 7, 14, 7)
        pill_layout.setSpacing(4)

        self.mic_btn = VectorIconButton(
            "mic",
            self._clock,
            "Hands-free auto-listen (click to toggle)",
            checkable=True,
            size=26,
            accent="#38bdf8",
        )
        self.mic_btn.clicked.connect(self._on_mic_toggle)
        pill_layout.addWidget(self.mic_btn)

        # Center stack: input | waveform | ticker
        self.center_stack = QStackedWidget()
        self.center_stack.setFixedHeight(26)
        self.center_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.goal_input = QLineEdit()
        self.goal_input.setPlaceholderText("Ask Skydive…")
        self.goal_input.setStyleSheet(
            """
            QLineEdit {
                background: transparent;
                border: none;
                color: #f8fafc;
                font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
                font-size: 12.5px;
                padding: 0 4px;
                selection-background-color: rgba(56, 189, 248, 92);
            }
            """
        )
        self.goal_input.returnPressed.connect(self._submit_goal)
        self.goal_input.textChanged.connect(self._sync_primary_btn)
        self.center_stack.addWidget(self.goal_input)

        self.waveform = WaveformWidget(self._clock, level_provider=self._bridge.get_mic_level)
        self.center_stack.addWidget(self.waveform)

        self.ticker = QLabel("Thinking…")
        self.ticker.setStyleSheet("color: #e2e8f0; font-size: 12px; padding: 0 4px;")
        self.center_stack.addWidget(self.ticker)

        pill_layout.addWidget(self.center_stack, 1)

        self.send_btn = VectorIconButton(
            "send",
            self._clock,
            "Run command (Enter)",
            size=24,
            filled_bg=QColor(56, 189, 248, 225),
        )
        self.send_btn.clicked.connect(self._submit_goal)
        self.send_btn.hide()
        pill_layout.addWidget(self.send_btn)

        self.stop_btn = VectorIconButton(
            "stop",
            self._clock,
            "Stop active task (F12)",
            size=24,
            filled_bg=QColor(251, 113, 133, 52),
        )
        self.stop_btn.clicked.connect(lambda: self._bridge.stop())
        self.stop_btn.hide()
        pill_layout.addWidget(self.stop_btn)

        self.text_btn = VectorIconButton(
            "text_only",
            self._clock,
            "Text-Only privacy mode (no screenshots)",
            checkable=True,
            size=24,
        )
        self.text_btn.setChecked(self._text_only)
        self.text_btn.clicked.connect(self._on_toggle_text_only)
        pill_layout.addWidget(self.text_btn)

        self.mute_btn = VectorIconButton(
            "muted" if self._muted else "speaker",
            self._clock,
            "Mute offline voice reply",
            checkable=True,
            size=24,
        )
        self.mute_btn.setChecked(self._muted)
        self.mute_btn.clicked.connect(self._on_toggle_mute)
        pill_layout.addWidget(self.mute_btn)

        self.budget_btn = QPushButton(f"{self._count}/{self._limit}")
        self.budget_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.budget_btn.setToolTip("Daily free requests — Activity & Audit")
        self.budget_btn.setFixedHeight(22)
        self.budget_btn.setStyleSheet(
            """
            QPushButton {
                background: rgba(255, 255, 255, 16);
                border: 1px solid rgba(255, 255, 255, 24);
                border-radius: 11px;
                color: rgba(226, 232, 240, 235);
                font-family: "Cascadia Mono", Consolas, monospace;
                font-size: 10px;
                padding: 0 7px;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 30);
            }
            """
        )
        self.budget_btn.clicked.connect(self._toggle_drawer)
        pill_layout.addWidget(self.budget_btn)

        self.dashboard_btn = VectorIconButton(
            "sliders",
            self._clock,
            "Open Control Center",
            size=24,
        )
        self.dashboard_btn.clicked.connect(self._toggle_dashboard)
        pill_layout.addWidget(self.dashboard_btn)

        self.exit_btn = VectorIconButton(
            "close",
            self._clock,
            "Quit Open Skydive",
            size=24,
            accent="#fb7185",
        )
        self.exit_btn.clicked.connect(self._quit_app)
        pill_layout.addWidget(self.exit_btn)

        top_row.addWidget(self.pill)
        root.addLayout(top_row)

        # ---- Downward Spring-Animated Sheets ----

        # Avatar Picker
        picker_inner = GlassCard("neutral")
        pv_layout = QVBoxLayout(picker_inner)
        pv_layout.setContentsMargins(20, 13, 20, 18)
        pv_layout.setSpacing(7)
        p_title = QLabel("CHOOSE AVATAR")
        p_title.setObjectName("titleMuted")
        pv_layout.addWidget(p_title)
        self.picker_grid = QGridLayout()
        self.picker_grid.setSpacing(6)
        pv_layout.addLayout(self.picker_grid)
        self._populate_picker(init["avatar_packs"])
        self.picker_card = SpringDrawer(picker_inner, self._clock, self._relayout)
        root.addWidget(self.picker_card)

        # Privacy First Card
        privacy_inner = GlassCard("cyan")
        pr_v = QVBoxLayout(privacy_inner)
        pr_v.setContentsMargins(20, 13, 20, 18)
        pr_v.setSpacing(6)
        pr_h = QHBoxLayout()
        pb = QLabel("Privacy First")
        pb.setObjectName("badgeCyan")
        pr_h.addWidget(pb)
        pr_h.addStretch()
        got_it = QPushButton("Got it")
        got_it.setObjectName("ghostLink")
        got_it.clicked.connect(self._dismiss_privacy)
        pr_h.addWidget(got_it)
        pr_v.addLayout(pr_h)
        pr_msg = QLabel(
            "Enable Zero Data Retention & disable prompt logging at "
            "<b>openrouter.ai/settings/privacy</b>, and cap your API key limit at <b>$0</b>."
        )
        pr_msg.setWordWrap(True)
        pr_v.addWidget(pr_msg)
        self.privacy_card = SpringDrawer(privacy_inner, self._clock, self._relayout)
        self.privacy_card.set_open(bool(init["show_privacy_notice"]), immediate=True)
        root.addWidget(self.privacy_card)

        # Guardrail Confirm Card
        confirm_inner = GlassCard("amber")
        cv = QVBoxLayout(confirm_inner)
        cv.setContentsMargins(20, 13, 20, 18)
        cv.setSpacing(6)
        ch = QHBoxLayout()
        cb = QLabel("Confirm Action")
        cb.setObjectName("badgeAmber")
        ch.addWidget(cb)
        ch.addStretch()
        self.confirm_model = QLabel("")
        self.confirm_model.setObjectName("muted")
        ch.addWidget(self.confirm_model)
        cv.addLayout(ch)
        self.confirm_msg = QLabel("")
        self.confirm_msg.setWordWrap(True)
        cv.addWidget(self.confirm_msg)
        self.confirm_reasons = QLabel("")
        self.confirm_reasons.setStyleSheet("color: #fcd34d; font-size: 11px;")
        self.confirm_reasons.setWordWrap(True)
        cv.addWidget(self.confirm_reasons)
        c_btns = QHBoxLayout()
        c_btns.addStretch()
        c_cancel = QPushButton("Cancel")
        c_cancel.clicked.connect(self._on_cancel_gate)
        c_allow = QPushButton("Allow")
        c_allow.setObjectName("amberBtn")
        c_allow.clicked.connect(self._on_allow_gate)
        c_btns.addWidget(c_cancel)
        c_btns.addWidget(c_allow)
        cv.addLayout(c_btns)
        self.confirm_card = SpringDrawer(confirm_inner, self._clock, self._relayout)
        root.addWidget(self.confirm_card)

        # Elevated Window Card
        elevated_inner = GlassCard("amber")
        ev = QVBoxLayout(elevated_inner)
        ev.setContentsMargins(20, 13, 20, 18)
        ev.setSpacing(6)
        eb = QLabel("Elevated Window")
        eb.setObjectName("badgeAmber")
        ev.addWidget(eb, alignment=Qt.AlignmentFlag.AlignLeft)
        self.elevated_msg = QLabel("")
        self.elevated_msg.setWordWrap(True)
        ev.addWidget(self.elevated_msg)
        e_btns = QHBoxLayout()
        e_btns.addStretch()
        e_cancel = QPushButton("Cancel")
        e_cancel.clicked.connect(self._on_cancel_gate)
        e_resume = QPushButton("Resume")
        e_resume.setObjectName("amberBtn")
        e_resume.clicked.connect(self._on_resume_elevated)
        e_btns.addWidget(e_cancel)
        e_btns.addWidget(e_resume)
        ev.addLayout(e_btns)
        self.elevated_card = SpringDrawer(elevated_inner, self._clock, self._relayout)
        root.addWidget(self.elevated_card)

        # Notice / Blocked / Error Card
        self._notice_inner = GlassCard("rose")
        nv = QVBoxLayout(self._notice_inner)
        nv.setContentsMargins(20, 13, 20, 18)
        nv.setSpacing(5)
        nh = QHBoxLayout()
        self.notice_badge = QLabel("Notice")
        self.notice_badge.setObjectName("badgeRose")
        nh.addWidget(self.notice_badge)
        nh.addStretch()
        nd = QPushButton("Dismiss")
        nd.setObjectName("ghostLink")
        nd.clicked.connect(self._dismiss_notice)
        nh.addWidget(nd)
        nv.addLayout(nh)
        self.notice_msg = QLabel("")
        self.notice_msg.setWordWrap(True)
        self.notice_msg.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        nv.addWidget(self.notice_msg)
        self.notice_card = SpringDrawer(self._notice_inner, self._clock, self._relayout)
        root.addWidget(self.notice_card)

        # Activity / Audit Drawer Card
        drawer_inner = GlassCard("neutral")
        dv = QVBoxLayout(drawer_inner)
        dv.setContentsMargins(18, 12, 18, 18)
        dv.setSpacing(6)
        tabs = QHBoxLayout()
        self.tab_log_btn = QPushButton("Activity")
        self.tab_log_btn.setObjectName("tabActive")
        self.tab_log_btn.clicked.connect(lambda: self._switch_tab("log"))
        self.tab_audit_btn = QPushButton("Audit")
        self.tab_audit_btn.setObjectName("tabInactive")
        self.tab_audit_btn.clicked.connect(lambda: self._switch_tab("audit"))
        tabs.addWidget(self.tab_log_btn)
        tabs.addWidget(self.tab_audit_btn)
        tabs.addStretch()
        clr = QPushButton("Clear")
        clr.setObjectName("ghostLink")
        clr.clicked.connect(self._clear_log)
        qt = QPushButton("Quit")
        qt.setObjectName("dangerLink")
        qt.clicked.connect(self._quit_app)
        tabs.addWidget(clr)
        tabs.addWidget(qt)
        dv.addLayout(tabs)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFixedHeight(138)
        self.scroll_inner = QWidget()
        self.scroll_inner.setStyleSheet("background: transparent;")
        self.scroll_layout = QVBoxLayout(self.scroll_inner)
        self.scroll_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll_layout.setSpacing(4)
        self.scroll.setWidget(self.scroll_inner)
        dv.addWidget(self.scroll)
        self.drawer_card = SpringDrawer(drawer_inner, self._clock, self._relayout)
        root.addWidget(self.drawer_card)
        root.addStretch(1)

        self._relayout()

    def _sync_primary_btn(self) -> None:
        busy = self._state in ("thinking", "acting", "confirm")
        has_text = bool(self.goal_input.text().strip())
        self.stop_btn.setVisible(busy)
        self.send_btn.setVisible(not busy and has_text)

    def _populate_picker(self, packs: list[dict[str, Any]]) -> None:
        while self.picker_grid.count():
            item = self.picker_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._pack_buttons: dict[str, QPushButton] = {}
        for idx, pack in enumerate(packs):
            pid = str(pack["id"])
            label = str(pack.get("label") or pid)
            btn = QPushButton(label)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            path = _uri_to_path(pack.get("preview"))
            if path is not None and path.is_file():
                pix = _crop_square_pixmap(QPixmap(str(path)), 52)
                btn.setIcon(QIcon(pix))
                btn.setIconSize(QSize(26, 26))
            btn.clicked.connect(lambda _=False, p=pid: self._select_pack(p))
            self._pack_buttons[pid] = btn
            self.picker_grid.addWidget(btn, idx // 3, idx % 3)
        self._highlight_active_pack()

    def _highlight_active_pack(self) -> None:
        for pid, btn in self._pack_buttons.items():
            if pid == self._active_avatar:
                btn.setStyleSheet(
                    "background: rgba(56,189,248,46); border: 1px solid #38bdf8; "
                    "border-radius: 10px; padding: 5px 8px; color: #fff;"
                )
            else:
                btn.setStyleSheet(
                    "background: rgba(255,255,255,14); border: 1px solid transparent; "
                    "border-radius: 10px; padding: 5px 8px; color: #cbd5e1;"
                )

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self)
        icon = self.avatar.current_icon()
        if not icon.isNull():
            self.tray.setIcon(icon)
        self.tray.setToolTip("Open Skydive")
        menu = QMenu()
        act_dash = QAction("Control Center", self)
        act_dash.triggered.connect(self._toggle_dashboard)
        act_show = QAction("Show / Hide", self)
        act_show.triggered.connect(lambda: self.setVisible(not self.isVisible()))
        act_quit = QAction("Quit", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_dash)
        menu.addAction(act_show)
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.show()

    def _position_top_center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + 6
            self.move(max(geo.x(), x), max(geo.y(), y))

    def _move_by(self, delta: QPoint) -> None:
        self.move(self.x() + delta.x(), self.y() + delta.y())

    def _set_state(self, state: str) -> None:
        self._state = state or "idle"
        self.avatar.set_state(self._state)
        self.pill.set_state(self._state)
        self.waveform.set_active(self._state == "listening")
        if self._state != "listening":
            self.mic_btn.setChecked(self._bridge.is_auto_listening())

        if self._state == "listening":
            self.center_stack.setCurrentWidget(self.waveform)
        elif self._state in ("thinking", "acting"):
            if self._state == "thinking":
                self.ticker.setText("Thinking…")
            self.center_stack.setCurrentWidget(self.ticker)
        else:
            self.center_stack.setCurrentWidget(self.goal_input)
        self._sync_primary_btn()

    def _toggle_picker(self) -> None:
        show = not self.picker_card.is_open()
        if show and self._drawer_open:
            self._drawer_open = False
            self.drawer_card.set_open(False)
        self.picker_card.set_open(show)

    def _select_pack(self, pack_id: str) -> None:
        try:
            res = self._bridge.set_avatar(pack_id)
        except Exception as exc:
            self._show_notice("rose", "Avatar", str(exc))
            return
        self._active_avatar = res["active_avatar"]
        self.avatar.set_assets(res["avatars"])
        self._highlight_active_pack()
        icon = self.avatar.current_icon()
        if not icon.isNull():
            self.tray.setIcon(icon)
        self.picker_card.set_open(False)

    def _apply_avatar_result(self, res: dict[str, Any]) -> None:
        self._active_avatar = res["active_avatar"]
        self.avatar.set_assets(res["avatars"])
        self._highlight_active_pack()
        icon = self.avatar.current_icon()
        if not icon.isNull():
            self.tray.setIcon(icon)

    def _toggle_dashboard(self) -> None:
        if self._dashboard is None:
            from open_skydive.ui.dashboard import SkydiveDashboardWindow

            self._dashboard = SkydiveDashboardWindow(
                self._app,
                hud_window=self,
                on_toggle_hud=lambda: self.setVisible(not self.isVisible()),
                on_recenter_hud=self._position_top_center,
                on_avatar_changed=self._apply_avatar_result,
                on_quit=self._quit_app,
            )
        if self._dashboard.isVisible():
            self._dashboard.hide()
        else:
            self._dashboard._load_state_into_ui()
            self._dashboard.show()
            self._dashboard.raise_()
            self._dashboard.activateWindow()

    def _submit_goal(self) -> None:
        text = self.goal_input.text().strip()
        if not text:
            return
        self.goal_input.clear()
        self.notice_card.set_open(False)
        self._append_log("goal", text)
        self._bridge.submit_goal(text)

    def _on_mic_toggle(self) -> None:
        if self._bridge.is_auto_listening():
            self._bridge.stop_auto_listen()
            self.mic_btn.setChecked(False)
        elif self._bridge.is_recording():
            self._bridge.mic_stop()
            self.mic_btn.setChecked(False)
        else:
            if self._bridge.get_settings().get("auto_listen"):
                res = self._bridge.start_auto_listen()
            else:
                res = self._bridge.mic_start()
            self.mic_btn.setChecked(bool(res.get("ok")))

    def _on_toggle_text_only(self) -> None:
        res = self._bridge.toggle_text_only()
        self._text_only = bool(res.get("text_only"))
        self.text_btn.setChecked(self._text_only)

    def _on_toggle_mute(self) -> None:
        res = self._bridge.toggle_mute()
        self._muted = bool(res.get("muted"))
        self.mute_btn.setChecked(self._muted)
        self.mute_btn.set_icon("muted" if self._muted else "speaker")

    def _dismiss_privacy(self) -> None:
        self._bridge.dismiss_privacy_notice()
        self.privacy_card.set_open(False)

    def _dismiss_notice(self) -> None:
        self.notice_card.set_open(False)
        if self._state in ("error", "blocked"):
            self._set_state("idle")

    def _on_allow_gate(self) -> None:
        self.confirm_card.set_open(False)
        self.elevated_card.set_open(False)
        self._bridge.allow_action()

    def _on_resume_elevated(self) -> None:
        self.elevated_card.set_open(False)
        self._bridge.resume_elevated()

    def _on_cancel_gate(self) -> None:
        self.confirm_card.set_open(False)
        self.elevated_card.set_open(False)
        self._bridge.cancel_action()

    def _toggle_drawer(self) -> None:
        self._drawer_open = not self._drawer_open
        if self._drawer_open:
            self.picker_card.set_open(False)
            self._render_drawer()
        self.drawer_card.set_open(self._drawer_open)

    def _switch_tab(self, tab: str) -> None:
        self._active_tab = tab
        self.tab_log_btn.setObjectName("tabActive" if tab == "log" else "tabInactive")
        self.tab_audit_btn.setObjectName("tabActive" if tab == "audit" else "tabInactive")
        self.tab_log_btn.style().unpolish(self.tab_log_btn)
        self.tab_log_btn.style().polish(self.tab_log_btn)
        self.tab_audit_btn.style().unpolish(self.tab_audit_btn)
        self.tab_audit_btn.style().polish(self.tab_audit_btn)
        self._render_drawer()

    def _clear_log(self) -> None:
        self._log_items.clear()
        self._bridge.clear_session()
        self._render_drawer()

    def _append_log(self, tag: str, text: str) -> None:
        self._log_items.append((tag, text))
        self._log_items = self._log_items[-40:]
        if self._drawer_open and self._active_tab == "log":
            self._render_drawer()

    def _render_drawer(self) -> None:
        while self.scroll_layout.count():
            item = self.scroll_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if self._active_tab == "log":
            if not self._log_items:
                lbl = QLabel("No activity yet.")
                lbl.setObjectName("muted")
                self.scroll_layout.addWidget(lbl)
            else:
                for tag, text in reversed(self._log_items):
                    row = QLabel(f"[{tag}] {text}")
                    row.setWordWrap(True)
                    row.setStyleSheet(
                        "background: rgba(255,255,255,10); border-radius: 7px; padding: 5px 7px; font-size: 11px;"
                    )
                    self.scroll_layout.addWidget(row)
        else:
            entries = self._bridge.get_recent_audit(20)
            if not entries:
                lbl = QLabel("No audit entries.")
                lbl.setObjectName("muted")
                self.scroll_layout.addWidget(lbl)
            else:
                for entry in reversed(entries):
                    row = QLabel(json.dumps(entry, ensure_ascii=False))
                    row.setWordWrap(True)
                    row.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    row.setStyleSheet(
                        "background: rgba(255,255,255,10); border-radius: 7px; padding: 5px 7px; "
                        "font-family: 'Cascadia Mono', Consolas, monospace; font-size: 10px; color: rgba(186,198,220,210);"
                    )
                    self.scroll_layout.addWidget(row)
        self.scroll_layout.addStretch()

    def _show_notice(self, kind: str, badge: str, message: str) -> None:
        if kind == "emerald":
            accent, obj_name = "emerald", "badgeEmerald"
        elif kind == "amber":
            accent, obj_name = "amber", "badgeAmber"
        else:
            accent, obj_name = "rose", "badgeRose"
        self._notice_inner.set_accent(accent)
        self.notice_badge.setObjectName(obj_name)
        self.notice_badge.style().unpolish(self.notice_badge)
        self.notice_badge.style().polish(self.notice_badge)
        self.notice_badge.setText(badge)
        self.notice_msg.setText(message)
        self.notice_card.set_open(True)

    def _handle_event(self, evt: dict[str, Any]) -> None:
        if "count" in evt or "limit" in evt:
            if isinstance(evt.get("count"), int):
                self._count = evt["count"]
            if isinstance(evt.get("limit"), int):
                self._limit = evt["limit"]
            self.budget_btn.setText(f"{self._count}/{self._limit}")

        etype = evt.get("type")
        if etype == "state":
            self._set_state(str(evt.get("state") or "idle"))
        elif etype == "draft":
            text = str(evt.get("text") or "").strip()
            if text:
                self.goal_input.setText(text)
                self.goal_input.setFocus()
        elif etype == "voice_submitted":
            text = str(evt.get("text") or "").strip()
            if text:
                self.notice_card.set_open(False)
                self._append_log("voice", text)
                self.ticker.setText(f"“{text}”")
        elif etype == "step":
            tag = str(evt.get("action") or "step")
            detail = str(evt.get("message") or evt.get("speak") or evt.get("thought") or tag)
            self.ticker.setText(detail)
            self._append_log(tag, detail)
        elif etype == "confirm":
            self.elevated_card.set_open(False)
            self.confirm_model.setText(str(evt.get("model") or ""))
            self.confirm_msg.setText(str(evt.get("speak") or evt.get("thought") or "Confirm proposed actions:"))
            reasons = evt.get("reasons") or []
            self.confirm_reasons.setText("\n".join(f"• {r}" for r in reasons))
            self.confirm_card.set_open(True)
            self._set_state("confirm")
        elif etype == "elevated":
            self.confirm_card.set_open(False)
            self.elevated_msg.setText(str(evt.get("message") or f"Elevated window: {evt.get('window', '')}"))
            self.elevated_card.set_open(True)
            self._set_state("confirm")
        elif etype == "blocked":
            self._show_notice("amber", "Blocked", str(evt.get("reason") or "Protected window paused."))
            self._append_log("blocked", str(evt.get("reason") or evt.get("window") or "Blocked"))
            self._set_state("blocked")
        elif etype == "budget":
            self._show_notice("amber", "Daily Cap", str(evt.get("message") or "Daily free limit reached."))
            self._append_log("budget", str(evt.get("message") or "Limit reached"))
            self._set_state("blocked")
        elif etype == "error":
            self._show_notice("rose", "Error", str(evt.get("message") or "Something went wrong."))
            self._append_log("error", str(evt.get("message") or "Error"))
            self._set_state("error")
        elif etype == "done":
            msg = str(evt.get("message") or "Done")
            self._append_log("stopped" if evt.get("aborted") else "done", msg)
            if evt.get("ask_user") and msg:
                self._show_notice("amber", "Question", msg)
            elif not evt.get("aborted") and msg and msg.strip().lower() != "done":
                self._show_notice("emerald", "Skydive", msg)
            self._set_state("idle" if (evt.get("aborted") or evt.get("ask_user")) else "done")
        elif etype == "settings":
            s = evt.get("settings") or {}
            if "text_only" in s:
                self._text_only = bool(s["text_only"])
                self.text_btn.setChecked(self._text_only)
            if "muted" in s:
                self._muted = bool(s["muted"])
                self.mute_btn.setChecked(self._muted)
                self.mute_btn.set_icon("muted" if self._muted else "speaker")
        if self._dashboard is not None:
            self._dashboard.sync_from_event(evt)

    def closeEvent(self, event) -> None:
        self._bridge.stop_auto_listen()
        self._bridge.stop_mic_monitor()
        super().closeEvent(event)

    def _quit_app(self) -> None:
        if self._dashboard is not None:
            self._dashboard.hide()
            self._dashboard.close()
        self._bridge.stop_auto_listen()
        self._bridge.stop_mic_monitor()
        self._clock.stop_all()
        self.tray.hide()
        self._app.agent.stop()
        QApplication.quit()
