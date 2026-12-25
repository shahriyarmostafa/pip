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


def test_hey_pip_wake_greeting_normalization_and_prefix_stripping() -> None:
    from open_skydive.voice_server import _is_desktop_goal, _normalize_transcript

    assert _normalize_transcript("hey peep open youtube") == "hey Pip open youtube"
    assert _normalize_transcript("pipe is clogged") == "pipe is clogged"

    drv = MagicMock()
    greet = try_instant_action("Hey Pip", drv)
    assert greet is not None and "Pip" in greet
    drv.execute.assert_not_called()

    drv.reset_mock()
    reply_yt = try_instant_action("Hey Pip, open YouTube", drv)
    assert reply_yt is not None
    assert drv.execute.call_args.args[0].app == "https://www.youtube.com"

    drv.reset_mock()
    reply_chain = try_instant_action("Hey Pip, minimize Antigravity, open Microsoft Edge", drv)
    assert reply_chain is not None
    actions = [c.args[0] for c in drv.execute.call_args_list]
    assert (actions[0].type, actions[0].window_title) == ("minimize_window", "Antigravity")
    assert (actions[1].type, actions[1].app) == ("open_app", "edge")

    assert _is_desktop_goal("Hey Pip, who are you?") is False


def test_multi_step_queue_youtube_autoplay_and_transcript_polish() -> None:
    import time
    from unittest.mock import patch

    from open_skydive.voice_server import _is_noise_transcript, _normalize_transcript, _split_multi_steps

    assert _normalize_transcript("close Microsoft Age") == "close Microsoft Edge"
    assert _is_noise_transcript("Yeah.") is True
    assert _is_noise_transcript("Hey Pip") is False

    assert _split_multi_steps("open notepad and type hello and press enter") == [
        "open notepad",
        "type hello",
        "press enter",
    ]
    assert _split_multi_steps("play rock and roll") == ["play rock and roll"]
    assert _split_multi_steps("minimize Antigravity, open YouTube, and play Starboy") == [
        "minimize Antigravity",
        "play Starboy",
    ]

    drv = MagicMock()
    with patch(
        "open_skydive.voice_server._resolve_youtube_watch_url",
        return_value="https://www.youtube.com/watch?v=34Na4j8AVgA",
    ):
        reply = try_instant_action("play Starboy", drv)
        assert reply == "Done — playing “Starboy” on YouTube."
        assert drv.execute.call_args.args[0].app == "https://www.youtube.com/watch?v=34Na4j8AVgA"

    # Full sequential queue runs every step and reports Done only once all finish.
    fake_driver = MagicMock()
    fake_agent = MagicMock()
    fake_app = SimpleNamespace(config=AppConfig(llm_provider="ollama", ollama_model="qwen2.5:1.5b"), driver=fake_driver, agent=fake_agent, shield=None)
    bridge = AgentBridgeRuntime(app_container=fake_app)
    with patch("open_skydive.voice_server.time.sleep", return_value=None):
        res = bridge.run("open notepad and type hello and press enter")
        assert res["ok"] is True
        for _ in range(50):
            st = bridge.status()
            if st["done"]:
                break
            time.sleep(0.02)
    assert st["done"] is True and st["state"] == "done"
    assert [c.args[0].type for c in fake_driver.execute.call_args_list] == ["open_app", "type", "hotkey"]
    assert "notepad" in st["reply"].lower() and "hello" in st["reply"].lower() and "enter" in st["reply"].lower()


