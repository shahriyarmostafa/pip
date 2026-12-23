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

        # Non-empty normal done replies open emerald Skydive reply card
        hud.notice_card.set_open(False, immediate=True)
        hud._handle_event({"type": "done", "message": "Hi! Ready to help."})
        assert hud.notice_card.is_open() is True
        assert hud.notice_badge.text() == "Skydive"
        assert hud.notice_msg.text() == "Hi! Ready to help."
        assert hud.size() == fixed_size

        # Click-to-toggle mic button calls mic_start / mic_stop properly
        mic_calls = []
        recording = {"on": False}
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


