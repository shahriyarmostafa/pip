"""Tests for the loopback-only Companion Island voice + Skydive agent sidecar."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.request import Request, urlopen

from open_skydive.config import AppConfig
from open_skydive.voice_server import AgentBridgeRuntime, VoiceRuntime, create_server, try_instant_action


def test_voice_server_health_cors_tts_and_agent_endpoints() -> None:
    stt = MagicMock()
    stt.available.return_value = True
    stt.current_level.return_value = 0.25
    stt.start_recording.return_value = None
    stt.stop_and_transcribe.return_value = "hello gemma"

    tts = MagicMock()
    tts.speaking = False

    fake_driver = MagicMock()
    fake_agent = MagicMock()
    fake_app = SimpleNamespace(config=AppConfig(llm_provider="ollama", ollama_model="gemma4:e2b"), driver=fake_driver, agent=fake_agent)
    bridge = AgentBridgeRuntime(app_container=fake_app)

    runtime = VoiceRuntime(stt=stt, tts=tts)
    server = create_server(runtime, host="127.0.0.1", port=0, agent_bridge=bridge)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urlopen(f"{base}/health") as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"
            data = json.loads(resp.read().decode("utf-8"))
            assert data["ok"] is True
            assert data["stt"] is True
            assert data["agent"] is True

        # Fast-path open app
        req_open = Request(
            f"{base}/agent/run",
            data=json.dumps({"goal": "open notepad"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req_open) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            assert res["ok"] is True
            assert "notepad" in res["instant_reply"].lower()
        fake_driver.execute.assert_called_once()
        fake_agent.run_goal.assert_not_called()

        # Non-trivial command delegates to full AgentController
        req_task = Request(
            f"{base}/agent/run",
            data=json.dumps({"goal": "click the submit button"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req_task) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            assert res["ok"] is True
            assert res["instant_reply"] is None
        fake_agent.run_goal.assert_called_once_with("click the submit button")

        # Confirm + stop endpoints
        req_conf = Request(
            f"{base}/agent/confirm",
            data=json.dumps({"allow": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req_conf) as resp:
            assert resp.status == 200
        fake_agent.approve_confirmation.assert_called_once()

        req_stop = Request(f"{base}/agent/stop", method="POST")
        with urlopen(req_stop) as resp:
            assert resp.status == 200
        fake_agent.stop.assert_called()

        # TTS endpoints still work
        req_tts = Request(
            f"{base}/tts/speak",
            data=json.dumps({"text": "Ready"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req_tts) as resp:
            assert resp.status == 200
        tts.speak.assert_called_once_with("Ready")
    finally:
        server.shutdown()
        server.server_close()


def test_try_instant_action_blocks_shell_and_compound_commands() -> None:
    drv = MagicMock()
    assert try_instant_action("open powershell", drv) is None
    assert try_instant_action("open cmd.exe -c whoami", drv) is None
    assert try_instant_action("open notepad and type hi", drv) is None
    drv.execute.assert_not_called()

    reply = try_instant_action("search youtube for lo-fi beats", drv)
    assert reply is not None and "youtube" in reply.lower()
    drv.execute.assert_called_once()


def test_try_instant_action_handles_conversational_youtube_phrasing() -> None:
    drv = MagicMock()
    reply = try_instant_action("Okay, so I want you to open YouTube, okay?", drv)
    assert reply is not None and "youtube" in reply.lower()
    drv.execute.assert_called_once()
    action = drv.execute.call_args[0][0]
    assert action.app == "https://www.youtube.com"


def test_try_instant_action_handles_multi_sentence_rephrase_and_go_to() -> None:
    drv = MagicMock()
    reply = try_instant_action("How I want you to open YouTube? Open YouTube for me.", drv)
    assert reply is not None and "youtube" in reply.lower()
    assert drv.execute.call_args[0][0].app == "https://www.youtube.com"

    drv.reset_mock()
    reply_gh = try_instant_action("go to github", drv)
    assert reply_gh is not None and "github" in reply_gh.lower()
    assert drv.execute.call_args[0][0].app == "https://github.com"


def test_agent_bridge_filters_internal_json_retry_steps() -> None:
    fake_app = SimpleNamespace(config=AppConfig(llm_provider="ollama"), driver=MagicMock(), agent=MagicMock())
    bridge = AgentBridgeRuntime(app_container=fake_app)
    bridge._on_event({"type": "step", "message": "Retrying after invalid JSON: bad format"})
    bridge._on_event({"type": "step", "message": "Opening YouTube"})
    assert bridge.status()["steps"] == ["Opening YouTube"]


def test_try_instant_action_spotify_compound_dynamic_startapp_and_media() -> None:
    from unittest.mock import patch

    drv = MagicMock()
    with patch("open_skydive.voice_server.time.sleep"):
        reply = try_instant_action("open Spotify and play some music", drv)
    assert reply is not None and "spotify" in reply.lower()
    assert drv.execute.call_count == 2
    assert drv.execute.call_args_list[0][0][0].type == "open_app"
    assert drv.execute.call_args_list[0][0][0].app == "spotify"
    assert drv.execute.call_args_list[1][0][0].keys == ["media_play_pause"]

    drv.reset_mock()
    with patch("open_skydive.voice_server.resolve_start_app", return_value=("CodeBlocks", r"D:\cb.exe")):
        reply_cb = try_instant_action("open CodeBlocks", drv)
    assert reply_cb is not None and "codeblocks" in reply_cb.lower()
    assert drv.execute.call_args[0][0].app == "CodeBlocks"

    drv.reset_mock()
    assert try_instant_action("pause music", drv) is not None
    assert drv.execute.call_args[0][0].keys == ["media_play_pause"]
    drv.reset_mock()
    assert try_instant_action("volume up", drv) is not None
    assert drv.execute.call_count == 4
    drv.reset_mock()
    assert try_instant_action("new tab", drv) is not None
    assert drv.execute.call_args[0][0].keys == ["ctrl", "t"]


def test_is_desktop_goal_classification() -> None:
    from open_skydive.voice_server import _is_desktop_goal

    assert _is_desktop_goal("click the submit button") is True
    assert _is_desktop_goal("open Spotify and play music") is True
    assert _is_desktop_goal("why aren't you answering me?") is False
    assert _is_desktop_goal("explain gravity in one sentence") is False


def test_agent_bridge_compact_step_labels_and_sse_stream() -> None:
    fake_app = SimpleNamespace(config=AppConfig(llm_provider="ollama"), driver=MagicMock(), agent=MagicMock())
    bridge = AgentBridgeRuntime(app_container=fake_app)
    bridge._on_event({"type": "step", "action": "click"})
    assert bridge.status()["steps"] == ["Clicking element"]
    bridge._on_event({"type": "done", "message": "Done"})

    stt = MagicMock()
    stt.available.return_value = True
    server = create_server(VoiceRuntime(stt=stt), host="127.0.0.1", port=0, agent_bridge=bridge)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/agent/stream") as resp:
            assert resp.status == 200
            assert "text/event-stream" in (resp.headers.get("Content-Type") or "")
            body = resp.read().decode("utf-8")
            assert '"done": true' in body
            assert "Clicking element" in body
    finally:
        server.shutdown()
        server.server_close()


def test_try_instant_action_handles_clipped_open_and_hello_youtube() -> None:
    drv = MagicMock()
    assert try_instant_action("Hello can you open?", drv) == "What would you like me to open?"
    drv.execute.assert_not_called()

    reply = try_instant_action("Hello, can you open YouTube?", drv)
    assert reply is not None and "youtube" in reply.lower()
    assert drv.execute.call_args[0][0].app == "https://www.youtube.com"


def test_auto_hands_free_endpoints_and_noise_filter() -> None:
    from open_skydive.voice_server import _is_noise_transcript

    assert _is_noise_transcript("") is True
    assert _is_noise_transcript("thank you") is True
    assert _is_noise_transcript("[BLANK_AUDIO]") is True
    assert _is_noise_transcript("open youtube") is False

    stt = MagicMock()
    stt.available.return_value = True
    stt.current_level.return_value = 0.0
    stt.is_auto_listening.return_value = False
    stt.transcribe_audio.return_value = "open spotify"
    callbacks: dict[str, object] = {}

    def _fake_start(on_speech_start, on_utterance, **_kw):
        callbacks["start"] = on_speech_start
        callbacks["utt"] = on_utterance
        stt.is_auto_listening.return_value = True

    stt.start_auto_listen.side_effect = _fake_start
    runtime = VoiceRuntime(stt=stt)
    server = create_server(runtime, host="127.0.0.1", port=0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urlopen(Request(f"{base}/mic/auto/start", method="POST")) as resp:
            assert resp.status == 200
        callbacks["start"]()  # type: ignore[operator]
        with urlopen(f"{base}/mic/auto/status") as resp:
            st = json.loads(resp.read().decode("utf-8"))
            assert st["enabled"] is True and st["hearing"] is True
        callbacks["utt"]([], 16000)  # type: ignore[operator]
        with urlopen(f"{base}/mic/auto/status") as resp:
            st2 = json.loads(resp.read().decode("utf-8"))
            assert st2["seq"] == 1 and st2["text"] == "open spotify"
        with urlopen(Request(f"{base}/mic/auto/pause", method="POST")) as resp:
            assert resp.status == 200
        with urlopen(Request(f"{base}/mic/auto/resume", method="POST")) as resp:
            assert resp.status == 200
        with urlopen(Request(f"{base}/mic/auto/stop", method="POST")) as resp:
            assert resp.status == 200
        with urlopen(f"{base}/mic/auto/status") as resp:
            st3 = json.loads(resp.read().decode("utf-8"))
            assert st3["enabled"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_try_instant_action_compound_minimize_open_maximize_chain() -> None:
    drv = MagicMock()
    reply = try_instant_action("minimize Antigravity and then open Microsoft Edge or maximize that", drv)
    assert reply is not None
    actions = [call.args[0] for call in drv.execute.call_args_list]
    assert len(actions) == 3
    assert (actions[0].type, actions[0].window_title) == ("minimize_window", "Antigravity")
    assert (actions[1].type, actions[1].app) == ("open_app", "edge")
    assert (actions[2].type, actions[2].window_title) == ("maximize_window", "Microsoft Edge")

    # Compound with "type" still delegates to AgentController.
    drv.reset_mock()
    assert try_instant_action("open notepad and type hi", drv) is None
    drv.execute.assert_not_called()


def test_normalize_transcript_repairs_whisper_slips() -> None:
    from open_skydive.voice_server import _normalize_transcript

    assert _normalize_transcript("close Integrity") == "close Antigravity"
    assert _normalize_transcript("minimize integriti.") == "minimize Antigravity."
    assert _normalize_transcript("unmute my reals") == "unmute my reels"
    assert _normalize_transcript("un mute reels") == "unmute reels"
    assert _normalize_transcript("scrolls.") == "scroll"
    # Non-command long sentence shouldn't replace unrelated "integrity".
    assert "integrity" in _normalize_transcript("system integrity check failed on disk today for sure")


def test_try_instant_action_scroll_unmute_reels_close_and_click() -> None:
    from unittest.mock import patch

    from open_skydive.driver.windows import WindowsDriver
    from open_skydive.models import Rect, UIElement, WindowInfo

    drv = MagicMock()
    assert try_instant_action("scroll.", drv) is not None
    assert drv.execute.call_args.args[0].type == "scroll"
    assert drv.execute.call_args.args[0].direction == "down"

    drv.reset_mock()
    assert try_instant_action("next reel", drv) is not None
    assert drv.execute.call_args.args[0].type == "scroll"
    assert drv.execute.call_args.args[0].direction == "down"

    drv.reset_mock()
    assert try_instant_action("unmute my reels", drv) is not None
    assert drv.execute.call_args.args[0].keys == ["m"]

    drv.reset_mock()
    assert try_instant_action("go to Instagram and press Reels", drv) is not None
    assert drv.execute.call_args.args[0].app == "https://www.instagram.com/reels/"

    drv.reset_mock()
    assert try_instant_action("close Integrity", drv) is not None
    assert drv.execute.call_args.args[0].type == "close_window"
    assert drv.execute.call_args.args[0].window_title == "Antigravity"

    # Non-browser bare "unmute" sends volume_mute.
    drv.reset_mock()
    edge = WindowInfo(10, "Instagram - Microsoft Edge", "msedge.exe", Rect(0, 0, 1200, 800))
    notepad = WindowInfo(20, "notes.txt - Notepad", "notepad.exe", Rect(0, 0, 800, 600))
    with patch("open_skydive.voice_server._top_desktop_window", return_value=notepad):
        assert try_instant_action("unmute", drv) is not None
        assert drv.execute.call_args.args[0].keys == ["volume_mute"]

    # Browser bare "unmute" sends video toggle "m".
    drv.reset_mock()
    with patch("open_skydive.voice_server._top_desktop_window", return_value=edge):
        assert try_instant_action("unmute", drv) is not None
        assert drv.execute.call_args.args[0].keys == ["m"]

    # "click Reels" matches UIA first, falls back to OCR, and defers risky "click Delete".
    real_drv = WindowsDriver(init_dpi=False)
    reels_el = UIElement(1, "Button", "Reels", Rect(40, 200, 120, 240))
    delete_el = UIElement(2, "Button", "Delete post", Rect(40, 260, 160, 300))
    with (
        patch("open_skydive.voice_server.sys.platform", "win32"),
        patch("open_skydive.voice_server._top_desktop_window", return_value=edge),
        patch("open_skydive.voice_server.win32_uia.focus_hwnd_reliable", return_value=True),
        patch("open_skydive.voice_server.win32_uia.extract_interactive_elements", return_value=[reels_el, delete_el]),
        patch.object(real_drv, "execute") as mock_exec,
    ):
        reply = try_instant_action("click Reels", real_drv)
        assert reply == "Done — clicked Reels."
        assert mock_exec.call_args.args[0].type == "click"
        assert (mock_exec.call_args.args[0].x, mock_exec.call_args.args[0].y) == (80, 220)

        mock_exec.reset_mock()
        assert try_instant_action("click Delete post", real_drv) is None
        mock_exec.assert_not_called()

    with (
        patch("open_skydive.voice_server.sys.platform", "win32"),
        patch("open_skydive.voice_server._top_desktop_window", return_value=edge),
        patch("open_skydive.voice_server.win32_uia.focus_hwnd_reliable", return_value=True),
        patch("open_skydive.voice_server.win32_uia.extract_interactive_elements", return_value=[]),
        patch("open_skydive.voice_server.win32_ocr.find_text_in_window", return_value=("Reels", Rect(30, 300, 90, 330))),
        patch.object(real_drv, "execute") as mock_exec,
    ):
        reply = try_instant_action("press Reels", real_drv)
        assert reply == "Done — clicked Reels."
        assert (mock_exec.call_args.args[0].x, mock_exec.call_args.args[0].y) == (60, 315)


def test_conversational_questions_route_to_chat_and_tab_commands_never_close_window() -> None:
    from unittest.mock import patch

    from open_skydive.voice_server import _is_desktop_goal

    assert _is_desktop_goal("What are you running on?") is False
    assert _is_desktop_goal("Did you just close all the tabs? Why?") is False
    assert _is_desktop_goal("Which model are you using?") is False
    assert _is_desktop_goal("keep one Instagram tab and close the others") is True

    drv = MagicMock()
    with patch(
        "open_skydive.voice_server._close_other_browser_tabs",
        return_value="Done — kept Instagram tab and closed the other tabs.",
    ) as mock_keep:
        reply = try_instant_action("keep one Instagram tab and close the others", drv)
        assert reply == "Done — kept Instagram tab and closed the other tabs."
        mock_keep.assert_called_once_with("Instagram", drv)
        drv.execute.assert_not_called()

    drv.reset_mock()
    assert try_instant_action("reopen closed tab", drv) == "Done — reopened the last closed tab."
    assert drv.execute.call_args.args[0].keys == ["ctrl", "shift", "t"]

    drv.reset_mock()
    reply_guard = try_instant_action("close the rest of the tabs", drv)
    assert reply_guard is not None
    # Must never emit close_window for tab phrasing!
    assert all(c.args[0].type != "close_window" for c in drv.execute.call_args_list)


def test_try_instant_action_extra_fast_hotkeys() -> None:
    drv = MagicMock()
    expected = [
        ("fullscreen", ["f11"]),
        ("exit fullscreen", ["f11"]),
        ("zoom in", ["ctrl", "="]),
        ("zoom out", ["ctrl", "-"]),
        ("select all", ["ctrl", "a"]),
        ("press enter", ["enter"]),
        ("press escape", ["escape"]),
        ("switch window", ["alt", "tab"]),
    ]
    for phrase, keys in expected:
        drv.reset_mock()
        reply = try_instant_action(phrase, drv)
        assert reply is not None, phrase
        assert drv.execute.call_args.args[0].keys == keys, phrase


def test_try_instant_action_handles_comma_chain_and_trailing_hesitation() -> None:
    drv = MagicMock()
    reply = try_instant_action("Okay, minimize Antigravity, open Microsoft Edge and uh", drv)
    assert reply is not None
    actions = [c.args[0] for c in drv.execute.call_args_list]
    assert len(actions) == 2
    assert (actions[0].type, actions[0].window_title) == ("minimize_window", "Antigravity")
    assert (actions[1].type, actions[1].app) == ("open_app", "edge")

    drv.reset_mock()
    assert try_instant_action("open notepad and type hi", drv) is None
    drv.execute.assert_not_called()


def test_try_instant_action_integravity_and_bare_site_chain_and_initial_seq() -> None:
    drv = MagicMock()
    reply = try_instant_action("Alright, minimize integravity, open Microsoft Edge and Instagram there.", drv)
    assert reply is not None
    actions = [c.args[0] for c in drv.execute.call_args_list]
    assert len(actions) == 3
    assert (actions[0].type, actions[0].window_title) == ("minimize_window", "Antigravity")
    assert (actions[1].type, actions[1].app) == ("open_app", "edge")
    assert (actions[2].type, actions[2].app) == ("open_app", "https://www.instagram.com")

    rt = VoiceRuntime(stt=MagicMock(), initial_seq=1000)
    assert rt.auto_status()["seq"] == 1000


def test_sidecar_shutdown_endpoint_stops_server() -> None:
    runtime = VoiceRuntime(stt=MagicMock())
    server = create_server(runtime, host="127.0.0.1", port=0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        req = Request(f"http://127.0.0.1:{port}/shutdown", method="POST")
        with urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8")) == {"ok": True}
        t.join(timeout=3.0)
        assert not t.is_alive()
    finally:
        server.server_close()
