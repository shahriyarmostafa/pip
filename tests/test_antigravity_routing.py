"""Unit tests for official Antigravity CLI integration, lazy Qwen fallback, and action guardrails."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from open_skydive.antigravity_client import (
    AntigravityClient,
    AntigravityError,
    AntigravityOfflineError,
    AntigravityQuotaError,
    classify_agy_error,
)
from open_skydive.config import AppConfig
from open_skydive.guardrails import check_goal_action_mismatch
from open_skydive.models import Action
from open_skydive.router import OpenRouterClient
from open_skydive.voice_server import AgentBridgeRuntime


class _FakePipe:
    def __init__(self, lines: list[str] | None = None, on_write=None) -> None:
        self._lines = list(lines or [])
        self._on_write = on_write
        self.closed = False
        self.written: list[str] = []

    def write(self, data: str) -> int:
        self.written.append(data)
        if self._on_write is not None:
            self._on_write(data)
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    def __iter__(self):
        return iter(self._lines)


class _FakeProc:
    def __init__(self, stdout_lines: list[str], stderr_lines: list[str] | None = None, on_write=None) -> None:
        self.stdin = _FakePipe(on_write=on_write)
        self.stdout = _FakePipe(stdout_lines)
        self.stderr = _FakePipe(stderr_lines or [])
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15

    def kill(self) -> None:
        self.returncode = -9


def test_classify_agy_error_categories() -> None:
    assert classify_agy_error("HTTP 429 Resource Exhausted: quota exceeded") is AntigravityQuotaError
    assert classify_agy_error("5-hour limit reached; enable overage credits") is AntigravityQuotaError
    assert classify_agy_error("weekly limit reached") is AntigravityQuotaError
    assert classify_agy_error("dial tcp: no such host") is AntigravityOfflineError
    assert classify_agy_error("network unreachable") is AntigravityOfflineError
    assert classify_agy_error("request timed out") is AntigravityOfflineError
    assert classify_agy_error("unexpected internal failure") is AntigravityError


def test_antigravity_client_enforces_no_credits_and_parses_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_argv: list[str] = []
    captured_kwargs: dict = {}
    stream_lines = [
        json.dumps({"event": "init", "conversation_id": "abc"}),
        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "```json\n"}}),
        json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": '{"actions":[],"done":true}\n```'}}),
        json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": '```json\n{"actions":[],"done":true}\n```'}}),
    ]
    fake_proc = _FakeProc(stream_lines)

    def _fake_popen(argv, **kwargs):
        captured_argv.extend(argv)
        captured_kwargs.update(kwargs)
        return fake_proc

    monkeypatch.setattr("open_skydive.antigravity_client.subprocess.Popen", _fake_popen)
    tokens: list[str] = []
    client = AntigravityClient(model="gemini-helium-low", agy_bin="C:/fake/agy.exe", max_turns_per_session=1)
    assert client.available() is True

    reply = client.plan_desktop_json([{"role": "user", "content": "goal: wait"}])
    assert reply == '{"actions":[],"done":true}'

    # Official CLI argv invariants: shell=False, useG1Credits=false, toolPermission=strict.
    assert captured_kwargs.get("shell") is False
    assert "--input-format" in captured_argv and "stream-json" in captured_argv
    assert "--output-format" in captured_argv
    assert "--disable-slash-commands" in captured_argv
    settings_idx = captured_argv.index("--settings")
    settings_obj = json.loads(captured_argv[settings_idx + 1])
    assert settings_obj == {
        "useG1Credits": False,
        "toolPermission": "strict",
        "disableSlashCommands": True,
    }
    # Recycled cleanly after hitting max_turns_per_session=1.
    assert client._proc is None

    # Streaming token callback fires on agent_response deltas.
    fake_proc2 = _FakeProc(
        [
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Hello "}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Pip"}}),
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "Hello Pip"}}),
        ]
    )
    monkeypatch.setattr("open_skydive.antigravity_client.subprocess.Popen", lambda *_a, **_kw: fake_proc2)
    text = client.send_prompt("hi", on_token=tokens.append)
    assert text == "Hello Pip"
    assert tokens == ["Hello ", "Pip"]
    client.close()


def test_antigravity_quota_sets_cooldown_and_skips_respawn(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn_count = 0

    def _fake_popen(*_a, **_kw):
        nonlocal spawn_count
        spawn_count += 1
        return _FakeProc([json.dumps({"event": "result", "result": {"status": "ERROR", "error": "429 quota exceeded"}})])

    monkeypatch.setattr("open_skydive.antigravity_client.subprocess.Popen", _fake_popen)
    client = AntigravityClient(agy_bin="C:/fake/agy.exe", quota_cooldown_s=120.0)
    with pytest.raises(AntigravityQuotaError):
        client.send_prompt("test")
    assert spawn_count == 1
    assert client.cooldown_status()[0] == "quota"
    # Second call short-circuits without spawning agy again.
    with pytest.raises(AntigravityQuotaError):
        client.send_prompt("test2")
    assert spawn_count == 1
    client.clear_cooldown()
    assert client.cooldown_status() == (None, 0.0)


def _mock_ollama_client(calls: list[tuple[str, dict]]):
    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append((str(request.url), body))
        return httpx.Response(200, json={"message": {"content": '{"actions":[{"type":"wait","seconds":0.1}],"done":true}'}})

    return httpx.Client(transport=httpx.MockTransport(_handler))


def test_router_antigravity_auto_fallback_and_never_openrouter(tmp_path: Path) -> None:
    calls: list[tuple[str, dict]] = []
    http = _mock_ollama_client(calls)
    cfg = AppConfig(
        llm_provider="antigravity",
        antigravity_model="gemini-helium-low",
        ollama_model="qwen2.5:1.5b",
        routing_mode="auto",
    )

    # 1. Auto success delegates to Antigravity without touching Ollama or OpenRouter.
    agy_ok = MagicMock()
    agy_ok.available.return_value = True
    agy_ok.model = "gemini-helium-low"
    agy_ok.plan_desktop_json.return_value = '{"actions":[{"type":"scroll","direction":"down"}],"done":true}'
    router = OpenRouterClient(cfg, "sk-should-never-be-used", tmp_path, http_client=http, antigravity_client=agy_ok)
    content, model_id = router.chat([{"role": "user", "content": "scroll down"}])
    assert model_id == "antigravity/gemini-helium-low"
    assert router.last_route_mode == "antigravity"
    assert "scroll" in content
    assert calls == []

    # 2. Quota error falls back to local Qwen with short keep_alive="90s" (never OpenRouter).
    agy_quota = MagicMock()
    agy_quota.available.return_value = True
    agy_quota.model = "gemini-helium-low"
    agy_quota.plan_desktop_json.side_effect = AntigravityQuotaError("429 quota")
    router._antigravity_client = agy_quota
    _, model_id = router.chat([{"role": "user", "content": "scroll down"}])
    assert model_id == "ollama/qwen2.5:1.5b"
    assert router.last_route_mode == "local"
    assert "quota" in router.last_route_reason.lower()
    assert calls[-1][0] == "http://127.0.0.1:11434/api/chat"
    assert calls[-1][1]["keep_alive"] == "90s"

    # 3. Offline error falls back to Qwen and records offline mode.
    agy_off = MagicMock()
    agy_off.available.return_value = True
    agy_off.model = "gemini-helium-low"
    agy_off.plan_desktop_json.side_effect = AntigravityOfflineError("network unreachable")
    router._antigravity_client = agy_off
    _, model_id = router.chat([{"role": "user", "content": "scroll down"}])
    assert model_id == "ollama/qwen2.5:1.5b"
    assert router.last_route_mode == "offline"
    assert calls[-1][1]["keep_alive"] == "90s"

    # 4. Generic Antigravity error falls back to Qwen (never OpenRouter).
    router._connectivity.mark(True)
    agy_err = MagicMock()
    agy_err.available.return_value = True
    agy_err.model = "gemini-helium-low"
    agy_err.plan_desktop_json.side_effect = AntigravityError("boom")
    router._antigravity_client = agy_err
    _, model_id = router.chat([{"role": "user", "content": "scroll down"}])
    assert model_id == "ollama/qwen2.5:1.5b"
    assert router.last_route_mode == "local"

    # 5. Manual local / offline modes skip Antigravity completely.
    agy_ok.reset_mock()
    router._antigravity_client = agy_ok
    cfg.routing_mode = "local"
    router.chat([{"role": "user", "content": "wait"}])
    assert router.last_route_mode == "local"
    assert calls[-1][1]["keep_alive"] == "5m"
    agy_ok.plan_desktop_json.assert_not_called()

    cfg.routing_mode = "offline"
    router.chat([{"role": "user", "content": "wait"}])
    assert router.last_route_mode == "offline"
    assert calls[-1][1]["keep_alive"] == "5m"
    agy_ok.plan_desktop_json.assert_not_called()
    assert all("openrouter.ai" not in url for url, _ in calls)
    http.close()


def test_check_goal_action_mismatch_blocks_accidental_close() -> None:
    assert check_goal_action_mismatch("scroll down", [Action(type="close_window")]) is not None
    assert check_goal_action_mismatch("scroll down", [Action(type="hotkey", keys=["ctrl", "w"])]) is not None
    assert check_goal_action_mismatch("move cursor left", [Action(type="hotkey", keys=["alt", "f4"])]) is not None
    assert check_goal_action_mismatch("mute video", [Action(type="hotkey", keys=["shift", "delete"])]) is not None
    assert check_goal_action_mismatch("close tab", [Action(type="hotkey", keys=["ctrl", "w"])]) is None
    assert check_goal_action_mismatch("close Notepad", [Action(type="close_window", window_title="Notepad")]) is None
    assert check_goal_action_mismatch("scroll down", [Action(type="scroll", direction="down")]) is None


def test_bridge_lazy_prewarm_direct_mode_and_mode_switches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = AppConfig(
        llm_provider="antigravity",
        antigravity_model="gemini-helium-low",
        ollama_model="qwen2.5:1.5b",
        routing_mode="auto",
    )
    agy = MagicMock()
    agy.available.return_value = True
    agy.model = "gemini-helium-low"
    agy.send_prompt.return_value = "Binary search halves the sorted list each step."
    fake_app = SimpleNamespace(
        config=cfg,
        state_dir=tmp_path,
        shield=None,
        driver=MagicMock(),
        agent=MagicMock(),
        router=SimpleNamespace(last_route_mode="antigravity", last_route_reason=""),
        antigravity=agy,
    )
    bridge = AgentBridgeRuntime(app_container=fake_app)
    ollama_posts: list[dict] = []

    class _FakeHTTP:
        def post(self, url, json=None, timeout=None):
            ollama_posts.append({"url": url, "json": json})
            return SimpleNamespace(status_code=200)

        def stream(self, method, url, json=None):
            ollama_posts.append({"url": url, "json": json})

            class _Resp:
                def __enter__(self):
                    return self

                def __exit__(self, *_a):
                    return False

                def raise_for_status(self):
                    return None

                def iter_lines(self):
                    yield '{"message":{"content":"Four."},"done":true}'

            return _Resp()

    bridge._http = _FakeHTTP()

    # Lazy Qwen: prewarm does NOT load Ollama in antigravity auto mode.
    bridge.prewarm()
    assert ollama_posts == []

    # Direct fast-path sets route_mode="direct" without invoking Antigravity or Qwen.
    res = bridge.run("scroll down")
    assert res["ok"] is True
    assert res["route_mode"] == "direct"
    agy.send_prompt.assert_not_called()
    assert ollama_posts == []

    # Voice switches between offline, local, and auto.
    r_off = bridge.run("offline mode")
    assert r_off["route_mode"] == "offline"
    assert cfg.routing_mode == "offline"
    r_loc = bridge.run("local qwen mode")
    assert r_loc["route_mode"] == "local"
    assert cfg.routing_mode == "local"
    r_auto = bridge.run("antigravity mode")
    assert r_auto["route_mode"] == "antigravity"
    assert cfg.routing_mode == "auto"
    agy.clear_cooldown.assert_called_once()

    # _run_fast_chat streams via Antigravity in auto mode (mock web search for deterministic unit test).
    monkeypatch.setattr("open_skydive.voice_server.search_web_snippets", lambda *_a, **_kw: [])
    import threading
    cancel = threading.Event()
    bridge._run_id = 10
    bridge._run_fast_chat(10, "Explain binary search briefly.", cancel, cfg)
    st = bridge.status()
    assert st["route_mode"] == "antigravity"
    assert "Binary search" in st["reply"]

    # _run_fast_chat falls back cleanly to Local Qwen on quota error.
    agy.send_prompt.side_effect = AntigravityQuotaError("429 quota exceeded")
    bridge._run_id = 11
    bridge._reply = ""
    bridge._run_fast_chat(11, "Compute 2 plus 2 briefly.", cancel, cfg)
    st2 = bridge.status()
    assert st2["route_mode"] == "local"
    assert "quota" in st2["route_note"].lower()
    assert st2["reply"] == "Four."
    assert any(p["json"].get("keep_alive") == "90s" for p in ollama_posts if p["json"].get("messages"))


def test_antigravity_vision_settings_and_prewarm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shot = tmp_path / "live_screen.jpg"
    captured_argv: list[str] = []
    fake_proc = _FakeProc([json.dumps({"event": "init", "conversation_id": "warm-1"})])

    def _fake_popen(argv, **_kw):
        captured_argv.extend(argv)
        return fake_proc

    monkeypatch.setattr("open_skydive.antigravity_client.subprocess.Popen", _fake_popen)
    client = AntigravityClient(model="gemini-helium-low", agy_bin="C:/fake/agy.exe", vision_image_path=shot)
    ok = client.prewarm(timeout=3.0)
    assert ok is True
    assert fake_proc.stdin.written == []  # 0 prompts / 0 tokens burned!

    settings_obj = json.loads(captured_argv[captured_argv.index("--settings") + 1])
    assert settings_obj["useG1Credits"] is False
    assert settings_obj["disableSlashCommands"] is True
    assert settings_obj["permissions"]["allow"] == [f"read_file({shot.as_posix()})"]
    assert "run_command" in settings_obj["permissions"]["deny"]
    assert "write_file" in settings_obj["permissions"]["deny"]

    client._write_vision_image(b"\xff\xd8fakejpeg")
    assert shot.is_file()
    client.close()
    assert not shot.exists()


def test_router_strips_images_on_qwen_fallback(tmp_path: Path) -> None:
    calls: list[tuple[str, dict]] = []
    http = _mock_ollama_client(calls)
    cfg = AppConfig(
        llm_provider="antigravity",
        antigravity_model="gemini-helium-low",
        ollama_model="qwen2.5:1.5b",
        routing_mode="auto",
    )
    agy_off = MagicMock()
    agy_off.available.return_value = True
    agy_off.model = "gemini-helium-low"
    agy_off.plan_desktop_json.side_effect = AntigravityOfflineError("offline")
    router = OpenRouterClient(cfg, "", tmp_path, http_client=http, antigravity_client=agy_off)
    vision_msgs = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Click Play"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,aGVsbG8="}},
            ],
        }
    ]
    _, model_id = router.chat(vision_msgs, vision=True)
    assert model_id == "ollama/qwen2.5:1.5b"
    assert calls
    sent_msgs = calls[-1][1]["messages"]
    assert all("images" not in m for m in sent_msgs)
    assert "Click Play" in sent_msgs[0]["content"]
    http.close()


def test_agent_dynamic_batch_cap_helium_vs_qwen() -> None:
    from open_skydive.agent import AgentController
    from open_skydive.models import Rect, UIElement, WindowInfo

    five_actions = json.dumps(
        {
            "actions": [
                {"type": "wait", "seconds": 0.01},
                {"type": "wait", "seconds": 0.01},
                {"type": "wait", "seconds": 0.01},
                {"type": "wait", "seconds": 0.01},
                {"type": "wait", "seconds": 0.01},
            ],
            "done": True,
        }
    )

    def _run_with_model(model_id: str) -> int:
        executed: list[str] = []
        win = WindowInfo(hwnd=1, title="Notepad", process_name="notepad.exe", rect=Rect(0, 0, 800, 600), is_elevated=False)
        obs = SimpleNamespace(window=win, elements=[UIElement(id=1, name="Text", role="edit", rect=Rect(10, 10, 200, 40))], region_hash="0000000000000000", image_jpeg=None)
        driver = SimpleNamespace(
            arm_kill_switch=lambda *_a, **_kw: None,
            disarm_kill_switch=lambda: None,
            is_corner_failsafe=lambda: False,
            active_window_info=lambda: win,
            is_elevated=lambda _h: False,
            observe=lambda **_kw: obs,
            region_hash=lambda _r: "0000000000000000",
            execute=lambda a, _els: executed.append(a.type),
            focus_hwnd=lambda _h: None,
        )
        router = SimpleNamespace(chat=lambda *_a, **_kw: (five_actions, model_id), budget=None)
        shield = SimpleNamespace(is_window_blocked=lambda _w: None, filter_elements=lambda els: els, redact_text=lambda s: s)
        audit = SimpleNamespace(record=lambda _e: None)
        cfg = AppConfig(max_calls_per_task=1, max_actions_per_batch=2, vision_enabled=False, confirm_gate_enabled=False)
        ctrl = AgentController(cfg, driver, router, shield, audit)
        ctrl.run_goal_sync("wait five times")
        return len(executed)

    assert _run_with_model("antigravity/gemini-helium-low") == 5
    assert _run_with_model("ollama/qwen2.5:1.5b") == 2


def test_screen_vision_qa_respects_privacy_shield(tmp_path: Path) -> None:
    import threading
    from open_skydive.models import Rect, WindowInfo

    cfg = AppConfig(llm_provider="antigravity", antigravity_model="gemini-helium-low", routing_mode="auto")
    agy = MagicMock()
    agy.available.return_value = True
    agy.model = "gemini-helium-low"
    blocked_win = WindowInfo(hwnd=9, title="Bitwarden", process_name="bitwarden.exe", rect=Rect(0, 0, 500, 500), is_elevated=False)
    fake_obs = SimpleNamespace(window=blocked_win, elements=[], image_jpeg=b"\xff\xd8secret")
    driver = SimpleNamespace(observe=lambda **_kw: fake_obs)
    shield = SimpleNamespace(is_window_blocked=lambda w: "password manager" if "bitwarden" in w.title.lower() else None)
    fake_app = SimpleNamespace(
        config=cfg,
        state_dir=tmp_path,
        shield=shield,
        driver=driver,
        agent=MagicMock(),
        router=SimpleNamespace(last_route_mode="antigravity", last_route_reason=""),
        antigravity=agy,
    )
    bridge = AgentBridgeRuntime(app_container=fake_app)
    bridge._run_id = 20
    bridge._run_fast_chat(20, "What is on my screen right now?", threading.Event(), cfg)
    st = bridge.status()
    assert st["state"] == "blocked"
    assert "PrivacyShield" in st["reply"]
    agy.clear_vision_image.assert_called_once()
    agy.answer_with_image.assert_not_called()
    agy.send_prompt.assert_not_called()


def test_model_status_direct_fast_path(tmp_path: Path) -> None:
    cfg = AppConfig(llm_provider="antigravity", antigravity_model="gemini-helium-low", routing_mode="auto")
    agy = MagicMock()
    agy.available.return_value = True
    agy.model = "gemini-helium-low"
    fake_app = SimpleNamespace(
        config=cfg,
        state_dir=tmp_path,
        shield=None,
        driver=MagicMock(),
        agent=MagicMock(),
        router=SimpleNamespace(last_route_mode="antigravity", last_route_reason=""),
        antigravity=agy,
    )
    bridge = AgentBridgeRuntime(app_container=fake_app)
    res = bridge.run("what model are you using")
    assert res["ok"] is True
    assert res["route_mode"] == "direct"
    assert "gemini-helium-low" in res["instant_reply"]
    agy.send_prompt.assert_not_called()


def test_four_mode_routing_auto_online_offline_smart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from open_skydive.antigravity_client import ConnectivityCache
    from open_skydive.router import NoFreeModelError, is_complex_prompt

    assert is_complex_prompt("hi") is False
    assert is_complex_prompt("what is 2 plus 2") is False
    assert is_complex_prompt("Compare BFS and DFS in detail") is True
    assert is_complex_prompt("Describe what icon is on my screen") is True

    calls: list[tuple[str, dict]] = []
    http = _mock_ollama_client(calls)
    cfg = AppConfig(
        llm_provider="antigravity",
        antigravity_model="gemini-helium-low",
        ollama_model="qwen2.5:1.5b",
        routing_mode="auto",
    )
    online_flag = [True]
    conn = ConnectivityCache(ttl_s=60.0, probe_fn=lambda: online_flag[0])
    agy = MagicMock()
    agy.available.return_value = True
    agy.model = "gemini-helium-low"
    agy.plan_desktop_json.return_value = '{"actions":[{"type":"wait","seconds":0.1}],"done":true}'
    router = OpenRouterClient(cfg, "sk-never", tmp_path, http_client=http, antigravity_client=agy, connectivity=conn)

    # Auto online -> Antigravity; Auto offline -> skips Antigravity immediately and uses Qwen.
    _, mid = router.chat([{"role": "user", "content": "Goal: click OK"}])
    assert mid == "antigravity/gemini-helium-low"
    agy.plan_desktop_json.reset_mock()
    online_flag[0] = False
    conn.is_online(force=True)
    _, mid = router.chat([{"role": "user", "content": "Goal: click OK"}])
    assert mid == "ollama/qwen2.5:1.5b"
    assert router.last_route_mode == "offline"
    agy.plan_desktop_json.assert_not_called()

    # Online mode -> refuses silent fallback when offline OR quota exhausted.
    cfg.routing_mode = "online"
    with pytest.raises(NoFreeModelError, match="offline"):
        router.chat([{"role": "user", "content": "Goal: click OK"}])
    online_flag[0] = True
    conn.is_online(force=True)
    agy.plan_desktop_json.side_effect = AntigravityQuotaError("429 quota")
    calls_before = len(calls)
    with pytest.raises(NoFreeModelError, match="quota"):
        router.chat([{"role": "user", "content": "Goal: click OK"}])
    assert len(calls) == calls_before  # Never silently fell back to Qwen!

    # Smart mode -> simple goes to Local Qwen, complex/vision goes to Helium, offline goes to Qwen.
    agy.plan_desktop_json.side_effect = None
    agy.plan_desktop_json.return_value = '{"actions":[{"type":"wait","seconds":0.1}],"done":true}'
    cfg.routing_mode = "smart"
    agy.plan_desktop_json.reset_mock()
    _, mid_simple = router.chat([{"role": "user", "content": "Goal: click Next"}])
    assert mid_simple == "ollama/qwen2.5:1.5b"
    assert router.last_route_mode == "local"
    agy.plan_desktop_json.assert_not_called()
    _, mid_complex = router.chat([{"role": "user", "content": "Goal: explain and compare these two tabs step by step"}])
    assert mid_complex == "antigravity/gemini-helium-low"
    assert router.last_route_mode == "antigravity"
    online_flag[0] = False
    conn.is_online(force=True)
    _, mid_smart_off = router.chat([{"role": "user", "content": "Goal: explain and compare these two tabs step by step"}])
    assert mid_smart_off == "ollama/qwen2.5:1.5b"
    assert router.last_route_mode == "offline"
    http.close()

    # Sidecar voice switches & online-mode fast-chat refusal.
    monkeypatch.setattr("open_skydive.voice_server.search_web_snippets", lambda *_a, **_kw: [])
    online_flag[0] = True
    conn.is_online(force=True)
    agy.send_prompt.return_value = "Helium answer"
    fake_app = SimpleNamespace(
        config=cfg,
        config_path=tmp_path / "missing.json",
        state_dir=tmp_path,
        shield=None,
        driver=MagicMock(),
        agent=MagicMock(),
        router=router,
        antigravity=agy,
        connectivity=conn,
    )
    bridge = AgentBridgeRuntime(app_container=fake_app)
    assert bridge.run("smart mode")["routing_pref"] == "smart"
    assert bridge.run("online mode")["routing_pref"] == "online"
    assert bridge.run("offline mode")["routing_pref"] == "offline"
    assert bridge.run("auto mode")["routing_pref"] == "auto"

    # Online mode when offline refuses silently calling Qwen.
    bridge.set_routing_mode("online")
    online_flag[0] = False
    conn.is_online(force=True)
    import threading
    bridge._run_id = 40
    bridge._run_fast_chat(40, "Hello", threading.Event(), cfg)
    assert bridge.status()["state"] == "error"
    assert "offline" in bridge.status()["error"].lower()


def test_connectivity_cache_nonblocking_and_agy_no_server() -> None:
    import time
    from open_skydive.antigravity_client import ConnectivityCache

    called = threading.Event() if "threading" in globals() else __import__("threading").Event()

    def _slow_probe() -> bool:
        time.sleep(0.05)
        called.set()
        return False

    conn = ConnectivityCache(ttl_s=60.0, probe_fn=_slow_probe)
    t0 = time.perf_counter()
    first = conn.cached_online()
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert first is True
    assert elapsed_ms < 25.0  # Non-blocking!
    assert called.wait(timeout=1.0)
    assert conn.cached_online() is False

    client = AntigravityClient(model="gemini-helium-low", agy_bin="C:/fake/agy.exe")
    argv = client._build_argv()
    assert "--no-server" in argv
    assert client._max_turns == 24
    assert client.session_turns == 0


def test_skill_memory_fact_no_false_collision(tmp_path: Path) -> None:
    from open_skydive.skill_memory import SkillMemory

    mem = SkillMemory(tmp_path / "skills.json")
    mem.save(goal="In 8 words, what is RAM?", answer="Temporary working memory.", source="Test", kind="fact")
    assert mem.lookup("In 8 words, what is CPU?", kind="fact") is None
    hit = mem.lookup("what is RAM", kind="fact")
    assert hit is not None and "Temporary" in hit.answer


def test_web_search_regex_skips_general_knowledge() -> None:
    from open_skydive.voice_server import _NEEDS_WEB_SEARCH_RE

    assert _NEEDS_WEB_SEARCH_RE.search("What is 3 plus 5?") is None
    assert _NEEDS_WEB_SEARCH_RE.search("In 8 words, what is RAM?") is None
    assert _NEEDS_WEB_SEARCH_RE.search("what is the price of bitcoin today?") is not None
    assert _NEEDS_WEB_SEARCH_RE.search("how do I turn on dark mode in windows 11?") is not None


def test_agent_caps_consecutive_vision_calls() -> None:
    from open_skydive.agent import AgentController
    from open_skydive.models import Rect, UIElement, WindowInfo

    vision_flags: list[bool] = []
    call_idx = [0]
    hashes = ["0000000000000001", "0000000000000002", "0000000000000003", "0000000000000004"]
    win = WindowInfo(hwnd=1, title="Edge", process_name="msedge.exe", rect=Rect(0, 0, 1000, 700), is_elevated=False)
    obs = SimpleNamespace(
        window=win,
        elements=[UIElement(id=1, name="Btn", role="button", rect=Rect(10, 10, 80, 40))],
        region_hash=hashes[0],
        image_jpeg=b"\xff\xd8jpg",
    )

    def _chat(_msgs, vision=False, **_kw):
        vision_flags.append(bool(vision))
        call_idx[0] += 1
        if call_idx[0] >= 4:
            return (json.dumps({"actions": [{"type": "done", "message": "ok"}], "done": True}), "antigravity/gemini-helium-low")
        return (json.dumps({"actions": [{"type": "scroll", "direction": "down"}], "done": False}), "antigravity/gemini-helium-low")

    hash_seq = [0]
    def _next_hash(_r):
        hash_seq[0] += 1
        return f"{hash_seq[0]:016x}"

    driver = SimpleNamespace(
        arm_kill_switch=lambda *_a, **_kw: None,
        disarm_kill_switch=lambda: None,
        is_corner_failsafe=lambda: False,
        active_window_info=lambda: win,
        is_elevated=lambda _h: False,
        observe=lambda **_kw: obs,
        region_hash=_next_hash,
        execute=lambda _a, _els: None,
        focus_hwnd=lambda _h: None,
    )
    router = SimpleNamespace(chat=_chat, budget=None)
    shield = SimpleNamespace(is_window_blocked=lambda _w: None, filter_elements=lambda els: els, redact_text=lambda s: s)
    audit = SimpleNamespace(record=lambda _e: None)
    cfg = AppConfig(max_calls_per_task=4, vision_enabled=True, vision_min_uia_nodes=3, confirm_gate_enabled=False)
    ctrl = AgentController(cfg, driver, router, shield, audit)
    ctrl.run_goal_sync("scroll feed")
    assert vision_flags == [True, False, True, False]
    assert sum(vision_flags) <= 2


def test_direct_youtube_play_and_tab_mute_fast_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    from open_skydive.voice_server import try_instant_action

    actions: list[Action] = []
    driver = SimpleNamespace(
        execute=lambda action, _els: actions.append(action),
        focus_last_desktop_window=lambda: False,
    )
    monkeypatch.setattr(
        "open_skydive.voice_server._resolve_youtube_watch_url",
        lambda q: f"https://www.youtube.com/watch?v=TEST1234567",
    )
    rep = try_instant_action("open youtube and play lofi hip hop", driver)
    assert rep is not None and "playing" in rep.lower()
    assert actions[-1].type == "open_app"
    assert actions[-1].app == "https://www.youtube.com/watch?v=TEST1234567"

    actions.clear()
    assert "tab mute" in (try_instant_action("mute tab", driver) or "").lower()
    assert actions[-1].keys == ["ctrl", "m"]
    actions.clear()
    assert "tab mute" in (try_instant_action("unmute tab", driver) or "").lower()
    assert actions[-1].keys == ["ctrl", "m"]




