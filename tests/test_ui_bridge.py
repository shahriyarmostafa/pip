"""Tests for UI bridge, avatar asset resolver, target overlay, and app builder."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from open_skydive.main import build_app
from open_skydive.models import HudState
from open_skydive.privacy import AuditLogger, PrivacyShield
from open_skydive.config import AppConfig
from open_skydive.ui.bridge import (
    AVATAR_STATES,
    HudBridge,
    list_avatar_packs,
    resolve_avatar_assets,
)
from open_skydive.ui.target_overlay import TargetOverlay


def _make_bridge(tmp_path: Path) -> tuple[HudBridge, MagicMock, AuditLogger, Path]:
    avatars_root = tmp_path / "assets" / "avatars"
    for name in ("sakura", "crimson"):
        pack = avatars_root / name
        pack.mkdir(parents=True)
        (pack / "idle.png").write_bytes(b"png")
        (pack / "done.png").write_bytes(b"png")

    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"active_avatar": "sakura", "daily_request_limit": 50}), encoding="utf-8")

    cfg = AppConfig()
    shield = PrivacyShield(cfg)
    audit = AuditLogger(tmp_path / "logs" / "audit.jsonl", shield)

    agent = MagicMock()
    agent.config = cfg
    agent.router = MagicMock()
    agent.router.budget = MagicMock(count=3, daily_limit=50)
    agent.stt = MagicMock()
    agent.stt.available.return_value = False

    bridge = HudBridge(
        agent=agent,
        avatars_root=avatars_root,
        audit=audit,
        config_path=config_path,
        active_avatar="sakura",
    )
    return bridge, agent, audit, config_path


def test_resolve_avatar_assets_prefers_animated_webp_then_gif_then_png(tmp_path: Path) -> None:
    (tmp_path / "idle.png").write_bytes(b"png")
    (tmp_path / "idle.gif").write_bytes(b"gif")
    (tmp_path / "idle.webp").write_bytes(b"webp")
    (tmp_path / "thinking.png").write_bytes(b"png")
    (tmp_path / "thinking.gif").write_bytes(b"gif")
    (tmp_path / "done.png").write_bytes(b"png")

    resolved = resolve_avatar_assets(tmp_path)
    assert set(resolved.keys()) == set(AVATAR_STATES)
    assert resolved["idle"] is not None and resolved["idle"].endswith("idle.webp")
    assert resolved["thinking"] is not None and resolved["thinking"].endswith("thinking.gif")
    assert resolved["done"] is not None and resolved["done"].endswith("done.png")
    assert resolved["blocked"] is None


def test_list_avatar_packs_discovers_all_subfolders(tmp_path: Path) -> None:
    for name in ("sakura", "crimson"):
        d = tmp_path / name
        d.mkdir()
        (d / "idle.png").write_bytes(b"png")
    # Hidden directory and loose file must be ignored.
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "readme.txt").write_text("ignore me", encoding="utf-8")

    packs = list_avatar_packs(tmp_path)
    assert [p["id"] for p in packs] == ["crimson", "sakura"]
    assert all(p["preview"] is not None and p["preview"].endswith("idle.png") for p in packs)
    assert [p["label"] for p in packs] == ["Crimson", "Sakura"]


def test_set_avatar_persists_to_config_and_returns_resolved_urls(tmp_path: Path) -> None:
    bridge, _agent, _audit, config_path = _make_bridge(tmp_path)

    result = bridge.set_avatar("crimson")
    assert result["active_avatar"] == "crimson"
    assert result["avatars"]["idle"].endswith("crimson/idle.png")
    assert result["avatars"]["done"].endswith("crimson/done.png")
    assert result["avatars"]["blocked"] is None

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["active_avatar"] == "crimson"
    assert saved["daily_request_limit"] == 50  # preserves existing keys

    state = bridge.get_initial_state()
    assert state["active_avatar"] == "crimson"


@pytest.mark.parametrize("bad_id", ["", "../secret", "sakura/..", "..\\crimson", "unknown", "sakura/idle.png", "."])
def test_set_avatar_rejects_path_traversal_and_unknown_packs(tmp_path: Path, bad_id: str) -> None:
    bridge, _agent, _audit, config_path = _make_bridge(tmp_path)
    before = config_path.read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        bridge.set_avatar(bad_id)

    assert config_path.read_text(encoding="utf-8") == before


def test_bridge_controls_and_initial_state(tmp_path: Path) -> None:
    bridge, agent, audit, _config_path = _make_bridge(tmp_path)
    audit.record({"event": "test_event", "ok": True})

    init = bridge.get_initial_state()
    assert init["state"] == HudState.IDLE.value
    assert init["count"] == 3
    assert init["limit"] == 50
    assert init["voice_available"] is False
    assert [p["id"] for p in init["avatar_packs"]] == ["crimson", "sakura"]

    assert bridge.submit_goal("Open Notepad")["ok"] is True
    agent.run_goal.assert_called_once_with("Open Notepad")

    assert bridge.submit_goal("   ")["ok"] is False

    toggled_to = bridge.toggle_text_only()
    assert toggled_to["text_only"] is True
    agent.set_text_only.assert_called_with(True)

    muted = bridge.toggle_mute()
    assert muted["muted"] is True
    agent.set_muted.assert_called_with(True)

    bridge.allow_action()
    agent.approve_confirmation.assert_called_once()

    bridge.cancel_action()
    agent.cancel_confirmation.assert_called_once()
    agent.stop.assert_called()

    bridge.resume_elevated()
    agent.resume_elevated.assert_called_once()

    bridge.clear_session()
    agent.clear_session.assert_called_once()

    recent = bridge.get_recent_audit()
    assert len(recent) == 1
    assert recent[0]["event"] == "test_event"


def test_mic_start_reports_friendly_error_when_voice_missing(tmp_path: Path) -> None:
    bridge, _agent, _audit, _config_path = _make_bridge(tmp_path)
    window = MagicMock()
    bridge.attach_window(window)

    res = bridge.mic_start()
    assert res["ok"] is False
    assert "voice" in res["error"].lower()
    window.evaluate_js.assert_called()


def test_mic_stop_when_not_recording_does_not_clear_error(tmp_path: Path) -> None:
    bridge, _agent, _audit, _config_path = _make_bridge(tmp_path)
    window = MagicMock()
    bridge.attach_window(window)

    start_res = bridge.mic_start()
    assert start_res["ok"] is False
    window.evaluate_js.reset_mock()

    stop_res = bridge.mic_stop()
    assert stop_res["ok"] is True
    window.evaluate_js.assert_not_called()


def test_build_app_creates_container_without_gui_loop(tmp_path: Path) -> None:
    app = build_app(base_dir=tmp_path)
    try:
        assert app.bridge is not None
        assert app.agent is not None
        assert isinstance(app.overlay, TargetOverlay)
        state = app.bridge.get_initial_state()
        assert state["show_privacy_notice"] is True
    finally:
        app.tts.close()
        app.router.close()
        app.audit.close()


def test_web_assets_are_zero_bundler_and_follow_motion_rules() -> None:
    web_dir = Path("open_skydive/ui/web")
    html = (web_dir / "hud.html").read_text(encoding="utf-8")
    css = (web_dir / "hud.css").read_text(encoding="utf-8")
    js = (web_dir / "hud.js").read_text(encoding="utf-8")

    # Zero external CDNs or remote scripts/styles.
    for content in (html, css, js):
        assert "http://" not in content
        assert "https://" not in content

    # Exact easing curves, reduced motion, and hover media query.
    assert "--ease-out: cubic-bezier(0.23, 1, 0.32, 1);" in css
    assert "--ease-in-out: cubic-bezier(0.77, 0, 0.175, 1);" in css
    assert "--ease-drawer: cubic-bezier(0.32, 0.72, 0, 1);" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert "@media (hover: hover) and (pointer: fine)" in css
    assert "openrouter.ai/settings/privacy" in html


def test_qt_hud_translucent_and_handles_events_offscreen(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from open_skydive.ui.qt_hud import SkydiveHudWindow, Spring

    # Critically damped spring settles smoothly without overshoot
    sp = Spring(0.0, damping=1.0, response=0.25)
    sp.set_target(100.0)
    max_val = 0.0
    for _ in range(120):
        still = sp.step(1.0 / 120.0)
        max_val = max(max_val, sp.value)
        if not still:
            break
    assert sp.value == 100.0
    assert max_val <= 100.5

    qt_app = QApplication.instance() or QApplication([])
    app = build_app(base_dir=tmp_path)
    try:
        hud = SkydiveHudWindow(app)
        assert hud.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True
        assert bool(hud.windowFlags() & Qt.WindowType.FramelessWindowHint) is True
        assert hasattr(hud, "exit_btn")
        fixed_size = hud.size()

        for st in ("thinking", "acting", "done", "blocked", "error", "idle"):
            hud._handle_event({"type": "state", "state": st})
            assert hud._state == st

        hud._handle_event({"type": "confirm", "model": "m:free", "speak": "Proceed?", "reasons": ["shell"]})
        assert hud.confirm_card.is_open() is True
        assert hud.size() == fixed_size
        hud._handle_event({"type": "done", "message": "ok", "ask_user": True})
        assert hud._state == "idle"
        assert hud.notice_card.is_open() is True
        assert hud.size() == fixed_size
        assert hasattr(hud, "dashboard_btn")

        # Non-empty normal done replies open emerald Skydive reply card
        hud.notice_card.set_open(False, immediate=True)
        hud._handle_event({"type": "done", "message": "Hi! Ready to help."})
        assert hud.notice_card.is_open() is True
        assert hud.notice_badge.text() == "Skydive"
        assert hud.notice_msg.text() == "Hi! Ready to help."
        assert hud.size() == fixed_size

        # Click-to-toggle mic button calls mic_start / mic_stop properly when auto_listen is off
        mic_calls = []
        recording = {"on": False}
        app.bridge._auto_listen = False
        app.bridge._auto_listening = False
        app.bridge.is_recording = lambda: recording["on"]
        app.bridge.mic_start = lambda: (mic_calls.append("start"), recording.__setitem__("on", True), {"ok": True})[2]
        app.bridge.mic_stop = lambda: (mic_calls.append("stop"), recording.__setitem__("on", False), {"ok": True})[2]
        hud._on_mic_toggle()
        assert hud.mic_btn.isChecked() is True
        hud._on_mic_toggle()
        assert hud.mic_btn.isChecked() is False
        assert mic_calls == ["start", "stop"]

        submitted = []
        app.bridge.submit_goal = lambda text: submitted.append(text) or {"ok": True}
        hud.goal_input.setText("open notepad")
        hud._submit_goal()
        assert submitted == ["open notepad"]
        hud._clock.stop_all()
        hud.tray.hide()
        hud.close()
    finally:
        app.tts.close()
        app.router.close()
        app.audit.close()
    qt_app.processEvents()


def test_bridge_settings_and_mic_devices_persist_to_config(tmp_path: Path) -> None:
    bridge, agent, _audit, config_path = _make_bridge(tmp_path)
    agent.stt.list_input_devices.return_value = [
        {"index": None, "name": "System Default", "samplerate": 16000, "channels": 1},
        {"index": 2, "name": "USB Mic (MME)", "samplerate": 48000, "channels": 1},
    ]
    events: list[dict] = []
    bridge.set_event_sink(events.append)

    devices = bridge.list_mic_devices()
    assert len(devices) == 2
    assert devices[1]["index"] == 2

    res = bridge.update_settings(
        {
            "mic_device_index": 2,
            "mic_gain": 1.8,
            "stt_model_size": "base.en",
            "confirm_gate_enabled": False,
        }
    )
    assert res["ok"] is True
    assert agent.config.mic_device_index == 2
    assert agent.config.mic_gain == 1.8
    assert agent.config.stt_model_size == "base.en"
    assert agent.config.confirm_gate_enabled is False
    agent.stt.configure.assert_called_once_with(device_index=2, gain=1.8, model_size="base.en")

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["mic_device_index"] == 2
    assert saved["mic_gain"] == 1.8
    assert saved["stt_model_size"] == "base.en"
    assert saved["confirm_gate_enabled"] is False
    assert any(e.get("type") == "settings" for e in events)

    current = bridge.get_settings()
    assert current["mic_device_index"] == 2
    assert current["mic_gain"] == 1.8
    assert current["confirm_gate_enabled"] is False


def test_dashboard_window_offscreen_controls_all_tabs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from open_skydive.ui.dashboard import SkydiveDashboardWindow

    qt_app = QApplication.instance() or QApplication([])
    app = build_app(base_dir=tmp_path)
    stopped_monitor = {"called": 0}
    orig_stop = app.bridge.stop_mic_monitor
    app.bridge.stop_mic_monitor = lambda: (stopped_monitor.__setitem__("called", stopped_monitor["called"] + 1), orig_stop())[1]

    try:
        dash = SkydiveDashboardWindow(app)
        assert dash.pages.count() == 5
        assert dash.mic_combo.count() >= 1

        # Cycle through all 5 tabs
        for idx in range(5):
            dash._select_tab(idx)
            assert dash.pages.currentIndex() == idx

        # Gain slider persists to config
        dash.gain_slider.setValue(160)
        assert app.config.mic_gain == 1.6

        # Safety toggle persists to config
        dash.confirm_chk.setChecked(False)
        assert app.config.confirm_gate_enabled is False

        # Live event sync updates status pill
        dash.sync_from_event({"type": "state", "state": "thinking"})
        assert dash.status_pill.text() == "THINKING"

        dash.close()
        assert stopped_monitor["called"] >= 1
    finally:
        app.tts.close()
        app.router.close()
        app.audit.close()
    qt_app.processEvents()


def test_bridge_auto_listen_and_auto_submit_voice(tmp_path: Path) -> None:
    bridge, agent, _audit, config_path = _make_bridge(tmp_path)
    agent.stt.available.return_value = True
    agent.stt.stop_and_transcribe.return_value = "open notepad"
    agent.stt._model = object()
    events: list[dict] = []
    bridge.set_event_sink(events.append)

    res = bridge.update_settings({"auto_listen": False, "auto_submit_voice": True})
    assert res["ok"] is True
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["auto_listen"] is False
    assert saved["auto_submit_voice"] is True

    # Manual mic_stop auto-submits directly to agent.run_goal without Enter
    bridge._recording = True
    bridge.mic_stop()
    for _ in range(100):
        if agent.run_goal.called:
            break
        import time as _t
        _t.sleep(0.01)
    agent.run_goal.assert_called_once_with("open notepad")
    assert any(e.get("type") == "voice_submitted" and e.get("text") == "open notepad" for e in events)