def test_cursor_relative_move_and_non_interrupting_scroll() -> None:
    from unittest.mock import patch

    from open_skydive.models import Rect, WindowInfo

    edge = WindowInfo(10, "Instagram - Microsoft Edge", "msedge.exe", Rect(0, 0, 1200, 800))
    drv = MagicMock()

    with (
        patch("open_skydive.voice_server.sys.platform", "win32"),
        patch("open_skydive.voice_server._top_desktop_window", return_value=edge),
        patch("open_skydive.voice_server.win32_input.virtual_desktop_bounds", return_value=(0, 0, 1920, 1080)),
        patch("open_skydive.voice_server.win32_input.get_cursor_pos", return_value=(500, 400)),
    ):
        reply_r = try_instant_action("move your cursor a little to the right", drv)
        assert reply_r is not None and "right" in reply_r.lower()
        act_r = drv.execute.call_args.args[0]
        assert (act_r.type, act_r.x, act_r.y) == ("hover", 610, 400)

        drv.reset_mock()
        try_instant_action("move your cursor from the top of the reels to the right", drv)
        act_reels = drv.execute.call_args.args[0]
        assert (act_reels.type, act_reels.x, act_reels.y) == ("hover", 680, 400)

        drv.reset_mock()
        try_instant_action("move cursor 250 pixels up", drv)
        act_u = drv.execute.call_args.args[0]
        assert (act_u.type, act_u.x, act_u.y) == ("hover", 500, 150)

        drv.reset_mock()
        try_instant_action("move cursor off the video", drv)
        act_side = drv.execute.call_args.args[0]
        assert (act_side.type, act_side.x, act_side.y) == ("hover", 1140, 400)

        # Scroll when cursor is already inside window leaves cursor in place (no jump to video center).
        drv.reset_mock()
        try_instant_action("scroll", drv)
        act_sc = drv.execute.call_args.args[0]
        assert act_sc.type == "scroll" and act_sc.x is None and act_sc.y is None

        # Chain: relative move + scroll.
        drv.reset_mock()
        reply_ch = try_instant_action("move cursor a little right and scroll", drv)
        assert reply_ch is not None
        assert [c.args[0].type for c in drv.execute.call_args_list] == ["hover", "scroll"]

    # Scroll when cursor is outside window uses quiet right edge margin, never center (600, 400).
    drv.reset_mock()
    with (
        patch("open_skydive.voice_server.sys.platform", "win32"),
        patch("open_skydive.voice_server._top_desktop_window", return_value=edge),
        patch("open_skydive.voice_server.win32_input.get_cursor_pos", return_value=(1400, 950)),
    ):
        try_instant_action("scroll", drv)
        act_out = drv.execute.call_args.args[0]
        assert act_out.type == "scroll" and act_out.x == 1110 and act_out.y == 400


