"""Apple-grade translucent PySide6 Control Center dashboard for Open Skydive."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from open_skydive.ui.bridge import HudBridge

_DASH_QSS = """
QLabel {
    color: rgba(244, 247, 255, 240);
    font-family: "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif;
    font-size: 12px;
    background: transparent;
}
QLabel#dashTitle {
    color: rgba(248, 250, 255, 250);
    font-size: 13.5px;
    font-weight: 600;
}
QLabel#pageTitle {
    color: rgba(248, 250, 255, 250);
    font-size: 17px;
    font-weight: 600;
}
QLabel#sectionLabel {
    color: rgba(164, 178, 206, 200);
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.7px;
}
QLabel#muted {
    color: rgba(164, 178, 206, 195);
    font-size: 11px;
}
QFrame#panelCard {
    background-color: rgba(255, 255, 255, 11);
    border: 1px solid rgba(255, 255, 255, 22);
    border-radius: 12px;
}
QPushButton {
    background-color: rgba(255, 255, 255, 18);
    color: rgba(242, 246, 255, 238);
    border: 1px solid rgba(255, 255, 255, 26);
    border-radius: 8px;
    padding: 6px 12px;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 11.5px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: rgba(255, 255, 255, 30);
    border-color: rgba(255, 255, 255, 42);
}
QPushButton:pressed {
    background-color: rgba(255, 255, 255, 12);
}
QPushButton#primaryBtn {
    background-color: rgba(56, 189, 248, 215);
    color: #06131c;
    border: none;
}
QPushButton#primaryBtn:hover {
    background-color: #7dd3fc;
}
QPushButton#dangerBtn {
    background-color: rgba(251, 113, 133, 36);
    color: #fda4af;
    border: 1px solid rgba(251, 113, 133, 88);
}
QPushButton#dangerBtn:hover {
    background-color: rgba(251, 113, 133, 62);
    color: #ffe4e6;
}
QPushButton#closeBtn {
    background: transparent;
    border: none;
    color: rgba(203, 213, 225, 210);
    border-radius: 12px;
    font-size: 15px;
    font-weight: 500;
    padding: 0;
}
QPushButton#closeBtn:hover {
    background-color: rgba(251, 113, 133, 56);
    color: #fda4af;
}
QPushButton#navBtn {
    background: transparent;
    border: 1px solid transparent;
    color: rgba(190, 202, 224, 210);
    border-radius: 9px;
    padding: 8px 12px;
    text-align: left;
    font-size: 12px;
    font-weight: 500;
}
QPushButton#navBtn:hover {
    background-color: rgba(255, 255, 255, 16);
    color: #ffffff;
}
QPushButton#navBtnActive {
    background-color: rgba(56, 189, 248, 38);
    border: 1px solid rgba(56, 189, 248, 92);
    color: #e0f2fe;
    border-radius: 9px;
    padding: 8px 12px;
    text-align: left;
    font-size: 12px;
    font-weight: 600;
}
QComboBox, QSpinBox {
    background-color: rgba(14, 18, 28, 215);
    color: rgba(242, 246, 255, 240);
    border: 1px solid rgba(255, 255, 255, 30);
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 11.5px;
    min-height: 20px;
}
QComboBox:hover, QSpinBox:hover {
    border-color: rgba(56, 189, 248, 120);
}
QComboBox::drop-down {
    border: none;
    width: 20px;
}
QComboBox QAbstractItemView {
    background-color: #131824;
    color: #f1f5f9;
    border: 1px solid rgba(255, 255, 255, 34);
    selection-background-color: rgba(56, 189, 248, 80);
    outline: 0;
}
QCheckBox {
    color: rgba(235, 241, 252, 235);
    font-size: 12px;
    spacing: 8px;
    background: transparent;
}
QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1px solid rgba(255, 255, 255, 52);
    background-color: rgba(255, 255, 255, 14);
}
QCheckBox::indicator:checked {
    background-color: #38bdf8;
    border-color: #7dd3fc;
}
QSlider::groove:horizontal {
    height: 5px;
    border-radius: 2.5px;
    background-color: rgba(255, 255, 255, 26);
}
QSlider::sub-page:horizontal {
    height: 5px;
    border-radius: 2.5px;
    background-color: #38bdf8;
}
QSlider::handle:horizontal {
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
    background-color: #f8fafc;
    border: 1px solid rgba(56, 189, 248, 190);
}
QProgressBar {
    background-color: rgba(255, 255, 255, 18);
    border: none;
    border-radius: 5px;
    height: 10px;
    text-align: center;
}
QProgressBar::chunk {
    border-radius: 5px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #38bdf8, stop:1 #34d399);
}
QListWidget {
    background-color: rgba(10, 13, 22, 165);
    border: 1px solid rgba(255, 255, 255, 20);
    border-radius: 8px;
    color: rgba(214, 224, 242, 225);
    font-family: "Cascadia Mono", Consolas, monospace;
    font-size: 10.5px;
    padding: 4px;
    outline: 0;
}
QScrollArea {
    background: transparent;
    border: none;
}
QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 2px 0;
}
QScrollBar::handle:vertical {
    background: rgba(255, 255, 255, 48);
    border-radius: 3px;
    min-height: 22px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
"""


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


def _crop_circle_icon(path: Path, size: int = 56) -> QIcon:
    raw = QPixmap(str(path))
    if raw.isNull():
        return QIcon()
    w, h = raw.width(), raw.height()
    side = min(w, h)
    x = (w - side) // 2
    y = max(0, (h - side) // 3)
    sq = raw.copy(x, y, side, side).scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    out = QPixmap(size, size)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    clip = QPainterPath()
    clip.addEllipse(QRectF(0, 0, size, size))
    p.setClipPath(clip)
    p.drawPixmap(0, 0, sq)
    p.end()
    return QIcon(out)


def _card() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("panelCard")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(8)
    return frame, lay


class MicMeterWidget(QWidget):
    """Smooth 60fps horizontal segmented microphone level meter with peak hold."""

    def __init__(self, level_provider: Callable[[], float], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._level_provider = level_provider
        self._active = False
        self._level = 0.0
        self._peak = 0.0
        self._segments = 28
        self.setFixedHeight(16)
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if self._active:
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._level = 0.0
            self._peak = 0.0
            self.update()

    def _tick(self) -> None:
        try:
            raw = max(0.0, min(1.0, float(self._level_provider())))
        except Exception:
            raw = 0.0
        if raw > self._level:
            self._level += (raw - self._level) * 0.55
        else:
            self._level += (raw - self._level) * 0.16
        if self._level >= self._peak:
            self._peak = self._level
        else:
            self._peak = max(0.0, self._peak - 0.012)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)

        gap = 3.0
        seg_w = max(2.0, (self.width() - gap * (self._segments - 1)) / self._segments)
        lit = int(round(self._level * self._segments))
        peak_idx = int(round(self._peak * (self._segments - 1))) if self._peak > 0.02 else -1

        for i in range(self._segments):
            x = i * (seg_w + gap)
            rect = QRectF(x, 2.0, seg_w, self.height() - 4.0)
            ratio = i / max(1, self._segments - 1)
            if ratio < 0.58:
                on_col = QColor("#38bdf8") if ratio < 0.30 else QColor("#34d399")
            elif ratio < 0.82:
                on_col = QColor("#fbbf24")
            else:
                on_col = QColor("#fb7185")

            if i < lit or i == peak_idx:
                p.setBrush(on_col)
            else:
                p.setBrush(QColor(255, 255, 255, 20))
            p.drawRoundedRect(rect, 2.0, 2.0)


class SkydiveDashboardWindow(QWidget):
    """Frameless translucent obsidian-glass Control Center for Open Skydive."""

    catalog_loaded = Signal(dict)

    def __init__(
        self,
        app_container: Any,
        hud_window: Any = None,
        on_toggle_hud: Callable[[], None] | None = None,
        on_recenter_hud: Callable[[], None] | None = None,
        on_avatar_changed: Callable[[dict[str, Any]], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._app = app_container
        self._bridge: HudBridge = app_container.bridge
        self._hud = hud_window
        self._on_toggle_hud = on_toggle_hud
        self._on_recenter_hud = on_recenter_hud
        self._on_avatar_changed = on_avatar_changed
        self._on_quit = on_quit

        self._dragging = False
        self._drag_offset = QPoint()
        self._monitoring = False
        self._activity_lines: list[str] = []
        self._updating_ui = False
        self._avatar_buttons: dict[str, QPushButton] = {}
        self._nav_buttons: list[QPushButton] = []

        self.setWindowTitle("Open Skydive — Control Center")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(740, 540)
        self.setStyleSheet(_DASH_QSS)

        self.catalog_loaded.connect(self._apply_catalog)

        self._build_ui()
        self._load_state_into_ui()
        self._center_on_screen()

    def _center_on_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + (geo.height() - self.height()) // 2
            self.move(max(geo.x(), x), max(geo.y(), y))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        outer = QRectF(8.0, 8.0, self.width() - 16.0, self.height() - 16.0)
        radius = 18.0

        # Soft layered ambient shadow.
        p.setPen(Qt.PenStyle.NoPen)
        for spread, dy, alpha in ((8.0, 4.0, 22), (4.0, 2.0, 34)):
            p.setBrush(QColor(0, 0, 0, alpha))
            p.drawRoundedRect(outer.adjusted(-spread, -spread + dy, spread, spread + dy), radius + spread, radius + spread)

        # Dark obsidian glass fill.
        fill = QLinearGradient(outer.topLeft(), outer.bottomLeft())
        fill.setColorAt(0.0, QColor(20, 24, 35, 244))
        fill.setColorAt(1.0, QColor(11, 13, 21, 250))
        p.setPen(QPen(QColor(255, 255, 255, 38), 1.15))
        p.setBrush(fill)
        p.drawRoundedRect(outer, radius, radius)

        # Top specular edge sheen.
        spec = QLinearGradient(outer.topLeft(), QPointF(outer.left(), outer.top() + 26))
        spec.setColorAt(0.0, QColor(255, 255, 255, 36))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(QPen(spec, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(outer.adjusted(1.0, 1.0, -1.0, -1.0), radius - 1.0, radius - 1.0)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 48:
            self._dragging = True
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False
        super().mouseReleaseEvent(event)

    def closeEvent(self, event) -> None:
        self._stop_monitoring()
        super().closeEvent(event)

    def hideEvent(self, event) -> None:
        self._stop_monitoring()
        super().hideEvent(event)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 20)
        root.setSpacing(10)

        # Draggable top titlebar
        header = QHBoxLayout()
        header.setContentsMargins(4, 2, 0, 4)
        title = QLabel("Open Skydive — Control Center")
        title.setObjectName("dashTitle")
        header.addWidget(title)
        header.addStretch()
        self.status_pill = QLabel("IDLE")
        self.status_pill.setStyleSheet(
            "color: #94a3b8; background: rgba(255,255,255,14); border-radius: 9px; "
            "padding: 2px 10px; font-size: 10px; font-weight: 700; letter-spacing: 0.6px;"
        )
        header.addWidget(self.status_pill)
        close_btn = QPushButton("×")
        close_btn.setObjectName("closeBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("Close Control Center")
        close_btn.clicked.connect(self.hide)
        header.addWidget(close_btn)
        root.addLayout(header)

        # Divider
        div = QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet("background-color: rgba(255, 255, 255, 18);")
        root.addWidget(div)

        # Body: sidebar + stacked pages
        body = QHBoxLayout()
        body.setSpacing(14)

        sidebar = QVBoxLayout()
        sidebar.setSpacing(4)
        nav_labels = (
            "Audio & Mic",
            "Models & Budget",
            "Safety & Privacy",
            "Avatar & HUD",
            "Activity & Audit",
        )
        for idx, text in enumerate(nav_labels):
            btn = QPushButton(text)
            btn.setObjectName("navBtnActive" if idx == 0 else "navBtn")
            btn.setFixedWidth(164)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=idx: self._select_tab(i))
            self._nav_buttons.append(btn)
            sidebar.addWidget(btn)
        sidebar.addStretch()
        body.addLayout(sidebar)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_audio_page())
        self.pages.addWidget(self._build_models_page())
        self.pages.addWidget(self._build_safety_page())
        self.pages.addWidget(self._build_avatar_page())
        self.pages.addWidget(self._build_activity_page())
        body.addWidget(self.pages, 1)

        root.addLayout(body, 1)

    def _select_tab(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        for i, btn in enumerate(self._nav_buttons):
            btn.setObjectName("navBtnActive" if i == index else "navBtn")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if index == 4:
            self._refresh_audit()

    def _wrap_scroll(self, content: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(content)
        return area

    def _build_audio_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(10)

        h = QLabel("Audio & Microphone")
        h.setObjectName("pageTitle")
        lay.addWidget(h)

        # Mic Input card
        c1, l1 = _card()
        sec1 = QLabel("MICROPHONE INPUT")
        sec1.setObjectName("sectionLabel")
        l1.addWidget(sec1)

        row_dev = QHBoxLayout()
        self.mic_combo = QComboBox()
        self.mic_combo.currentIndexChanged.connect(self._on_mic_device_changed)
        refresh_dev = QPushButton("Refresh")
        refresh_dev.clicked.connect(self._refresh_mic_devices)
        row_dev.addWidget(self.mic_combo, 1)
        row_dev.addWidget(refresh_dev)
        l1.addLayout(row_dev)

        row_mon = QHBoxLayout()
        self.monitor_btn = QPushButton("Start Live Mic Monitor")
        self.monitor_btn.setCheckable(True)
        self.monitor_btn.clicked.connect(self._toggle_monitor)
        row_mon.addWidget(self.monitor_btn)
        self.mic_status = QLabel("Monitor off")
        self.mic_status.setObjectName("muted")
        row_mon.addWidget(self.mic_status, 1)
        l1.addLayout(row_mon)

        self.mic_meter = MicMeterWidget(self._current_meter_level)
        l1.addWidget(self.mic_meter)

        # Gain slider
        row_gain = QHBoxLayout()
        row_gain.addWidget(QLabel("Mic Gain"))
        self.gain_slider = QSlider(Qt.Orientation.Horizontal)
        self.gain_slider.setRange(50, 300)
        self.gain_slider.setValue(100)
        self.gain_slider.valueChanged.connect(self._on_gain_changed)
        self.gain_value_lbl = QLabel("1.0×")
        self.gain_value_lbl.setFixedWidth(40)
        self.gain_value_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row_gain.addWidget(self.gain_slider, 1)
        row_gain.addWidget(self.gain_value_lbl)
        l1.addLayout(row_gain)
        lay.addWidget(c1)

        # Speech-to-Text card
        c2, l2 = _card()
        sec2 = QLabel("SPEECH RECOGNITION (LOCAL WHISPER)")
        sec2.setObjectName("sectionLabel")
        l2.addWidget(sec2)

        row_stt = QHBoxLayout()
        row_stt.addWidget(QLabel("Model Size"))
        self.stt_combo = QComboBox()
        self.stt_combo.addItems(["tiny.en", "base.en", "small.en"])
        self.stt_combo.currentTextChanged.connect(self._on_stt_model_changed)
        row_stt.addWidget(self.stt_combo, 1)
        l2.addLayout(row_stt)

        row_test = QHBoxLayout()
        self.stt_test_btn = QPushButton("Test Transcription (Start)")
        self.stt_test_btn.setObjectName("primaryBtn")
        self.stt_test_btn.clicked.connect(self._on_stt_test_toggle)
        row_test.addWidget(self.stt_test_btn)
        row_test.addStretch()
        l2.addLayout(row_test)

        self.stt_result_lbl = QLabel("Click to record a test phrase; result appears here.")
        self.stt_result_lbl.setObjectName("muted")
        self.stt_result_lbl.setWordWrap(True)
        l2.addWidget(self.stt_result_lbl)

        self.auto_listen_chk = QCheckBox("Hands-free auto-listen (speak anytime, no clicking)")
        self.auto_listen_chk.toggled.connect(lambda v: self._save_setting("auto_listen", bool(v)))
        l2.addWidget(self.auto_listen_chk)

        self.auto_submit_chk = QCheckBox("Auto-run voice commands (no Enter needed)")
        self.auto_submit_chk.toggled.connect(lambda v: self._save_setting("auto_submit_voice", bool(v)))
        l2.addWidget(self.auto_submit_chk)
        lay.addWidget(c2)

        # Offline TTS card
        c3, l3 = _card()
        sec3 = QLabel("VOICE OUTPUT (OFFLINE SAPI5)")
        sec3.setObjectName("sectionLabel")
        l3.addWidget(sec3)
        row_tts = QHBoxLayout()
        self.mute_chk = QCheckBox("Mute voice replies")
        self.mute_chk.toggled.connect(self._on_mute_toggled)
        tts_test = QPushButton("Speak Test")
        tts_test.clicked.connect(lambda: self._bridge.test_tts())
        row_tts.addWidget(self.mute_chk)
        row_tts.addStretch()
        row_tts.addWidget(tts_test)
        l3.addLayout(row_tts)
        lay.addWidget(c3)

        lay.addStretch()
        return self._wrap_scroll(page)

    def _build_models_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(10)

        h = QLabel("Models & Free Budget")
        h.setObjectName("pageTitle")
        lay.addWidget(h)

        c0, l0 = _card()
        sec0 = QLabel("ENGINE / LOCAL GEMMA 4 (OLLAMA)")
        sec0.setObjectName("sectionLabel")
        l0.addWidget(sec0)

        row_prov = QHBoxLayout()
        row_prov.addWidget(QLabel("Provider"))
        self.provider_combo = QComboBox()
        self.provider_combo.addItem("Hybrid (Local Gemma 4 → OpenRouter :free)", "hybrid")
        self.provider_combo.addItem("Local Only (Ollama — 100% Offline)", "ollama")
        self.provider_combo.addItem("Cloud Only (OpenRouter :free)", "openrouter")
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        row_prov.addWidget(self.provider_combo, 1)
        l0.addLayout(row_prov)

        row_ol = QHBoxLayout()
        row_ol.addWidget(QLabel("Local Model"))
        self.ollama_combo = QComboBox()
        self.ollama_combo.setEditable(True)
        self.ollama_combo.currentTextChanged.connect(self._on_ollama_model_changed)
        ref_ol = QPushButton("Refresh Local")
        ref_ol.clicked.connect(self._refresh_ollama_models)
        row_ol.addWidget(self.ollama_combo, 1)
        row_ol.addWidget(ref_ol)
        l0.addLayout(row_ol)
        lay.addWidget(c0)

        c1, l1 = _card()
        sec1 = QLabel("DAILY $0 FREE REQUEST CAP")
        sec1.setObjectName("sectionLabel")
        l1.addWidget(sec1)
        row_b = QHBoxLayout()
        self.budget_lbl = QLabel("0 / 50 used today")
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(1, 1000)
        self.limit_spin.valueChanged.connect(lambda v: self._save_setting("daily_request_limit", int(v)))
        row_b.addWidget(self.budget_lbl, 1)
        row_b.addWidget(QLabel("Daily Limit"))
        row_b.addWidget(self.limit_spin)
        l1.addLayout(row_b)
        self.budget_bar = QProgressBar()
        self.budget_bar.setRange(0, 50)
        self.budget_bar.setValue(0)
        self.budget_bar.setTextVisible(False)
        l1.addWidget(self.budget_bar)
        lay.addWidget(c1)

        c2, l2 = _card()
        hdr2 = QHBoxLayout()
        sec2 = QLabel("OPENROUTER :FREE MODELS")
        sec2.setObjectName("sectionLabel")
        hdr2.addWidget(sec2)
        hdr2.addStretch()
        self.refresh_models_btn = QPushButton("Refresh Free Models")
        self.refresh_models_btn.clicked.connect(lambda: self._load_catalog_async(force=True))
        hdr2.addWidget(self.refresh_models_btn)
        l2.addLayout(hdr2)

        row_tm = QHBoxLayout()
        row_tm.addWidget(QLabel("Preferred Text"))
        self.text_model_combo = QComboBox()
        self.text_model_combo.currentTextChanged.connect(self._on_pref_text_model)
        row_tm.addWidget(self.text_model_combo, 1)
        l2.addLayout(row_tm)

        row_vm = QHBoxLayout()
        row_vm.addWidget(QLabel("Preferred Vision"))
        self.vision_model_combo = QComboBox()
        self.vision_model_combo.currentTextChanged.connect(self._on_pref_vision_model)
        row_vm.addWidget(self.vision_model_combo, 1)
        l2.addLayout(row_vm)

        self.models_status = QLabel("Click 'Refresh Free Models' to fetch the live $0 catalog.")
        self.models_status.setObjectName("muted")
        l2.addWidget(self.models_status)

        self.models_list = QListWidget()
        self.models_list.setMinimumHeight(130)
        l2.addWidget(self.models_list)
        lay.addWidget(c2, 1)

        return page

    def _build_safety_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(10)

        h = QLabel("Safety & Privacy")
        h.setObjectName("pageTitle")
        lay.addWidget(h)

        c1, l1 = _card()
        sec1 = QLabel("RUNTIME GUARDRAILS")
        sec1.setObjectName("sectionLabel")
        l1.addWidget(sec1)
        self.text_only_chk = QCheckBox("Text-Only Mode (never capture screenshots)")
        self.text_only_chk.toggled.connect(lambda v: self._save_setting("text_only", bool(v)))
        self.confirm_chk = QCheckBox("Confirm risky actions before executing")
        self.confirm_chk.toggled.connect(lambda v: self._save_setting("confirm_gate_enabled", bool(v)))
        self.vision_chk = QCheckBox("Allow vision escalation on sparse UI")
        self.vision_chk.toggled.connect(lambda v: self._save_setting("vision_enabled", bool(v)))
        self.wipe_chk = QCheckBox("Wipe local audit log on exit")
        self.wipe_chk.toggled.connect(lambda v: self._save_setting("wipe_logs_on_exit", bool(v)))
        for chk in (self.text_only_chk, self.confirm_chk, self.vision_chk, self.wipe_chk):
            l1.addWidget(chk)

        row_lim = QHBoxLayout()
        row_lim.addWidget(QLabel("Max Calls / Task"))
        self.max_calls_spin = QSpinBox()
        self.max_calls_spin.setRange(1, 50)
        self.max_calls_spin.valueChanged.connect(lambda v: self._save_setting("max_calls_per_task", int(v)))
        row_lim.addWidget(self.max_calls_spin)
        row_lim.addSpacing(12)
        row_lim.addWidget(QLabel("Session Turns"))
        self.turns_spin = QSpinBox()
        self.turns_spin.setRange(0, 30)
        self.turns_spin.valueChanged.connect(lambda v: self._save_setting("session_turn_limit", int(v)))
        row_lim.addWidget(self.turns_spin)
        row_lim.addStretch()
        l1.addLayout(row_lim)
        lay.addWidget(c1)

        c2, l2 = _card()
        sec2 = QLabel("PROTECTED WINDOWS (HARD-BLOCKED)")
        sec2.setObjectName("sectionLabel")
        l2.addWidget(sec2)
        self.blocked_list = QListWidget()
        self.blocked_list.setMinimumHeight(110)
        l2.addWidget(self.blocked_list)
        clr_row = QHBoxLayout()
        clr_btn = QPushButton("Clear Session Memory")
        clr_btn.clicked.connect(lambda: self._bridge.clear_session())
        clr_row.addWidget(clr_btn)
        clr_row.addStretch()
        l2.addLayout(clr_row)
        lay.addWidget(c2, 1)

        return page

    def _build_avatar_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(10)

        h = QLabel("Avatar & HUD")
        h.setObjectName("pageTitle")
        lay.addWidget(h)

        c1, l1 = _card()
        sec1 = QLabel("COMPANION AVATAR")
        sec1.setObjectName("sectionLabel")
        l1.addWidget(sec1)
        self.avatar_grid = QGridLayout()
        self.avatar_grid.setSpacing(8)
        l1.addLayout(self.avatar_grid)
        lay.addWidget(c1)

        c2, l2 = _card()
        sec2 = QLabel("FLOATING PILL CONTROLS")
        sec2.setObjectName("sectionLabel")
        l2.addWidget(sec2)
        row_h = QHBoxLayout()
        toggle_btn = QPushButton("Show / Hide Top Pill")
        toggle_btn.clicked.connect(self._handle_toggle_hud)
        recenter_btn = QPushButton("Recenter Top-Center")
        recenter_btn.clicked.connect(self._handle_recenter_hud)
        quit_btn = QPushButton("Quit Open Skydive")
        quit_btn.setObjectName("dangerBtn")
        quit_btn.clicked.connect(self._handle_quit)
        row_h.addWidget(toggle_btn)
        row_h.addWidget(recenter_btn)
        row_h.addStretch()
        row_h.addWidget(quit_btn)
        l2.addLayout(row_h)
        lay.addWidget(c2)

        lay.addStretch()
        return page

    def _build_activity_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        h = QLabel("Activity & Audit")
        h.setObjectName("pageTitle")
        hdr.addWidget(h)
        hdr.addStretch()
        ref_btn = QPushButton("Refresh")
        ref_btn.clicked.connect(self._refresh_audit)
        clr_btn = QPushButton("Clear Activity")
        clr_btn.clicked.connect(self._clear_activity)
        hdr.addWidget(ref_btn)
        hdr.addWidget(clr_btn)
        lay.addLayout(hdr)

        sec_a = QLabel("LIVE ACTIVITY")
        sec_a.setObjectName("sectionLabel")
        lay.addWidget(sec_a)
        self.activity_list = QListWidget()
        self.activity_list.setMinimumHeight(140)
        lay.addWidget(self.activity_list, 1)

        sec_b = QLabel("REDACTED AUDIT LOG (audit.jsonl)")
        sec_b.setObjectName("sectionLabel")
        lay.addWidget(sec_b)
        self.audit_list = QListWidget()
        self.audit_list.setMinimumHeight(160)
        lay.addWidget(self.audit_list, 1)

        return page

    def _load_state_into_ui(self) -> None:
        self._updating_ui = True
        try:
            settings = self._bridge.get_settings()
            self._refresh_mic_devices(selected_index=settings.get("mic_device_index"))

            gain = float(settings.get("mic_gain", 1.0))
            self.gain_slider.setValue(int(round(gain * 100)))
            self.gain_value_lbl.setText(f"{gain:.1f}×")

            model_size = str(settings.get("stt_model_size", "tiny.en"))
            idx = self.stt_combo.findText(model_size)
            if idx >= 0:
                self.stt_combo.setCurrentIndex(idx)

            self.mute_chk.setChecked(bool(settings.get("muted")))
            self.auto_listen_chk.setChecked(bool(settings.get("auto_listen", True)))
            self.auto_submit_chk.setChecked(bool(settings.get("auto_submit_voice", True)))
            self.text_only_chk.setChecked(bool(settings.get("text_only")))
            self.confirm_chk.setChecked(bool(settings.get("confirm_gate_enabled", True)))
            self.vision_chk.setChecked(bool(settings.get("vision_enabled", True)))
            self.wipe_chk.setChecked(bool(settings.get("wipe_logs_on_exit", False)))
            self.limit_spin.setValue(int(settings.get("daily_request_limit", 50)))
            self.max_calls_spin.setValue(int(settings.get("max_calls_per_task", 8)))
            self.turns_spin.setValue(int(settings.get("session_turn_limit", 5)))
            prov_idx = self.provider_combo.findData(settings.get("llm_provider", "openrouter"))
            if prov_idx >= 0:
                self.provider_combo.setCurrentIndex(prov_idx)
            self._refresh_ollama_models(selected=str(settings.get("ollama_model", "gemma4:e2b")))
            self._update_budget(int(settings.get("count", 0)), int(settings.get("limit", 50)))

            self.blocked_list.clear()
            for proc in settings.get("blocked_processes", []):
                self.blocked_list.addItem(f"[proc]  {proc}")
            for title in settings.get("blocked_window_titles", []):
                self.blocked_list.addItem(f"[title] {title}")

            self._populate_avatars(settings.get("active_avatar", "sakura"))
            self._refresh_audit()
        finally:
            self._updating_ui = False

    def _populate_avatars(self, active_id: str) -> None:
        while self.avatar_grid.count():
            item = self.avatar_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._avatar_buttons.clear()
        init = self._bridge.get_initial_state()
        for idx, pack in enumerate(init.get("avatar_packs", [])):
            pid = str(pack["id"])
            label = str(pack.get("label") or pid)
            btn = QPushButton(label)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            path = _uri_to_path(pack.get("preview"))
            if path is not None and path.is_file():
                btn.setIcon(_crop_circle_icon(path, 48))
                btn.setIconSize(QSize(34, 34))
            btn.setMinimumHeight(48)
            btn.clicked.connect(lambda _=False, p=pid: self._select_avatar(p))
            self._avatar_buttons[pid] = btn
            self.avatar_grid.addWidget(btn, idx // 3, idx % 3)
        self._highlight_avatar(active_id)

    def _highlight_avatar(self, active_id: str) -> None:
        for pid, btn in self._avatar_buttons.items():
            if pid == active_id:
                btn.setStyleSheet(
                    "background: rgba(56,189,248,46); border: 1.5px solid #38bdf8; "
                    "border-radius: 10px; padding: 6px 10px; color: #fff; text-align: left;"
                )
            else:
                btn.setStyleSheet(
                    "background: rgba(255,255,255,14); border: 1px solid rgba(255,255,255,20); "
                    "border-radius: 10px; padding: 6px 10px; color: #cbd5e1; text-align: left;"
                )

    def _select_avatar(self, pack_id: str) -> None:
        try:
            res = self._bridge.set_avatar(pack_id)
        except Exception:
            return
        self._highlight_avatar(res["active_avatar"])
        if self._on_avatar_changed is not None:
            self._on_avatar_changed(res)

    def _refresh_mic_devices(self, _checked: bool = False, selected_index: int | None | object = ...) -> None:
        if selected_index is ...:
            selected_index = self._bridge.get_settings().get("mic_device_index")
        prev_updating = self._updating_ui
        self._updating_ui = True
        try:
            self.mic_combo.clear()
            devices = self._bridge.list_mic_devices()
            target_row = 0
            for i, dev in enumerate(devices):
                idx = dev.get("index")
                name = str(dev.get("name") or "Input")
                rate = dev.get("samplerate")
                label = name if idx is None else f"{name} · {rate} Hz"
                self.mic_combo.addItem(label, idx)
                if idx == selected_index:
                    target_row = i
            self.mic_combo.setCurrentIndex(target_row)
        finally:
            self._updating_ui = prev_updating

    def _on_mic_device_changed(self, combo_idx: int) -> None:
        if self._updating_ui or combo_idx < 0:
            return
        dev_idx = self.mic_combo.itemData(combo_idx)
        self._save_setting("mic_device_index", dev_idx)
        if self._monitoring:
            res = self._bridge.start_mic_monitor()
            if not res.get("ok"):
                self.mic_status.setText(str(res.get("error") or "Monitor failed"))
                self._stop_monitoring()

    def _current_meter_level(self) -> float:
        if self._bridge.is_recording():
            return self._bridge.get_mic_level()
        return self._bridge.get_monitor_level()

    def _toggle_monitor(self) -> None:
        if self.monitor_btn.isChecked():
            res = self._bridge.start_mic_monitor()
            if res.get("ok"):
                self._monitoring = True
                self.monitor_btn.setText("Stop Live Mic Monitor")
                self.mic_status.setText("Listening live (not recorded)")
                self.mic_meter.set_active(True)
            else:
                self.monitor_btn.setChecked(False)
                self.mic_status.setText(str(res.get("error") or "Mic unavailable"))
        else:
            self._stop_monitoring()

    def _stop_monitoring(self) -> None:
        self._monitoring = False
        self._bridge.stop_mic_monitor()
        self.monitor_btn.setChecked(False)
        self.monitor_btn.setText("Start Live Mic Monitor")
        self.mic_status.setText("Monitor off")
        if not self._bridge.is_recording():
            self.mic_meter.set_active(False)

    def _on_gain_changed(self, value: int) -> None:
        gain = value / 100.0
        self.gain_value_lbl.setText(f"{gain:.1f}×")
        if not self._updating_ui:
            self._save_setting("mic_gain", gain)

    def _on_stt_model_changed(self, model_size: str) -> None:
        if not self._updating_ui and model_size:
            self._save_setting("stt_model_size", model_size)

    def _on_stt_test_toggle(self) -> None:
        if self._bridge.is_recording():
            self._bridge.mic_stop()
            self.stt_test_btn.setText("Test Transcription (Start)")
            self.stt_result_lbl.setText("Transcribing…")
            if not self._monitoring:
                self.mic_meter.set_active(False)
        else:
            res = self._bridge.mic_start()
            if res.get("ok"):
                self.stt_test_btn.setText("Stop & Transcribe")
                self.stt_result_lbl.setText("Recording… speak now, then click Stop.")
                self.mic_meter.set_active(True)
            else:
                self.stt_result_lbl.setText(str(res.get("error") or "Mic unavailable"))

    def _on_mute_toggled(self, muted: bool) -> None:
        if not self._updating_ui:
            self._save_setting("muted", bool(muted))

    def _save_setting(self, key: str, value: Any) -> None:
        if self._updating_ui:
            return
        try:
            self._bridge.update_settings({key: value})
        except Exception:
            pass

    def _update_budget(self, count: int, limit: int) -> None:
        self.budget_lbl.setText(f"{count} / {limit} used today")
        self.budget_bar.setMaximum(max(1, limit))
        self.budget_bar.setValue(min(max(0, count), max(1, limit)))

    def _load_catalog_async(self, force: bool = False) -> None:
        self.models_status.setText("Fetching live OpenRouter :free catalog…")
        self.refresh_models_btn.setEnabled(False)

        def _worker() -> None:
            res = self._bridge.get_model_catalog(force_refresh=force)
            self.catalog_loaded.emit(res)

        threading.Thread(target=_worker, name="skydive-catalog", daemon=True).start()

    def _apply_catalog(self, res: dict[str, Any]) -> None:
        self.refresh_models_btn.setEnabled(True)
        if not res.get("ok"):
            self.models_status.setText(f"Failed to load catalog: {res.get('error', 'error')}")
            return
        text_models = list(res.get("text_models") or [])
        vision_models = list(res.get("vision_models") or [])
        settings = self._bridge.get_settings()
        pref_text = (settings.get("text_model_priority") or [""])[0]
        pref_vision = (settings.get("vision_model_priority") or [""])[0]

        prev = self._updating_ui
        self._updating_ui = True
        try:
            self.text_model_combo.clear()
            self.text_model_combo.addItem("Auto (best free)", "")
            for m in text_models:
                self.text_model_combo.addItem(m, m)
            idx_t = self.text_model_combo.findData(pref_text)
            if idx_t >= 0:
                self.text_model_combo.setCurrentIndex(idx_t)

            self.vision_model_combo.clear()
            self.vision_model_combo.addItem("Auto (best free vision)", "")
            for m in vision_models:
                self.vision_model_combo.addItem(m, m)
            idx_v = self.vision_model_combo.findData(pref_vision)
            if idx_v >= 0:
                self.vision_model_combo.setCurrentIndex(idx_v)

            self.models_list.clear()
            for m in text_models:
                self.models_list.addItem(f"[text]   {m}")
            for m in vision_models:
                self.models_list.addItem(f"[vision] {m}")
            self.models_status.setText(
                f"Loaded {len(text_models)} free text + {len(vision_models)} free vision models ($0 only)."
            )
        finally:
            self._updating_ui = prev

    def _on_provider_changed(self, idx: int) -> None:
        if self._updating_ui or idx < 0:
            return
        prov = str(self.provider_combo.itemData(idx) or "openrouter")
        self._save_setting("llm_provider", prov)

    def _on_ollama_model_changed(self, model_name: str) -> None:
        if self._updating_ui:
            return
        clean = (model_name or "").strip()
        if clean:
            self._save_setting("ollama_model", clean)

    def _refresh_ollama_models(self, _checked: bool = False, selected: str | None = None) -> None:
        target = selected if selected is not None else str(self._bridge.get_settings().get("ollama_model", "gemma4:e2b"))
        prev = self._updating_ui
        self._updating_ui = True
        try:
            models = self._bridge.list_ollama_models()
            if target and target not in models:
                models.insert(0, target)
            self.ollama_combo.clear()
            for m in models:
                self.ollama_combo.addItem(m)
            idx = self.ollama_combo.findText(target)
            if idx >= 0:
                self.ollama_combo.setCurrentIndex(idx)
            else:
                self.ollama_combo.setEditText(target)
        finally:
            self._updating_ui = prev

    def _on_pref_text_model(self, _text: str) -> None:
        if self._updating_ui:
            return
        val = str(self.text_model_combo.currentData() or "").strip()
        self._save_setting("text_model_priority", [val] if val else [])

    def _on_pref_vision_model(self, _text: str) -> None:
        if self._updating_ui:
            return
        val = str(self.vision_model_combo.currentData() or "").strip()
        self._save_setting("vision_model_priority", [val] if val else [])

    def _refresh_audit(self) -> None:
        self.audit_list.clear()
        entries = self._bridge.get_recent_audit(40)
        for entry in reversed(entries):
            self.audit_list.addItem(json.dumps(entry, ensure_ascii=False))

    def _clear_activity(self) -> None:
        self._activity_lines.clear()
        self.activity_list.clear()

    def _handle_toggle_hud(self) -> None:
        if self._on_toggle_hud is not None:
            self._on_toggle_hud()
        elif self._hud is not None:
            self._hud.setVisible(not self._hud.isVisible())

    def _handle_recenter_hud(self) -> None:
        if self._on_recenter_hud is not None:
            self._on_recenter_hud()
        elif self._hud is not None and hasattr(self._hud, "_position_top_center"):
            self._hud._position_top_center()

    def _handle_quit(self) -> None:
        if self._on_quit is not None:
            self._on_quit()
        elif self._hud is not None and hasattr(self._hud, "_quit_app"):
            self._hud._quit_app()

    def sync_from_event(self, evt: dict[str, Any]) -> None:
        """Keep dashboard indicators, STT test status, budget, and settings synced live."""
        if "count" in evt or "limit" in evt:
            settings = self._bridge.get_settings()
            self._update_budget(int(evt.get("count", settings["count"])), int(evt.get("limit", settings["limit"])))

        etype = evt.get("type")
        if etype == "state":
            st = str(evt.get("state") or "idle")
            self.status_pill.setText(st.upper())
            if st != "listening" and not self._bridge.is_recording():
                self.stt_test_btn.setText("Test Transcription (Start)")
                if not self._monitoring:
                    self.mic_meter.set_active(False)
        elif etype == "draft":
            text = str(evt.get("text") or "").strip()
            if text:
                self.stt_result_lbl.setText(f"Heard: “{text}”")
                self._append_activity(f"[voice] {text}")
        elif etype == "step":
            msg = str(evt.get("message") or evt.get("thought") or "")
            if msg:
                self._append_activity(f"[{evt.get('action', 'step')}] {msg}")
        elif etype == "done":
            msg = str(evt.get("message") or "Done")
            self._append_activity(f"[done] {msg}")
        elif etype == "error":
            msg = str(evt.get("message") or "Error")
            self.stt_result_lbl.setText(msg)
            self._append_activity(f"[error] {msg}")
        elif etype == "settings":
            s = evt.get("settings") or {}
            prev = self._updating_ui
            self._updating_ui = True
            try:
                if "muted" in s:
                    self.mute_chk.setChecked(bool(s["muted"]))
                if "auto_listen" in s:
                    self.auto_listen_chk.setChecked(bool(s["auto_listen"]))
                if "auto_submit_voice" in s:
                    self.auto_submit_chk.setChecked(bool(s["auto_submit_voice"]))
                if "text_only" in s:
                    self.text_only_chk.setChecked(bool(s["text_only"]))
                if "daily_request_limit" in s:
                    self.limit_spin.setValue(int(s["daily_request_limit"]))
                if "count" in s and "limit" in s:
                    self._update_budget(int(s["count"]), int(s["limit"]))
            finally:
                self._updating_ui = prev

    def _append_activity(self, line: str) -> None:
        self._activity_lines.append(line)
        self._activity_lines = self._activity_lines[-80:]
        self.activity_list.insertItem(0, line)
        while self.activity_list.count() > 80:
            self.activity_list.takeItem(self.activity_list.count() - 1)
