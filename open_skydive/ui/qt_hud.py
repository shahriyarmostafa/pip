"""Native 60fps translucent PySide6 (Qt 6) top-center HUD for Open Skydive."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QConicalGradient,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QMovie,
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
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from open_skydive.ui.bridge import AVATAR_STATES, HudBridge, list_avatar_packs, resolve_avatar_assets

_STATE_COLORS: dict[str, QColor] = {
    "idle": QColor(255, 255, 255, 72),
    "listening": QColor("#38bdf8"),
    "thinking": QColor("#a78bfa"),
    "acting": QColor("#34d399"),
    "confirm": QColor("#fbbf24"),
    "done": QColor("#34d399"),
    "blocked": QColor("#f59e0b"),
    "error": QColor("#fb7185"),
}

_CARD_QSS = """
QFrame#glassCard {
    background-color: rgba(15, 18, 28, 238);
    border: 1px solid rgba(255, 255, 255, 34);
    border-radius: 14px;
}
QFrame#amberCard {
    background-color: rgba(18, 18, 26, 242);
    border: 1px solid rgba(251, 191, 36, 150);
    border-radius: 14px;
}
QFrame#cyanCard {
    background-color: rgba(15, 19, 30, 242);
    border: 1px solid rgba(56, 189, 248, 130);
    border-radius: 14px;
}
QFrame#roseCard {
    background-color: rgba(20, 16, 24, 242);
    border: 1px solid rgba(251, 113, 133, 145);
    border-radius: 14px;
}
QLabel {
    color: rgba(240, 245, 255, 242);
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
    background: transparent;
}
QLabel#muted {
    color: rgba(176, 188, 210, 195);
    font-size: 11px;
}
QLabel#badgeCyan {
    color: #38bdf8;
    background-color: rgba(56, 189, 248, 36);
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#badgeAmber {
    color: #fbbf24;
    background-color: rgba(251, 191, 36, 40);
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#badgeRose {
    color: #fb7185;
    background-color: rgba(251, 113, 133, 40);
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}
QPushButton {
    background-color: rgba(255, 255, 255, 20);
    color: #f1f5f9;
    border: 1px solid rgba(255, 255, 255, 32);
    border-radius: 8px;
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: rgba(255, 255, 255, 34);
}
QPushButton:pressed {
    background-color: rgba(255, 255, 255, 16);
}
QPushButton#amberBtn {
    background-color: #fbbf24;
    color: #141106;
    border: none;
}
QPushButton#amberBtn:hover {
    background-color: #fcd34d;
}
QPushButton#ghostLink {
    background: transparent;
    border: none;
    color: rgba(186, 198, 220, 210);
    padding: 2px 6px;
}
QPushButton#ghostLink:hover {
    color: #ffffff;
    background-color: rgba(255, 255, 255, 18);
}
QPushButton#dangerLink {
    background: transparent;
    border: none;
    color: #fb7185;
    padding: 2px 6px;
}
QPushButton#dangerLink:hover {
    background-color: rgba(251, 113, 133, 28);
}
QPushButton#tabActive {
    background-color: rgba(255, 255, 255, 30);
    border: none;
    color: #ffffff;
    border-radius: 6px;
    padding: 3px 8px;
}
QPushButton#tabInactive {
    background: transparent;
    border: none;
    color: rgba(176, 188, 210, 190);
    border-radius: 6px;
    padding: 3px 8px;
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
    width: 6px;
}
QScrollBar::handle:vertical {
    background: rgba(255, 255, 255, 50);
    border-radius: 3px;
}
"""


def _uri_to_path(uri_or_path: str | None) -> Path | None:
    if not uri_or_path:
        return None
    if uri_or_path.startswith("file://"):
        parsed = urlparse(uri_or_path)
        raw = unquote(parsed.path)
        # On Windows file:///D:/path -> /D:/path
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


class AvatarOrbWidget(QWidget):
    """Rock-steady 58x58 circular avatar with 180ms opacity crossfade and .webp/.gif QMovie playback."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(58, 58)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Click to swap avatar")

        self._state = "idle"
        self._assets: dict[str, str | None] = {}
        self._pix_cache: dict[str, QPixmap] = {}
        self._current_key: str | None = None
        self._current_pix: QPixmap | None = None
        self._prev_pix: QPixmap | None = None
        self._movie: QMovie | None = None
        self._fade = 1.0

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_fade)

    def _on_fade(self, value: float) -> None:
        self._fade = float(value)
        self.update()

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
        lookup = state if state in AVATAR_STATES else "idle"
        uri = self._assets.get(lookup) or self._assets.get("idle")
        if uri == self._current_key:
            self.update()
            return
        self._current_key = uri

        # Snapshot previous frame for crisp 180ms opacity crossfade.
        if self._movie is not None:
            cur = self._movie.currentPixmap()
            if not cur.isNull():
                self._prev_pix = _crop_square_pixmap(cur, 112)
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
                        pix = _crop_square_pixmap(raw, 112)
                        self._pix_cache[str(path)] = pix
                self._current_pix = pix

        self._anim.stop()
        self._fade = 0.0 if self._prev_pix is not None else 1.0
        if self._prev_pix is not None:
            self._anim.start()
        self.update()

    def current_icon(self) -> QIcon:
        pix = self._current_pix
        if pix is None and self._movie is not None:
            pix = self._movie.currentPixmap()
        if pix is not None and not pix.isNull():
            return QIcon(pix)
        return QIcon()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        rect = QRectF(1.5, 1.5, self.width() - 3, self.height() - 3)
        rim_color = _STATE_COLORS.get(self._state, _STATE_COLORS["idle"])

        # Outer state-colored rim ring.
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, rim_color)
        grad.setColorAt(1.0, QColor(255, 255, 255, 45))
        painter.setPen(QPen(grad, 2.2))
        painter.setBrush(QColor(16, 20, 31, 248))
        painter.drawEllipse(rect)

        # Clipped portrait inside circular orb.
        inner = rect.adjusted(2.0, 2.0, -2.0, -2.0)
        clip = QPainterPath()
        clip.addEllipse(inner)
        painter.save()
        painter.setClipPath(clip)

        if self._prev_pix is not None and self._fade < 1.0:
            painter.setOpacity(1.0 - self._fade)
            painter.drawPixmap(inner.toRect(), self._prev_pix)

        active_pix = None
        if self._movie is not None:
            frame = self._movie.currentPixmap()
            if not frame.isNull():
                active_pix = _crop_square_pixmap(frame, 112)
        else:
            active_pix = self._current_pix

        if active_pix is not None and not active_pix.isNull():
            painter.setOpacity(self._fade)
            painter.drawPixmap(inner.toRect(), active_pix)
        else:
            painter.setOpacity(1.0)
            painter.setPen(QColor("#e2e8f0"))
            painter.drawText(inner, Qt.AlignmentFlag.AlignCenter, "AI")
        painter.restore()

        # Subtle corner status dot.
        dot_rect = QRectF(self.width() - 13, self.height() - 13, 10, 10)
        painter.setPen(QPen(QColor(14, 17, 24, 245), 2.0))
        painter.setBrush(rim_color if self._state != "idle" else QColor(148, 163, 184, 220))
        painter.drawEllipse(dot_rect)