def test_web_search_and_fast_chat_grounding_plus_speech_hook() -> None:
    import time
    from unittest.mock import patch

    from open_skydive.web_search import format_snippets_for_prompt, parse_ddg_instant_json, search_web_snippets

    parsed = parse_ddg_instant_json(
        {
            "Heading": "Windows 11",
            "AbstractText": "<b>Windows 11</b> supports Dark mode under Settings.",
            "AbstractURL": "https://example.com",
            "AbstractSource": "Wikipedia",
        }
    )
    assert parsed[0]["title"] == "Windows 11"
    assert "<b>" not in parsed[0]["snippet"]
    assert "Wikipedia" in format_snippets_for_prompt(parsed)

    shield = MagicMock()
    shield.redact_text.return_value = "dark mode [REDACTED]"
    seen_queries: list[str] = []

    def _fake_wiki(q: str, _t: float):
        seen_queries.append(q)
        return [{"title": "Dark mode", "snippet": "Settings -> Colors", "url": "", "source": "Wikipedia"}]

    with (
        patch("open_skydive.web_search._fetch_ddg_instant", return_value=[]),
        patch("open_skydive.web_search._fetch_wikipedia", side_effect=_fake_wiki),
        patch("open_skydive.web_search._fetch_stackexchange", return_value=[]),
    ):
        hits = search_web_snippets("dark mode sk-1234567890abcdef", shield=shield)
    assert seen_queries == ["dark mode [REDACTED]"]
    assert hits and hits[0]["source"] == "Wikipedia"

    # Identity question skips web search; live volatile query with no snippets refuses to hallucinate.
    fake_app = SimpleNamespace(config=AppConfig(llm_provider="ollama", ollama_model="qwen2.5:1.5b"), driver=MagicMock(), agent=MagicMock(), shield=None)
    bridge = AgentBridgeRuntime(app_container=fake_app)
    with (
        patch("open_skydive.voice_server.search_web_snippets", return_value=[]) as mock_ws,
        patch.object(bridge, "_http_client", return_value=None),
    ):
        bridge._run_fast_chat(1, "what is your name?", threading.Event(), fake_app.config)
        mock_ws.assert_not_called()

    with bridge._cond:
        bridge._run_id = 2
        bridge._done = False
        bridge._reply = ""
    with patch("open_skydive.voice_server.search_web_snippets", return_value=[]):
        bridge._run_fast_chat(2, "what is the price of bitcoin today?", threading.Event(), fake_app.config)
    st = bridge.status()
    assert st["done"] is True
    assert "google search" in st["reply"].lower()

    # How-to query injects [Web results] into Ollama payload.
    captured: list[dict] = []

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            yield json.dumps({"message": {"content": "Open Settings -> Personalization -> Colors."}, "done": True})

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _FakeClient:
        def stream(self, _method, _url, json=None):
            captured.append(json)
            return _FakeResp()

    with bridge._cond:
        bridge._run_id = 3
        bridge._done = False
        bridge._reply = ""
    with (
        patch(
            "open_skydive.voice_server.search_web_snippets",
            return_value=[{"title": "Dark mode", "snippet": "Go to Personalization > Colors > Dark.", "url": "", "source": "SuperUser"}],
        ),
        patch.object(bridge, "_http_client", return_value=_FakeClient()),
    ):
        bridge._run_fast_chat(3, "how do I turn on dark mode in windows 11?", threading.Event(), fake_app.config)
    assert captured and "[Web results]" in captured[0]["messages"][1]["content"]
    assert "SuperUser" in bridge.status()["reply"]

    # VoiceRuntime invokes on_speech_hook when user starts speaking.
    hook = MagicMock()
    stt = MagicMock()
    stt.available.return_value = True
    stt.is_auto_listening.return_value = False
    cbs: dict[str, object] = {}
    stt.start_auto_listen.side_effect = lambda on_speech_start, on_utterance, **_k: cbs.update({"s": on_speech_start, "u": on_utterance})
    rt = VoiceRuntime(stt=stt, on_speech_hook=hook)
    assert rt.start_auto()["ok"] is True
    cbs["s"]()  # type: ignore[operator]
    hook.assert_called_once()
    time.sleep(0.01)


def test_skill_memory_persistence_fuzzy_match_redaction_and_size_cap(tmp_path) -> None:
    import time
    from open_skydive.skill_memory import SkillMemory

    mem_path = tmp_path / "learned_skills.json"
    shield = MagicMock()
    shield.redact_text.side_effect = lambda s: s.replace("sk-1234567890abcdef", "[REDACTED]")

    mem = SkillMemory(mem_path, shield=shield)
    saved = mem.save(
        goal="turn on dark mode in windows 11",
        safe_uri="ms-settings:colors",
        hint="Choose Dark",
        answer="Opened Colors settings.",
        source="SuperUser",
        kind="action",
    )
    assert saved is not None and saved.safe_uri == "ms-settings:colors"

    # Reload from disk in a fresh instance -> persisted permanently.
    mem2 = SkillMemory(mem_path, shield=shield)
    hit = mem2.lookup("turn on dark mode in windows 11", kind="action")
    assert hit is not None and hit.safe_uri == "ms-settings:colors" and hit.hits == 2

    # Slightly rephrased query hits via token overlap.
    fuzzy = mem2.lookup("dark mode windows 11", kind="action")
    assert fuzzy is not None and fuzzy.safe_uri == "ms-settings:colors"

    # Redacts secrets and drops unsafe non-ms-settings/https URIs.
    bad = mem2.save(
        goal="run sketchy key sk-1234567890abcdef",
        safe_uri="powershell -c calc",
        answer="Secret sk-1234567890abcdef blocked.",
        source="Test",
        kind="fact",
    )
    assert bad is not None
    assert bad.safe_uri == ""
    assert "sk-1234567890abcdef" not in mem_path.read_text(encoding="utf-8")
    assert "[REDACTED]" in mem_path.read_text(encoding="utf-8")

    # Hard byte cap evicts oldest LRU entries.
    capped_path = tmp_path / "capped.json"
    capped = SkillMemory(capped_path, max_bytes=900)
    for i in range(15):
        capped.save(
            goal=f"unique skill number {i} alpha beta gamma",
            answer=("X" * 160) + f" #{i}",
            source="Wiki",
            kind="fact",
        )
        time.sleep(0.002)
    assert capped_path.stat().st_size <= 900
    assert capped.stats()["count"] < 15

    assert mem2.forget("dark mode windows 11") is True
    assert mem2.lookup("turn on dark mode in windows 11", kind="action") is None
    assert mem2.clear() >= 1
    assert mem2.stats()["count"] == 0


