"""Comprehensive 60+ scenario benchmark suite for Pip (Live Screen) & Pip Lite (Snapshot)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from open_skydive.agent import AgentController
from open_skydive.config import AppConfig
from open_skydive.driver.live_screen import LiveScreenCache, LiveSnapshot
from open_skydive.driver.windows import WindowsDriver
from open_skydive.guardrails import check_goal_action_mismatch, evaluate_batch
from open_skydive.models import Action, Observation, Rect, UIElement, WindowInfo
from open_skydive.planner import build_messages, parse_plan_response, should_escalate_to_vision
from open_skydive.privacy import AuditLogger, PrivacyShield
from open_skydive.voice_server import (
    AgentBridgeRuntime,
    VoiceRuntime,
    _is_noise_transcript,
    _normalize_transcript,
    _split_multi_steps,
    make_handler,
    parse_voice_confirm_decision,
    try_instant_action,
)


class _RecordingDriver:
    def __init__(self) -> None:
        self.actions: list[Action] = []
        self._live_cache = None

    def execute(self, action: Action, elements: list[UIElement]) -> None:
        self.actions.append(action)

    def focus_last_desktop_window(self) -> bool:
        return True

    def active_window_info(self) -> WindowInfo:
        return WindowInfo(hwnd=100, title="YouTube - Microsoft Edge", process_name="msedge.exe", rect=Rect(0, 0, 1920, 1080))

    def is_elevated(self, hwnd: int) -> bool:
        return False

    def is_corner_failsafe(self) -> bool:
        return False

    def arm_kill_switch(self, cb, hotkey: str = "F12") -> None:
        return None

    def disarm_kill_switch(self) -> None:
        return None

    def region_hash(self, rect=None) -> str:
        return "0000000000000000"


# ── 1. OS & Window Management Fast-Paths ─────────────────────────────────────


@pytest.mark.parametrize(
    ("cmd", "expected_type", "expected_val"),
    [
        ("minimize notepad", "minimize_window", "notepad"),
        ("maximize chrome", "maximize_window", "chrome"),
        ("close calculator", "close_window", "calculator"),
        ("show desktop", "hotkey", ["win", "d"]),
        ("minimize all", "hotkey", ["win", "d"]),
        ("snap left", "hotkey", ["win", "left"]),
        ("snap window left", "hotkey", ["win", "left"]),
        ("split screen left", "hotkey", ["win", "left"]),
        ("snap right", "hotkey", ["win", "right"]),
        ("snap window right", "hotkey", ["win", "right"]),
        ("split screen right", "hotkey", ["win", "right"]),
        ("switch window", "hotkey", ["alt", "tab"]),
        ("focus discord", "focus_window", "discord"),
    ],
)
def test_os_window_fast_paths(cmd: str, expected_type: str, expected_val) -> None:
    drv = _RecordingDriver()
    reply = try_instant_action(cmd, drv)
    assert reply is not None
    assert drv.actions, f"No action emitted for {cmd!r}"
    act = drv.actions[-1]
    assert act.type == expected_type
    if expected_type == "hotkey":
        assert act.keys == expected_val
    elif expected_type in ("minimize_window", "maximize_window", "close_window", "focus_window"):
        assert act.window_title == expected_val


@pytest.mark.parametrize("folder", ["downloads", "desktop", "documents"])
def test_quick_folder_fast_paths(folder: str) -> None:
    drv = _RecordingDriver()
    reply = try_instant_action(f"open {folder} folder", drv)
    assert reply is not None
    assert drv.actions[-1].type == "open_app"
    assert drv.actions[-1].app is not None
    assert drv.actions[-1].app.startswith("explorer.exe ")
    assert folder.lower() in drv.actions[-1].app.lower()


def test_close_ambiguous_tab_does_not_close_browser() -> None:
    drv = _RecordingDriver()
    reply = try_instant_action("close all other tabs weird phrase", drv)
    assert reply is not None
    assert "won't close the whole browser" in reply.lower() or "tab" in reply.lower()
    assert not any(a.type == "close_window" for a in drv.actions)


# ── 2. Browser, Media & Social Fast-Paths ────────────────────────────────────


@pytest.mark.parametrize(
    ("cmd", "expected_keys"),
    [
        ("go back", ["alt", "left"]),
        ("go forward", ["alt", "right"]),
        ("forward", ["alt", "right"]),
        ("focus address bar", ["ctrl", "l"]),
        ("address bar", ["ctrl", "l"]),
        ("reset zoom", ["ctrl", "0"]),
        ("zoom in", ["ctrl", "="]),
        ("zoom out", ["ctrl", "-"]),
        ("open downloads", ["ctrl", "j"]),
        ("open history", ["ctrl", "h"]),
        ("open bookmarks", ["ctrl", "shift", "o"]),
        ("new tab", ["ctrl", "t"]),
        ("close tab", ["ctrl", "w"]),
        ("reopen closed tab", ["ctrl", "shift", "t"]),
        ("next tab", ["ctrl", "tab"]),
        ("previous tab", ["ctrl", "shift", "tab"]),
        ("mute tab", ["ctrl", "m"]),
        ("refresh page", ["ctrl", "r"]),
        ("fullscreen", ["f11"]),
        ("skip forward", ["l"]),
        ("forward 10 seconds", ["l"]),
        ("rewind", ["j"]),
        ("back 10 seconds", ["j"]),
        ("captions", ["c"]),
        ("toggle captions", ["c"]),
        ("theater mode", ["t"]),
        ("miniplayer", ["i"]),
        ("play pause", ["media_play_pause"]),
        ("next song", ["media_next"]),
        ("previous song", ["media_prev"]),
        ("mute pc", ["volume_mute"]),
    ],
)
def test_browser_media_hotkey_fast_paths(cmd: str, expected_keys: list[str]) -> None:
    drv = _RecordingDriver()
    reply = try_instant_action(cmd, drv)
    assert reply is not None
    assert drv.actions[-1].type == "hotkey"
    assert drv.actions[-1].keys == expected_keys


def test_find_on_page_fast_path_and_negative_guard() -> None:
    drv = _RecordingDriver()
    reply = try_instant_action("find on page python tutorial", drv)
    assert reply is not None
    assert [(a.type, a.keys or a.text) for a in drv.actions] == [
        ("hotkey", ["ctrl", "f"]),
        ("type", "python tutorial"),
        ("hotkey", ["enter"]),
    ]

    drv2 = _RecordingDriver()
    assert try_instant_action("find out who won the match", drv2) is None
    assert not drv2.actions


@pytest.mark.parametrize(
    ("cmd", "expected_substr"),
    [
        ("open instagram and press reels", "instagram.com/reels/"),
        ("open youtube and press shorts", "youtube.com/shorts/"),
        ("open youtube and search lo-fi beats", "youtube.com/results?search_query=lo-fi+beats"),
        ("search cats on google", "google.com/search?q=cats"),
        ("search github for fastapi", "github.com/search?q=fastapi"),
        ("open bluetooth settings", "ms-settings:bluetooth"),
        ("open windows update settings", "ms-settings:windowsupdate"),
    ],
)
def test_compound_url_and_settings_fast_paths(cmd: str, expected_substr: str) -> None:
    drv = _RecordingDriver()
    reply = try_instant_action(cmd, drv)
    assert reply is not None
    assert drv.actions[-1].type == "open_app"
    assert expected_substr in (drv.actions[-1].app or "")


# ── 3. Editing & Single Keys ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("cmd", "expected_keys"),
    [
        ("copy", ["ctrl", "c"]),
        ("cut", ["ctrl", "x"]),
        ("paste", ["ctrl", "v"]),
        ("undo", ["ctrl", "z"]),
        ("redo", ["ctrl", "y"]),
        ("new file", ["ctrl", "n"]),
        ("bold", ["ctrl", "b"]),
        ("save", ["ctrl", "s"]),
        ("select all", ["ctrl", "a"]),
        ("press space", ["space"]),
        ("press tab", ["tab"]),
        ("press escape", ["escape"]),
        ("press enter", ["enter"]),
    ],
)
def test_editing_and_key_fast_paths(cmd: str, expected_keys: list[str]) -> None:
    drv = _RecordingDriver()
    reply = try_instant_action(cmd, drv)
    assert reply is not None
    assert drv.actions[-1].type == "hotkey"
    assert drv.actions[-1].keys == expected_keys


# ── 4. Multi-Step Chains ─────────────────────────────────────────────────────


def test_safe_chain_with_pronoun_and_new_verbs() -> None:
    drv = _RecordingDriver()
    reply = try_instant_action("minimize Antigravity and then open Microsoft Edge and maximize that", drv)
    assert reply is not None
    assert [(a.type, a.window_title or a.app) for a in drv.actions] == [
        ("minimize_window", "Antigravity"),
        ("open_app", "edge"),
        ("maximize_window", "Microsoft Edge"),
    ]


def test_chain_snap_and_media_controls() -> None:
    drv = _RecordingDriver()
    reply = try_instant_action("snap left and open bookmarks and turn on captions", drv)
    assert reply is not None
    assert [a.keys for a in drv.actions] == [["win", "left"], ["ctrl", "shift", "o"], ["c"]]


def test_split_multi_steps_long_chain_and_phrase_preservation() -> None:
    steps = _split_multi_steps("open youtube and play rock and roll")
    assert len(steps) == 1
    assert "rock and roll" in steps[0].lower()

    long_cmd = "; ".join(f"scroll down" for _ in range(12))
    many = _split_multi_steps(long_cmd)
    assert len(many) == 12


# ── 5. Planner Grounding & Guardrails ────────────────────────────────────────


def test_planner_parsing_and_batch_cap() -> None:
    fenced = '```json\n{"actions":[{"type":"click","target_id":1},{"type":"type","target_id":1,"text":"hi"},{"type":"hotkey","keys":["enter"]}],"done":true}\n```'
    plan = parse_plan_response(fenced, max_actions=2)
    assert plan.done is True
    assert len(plan.actions) == 2

    with pytest.raises(ValueError):
        parse_plan_response("not json at all")


@pytest.mark.parametrize(
    ("goal", "action", "should_block"),
    [
        ("scroll down on instagram", Action(type="close_window", window_title="Edge"), True),
        ("mute the video", Action(type="hotkey", keys=["ctrl", "w"]), True),
        ("play music", Action(type="hotkey", keys=["alt", "f4"]), True),
        ("open settings", Action(type="hotkey", keys=["shift", "delete"]), True),
        ("close notepad", Action(type="close_window", window_title="Notepad"), False),
        ("close the tab", Action(type="hotkey", keys=["ctrl", "w"]), False),
        ("delete the selected draft", Action(type="hotkey", keys=["delete"]), False),
    ],
)
def test_goal_action_mismatch_guard(goal: str, action: Action, should_block: bool) -> None:
    res = check_goal_action_mismatch(goal, [action])
    assert (res is not None) is should_block


def test_vision_escalation_and_guardrail_confirm() -> None:
    obs_few = Observation(
        window=WindowInfo(hwnd=1, title="Canvas App", process_name="app.exe", rect=Rect(0, 0, 800, 600)),
        elements=[],
        image_jpeg=None,
        image_size=None,
        region_hash="0" * 16,
        used_vision=False,
    )
    assert should_escalate_to_vision(obs_few, "click the play icon", min_uia_nodes=3, vision_enabled=True) is True
    assert should_escalate_to_vision(obs_few, "click the play icon", min_uia_nodes=3, vision_enabled=False) is False

    dec = evaluate_batch([Action(type="hotkey", keys=["ctrl", "enter"])], [], model_requires_confirm=True)
    assert dec.requires_confirm is True
    assert dec.hard_block is False


def test_build_messages_redacts_secrets() -> None:
    shield = PrivacyShield(AppConfig(blocked_window_titles=[], blocked_processes=[]))
    obs = Observation(
        window=WindowInfo(hwnd=1, title="Note", process_name="notepad.exe", rect=Rect(0, 0, 800, 600)),
        elements=[UIElement(id=1, role="edit", name="Body", rect=Rect(0, 0, 400, 300), state="", value="sk-or-v1-1234567890abcdef1234567890")],
        image_jpeg=None,
        image_size=None,
        region_hash="",
        used_vision=False,
    )
    msgs = build_messages("summarize note", obs, [], shield)
    joined = json.dumps(msgs)
    assert "sk-or-v1-1234567890abcdef1234567890" not in joined


# ── 6. Voice, ASR Normalization & PrivacyShield ──────────────────────────────


@pytest.mark.parametrize(
    ("raw", "must_contain"),
    [
        ("minimize integriti", "Antigravity"),
        ("open microsoft age", "Microsoft Edge"),
        ("un mute the reals", "unmute"),
        ("hey peep open you tube", "YouTube"),
        ("open insta gram", "Instagram"),
        ("scroll scroll down", "scroll down"),
        ("um open spot ify", "Spotify"),
    ],
)
def test_normalize_transcript_repairs(raw: str, must_contain: str) -> None:
    assert must_contain.lower() in _normalize_transcript(raw).lower()


def test_voice_confirm_and_noise_filters() -> None:
    assert parse_voice_confirm_decision("yes go ahead") is True
    assert parse_voice_confirm_decision("yes wait no cancel") is False
    assert parse_voice_confirm_decision("maybe later") is None
    assert _is_noise_transcript("[BLANK_AUDIO]") is True
    assert _is_noise_transcript("cough") is True
    assert _is_noise_transcript("open youtube") is False


def test_live_screen_privacy_shield_wipes_frames_and_events() -> None:
    shield = PrivacyShield(AppConfig(blocked_window_titles=["bitwarden"], blocked_processes=["bitwarden.exe"]))
    cache = LiveScreenCache(shield=shield, capture_frames=True)
    secret_win = WindowInfo(hwnd=9, title="Bitwarden Vault", process_name="bitwarden.exe", rect=Rect(0, 0, 800, 600))
    cache._snapshot = LiveSnapshot(
        window=secret_win,
        elements=[],
        ocr_words=[],
        region_hash="abcd",
        captured_at=9999999999.0,
        image_jpeg=b"secret-jpeg",
        image_size=(100, 100),
        recent_events=("bitwarden.exe: Vault",),
    )
    with patch("open_skydive.driver.live_screen.win32_uia.get_top_desktop_window_info", return_value=secret_win):
        assert cache.capture_once() is None
    st = cache.stats()
    assert st["has_snapshot"] is False
    assert st["has_frame"] is False
    assert st["recent_events"] == []


# ── 7. Pip (Live Screen) vs Pip Lite (Snapshot) + HTTP API ───────────────────


def test_app_config_default_pip_profile() -> None:
    assert AppConfig().pip_profile == "live"


def test_set_pip_profile_toggles_cache_and_persists(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"pip_profile": "live", "routing_mode": "auto"}), encoding="utf-8")
    cfg = AppConfig(pip_profile="live", llm_provider="antigravity")
    drv = _RecordingDriver()
    live_cache = MagicMock()
    live_cache.is_running.return_value = True
    drv._live_cache = live_cache
    app = SimpleNamespace(
        config=cfg,
        config_path=cfg_file,
        driver=drv,
        shield=PrivacyShield(AppConfig()),
        agent=MagicMock(),
        connectivity=SimpleNamespace(is_online=lambda force=False: True, cached_online=lambda: True, mark=lambda _: None),
        antigravity=SimpleNamespace(available=lambda: True, model="gemini-helium-low", prewarm=lambda: None, clear_cooldown=lambda: None),
        state_dir=tmp_path,
    )
    bridge = AgentBridgeRuntime(app_container=app, live_cache=live_cache)

    res_lite = bridge.set_pip_profile("lite")
    assert res_lite["ok"] is True
    assert res_lite["pip_profile"] == "lite"
    assert drv._live_cache is None
    live_cache.stop.assert_called_once()
    assert json.loads(cfg_file.read_text(encoding="utf-8"))["pip_profile"] == "lite"

    # Voice switch back to Pip Live
    with patch("open_skydive.voice_server.sys.platform", "win32"):
        voice_res = bridge.run("switch to live screen mode")
    assert voice_res["ok"] is True
    assert voice_res["pip_profile"] == "live"
    assert drv._live_cache is live_cache
    live_cache.start.assert_called_once()
    assert json.loads(cfg_file.read_text(encoding="utf-8"))["pip_profile"] == "live"


def test_windows_driver_returns_cached_live_jpeg_directly() -> None:
    win = WindowInfo(hwnd=55, title="Editor", process_name="notepad.exe", rect=Rect(0, 0, 800, 600))
    el = UIElement(id=1, role="button", name="OK", rect=Rect(10, 10, 80, 40), state="")
    snap = LiveSnapshot(
        window=win,
        elements=[el],
        ocr_words=[],
        region_hash="deadbeef00001111",
        captured_at=9999999999.0,
        image_jpeg=b"\xff\xd8cached-jpeg\xff\xd9",
        image_size=(640, 480),
        recent_events=("notepad.exe: Editor",),
    )
    mock_cache = SimpleNamespace(get_fresh=lambda hwnd, title, rect: snap, invalidate=lambda: None)
    drv = WindowsDriver(init_dpi=False, live_cache=mock_cache)
    with patch("open_skydive.driver.windows.win32_uia.get_active_window_info", return_value=win), \
         patch("open_skydive.driver.windows.win32_uia.is_overlay_window", return_value=False), \
         patch("open_skydive.driver.windows.win32_capture.capture_region_image") as mock_cap:
        obs = drv.observe(include_screenshot=True)
    mock_cap.assert_not_called()
    assert obs.used_vision is True
    assert obs.image_jpeg == b"\xff\xd8cached-jpeg\xff\xd9"
    assert obs.image_size == (640, 480)


def test_agent_invalidates_live_cache_before_vision_on_no_change(tmp_path: Path) -> None:
    cfg = AppConfig(vision_enabled=True, vision_min_uia_nodes=2, max_calls_per_task=4)
    win = WindowInfo(hwnd=77, title="Player", process_name="app.exe", rect=Rect(0, 0, 800, 600))
    el = UIElement(id=1, role="button", name="Play", rect=Rect(10, 10, 80, 40), state="")
    obs_text = Observation(window=win, elements=[el, el], image_jpeg=None, image_size=None, region_hash="1111111111111111", used_vision=False)
    obs_vis = Observation(window=win, elements=[el, el], image_jpeg=b"jpeg", image_size=(100, 100), region_hash="2222222222222222", used_vision=True)

    inv_calls = 0

    class _MockCache:
        def invalidate(self) -> None:
            nonlocal inv_calls
            inv_calls += 1

    drv = MagicMock()
    drv._live_cache = _MockCache()
    drv.is_corner_failsafe.return_value = False
    drv.is_elevated.return_value = False
    drv.active_window_info.return_value = win
    drv.region_hash.return_value = "1111111111111111"
    drv.observe.side_effect = [obs_text, obs_text, obs_vis]

    router = MagicMock()
    router.budget = SimpleNamespace(count=0, daily_limit=50)
    router.chat.side_effect = [
        ('{"actions":[{"type":"click","target_id":1}],"done":true}', "antigravity/gemini-helium-low"),
        ('{"actions":[{"type":"done","message":"ok"}],"done":true}', "antigravity/gemini-helium-low"),
    ]
    shield = PrivacyShield(AppConfig(blocked_window_titles=[], blocked_processes=[]))
    agent = AgentController(
        config=cfg,
        driver=drv,
        router=router,
        shield=shield,
        audit=AuditLogger(tmp_path / "audit.jsonl", shield),
    )
    agent.run_goal_sync("click play")
    assert inv_calls >= 1


def test_http_profile_endpoint_and_health(tmp_path: Path) -> None:
    import http.client
    from http.server import ThreadingHTTPServer
    import threading

    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"pip_profile": "live"}), encoding="utf-8")
    app = SimpleNamespace(
        config=AppConfig(pip_profile="live", llm_provider="antigravity"),
        config_path=cfg_file,
        driver=_RecordingDriver(),
        shield=PrivacyShield(AppConfig()),
        agent=MagicMock(),
        connectivity=SimpleNamespace(is_online=lambda force=False: True, cached_online=lambda: True, mark=lambda _: None),
        antigravity=SimpleNamespace(available=lambda: True, model="gemini-helium-low", prewarm=lambda: None, clear_cooldown=lambda: None),
        state_dir=tmp_path,
    )
    lc = MagicMock()
    lc.is_running.return_value = False
    bridge = AgentBridgeRuntime(app_container=app, live_cache=lc)
    rt = VoiceRuntime(stt=SimpleNamespace(available=lambda: False))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(rt, agent_bridge=bridge))
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("POST", "/profile", body=json.dumps({"profile": "lite"}), headers={"Content-Type": "application/json"})
        r1 = conn.getresponse()
        body1 = json.loads(r1.read().decode("utf-8"))
        assert r1.status == 200
        assert body1["pip_profile"] == "lite"
        assert body1["live_screen_active"] is False

        conn.request("GET", "/health")
        r2 = conn.getresponse()
        body2 = json.loads(r2.read().decode("utf-8"))
        assert r2.status == 200
        assert body2["pip_profile"] == "lite"
        assert body2["live_screen_active"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_parse_plan_drops_empty_noop_actions_when_other_valid_exist() -> None:
    raw = json.dumps(
        {
            "actions": [
                {"type": "click", "target_id": 1},
                {"type": "focus_window"},
                {"type": "wait"},
            ],
            "done": False,
        }
    )
    plan = parse_plan_response(raw, max_actions=5)
    assert [a.type for a in plan.actions] == ["click"]

    # If the only action is an empty wait, keep it so callers see original payload.
    only_wait = json.dumps({"actions": [{"type": "wait"}], "done": False})
    assert [a.type for a in parse_plan_response(only_wait, max_actions=5).actions] == ["wait"]


def test_agent_empty_elements_hallucinated_id_returns_ask_user(tmp_path: Path) -> None:
    cfg = AppConfig(vision_enabled=False, max_calls_per_task=4)
    win = WindowInfo(hwnd=88, title="Canvas", process_name="canvas.exe", rect=Rect(0, 0, 800, 600))
    obs_empty = Observation(window=win, elements=[], image_jpeg=None, image_size=None, region_hash="0" * 16, used_vision=False)
    drv = MagicMock()
    drv._live_cache = None
    drv.is_corner_failsafe.return_value = False
    drv.is_elevated.return_value = False
    drv.active_window_info.return_value = win
    drv.observe.return_value = obs_empty
    router = MagicMock()
    router.budget = SimpleNamespace(count=0, daily_limit=50)
    router.chat.return_value = ('{"actions":[{"type":"click","target_id":1}],"done":false}', "qwen2.5:1.5b")
    events: list[dict] = []
    shield = PrivacyShield(AppConfig(blocked_window_titles=[], blocked_processes=[]))
    agent = AgentController(
        config=cfg,
        driver=drv,
        router=router,
        shield=shield,
        audit=AuditLogger(tmp_path / "audit.jsonl", shield),
        on_event=events.append,
    )
    agent.run_goal_sync("click the gear icon")
    done_evts = [e for e in events if e.get("type") == "done"]
    assert done_evts
    assert done_evts[-1].get("ask_user") is True
    assert "clickable controls" in done_evts[-1].get("message", "").lower()
    drv.execute.assert_not_called()


def test_agent_click_then_type_enter_survives_same_window_pixel_change(tmp_path: Path) -> None:
    cfg = AppConfig(vision_enabled=False, max_calls_per_task=4, max_actions_per_batch=5)
    win = WindowInfo(hwnd=90, title="YouTube - Edge", process_name="msedge.exe", rect=Rect(0, 0, 1920, 1080))
    el = UIElement(id=1, role="edit", name="Search", rect=Rect(500, 12, 1100, 52), state="")
    obs = Observation(window=win, elements=[el], image_jpeg=None, image_size=None, region_hash="0000000000000000", used_vision=False)
    drv = MagicMock()
    drv._live_cache = None
    drv.is_corner_failsafe.return_value = False
    drv.is_elevated.return_value = False
    drv.active_window_info.return_value = win
    drv.observe.return_value = obs
    # Realistic 32-bit hex dropdown hash change after click (tolerated <40 bits), then results page changes after Enter
    drv.region_hash.side_effect = ["0000000000000000", "00000000ffffffff", "00000000ffffffff", "000000ffffffffff"]
    router = MagicMock()
    router.budget = SimpleNamespace(count=0, daily_limit=50)
    router.chat.return_value = (
        '{"actions":[{"type":"click","target_id":1},{"type":"type","text":"lo-fi"},{"type":"hotkey","keys":["enter"]}],"done":true}',
        "antigravity/gemini-helium-low",
    )
    events: list[dict] = []
    shield = PrivacyShield(AppConfig(blocked_window_titles=[], blocked_processes=[]))
    agent = AgentController(
        config=cfg,
        driver=drv,
        router=router,
        shield=shield,
        audit=AuditLogger(tmp_path / "audit.jsonl", shield),
        on_event=events.append,
    )
    agent.run_goal_sync("search lo-fi")
    executed_types = [call.args[0].type for call in drv.execute.call_args_list]
    assert executed_types == ["click", "type", "hotkey"]
    assert router.chat.call_count == 1


def test_write_fast_path_and_conversational_guard() -> None:
    drv = _RecordingDriver()
    reply = try_instant_action("write meeting at 3pm", drv)
    assert reply is not None
    assert drv.actions[-1].type == "type"
    assert drv.actions[-1].text == "meeting at 3pm"

    drv2 = _RecordingDriver()
    assert try_instant_action("write me a poem about rain", drv2) is None
    assert not drv2.actions


def test_split_multi_steps_merges_youtube_search() -> None:
    s1 = _split_multi_steps("open youtube and search lo-fi beats")
    s2 = _split_multi_steps("open youtube, search lo-fi beats")
    assert s1 == ["open youtube and search lo-fi beats"]
    assert s2 == ["open youtube and search lo-fi beats"]


def test_split_multi_steps_merges_spotify_search() -> None:
    assert _split_multi_steps("open spotify, search jazz") == ["search jazz on spotify"]


def test_trim_elements_for_local_caps_at_16() -> None:
    from open_skydive.router import _trim_elements_for_local

    el_lines = "\n".join(f"[{i}] button 'Btn {i}' @({i * 10},10)" for i in range(1, 29))
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": f"Goal: click Btn 2\nWin: Edge\nElements (28):\n{el_lines}"},
    ]
    out = _trim_elements_for_local(msgs, max_elements=16)
    content = out[1]["content"]
    assert "Goal: click Btn 2" in content
    assert "Win: Edge" in content
    assert "Elements (16):" in content
    assert "[16] button 'Btn 16'" in content
    assert "[17] button 'Btn 17'" not in content


def test_agent_emits_turn_timing_event(tmp_path: Path) -> None:
    cfg = AppConfig(vision_enabled=False, max_calls_per_task=4)
    win = WindowInfo(hwnd=91, title="Notepad", process_name="notepad.exe", rect=Rect(0, 0, 800, 600))
    el = UIElement(id=1, role="edit", name="Body", rect=Rect(10, 10, 400, 300), state="")
    obs = Observation(window=win, elements=[el], image_jpeg=None, image_size=None, region_hash="0000000000000000", used_vision=False)
    drv = MagicMock()
    drv._live_cache = None
    drv.is_corner_failsafe.return_value = False
    drv.is_elevated.return_value = False
    drv.active_window_info.return_value = win
    drv.observe.return_value = obs
    drv.region_hash.side_effect = ["0000000000000000", "1111111111111111"]
    router = MagicMock()
    router.budget = SimpleNamespace(count=0, daily_limit=50)
    router.chat.return_value = ('{"actions":[{"type":"type","target_id":1,"text":"hi"}],"done":true}', "ollama/qwen2.5:1.5b")
    events: list[dict] = []
    shield = PrivacyShield(AppConfig(blocked_window_titles=[], blocked_processes=[]))
    agent = AgentController(
        config=cfg,
        driver=drv,
        router=router,
        shield=shield,
        audit=AuditLogger(tmp_path / "audit.jsonl", shield),
        on_event=events.append,
    )
    agent.run_goal_sync("type hi")
    timings = [e for e in events if e.get("type") == "timing"]
    assert timings
    t = timings[-1]
    assert "capture_ms" in t and "model_ms" in t and "execute_ms" in t
    assert t["actions"] == 1


def test_http_timings_endpoint(tmp_path: Path) -> None:
    import http.client
    from http.server import ThreadingHTTPServer
    import threading

    app = SimpleNamespace(
        config=AppConfig(pip_profile="live", llm_provider="antigravity"),
        config_path=tmp_path / "missing.json",
        driver=_RecordingDriver(),
        shield=PrivacyShield(AppConfig()),
        agent=MagicMock(),
        connectivity=SimpleNamespace(is_online=lambda force=False: True, cached_online=lambda: True, mark=lambda _: None),
        antigravity=SimpleNamespace(available=lambda: True, model="gemini-helium-low", prewarm=lambda: None, clear_cooldown=lambda: None),
        state_dir=tmp_path,
    )
    bridge = AgentBridgeRuntime(app_container=app)
    bridge._record_timing({"kind": "direct", "total_ms": 3.5})
    rt = VoiceRuntime(stt=SimpleNamespace(available=lambda: False))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(rt, agent_bridge=bridge))
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("GET", "/timings")
        r = conn.getresponse()
        body = json.loads(r.read().decode("utf-8"))
        assert r.status == 200
        assert body["timings"] == [{"kind": "direct", "total_ms": 3.5}]
    finally:
        srv.shutdown()
        srv.server_close()


def test_parse_line_command_and_multi_line_grammar() -> None:
    from open_skydive.planner import parse_line_command, parse_line_commands

    assert parse_line_command("click #3") == Action(type="click", target_id=3)
    assert parse_line_command("double #2") == Action(type="double_click", target_id=2)
    assert parse_line_command("right #5") == Action(type="right_click", target_id=5)
    assert parse_line_command("click 120 340") == Action(type="click", x=120, y=340)
    assert parse_line_command('type #1 "lo-fi beats"') == Action(type="type", target_id=1, text="lo-fi beats")
    assert parse_line_command("key ctrl+shift+t") == Action(type="hotkey", keys=["ctrl", "shift", "t"])
    assert parse_line_command("scroll down 6") == Action(type="scroll", direction="down", amount=6)
    assert parse_line_command('open "https://www.youtube.com"') == Action(type="open_app", app="https://www.youtube.com")
    assert parse_line_command('minimize "Antigravity"') == Action(type="minimize_window", window_title="Antigravity")
    assert parse_line_command("wait 0.5") == Action(type="wait", seconds=0.5)
    assert parse_line_command('ask "Which tab?"') == Action(type="ask_user", question="Which tab?")
    assert parse_line_command("```") is None
    assert parse_line_command("# comment") is None

    plan = parse_line_commands('1. type #1 "hello"\n2. key enter\ndone "Sent"', max_actions=5)
    assert [a.type for a in plan.actions] == ["type", "hotkey", "done"]
    assert plan.done is True

    from open_skydive.planner import _LINE_SYSTEM_PROMPT
    from open_skydive.router import is_complex_prompt

    assert "|" not in _LINE_SYSTEM_PROMPT
    pipe_plan = parse_line_commands('type #3 "lo-fi beats" | key enter | done "OK"')
    assert [a.type for a in pipe_plan.actions] == ["type", "hotkey", "done"]
    assert pipe_plan.done is True

    quoted_pipe = parse_line_commands('type #1 "a | b"')
    assert quoted_pipe.actions == [Action(type="type", target_id=1, text="a | b")]

    assert parse_line_command('type "lo-fi beats" msedge.exe:Release') == Action(type="type", text="lo-fi beats")

    assert is_complex_prompt("what color is the sky") is False
    assert is_complex_prompt("what is your favorite color") is False
    assert is_complex_prompt("what color is the button on my screen") is True


def test_early_stt_consume_and_invalidation() -> None:
    from open_skydive.voice.stt import OptionalVoiceSTT

    stt = OptionalVoiceSTT(model_size="tiny.en")
    with stt._early_lock:
        stt._early_gen = 5
        stt._early_result = (5, "open youtube")
        stt._early_in_flight = False
        stt._early_done.set()
    assert stt.consume_early_transcript() == "open youtube"
    assert stt.consume_early_transcript() is None

    # Invalidation drops stale pre-computed transcript when speaker resumes
    with stt._early_lock:
        stt._early_gen = 6
        stt._early_result = (6, "open")
        stt._early_done.set()
    stt._invalidate_early()
    assert stt.consume_early_transcript() is None


def test_agent_streaming_lines_execute_incrementally_and_guard(tmp_path: Path) -> None:
    cfg = AppConfig(vision_enabled=False, stream_line_commands=True, max_calls_per_task=3)
    win = WindowInfo(hwnd=92, title="YouTube - Edge", process_name="msedge.exe", rect=Rect(0, 0, 1920, 1080))
    el = UIElement(id=1, role="edit", name="Search", rect=Rect(500, 12, 1100, 52), state="")
    obs = Observation(window=win, elements=[el], image_jpeg=None, image_size=None, region_hash="0" * 16, used_vision=False)
    drv = MagicMock()
    drv._live_cache = None
    drv.is_corner_failsafe.return_value = False
    drv.is_elevated.return_value = False
    drv.active_window_info.return_value = win
    drv.observe.return_value = obs

    exec_order: list[str] = []
    drv.execute.side_effect = lambda act, _els: exec_order.append(f"exec:{act.type}")

    class _StreamRouter:
        budget = SimpleNamespace(count=0, daily_limit=50)

        def chat_stream_lines(self, _msgs, *, vision=False, override_budget=False, on_line):
            exec_order.append("emit:1")
            on_line('type #1 "lo-fi"')
            exec_order.append("emit:2")
            on_line("key enter")
            exec_order.append("emit:3")
            on_line('done "Searched"')
            return 'type #1 "lo-fi"\nkey enter\ndone "Searched"', "ollama/qwen2.5:1.5b"

    events: list[dict] = []
    shield = PrivacyShield(AppConfig(blocked_window_titles=[], blocked_processes=[]))
    agent = AgentController(
        config=cfg,
        driver=drv,
        router=_StreamRouter(),  # type: ignore[arg-type]
        shield=shield,
        audit=AuditLogger(tmp_path / "audit.jsonl", shield),
        on_event=events.append,
    )
    agent.run_goal_sync("search lo-fi")
    # Proves line 1 executed BEFORE line 2 was even emitted!
    assert exec_order == ["emit:1", "exec:type", "emit:2", "exec:hotkey", "emit:3"]
    timings = [e for e in events if e.get("type") == "timing"]
    assert timings and timings[-1]["stream_lines"] is True
    assert "first_action_ms" in timings[-1]

    # Verify destructive line command is blocked on non-destructive goal!
    drv.execute.reset_mock()
    exec_order.clear()

    class _BadStreamRouter:
        budget = SimpleNamespace(count=0, daily_limit=50)

        def chat_stream_lines(self, _msgs, *, vision=False, override_budget=False, on_line):
            on_line('close "Edge"')
            return 'close "Edge"', "ollama/qwen2.5:1.5b"

    agent2 = AgentController(
        config=cfg,
        driver=drv,
        router=_BadStreamRouter(),  # type: ignore[arg-type]
        shield=shield,
        audit=AuditLogger(tmp_path / "audit2.jsonl", shield),
        on_event=events.append,
    )
    agent2.run_goal_sync("scroll down on the feed")
    drv.execute.assert_not_called()

    # Verify pipe-joined streaming line executes both actions sequentially.
    drv.execute.reset_mock()
    exec_order.clear()

    class _PipeStreamRouter:
        budget = SimpleNamespace(count=0, daily_limit=50)

        def chat_stream_lines(self, _msgs, *, vision=False, override_budget=False, on_line):
            on_line('type #1 "lo-fi" | key enter')
            on_line('done "Searched"')
            return 'type #1 "lo-fi" | key enter\ndone "Searched"', "ollama/qwen2.5:1.5b"

    agent3 = AgentController(
        config=cfg,
        driver=drv,
        router=_PipeStreamRouter(),  # type: ignore[arg-type]
        shield=shield,
        audit=AuditLogger(tmp_path / "audit3.jsonl", shield),
        on_event=events.append,
    )
    agent3.run_goal_sync("search lo-fi")
    assert exec_order == ["exec:type", "exec:hotkey"]


def test_user_takeover_monitor_mouse_and_double_esc() -> None:
    from open_skydive.driver.win32_input import UserTakeoverMonitor

    mon = UserTakeoverMonitor(move_threshold_px=48, target_tolerance_px=40, double_esc_window_s=0.55)
    assert mon.check_cursor_sample((100, 100), 1.0) is None
    # Small jitter does not trigger
    assert mon.check_cursor_sample((110, 105), 1.05) is None
    # Synthetic agent move suppresses jump during grace window
    mon.mark_agent_move(500, 400, now=1.1, grace_s=0.35)
    assert mon.check_cursor_sample((505, 402), 1.2) is None
    # Physical jump outside grace window triggers takeover
    assert mon.check_cursor_sample((700, 402), 2.0) == "User moved mouse"
    # Single Esc does not trigger; second rising edge within 0.55s triggers
    assert mon.check_esc_edge(True, 3.0) is None
    assert mon.check_esc_edge(True, 3.1) is None  # held key
    assert mon.check_esc_edge(False, 3.15) is None
    assert mon.check_esc_edge(True, 3.4) == "User pressed double-Esc"


def test_ws_proto_handshake_and_frame_roundtrip() -> None:
    import socket
    from open_skydive.ws_proto import compute_accept_key, encode_text_frame, read_frame, OPCODE_TEXT

    assert compute_accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    a, b = socket.socketpair()
    try:
        a.sendall(encode_text_frame('{"type":"mic_auto","enabled":true}', mask=b"\x12\x34\x56\x78"))
        frame = read_frame(b)
        assert frame is not None
        op, payload = frame
        assert op == OPCODE_TEXT
        assert payload.decode("utf-8") == '{"type":"mic_auto","enabled":true}'
    finally:
        a.close()
        b.close()


def test_mask_password_regions_overwrites_password_pixels_only() -> None:
    from PIL import Image
    from open_skydive.driver.win32_capture import mask_password_regions

    img = Image.new("RGB", (200, 100), (240, 240, 240))
    els = [
        UIElement(id=1, role="edit", name="Password", rect=Rect(20, 20, 120, 60), state="", is_password=True),
        UIElement(id=2, role="edit", name="Email", rect=Rect(20, 70, 120, 90), state="", is_password=False),
    ]
    masked = mask_password_regions(img, els, Rect(0, 0, 200, 100))
    # Password region masked dark
    assert masked.getpixel((25, 25)) == (20, 24, 32)
    # Non-password region untouched
    assert masked.getpixel((50, 80)) == (240, 240, 240)
    assert img.getpixel((25, 25)) == (240, 240, 240)


def test_agent_preview_and_guide_mode_skips_execute(tmp_path: Path) -> None:
    cfg = AppConfig(vision_enabled=False, stream_line_commands=True, guide_mode=True, max_calls_per_task=2)
    win = WindowInfo(hwnd=93, title="YouTube - Edge", process_name="msedge.exe", rect=Rect(0, 0, 1920, 1080))
    el = UIElement(id=1, role="button", name="Play", rect=Rect(100, 200, 180, 240), state="")
    obs = Observation(window=win, elements=[el], image_jpeg=None, image_size=None, region_hash="0" * 16, used_vision=False)
    drv = MagicMock()
    drv._live_cache = None
    drv.is_corner_failsafe.return_value = False
    drv.is_elevated.return_value = False
    drv.active_window_info.return_value = win
    drv.observe.return_value = obs

    class _GuideRouter:
        budget = SimpleNamespace(count=0, daily_limit=50)

        def chat_stream_lines(self, _msgs, *, vision=False, override_budget=False, on_line):
            on_line("click #1")
            on_line('done "Pointed"')
            return 'click #1\ndone "Pointed"', "ollama/qwen2.5:1.5b"

    events: list[dict] = []
    shield = PrivacyShield(AppConfig(blocked_window_titles=[], blocked_processes=[]))
    agent = AgentController(
        config=cfg,
        driver=drv,
        router=_GuideRouter(),  # type: ignore[arg-type]
        shield=shield,
        audit=AuditLogger(tmp_path / "guide_audit.jsonl", shield),
        on_event=events.append,
    )
    agent.run_goal_sync("click play")
    drv.preview_action.assert_called_once()
    drv.execute.assert_not_called()
    assert any(e.get("type") == "guide" and "Play" in str(e.get("message") or "") for e in events)


def test_local_first_smart_routing_for_pip_brain() -> None:
    from open_skydive.router import _should_use_helium_in_smart

    # pip-brain stays local on multi-step desktop chains and normal progress feedback.
    assert _should_use_helium_in_smart(False, "Goal: click Export As and then press enter", "click Export As and then press enter", "pip-brain") is False
    assert _should_use_helium_in_smart(False, "Goal: save file\nLast feedback: Executed click.", "save file", "pip-brain") is False
    assert _should_use_helium_in_smart(False, "Goal: click Export\nLast feedback: Learned tip: click \"File\" -> click \"Export\"", "click Export", "pip-brain") is False
    # pip-brain still escalates to Helium for vision, failure feedback, or deep reasoning.
    assert _should_use_helium_in_smart(True, "Goal: click icon", "click icon", "pip-brain") is True
    assert _should_use_helium_in_smart(False, "Goal: click Export\nLast feedback: Action produced NO visible change", "click Export", "pip-brain") is True
    assert _should_use_helium_in_smart(False, "Goal: compare BFS and DFS in detail", "compare BFS and DFS in detail", "pip-brain") is True
    # Stock Qwen preserves existing conservative escalation behavior.
    assert _should_use_helium_in_smart(False, "Goal: click Export As and then press enter", "click Export As and then press enter", "qwen2.5:1.5b") is True
    assert _should_use_helium_in_smart(False, "Goal: save\nLast feedback: Executed click.", "save", "qwen2.5:1.5b") is True


def test_helium_one_shot_skill_distillation_and_replay(tmp_path: Path) -> None:
    from open_skydive.skill_memory import SkillMemory
    from open_skydive.voice_server import AgentBridgeRuntime

    # 1. SkillMemory persists recipe list cleanly
    mem_path = tmp_path / "skills.json"
    mem = SkillMemory(mem_path)
    saved = mem.save(
        goal="export image in GIMP",
        hint='click "File" -> click "Export As"',
        recipe=['click "File"', 'click "Export As"'],
        source="helium-distilled",
        kind="action",
    )
    assert saved is not None and saved.recipe == ['click "File"', 'click "Export As"']
    reloaded = SkillMemory(mem_path).lookup("export image in GIMP", kind="action")
    assert reloaded is not None and reloaded.recipe == ['click "File"', 'click "Export As"']

    # 2. AgentBridgeRuntime auto-distills Helium done event and injects learned_hint locally next run
    cfg = AppConfig(llm_provider="antigravity", routing_mode="smart", ollama_model="pip-brain")
    fake_agent = MagicMock()
    fake_app = SimpleNamespace(
        config=cfg,
        state_dir=tmp_path,
        shield=None,
        driver=MagicMock(),
        agent=fake_agent,
        router=SimpleNamespace(last_route_mode="antigravity", last_route_reason=""),
        antigravity=MagicMock(available=lambda: True, model="gemini-helium-low"),
    )
    bridge = AgentBridgeRuntime(app_container=fake_app)
    bridge._run_id = 5
    bridge._active_goal = "export image in Photopea"
    bridge._running = True
    bridge._on_event(
        {
            "type": "done",
            "message": "Exported",
            "model": "antigravity/gemini-helium-low",
            "recipe": ['click "File"', 'click "Export As"'],
            "safe_uri": "",
        }
    )
    distilled = bridge._get_skill_memory().lookup("export image in Photopea", kind="action")
    assert distilled is not None and distilled.source == "helium-distilled"
    assert distilled.recipe == ['click "File"', 'click "Export As"']

    bridge.run("export image in Photopea")
    fake_agent.run_goal.assert_called_once_with(
        "export image in Photopea",
        learned_hint='click "File" -> click "Export As"',
    )


def test_close_current_tab_only_sends_ctrl_w() -> None:
    drv = _RecordingDriver()
    msg = try_instant_action("Close the current tab only.", drv)
    assert msg == "Done — closed the current tab."
    assert drv.actions == [Action(type="hotkey", keys=["ctrl", "w"])]


def test_reels_stt_fixes_bills_and_wheels() -> None:
    assert "instagram reels" in _normalize_transcript("Open Instagram bills").lower()
    assert "instagram reels" in _normalize_transcript("unmute the Instagram wheels").lower()


def test_browser_unmute_clicks_audio_button_before_m_fallback() -> None:
    drv = _RecordingDriver()
    clicked_labels: list[str] = []

    def _fake_find(label: str, _driver, shield=None):
        clicked_labels.append(label)
        if label == "Audio is muted":
            return ("Audio is muted", (100, 100))
        return None

    with patch("open_skydive.voice_server._find_and_click_label", side_effect=_fake_find):
        msg = try_instant_action("Unmute the Instagram reels.", drv)
    assert msg == "Done — unmuted."
    assert clicked_labels[0] == "Audio is muted"
    assert drv.actions == []

    # Falls back to 'm' only when no audio button exists on screen
    with patch("open_skydive.voice_server._find_and_click_label", return_value=None):
        msg2 = try_instant_action("Unmute the Instagram reels.", drv)
    assert msg2 == "Done — unmuted."
    assert drv.actions == [Action(type="hotkey", keys=["m"])]


def test_battery_status_fast_path_and_chat_history_specs(tmp_path: Path) -> None:
    import threading
    from open_skydive.voice_server import AgentBridgeRuntime

    cfg = AppConfig(llm_provider="ollama", routing_mode="offline", ollama_model="pip-brain")
    fake_app = SimpleNamespace(
        config=cfg,
        state_dir=tmp_path,
        shield=None,
        driver=_RecordingDriver(),
        agent=MagicMock(),
    )
    bridge = AgentBridgeRuntime(app_container=fake_app)

    with patch("open_skydive.voice_server._get_battery_status", return_value="Your laptop battery is at 82% (plugged in and charging)."):
        res = bridge.run("How much battery do I have left on my laptop?")
    assert res["ok"] is True
    assert "82%" in res["instant_reply"]
    assert res["route_mode"] == "direct"
    assert len(bridge._chat_history) == 1

    # Verify _run_fast_chat injects prior turns and PC specs into Ollama payload
    captured: dict[str, object] = {}

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_lines(self):
            yield json.dumps({"message": {"content": "Yes, on low settings."}, "done": True})

    class _FakeClient:
        def stream(self, _method, _url, json=None):
            captured["payload"] = json
            return _FakeResp()

    bridge._http = _FakeClient()
    with patch("open_skydive.voice_server._get_pc_specs", return_value="AMD Ryzen 5 7520U, 16 GB RAM, AMD Radeon 610M"):
        bridge._run_id = 99
        bridge._running = True
        bridge._run_fast_chat(99, "Can my laptop run Doom?", threading.Event(), cfg)
    payload = captured["payload"]
    assert isinstance(payload, dict)
    msgs = payload["messages"]
    assert "Ryzen 5 7520U" in msgs[0]["content"]
    assert any("battery" in m["content"].lower() for m in msgs if m["role"] == "user")
    assert any("82%" in m["content"] for m in msgs if m["role"] == "assistant")


def test_run_auto_stops_stale_running_agent(tmp_path: Path) -> None:
    import threading
    from open_skydive.voice_server import AgentBridgeRuntime

    cfg = AppConfig(llm_provider="ollama", routing_mode="offline", ollama_model="pip-brain")
    running_ev = threading.Event()
    running_ev.set()
    stopped = []

    def _stop():
        stopped.append(True)
        running_ev.clear()

    fake_agent = SimpleNamespace(_running=running_ev, stop=_stop, run_goal=MagicMock())
    fake_app = SimpleNamespace(
        config=cfg,
        state_dir=tmp_path,
        shield=None,
        driver=_RecordingDriver(),
        agent=fake_agent,
    )
    bridge = AgentBridgeRuntime(app_container=fake_app)
    res = bridge.run("click the hidden menu button")
    assert res["ok"] is True
    assert stopped == [True]
    fake_agent.run_goal.assert_called_once()


def test_voice_runtime_cancel_auto_and_stt_cancel_utterance() -> None:
    from open_skydive.voice.stt import OptionalVoiceSTT
    from open_skydive.voice_server import VoiceRuntime

    stt = OptionalVoiceSTT()
    stt._auto_paused = False
    stt._auto_cancel_req = False
    stt._level = 0.8
    stt.cancel_auto_utterance()
    assert stt._auto_paused is True
    assert stt._auto_cancel_req is True
    assert stt._level == 0.0

    rt = VoiceRuntime(stt=stt)
    with rt._lock:
        rt._auto_hearing = True
        rt._auto_transcribing = True
        rt._auto_paused = False
    res = rt.cancel_auto()
    assert res == {"ok": True, "paused": True}
    assert rt._auto_hearing is False
    assert rt._auto_transcribing is False
    assert rt._auto_paused is True


def test_auto_pick_ollama_model_preferences() -> None:
    from open_skydive.config import auto_pick_ollama_model

    with patch("open_skydive.config.list_ollama_models", return_value=["llama3.2:1b", "qwen2.5:3b", "pip-brain:latest", "pip-brain-v3:latest"]):
        assert auto_pick_ollama_model("http://127.0.0.1:11434", "llama3.2:1b")[0] == "llama3.2:1b"
        assert auto_pick_ollama_model("http://127.0.0.1:11434", "missing-model")[0] == "pip-brain-v3:latest"

    with patch("open_skydive.config.list_ollama_models", return_value=["llama3.2:1b", "qwen2.5:3b", "pip-brain:latest"]):
        assert auto_pick_ollama_model("http://127.0.0.1:11434", "missing-model")[0] == "pip-brain:latest"

    with patch("open_skydive.config.list_ollama_models", return_value=["llama3.2:1b", "qwen2.5:3b"]):
        assert auto_pick_ollama_model("http://127.0.0.1:11434", "missing-model")[0] == "qwen2.5:3b"

    with patch("open_skydive.config.list_ollama_models", return_value=[]):
        assert auto_pick_ollama_model("http://127.0.0.1:11434", "pip-brain:latest") == ("pip-brain:latest", [])


def test_clean_speech_audio_dc_highpass_and_autogain() -> None:
    import numpy as np
    from open_skydive.voice.stt import clean_speech_audio

    sr = 16000
    t = np.arange(sr, dtype=np.float32) / sr
    # Pure silence stays silent
    silent = np.zeros(sr, dtype=np.float32)
    assert float(np.max(np.abs(clean_speech_audio(silent, sr)))) == 0.0

    # Quiet 1 kHz speech-band tone + heavy DC offset + 40 Hz fan rumble
    quiet = (0.02 * np.sin(2 * np.pi * 1000 * t) + 0.05 + 0.03 * np.sin(2 * np.pi * 40 * t)).astype(np.float32)
    cleaned = clean_speech_audio(quiet, sr)
    assert abs(float(np.mean(cleaned))) < 1e-3
    assert float(np.max(np.abs(cleaned))) <= 0.95
    # Quiet speech gets boosted cleanly after rumble removal
    rms_out = float(np.sqrt(np.mean(cleaned * cleaned)))
    assert rms_out > 0.04


def test_voice_runtime_partial_transcript_lifecycle() -> None:
    from open_skydive.voice_server import VoiceRuntime

    captured: dict[str, object] = {}

    class _FakeSTT:
        def available(self) -> bool:
            return True

        def current_level(self) -> float:
            return 0.2

        def start_auto_listen(self, on_speech_start, on_utterance, on_partial=None, **_kw):
            captured["start"] = on_speech_start
            captured["partial"] = on_partial

        def cancel_auto_utterance(self) -> None:
            return None

    rt = VoiceRuntime(stt=_FakeSTT())
    assert rt.auto_status()["partial"] == ""
    assert rt.start_auto()["ok"] is True
    captured["start"]()
    captured["partial"]("open instagram bills")
    assert rt.auto_status()["partial"] == "open instagram reels"
    rt.cancel_auto()
    assert rt.auto_status()["partial"] == ""


def test_voice_runtime_speech_abort_clears_hearing_and_partial() -> None:
    import inspect
    from open_skydive.voice.stt import OptionalVoiceSTT
    from open_skydive.voice_server import VoiceRuntime

    sig = inspect.signature(OptionalVoiceSTT.start_auto_listen)
    assert "on_speech_abort" in sig.parameters
    assert sig.parameters["partial_interval_seconds"].default == 0.30

    captured: dict[str, object] = {}

    class _FakeSTT:
        def available(self) -> bool:
            return True

        def current_level(self) -> float:
            return 0.1

        def start_auto_listen(self, on_speech_start, on_utterance, on_partial=None, on_speech_abort=None, **_kw):
            captured["start"] = on_speech_start
            captured["partial"] = on_partial
            captured["abort"] = on_speech_abort

    rt = VoiceRuntime(stt=_FakeSTT())
    assert rt.start_auto()["ok"] is True
    captured["start"]()
    captured["partial"]("hello pip")
    assert rt.auto_status()["hearing"] is True
    assert rt.auto_status()["partial"] == "hello Pip"
    captured["abort"]()
    st = rt.auto_status()
    assert st["hearing"] is False
    assert st["partial"] == ""


def test_list_and_validate_pip_brains(tmp_path: Path) -> None:
    from open_skydive.voice_server import AgentBridgeRuntime

    cfg = AppConfig(llm_provider="ollama", routing_mode="offline", ollama_model="pip-brain-v3")
    fake_app = SimpleNamespace(
        config=cfg,
        state_dir=tmp_path,
        shield=None,
        driver=_RecordingDriver(),
        agent=MagicMock(),
    )
    bridge = AgentBridgeRuntime(app_container=fake_app)
    with patch("open_skydive.voice_server.list_ollama_models", return_value=["pip-brain-v3:latest", "pip-brain:latest"]):
        res = bridge.list_pip_brains()
    assert res["ok"] is True
    by_id = {b["id"]: b for b in res["brains"]}
    assert set(by_id.keys()) == {"v1", "v2", "v3"}
    assert by_id["v1"]["installed"] is False and by_id["v1"]["active"] is False
    assert by_id["v2"]["installed"] is True and by_id["v2"]["active"] is False
    assert by_id["v3"]["installed"] is True and by_id["v3"]["active"] is True

    bad = bridge.install_pip_brain("v99")
    assert bad["ok"] is False


def test_voice_runtime_list_and_set_device() -> None:
    from open_skydive.voice_server import VoiceRuntime

    calls: list[dict[str, object]] = []

    class _FakeSTT:
        def __init__(self) -> None:
            self._device_index = None

        def available(self) -> bool:
            return True

        def list_input_devices(self) -> list[dict[str, object]]:
            return [
                {"index": None, "name": "System Default", "samplerate": 16000, "channels": 1},
                {"index": 2, "name": "USB Mic (MME)", "samplerate": 48000, "channels": 1},
            ]

        def configure(self, **kw) -> None:
            calls.append(kw)
            self._device_index = kw.get("device_index")

        def start_auto_listen(self, **_kw) -> None:
            return None

        def stop_auto_listen(self) -> None:
            return None

    rt = VoiceRuntime(stt=_FakeSTT())
    listed = rt.list_devices()
    assert listed["ok"] is True
    assert listed["stt_available"] is True
    assert len(listed["devices"]) == 2
    assert listed["devices"][1]["index"] == 2

    res = rt.set_device(2)
    assert res == {"ok": True, "active": 2}
    assert calls == [{"device_index": 2}]
    assert rt.list_devices()["active"] == 2