class WaveformWidget(QWidget):
    """Smooth 60fps reactive audio waveform shown while Listening."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        self._phase += 0.16
        self.update()

    def set_active(self, active: bool) -> None:
        if active:
            self._timer.start()
        else:
            self._timer.stop()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        bars = 14
        gap = 3
        bw = 3.5
        total_w = bars * bw + (bars - 1) * gap
        start_x = 4.0
        cy = self.height() / 2.0
        for i in range(bars):
            amp = abs(math.sin(self._phase + i * 0.52)) * 9.0 + abs(math.cos(self._phase * 0.7 - i * 0.3)) * 4.0
            h = max(4.0, min(18.0, 4.0 + amp))
            x = start_x + i * (bw + gap)
            color = QColor("#67e8f9") if i % 3 == 0 else QColor("#38bdf8")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(x, cy - h / 2.0, bw, h), 1.8, 1.8)
        painter.setPen(QColor("#bae6fd"))
        painter.drawText(
            QRectF(start_x + total_w + 8, 0, max(20.0, self.width() - total_w - 14), self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            "Listening…",
        )


class PillBarWidget(QWidget):
    """Sleek 340x40px dark glass capsule with 60fps QConicalGradient thinking sweep."""

    drag_requested = Signal(QPoint)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(340, 40)
        self._state = "idle"
        self._angle = 0.0
        self._dragging = False
        self._drag_origin = QPoint()

        self._spin_timer = QTimer(self)
        self._spin_timer.setInterval(16)
        self._spin_timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        self._angle = (self._angle + 3.2) % 360.0
        self.update()

    def set_state(self, state: str) -> None:
        self._state = state
        if state == "thinking":
            self._spin_timer.start()
        else:
            self._spin_timer.stop()
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_origin = event.globalPosition().toPoint()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            now = event.globalPosition().toPoint()
            delta = now - self._drag_origin
            self._drag_origin = now
            self.drag_requested.emit(delta)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        outer = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        radius = outer.height() / 2.0

        # Outer border: 60fps conic sweep in Thinking, crisp state-colored rim otherwise.
        if self._state == "thinking":
            conic = QConicalGradient(outer.center(), -self._angle)
            conic.setColorAt(0.0, QColor(56, 189, 248, 0))
            conic.setColorAt(0.18, QColor(56, 189, 248, 245))
            conic.setColorAt(0.36, QColor(167, 139, 250, 255))
            conic.setColorAt(0.54, QColor(244, 114, 182, 240))
            conic.setColorAt(0.75, QColor(56, 189, 248, 0))
            conic.setColorAt(1.0, QColor(56, 189, 248, 0))
            pen = QPen(conic, 1.8)
        else:
            pen = QPen(_STATE_COLORS.get(self._state, _STATE_COLORS["idle"]), 1.4)

        painter.setPen(pen)
        painter.setBrush(QColor(13, 16, 24, 236))
        painter.drawRoundedRect(outer, radius, radius)

        # Subtle top glass specular line.
        painter.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
        painter.drawLine(
            QPoint(int(radius), 2),
            QPoint(int(self.width() - radius), 2),
        )


def _icon_btn(text: str, tooltip: str, checkable: bool = False) -> QToolButton:
    btn = QToolButton()
    btn.setText(text)
    btn.setToolTip(tooltip)
    btn.setCheckable(checkable)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setFixedSize(24, 24)
    btn.setStyleSheet(
        """
        QToolButton {
            background: transparent;
            color: rgba(203, 213, 225, 210);
            border: none;
            border-radius: 12px;
            font-size: 12px;
            font-weight: 600;
        }
        QToolButton:hover {
            background: rgba(255, 255, 255, 28);
            color: #ffffff;
        }
        QToolButton:checked {
            background: rgba(56, 189, 248, 48);
            color: #7dd3fc;
        }
        """
    )
    return btn


class SkydiveHudWindow(QWidget):
    """Frameless, truly transparent, always-on-top Qt 6 HUD docked top-center."""

    event_received = Signal(dict)

    def __init__(self, app_container: Any) -> None:
        super().__init__()
        self._app = app_container
        self._bridge: HudBridge = app_container.bridge
        self._state = "idle"
        self._drawer_open = False
        self._active_tab = "log"
        self._log_items: list[tuple[str, str]] = []
        self._mic_held = False

        self.setWindowTitle("Open Skydive")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet(_CARD_QSS)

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

    def _build_ui(self, init: dict[str, Any]) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)
        root.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)

        # Top row: Avatar Orb + Tiny Glass Pill
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)
        top_row.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

        self.avatar = AvatarOrbWidget()
        self.avatar.set_assets(init["avatars"])
        self.avatar.clicked.connect(self._toggle_picker)
        top_row.addWidget(self.avatar)

        self.pill = PillBarWidget()
        self.pill.drag_requested.connect(self._move_by)
        pill_layout = QHBoxLayout(self.pill)
        pill_layout.setContentsMargins(8, 0, 7, 0)
        pill_layout.setSpacing(3)

        self.grip = QLabel("⋮⋮")
        self.grip.setStyleSheet("color: rgba(148,163,184,120); font-size: 11px; padding: 0 2px;")
        self.grip.setCursor(Qt.CursorShape.OpenHandCursor)
        self.grip.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        pill_layout.addWidget(self.grip)

        self.mic_btn = _icon_btn("🎤", "Hold to talk (push-to-talk)")
        self.mic_btn.pressed.connect(self._on_mic_down)
        self.mic_btn.released.connect(self._on_mic_up)
        pill_layout.addWidget(self.mic_btn)

        # Center stack: input | waveform | status ticker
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
                font-size: 12px;
                padding: 0 3px;
                selection-background-color: rgba(56, 189, 248, 90);
            }
            """
        )
        self.goal_input.returnPressed.connect(self._submit_goal)
        self.center_stack.addWidget(self.goal_input)

        self.waveform = WaveformWidget()
        self.center_stack.addWidget(self.waveform)

        self.ticker = QLabel("Thinking…")
        self.ticker.setStyleSheet("color: #e2e8f0; font-size: 11.5px; padding: 0 3px;")
        self.center_stack.addWidget(self.ticker)

        pill_layout.addWidget(self.center_stack, 1)

        self.stop_btn = _icon_btn("■", "Stop active task (F12)")
        self.stop_btn.setStyleSheet(
            self.stop_btn.styleSheet() + "QToolButton { color: #fb7185; background: rgba(251,113,133,38); }"
        )
        self.stop_btn.clicked.connect(lambda: self._bridge.stop())
        self.stop_btn.hide()
        pill_layout.addWidget(self.stop_btn)

        self.text_btn = _icon_btn("T", "Text-Only privacy mode (no screenshots)", checkable=True)
        self.text_btn.setChecked(self._text_only)
        self.text_btn.clicked.connect(self._on_toggle_text_only)
        pill_layout.addWidget(self.text_btn)

        self.mute_btn = _icon_btn("🔇" if self._muted else "🔊", "Mute offline voice reply", checkable=True)
        self.mute_btn.setChecked(self._muted)
        self.mute_btn.clicked.connect(self._on_toggle_mute)
        pill_layout.addWidget(self.mute_btn)

        self.budget_btn = QPushButton(f"{self._count}/{self._limit}")
        self.budget_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.budget_btn.setToolTip("Daily free requests — click to toggle Activity / Audit")
        self.budget_btn.setFixedHeight(22)
        self.budget_btn.setStyleSheet(
            """
            QPushButton {
                background: rgba(255, 255, 255, 18);
                border: 1px solid rgba(255, 255, 255, 24);
                border-radius: 11px;
                color: #e2e8f0;
                font-family: "Cascadia Mono", Consolas, monospace;
                font-size: 10px;
                padding: 0 7px;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 32);
            }
            """
        )
        self.budget_btn.clicked.connect(self._toggle_drawer)
        pill_layout.addWidget(self.budget_btn)

        top_row.addWidget(self.pill)
        root.addLayout(top_row)

        # Downward Avatar Picker Card
        self.picker_card = QFrame()
        self.picker_card.setObjectName("glassCard")
        self.picker_card.setFixedWidth(406)
        picker_v = QVBoxLayout(self.picker_card)
        picker_v.setContentsMargins(10, 8, 10, 10)
        picker_v.setSpacing(6)
        p_title = QLabel("CHOOSE AVATAR")
        p_title.setObjectName("muted")
        picker_v.addWidget(p_title)
        self.picker_grid = QGridLayout()
        self.picker_grid.setSpacing(6)
        picker_v.addLayout(self.picker_grid)
        self._populate_picker(init["avatar_packs"])
        self.picker_card.hide()
        root.addWidget(self.picker_card)

        # Privacy First Notice Card
        self.privacy_card = QFrame()
        self.privacy_card.setObjectName("cyanCard")
        self.privacy_card.setFixedWidth(406)
        pv = QVBoxLayout(self.privacy_card)
        pv.setContentsMargins(12, 10, 12, 10)
        pv.setSpacing(5)
        pv_h = QHBoxLayout()
        b = QLabel("Privacy First")
        b.setObjectName("badgeCyan")
        pv_h.addWidget(b)
        pv_h.addStretch()
        got_it = QPushButton("Got it")
        got_it.setObjectName("ghostLink")
        got_it.clicked.connect(self._dismiss_privacy)
        pv_h.addWidget(got_it)
        pv.addLayout(pv_h)
        pv_msg = QLabel(
            "Enable Zero Data Retention & disable prompt logging at "
            "<b>openrouter.ai/settings/privacy</b>, and cap your API key spend limit at <b>$0</b>."
        )
        pv_msg.setWordWrap(True)
        pv.addWidget(pv_msg)
        self.privacy_card.setVisible(bool(init["show_privacy_notice"]))
        root.addWidget(self.privacy_card)

        # Guardrail Confirm Card
        self.confirm_card = QFrame()
        self.confirm_card.setObjectName("amberCard")
        self.confirm_card.setFixedWidth(406)
        cv = QVBoxLayout(self.confirm_card)
        cv.setContentsMargins(12, 10, 12, 10)
        cv.setSpacing(5)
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
        self.confirm_reasons.setStyleSheet("color: #fbbf24; font-size: 11px;")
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
        self.confirm_card.hide()
        root.addWidget(self.confirm_card)

        # Elevated Window Card
        self.elevated_card = QFrame()
        self.elevated_card.setObjectName("amberCard")
        self.elevated_card.setFixedWidth(406)
        ev = QVBoxLayout(self.elevated_card)
        ev.setContentsMargins(12, 10, 12, 10)
        ev.setSpacing(5)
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
        self.elevated_card.hide()
        root.addWidget(self.elevated_card)

        # Notice / Blocked / Error Card
        self.notice_card = QFrame()
        self.notice_card.setObjectName("roseCard")
        self.notice_card.setFixedWidth(406)
        nv = QVBoxLayout(self.notice_card)
        nv.setContentsMargins(12, 10, 12, 10)
        nv.setSpacing(4)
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
        self.notice_card.hide()
        root.addWidget(self.notice_card)

        # Activity / Audit Drawer Card
        self.drawer_card = QFrame()
        self.drawer_card.setObjectName("glassCard")
        self.drawer_card.setFixedWidth(406)
        dv = QVBoxLayout(self.drawer_card)
        dv.setContentsMargins(10, 8, 10, 10)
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
        self.scroll.setMaximumHeight(150)
        self.scroll_inner = QWidget()
        self.scroll_inner.setStyleSheet("background: transparent;")
        self.scroll_layout = QVBoxLayout(self.scroll_inner)
        self.scroll_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll_layout.setSpacing(4)
        self.scroll.setWidget(self.scroll_inner)
        dv.addWidget(self.scroll)
        self.drawer_card.hide()
        root.addWidget(self.drawer_card)

        self.adjustSize()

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
                pix = _crop_square_pixmap(QPixmap(str(path)), 48)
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
                    "background: rgba(56,189,248,48); border: 1px solid #38bdf8; border-radius: 9px; padding: 4px 6px; color: #fff;"
                )
            else:
                btn.setStyleSheet(
                    "background: rgba(255,255,255,14); border: 1px solid transparent; border-radius: 9px; padding: 4px 6px; color: #cbd5e1;"
                )

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self)
        icon = self.avatar.current_icon()
        if not icon.isNull():
            self.tray.setIcon(icon)
        self.tray.setToolTip("Open Skydive")
        menu = QMenu()
        act_show = QAction("Show / Hide", self)
        act_show.triggered.connect(lambda: self.setVisible(not self.isVisible()))
        act_quit = QAction("Quit", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_show)
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.show()

    def _position_top_center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + 10
            self.move(max(geo.x(), x), max(geo.y(), y))

    def _move_by(self, delta: QPoint) -> None:
        self.move(self.x() + delta.x(), self.y() + delta.y())

    def _relayout(self) -> None:
        self.adjustSize()

    def _set_state(self, state: str) -> None:
        self._state = state or "idle"
        self.avatar.set_state(self._state)
        self.pill.set_state(self._state)
        busy = self._state in ("thinking", "acting", "confirm")
        self.stop_btn.setVisible(busy)
        self.waveform.set_active(self._state == "listening")

        if self._state == "listening":
            self.center_stack.setCurrentWidget(self.waveform)
        elif self._state in ("thinking", "acting"):
            if self._state == "thinking":
                self.ticker.setText("Thinking…")
            self.center_stack.setCurrentWidget(self.ticker)
        else:
            self.center_stack.setCurrentWidget(self.goal_input)

    def _toggle_picker(self) -> None:
        show = not self.picker_card.isVisible()
        self.picker_card.setVisible(show)
        if show:
            self.drawer_card.hide()
            self._drawer_open = False
        self._relayout()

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
        self.picker_card.hide()
        self._relayout()

    def _submit_goal(self) -> None:
        text = self.goal_input.text().strip()
        if not text:
            return
        self.goal_input.clear()
        self.notice_card.hide()
        self._append_log("goal", text)
        self._bridge.submit_goal(text)
        self._relayout()

    def _on_mic_down(self) -> None:
        if self._mic_held:
            return
        self._mic_held = True
        self._bridge.mic_start()

    def _on_mic_up(self) -> None:
        if not self._mic_held:
            return
        self._mic_held = False
        self._bridge.mic_stop()

    def _on_toggle_text_only(self) -> None:
        res = self._bridge.toggle_text_only()
        self._text_only = bool(res.get("text_only"))
        self.text_btn.setChecked(self._text_only)

    def _on_toggle_mute(self) -> None:
        res = self._bridge.toggle_mute()
        self._muted = bool(res.get("muted"))
        self.mute_btn.setChecked(self._muted)
        self.mute_btn.setText("🔇" if self._muted else "🔊")

    def _dismiss_privacy(self) -> None:
        self._bridge.dismiss_privacy_notice()
        self.privacy_card.hide()
        self._relayout()

    def _dismiss_notice(self) -> None:
        self.notice_card.hide()
        if self._state in ("error", "blocked"):
            self._set_state("idle")
        self._relayout()

    def _on_allow_gate(self) -> None:
        self.confirm_card.hide()
        self.elevated_card.hide()
        self._bridge.allow_action()
        self._relayout()

    def _on_resume_elevated(self) -> None:
        self.elevated_card.hide()
        self._bridge.resume_elevated()
        self._relayout()

    def _on_cancel_gate(self) -> None:
        self.confirm_card.hide()
        self.elevated_card.hide()
        self._bridge.cancel_action()
        self._relayout()

    def _toggle_drawer(self) -> None:
        self._drawer_open = not self._drawer_open
        self.drawer_card.setVisible(self._drawer_open)
        if self._drawer_open:
            self.picker_card.hide()
            self._render_drawer()
        self._relayout()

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
                        "background: rgba(255,255,255,10); border-radius: 6px; padding: 4px 6px; font-size: 11px;"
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
                        "background: rgba(255,255,255,10); border-radius: 6px; padding: 4px 6px; "
                        "font-family: Consolas, monospace; font-size: 10px; color: rgba(186,198,220,210);"
                    )
                    self.scroll_layout.addWidget(row)
        self.scroll_layout.addStretch()

    def _show_notice(self, kind: str, badge: str, message: str) -> None:
        self.notice_card.setObjectName("amberCard" if kind == "amber" else "roseCard")
        self.notice_badge.setObjectName("badgeAmber" if kind == "amber" else "badgeRose")
        self.notice_card.style().unpolish(self.notice_card)
        self.notice_card.style().polish(self.notice_card)
        self.notice_badge.style().unpolish(self.notice_badge)
        self.notice_badge.style().polish(self.notice_badge)
        self.notice_badge.setText(badge)
        self.notice_msg.setText(message)
        self.notice_card.show()
        self._relayout()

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
        elif etype == "step":
            tag = str(evt.get("action") or "step")
            detail = str(evt.get("message") or evt.get("speak") or evt.get("thought") or tag)
            self.ticker.setText(detail)
            self._append_log(tag, detail)
        elif etype == "confirm":
            self.elevated_card.hide()
            self.confirm_model.setText(str(evt.get("model") or ""))
            self.confirm_msg.setText(str(evt.get("speak") or evt.get("thought") or "Confirm proposed actions:"))
            reasons = evt.get("reasons") or []
            self.confirm_reasons.setText("\n".join(f"• {r}" for r in reasons))
            self.confirm_card.show()
            self._set_state("confirm")
        elif etype == "elevated":
            self.confirm_card.hide()
            self.elevated_msg.setText(str(evt.get("message") or f"Elevated window: {evt.get('window', '')}"))
            self.elevated_card.show()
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
            self._set_state("idle" if (evt.get("aborted") or evt.get("ask_user")) else "done")
        self._relayout()

    def _quit_app(self) -> None:
        self.tray.hide()
        self._app.agent.stop()
        QApplication.quit()