def test_bridge_permanent_memory_learn_save_and_instant_recall(tmp_path) -> None:
    from unittest.mock import patch
    from open_skydive.skill_memory import SkillMemory

    mem = SkillMemory(tmp_path / "skills.json")
    fake_driver = MagicMock()
    fake_agent = MagicMock()
    fake_app = SimpleNamespace(
        config=AppConfig(llm_provider="ollama", ollama_model="qwen2.5:1.5b"),
        driver=fake_driver,
        agent=fake_agent,
        shield=None,
    )
    bridge = AgentBridgeRuntime(app_container=fake_app, skill_memory=mem)

    # Pre-saved action skill runs instantly without invoking agent.run_goal.
    mem.save(
        goal="enable night light",
        safe_uri="ms-settings:nightlight",
        answer="Opened Night light settings",
        source="SuperUser",
        kind="action",
    )
    res_act = bridge.run("enable night light")
    assert res_act["instant_reply"] is not None
    assert "remembered" in res_act["instant_reply"].lower()
    assert fake_driver.execute.call_args.args[0].app == "ms-settings:nightlight"
    fake_agent.run_goal.assert_not_called()

    # Pre-saved fact skill answers instantly without calling web search or Ollama.
    mem.save(
        goal="how do I turn on dark mode in windows 11",
        answer="Open Settings, go to Personalization, Colors, and pick Dark.",
        source="SuperUser",
        kind="fact",
    )
    with bridge._cond:
        bridge._run_id = 10
        bridge._done = False
        bridge._reply = ""
    with (
        patch("open_skydive.voice_server.search_web_snippets") as mock_ws,
        patch.object(bridge, "_http_client") as mock_http,
    ):
        bridge._run_fast_chat(10, "how do I turn on dark mode in windows 11?", threading.Event(), fake_app.config)
    mock_ws.assert_not_called()
    mock_http.assert_not_called()
    assert "remembered" in bridge.status()["reply"].lower()

    # Volatile query is never saved to permanent memory.
    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            yield json.dumps({"message": {"content": "$100000"}, "done": True})

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _FakeClient:
        def stream(self, _m, _u, json=None):
            return _FakeResp()

        def post(self, _u, json=None, timeout=12.0):
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "message": {
                        "content": json_mod.dumps(
                            {
                                "safe_uri": "ms-settings:bluetooth",
                                "hint": "",
                                "answer": "Opened Bluetooth settings.",
                            }
                        )
                    }
                },
            )

    json_mod = json
    with bridge._cond:
        bridge._run_id = 11
        bridge._done = False
        bridge._reply = ""
    with (
        patch(
            "open_skydive.voice_server.search_web_snippets",
            return_value=[{"title": "BTC", "snippet": "$100k", "url": "", "source": "Web"}],
        ),
        patch.object(bridge, "_http_client", return_value=_FakeClient()),
    ):
        bridge._run_fast_chat(11, "what is the price of bitcoin today?", threading.Event(), fake_app.config)
    assert mem.lookup("what is the price of bitcoin today", kind="fact") is None

    # _try_search_and_learn persists safe_uri skills permanently.
    with bridge._cond:
        bridge._run_id = 12
        bridge._done = False
        bridge._reply = ""
    with (
        patch(
            "open_skydive.voice_server.search_web_snippets",
            return_value=[{"title": "Bluetooth", "snippet": "Open ms-settings:bluetooth", "url": "", "source": "SuperUser"}],
        ),
        patch.object(bridge, "_http_client", return_value=_FakeClient()),
    ):
        bridge._try_search_and_learn(12, "pair bluetooth headphones", "ask_user", fake_app)
    assert mem.lookup("pair bluetooth headphones", kind="action") is not None
    assert "learned & saved" in bridge.status()["reply"].lower()

    # Memory voice control commands.
    st_rep = bridge.run("how much memory")["instant_reply"]
    assert st_rep is not None and "128 kb" in st_rep.lower()
    fg_rep = bridge.run("forget night light")["instant_reply"]
    assert fg_rep is not None and "forgot" in fg_rep.lower()
    cl_rep = bridge.run("clear your memory")["instant_reply"]
    assert cl_rep is not None and "cleared" in cl_rep.lower()
    assert mem.stats()["count"] == 0


def test_prefetch_repeat_new_fast_paths_and_queue_retry() -> None:
    import time
    from unittest.mock import patch

    # 1. Zero-poll prefetch deduplicates with zero double execution.
    drv = MagicMock()
    agent = MagicMock()
    app = SimpleNamespace(
        config=AppConfig(llm_provider="ollama", ollama_model="qwen2.5:1.5b"),
        driver=drv,
        agent=agent,
        shield=None,
    )
    bridge = AgentBridgeRuntime(app_container=app)
    bridge.prefetch_voice_goal("scroll down")
    assert drv.execute.call_count == 1
    res_dup = bridge.run("scroll down")
    assert res_dup["ok"] is True and res_dup["instant_reply"] is not None
    assert drv.execute.call_count == 1  # NOT executed twice!

    # 2. "repeat" / "do that again" re-runs last goal.
    res_rep = bridge.run("repeat")
    assert res_rep["ok"] is True and "scroll" in (res_rep["instant_reply"] or "").lower()
    assert drv.execute.call_count == 2

    # 3. Expanded <2ms fast paths: settings, site searches, type+enter, safe single keys.
    drv.reset_mock()
    assert "bluetooth" in (try_instant_action("open bluetooth settings", drv) or "").lower()
    assert drv.execute.call_args.args[0].app == "ms-settings:bluetooth"

    drv.reset_mock()
    assert "wifi" in (try_instant_action("open wifi", drv) or "").lower()
    assert drv.execute.call_args.args[0].app == "ms-settings:network-wifi"

    drv.reset_mock()
    assert "amazon" in (try_instant_action("search headphones on amazon", drv) or "").lower()
    assert "amazon.com/s?k=headphones" in drv.execute.call_args.args[0].app

    drv.reset_mock()
    assert "github" in (try_instant_action("search github for tauri", drv) or "").lower()
    assert "github.com/search?q=tauri" in drv.execute.call_args.args[0].app

    drv.reset_mock()
    assert "enter" in (try_instant_action("type hello world and press enter", drv) or "").lower()
    acts = [c.args[0] for c in drv.execute.call_args_list]
    assert [(a.type, a.text or a.keys) for a in acts] == [("type", "hello world"), ("hotkey", ["enter"])]

    for phrase, expected_key in [("press space", "space"), ("page down", "pagedown"), ("press f5", "f5")]:
        drv.reset_mock()
        assert try_instant_action(phrase, drv) is not None
        assert drv.execute.call_args.args[0].keys == [expected_key]

    # 4. Multi-step queue auto-retries a failed complex step once and succeeds.
    attempts: list[str] = []

    class _RetryAgent:
        def __init__(self):
            self._on_event = None

        def run_goal_sync(self, g: str) -> None:
            attempts.append(g)
            if len(attempts) == 1:
                self._on_event({"type": "error", "message": "transient miss"})
            else:
                self._on_event({"type": "done", "message": "Finished step"})

    drv_q = MagicMock()
    app_q = SimpleNamespace(
        config=AppConfig(llm_provider="ollama", ollama_model="qwen2.5:1.5b"),
        driver=drv_q,
        agent=_RetryAgent(),
        shield=None,
    )
    br_q = AgentBridgeRuntime(app_container=app_q)
    with patch("open_skydive.voice_server.time.sleep", return_value=None):
        br_q.run("click submit and scroll down")
        for _ in range(50):
            st = br_q.status()
            if st["done"]:
                break
            time.sleep(0.02)
    assert len(attempts) == 2
    assert "Hint:" in attempts[1]
    assert br_q.status()["state"] == "done"


def test_cough_noise_transcript_cleanup_voice_confirm_and_long_chains() -> None:
    from open_skydive.voice_server import (
        _is_noise_transcript,
        _normalize_transcript,
        _split_multi_steps,
        parse_voice_confirm_decision,
    )

    for noise in ("oh", "ugh", "cough", "mhm", "hm", "uh"):
        assert _is_noise_transcript(noise) is True

    assert _normalize_transcript("open open uh you tube") == "open YouTube"
    assert _normalize_transcript("um open whats app") == "open WhatsApp"
    assert _normalize_transcript("open spot ify") == "open Spotify"
    assert _normalize_transcript("hey peep open insta gram") == "hey Pip open Instagram"

    # Voice permission precedence: deny always beats allow.
    assert parse_voice_confirm_decision("yeah, I allow you to do it") is True
    assert parse_voice_confirm_decision("yes") is True
    assert parse_voice_confirm_decision("yeah, don't do that") is False
    assert parse_voice_confirm_decision("no, decline") is False
    assert parse_voice_confirm_decision("what is that?") is None

    # End-to-end voice confirmation without incrementing _auto_seq or dropping "yes"/"no".
    hook_called = threading.Event()
    fake_agent = MagicMock()
    fake_app = SimpleNamespace(
        config=AppConfig(llm_provider="ollama", ollama_model="qwen2.5:1.5b"),
        driver=MagicMock(),
        agent=fake_agent,
        shield=None,
    )
    bridge = AgentBridgeRuntime(app_container=fake_app, on_confirm_hook=hook_called.set)
    stt = MagicMock()
    stt.available.return_value = True
    stt.is_auto_listening.return_value = False
    cbs: dict[str, object] = {}
    stt.start_auto_listen.side_effect = lambda on_speech_start, on_utterance, **_k: cbs.update(
        {"s": on_speech_start, "u": on_utterance}
    )
    rt = VoiceRuntime(stt=stt, initial_seq=10, on_confirm_voice=bridge.handle_voice_confirm)
    assert rt.start_auto()["ok"] is True

    # Confirm prompt fires hook & "yes" approves WITHOUT bumping _auto_seq.
    bridge._on_event({"type": "confirm", "speak": "Close Edge?", "reasons": ["close"], "actions": ["close_window"]})
    assert hook_called.wait(timeout=1.0)
    stt.transcribe_audio.return_value = "yes"
    cbs["u"]([], 16000)  # type: ignore[operator]
    fake_agent.approve_confirmation.assert_called_once()
    assert rt.auto_status()["seq"] == 10
    assert bridge.has_pending_confirm() is False

    # Decline works even when phrase starts with "yeah, don't...".
    bridge._on_event({"type": "confirm", "speak": "Delete?", "reasons": ["delete"], "actions": ["click"]})
    stt.transcribe_audio.return_value = "yeah, don't do that"
    cbs["u"]([], 16000)  # type: ignore[operator]
    fake_agent.cancel_confirmation.assert_called_once()
    assert rt.auto_status()["seq"] == 10
    assert bridge.has_pending_confirm() is False

    # 12-step numbered chain splits cleanly into all 12 steps.
    chain12 = "1. open notepad 2. type alpha 3. press enter 4. type beta 5. press enter 6. type gamma 7. press enter 8. type delta 9. press enter 10. scroll down 11. scroll up 12. save"
    split12 = _split_multi_steps(chain12)
    assert len(split12) == 12
    assert split12[0] == "open notepad"
    assert split12[-1] == "save"
