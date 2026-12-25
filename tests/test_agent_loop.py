import threading
from types import SimpleNamespace

import pytest

from open_skydive.agent import AgentController
from open_skydive.config import load_config
from open_skydive.models import HudState, Observation, Rect, UIElement, WindowInfo
from open_skydive.privacy import AuditLogger, PrivacyShield
from open_skydive.router import BudgetExceededError, NoFreeModelError
from open_skydive.voice.stt import OptionalVoiceSTT
from open_skydive.voice.tts import OfflineTTS


class FakeDriver:
    def __init__(self, hashes=None, window=None, elevated=False, corner_failsafe=False):
        self.executed = []
        self.armed = False
        self.arm_calls = 0
        self.disarm_calls = 0
        self.observe_calls = 0
        self.kill_cb = None
        self.hashes = list(hashes or ["h1", "h1", "h1"])
        self.corner_failsafe = corner_failsafe
        self._window = window or WindowInfo(
            1, "draft.txt - Notepad", "notepad.exe", Rect(0, 0, 800, 600), is_elevated=elevated
        )

    def active_window_info(self):
        return self._window

    def is_elevated(self, hwnd):
        return self._window.is_elevated

    def observe(self, **kw):
        self.observe_calls += 1
        els = [UIElement(i, "Button", f"B{i}", Rect(0, i * 10, 40, i * 10 + 10)) for i in range(1, 10)]
        return Observation(self._window, els, region_hash=self.hashes[0])

    def region_hash(self, rect=None):
        return self.hashes.pop(0) if len(self.hashes) > 1 else self.hashes[0]

    def execute(self, action, elements):
        self.executed.append(action.type)

    def arm_kill_switch(self, cb, hotkey="F12"):
        self.armed = True
        self.arm_calls += 1
        self.kill_cb = cb

    def disarm_kill_switch(self):
        self.armed = False
        self.disarm_calls += 1

    def is_corner_failsafe(self):
        return self.corner_failsafe


class FakeBudget:
    count = 1
    daily_limit = 50


class FakeRouter:
    def __init__(self, replies):
        self.replies = list(replies)
        self.budget = FakeBudget()
        self.calls = []

    def chat(self, messages, vision=False, override_budget=False):
        self.calls.append({"messages": messages, "vision": vision, "override_budget": override_budget})
        item = self.replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item, "fake/model:free"


def _make_agent(tmp_path, drv, router, events, cfg=None, tts=None):
    cfg = cfg or load_config(tmp_path)
    shield = PrivacyShield(cfg)
    audit = AuditLogger(tmp_path / "a.jsonl", shield)
    return AgentController(cfg, drv, router, shield, audit, tts=tts, on_event=events.append)


def test_agent_aborts_remaining_batch_on_ui_hash_divergence(tmp_path):
    cfg = load_config(tmp_path)
    events = []
    # Action 1 changes hash unexpectedly from "h1" -> "DIFFERENT"
    drv = FakeDriver(hashes=["h1", "DIFFERENT", "DIFFERENT"])
    router = FakeRouter([
        '{"thought":"batch","actions":[{"type":"click","target_id":1},{"type":"type","text":"oops"}],"done":false}',
        '{"thought":"done","actions":[{"type":"done","message":"Recovered"}],"done":true}',
    ])
    shield = PrivacyShield(cfg)
    agent = AgentController(cfg, drv, router, shield, AuditLogger(tmp_path / "a.jsonl", shield), on_event=events.append)
    agent.run_goal_sync("test")
    assert drv.executed == ["click"]
    assert drv.armed is False
    assert any(e["type"] == "done" for e in events)


def test_agent_aborts_remaining_batch_on_hwnd_divergence(tmp_path):
    events = []
    win1 = WindowInfo(1, "draft.txt - Notepad", "notepad.exe", Rect(0, 0, 800, 600))
    win2 = WindowInfo(99, "Other Window", "other.exe", Rect(0, 0, 800, 600))

    class SwitchingDriver(FakeDriver):
        def execute(self, action, elements):
            super().execute(action, elements)
            self._window = win2

    drv = SwitchingDriver(hashes=["h1", "h1", "h1"], window=win1)
    router = FakeRouter([
        '{"thought":"batch","actions":[{"type":"click","target_id":1},{"type":"type","text":"wrong"}],"done":false}',
        '{"thought":"done","actions":[{"type":"done","message":"Recovered"}],"done":true}',
    ])
    agent = _make_agent(tmp_path, drv, router, events)
    agent.run_goal_sync("test hwnd")
    assert drv.executed == ["click"]
    assert drv.armed is False
    assert any(e["type"] == "done" for e in events)


def test_agent_blocks_sensitive_window_with_zero_api_calls(tmp_path):
    cfg = load_config(tmp_path)
    events = []
    win = WindowInfo(2, "Bitwarden", "bitwarden.exe", Rect(0, 0, 500, 500))
    drv = FakeDriver(window=win)
    router = FakeRouter([])
    shield = PrivacyShield(cfg)
    agent = AgentController(cfg, drv, router, shield, AuditLogger(tmp_path / "a.jsonl", shield), on_event=events.append)
    agent.run_goal_sync("read vault")
    assert any(e["type"] == "blocked" for e in events)
    assert drv.observe_calls == 0
    assert drv.executed == []
    assert router.calls == []
    assert drv.armed is False


def test_agent_pauses_for_confirm_and_cancels_cleanly(tmp_path):
    cfg = load_config(tmp_path)
    events = []
    drv = FakeDriver()
    router = FakeRouter(['{"thought":"run","actions":[{"type":"open_app","app":"powershell.exe"}],"done":true}'])
    shield = PrivacyShield(cfg)
    agent = AgentController(cfg, drv, router, shield, AuditLogger(tmp_path / "a.jsonl", shield), on_event=events.append)
    t = threading.Thread(target=agent.run_goal_sync, args=("open ps",))
    t.start()
    for _ in range(100):
        if any(e["type"] == "confirm" for e in events):
            break
        threading.Event().wait(0.01)
    agent.cancel_confirmation()
    t.join(timeout=2)
    assert drv.executed == []
    assert drv.armed is False
    assert any(e["type"] == "confirm" for e in events)


def test_agent_pauses_for_confirm_and_executes_when_approved(tmp_path):
    events = []
    drv = FakeDriver()
    router = FakeRouter(['{"thought":"run","actions":[{"type":"open_app","app":"powershell.exe"}],"done":true}'])
    agent = _make_agent(tmp_path, drv, router, events)
    t = threading.Thread(target=agent.run_goal_sync, args=("open ps",))
    t.start()
    for _ in range(100):
        if any(e["type"] == "confirm" for e in events):
            break
        threading.Event().wait(0.01)
    agent.approve_confirmation()
    t.join(timeout=2)
    assert drv.executed == ["open_app"]
    assert drv.armed is False
    assert any(e["type"] == "done" for e in events)


def test_agent_pauses_for_elevated_window_and_resumes(tmp_path):
    events = []
    drv = FakeDriver(elevated=True)
    router = FakeRouter(['{"thought":"done","actions":[{"type":"done","message":"ok"}],"done":true}'])
    agent = _make_agent(tmp_path, drv, router, events)
    t = threading.Thread(target=agent.run_goal_sync, args=("elevated task",))
    t.start()
    for _ in range(100):
        if any(e["type"] == "elevated" for e in events):
            break
        threading.Event().wait(0.01)
    assert drv.observe_calls == 0
    agent.resume_elevated()
    t.join(timeout=2)
    assert drv.observe_calls == 1
    assert drv.armed is False
    assert any(e["type"] == "done" for e in events)


def test_agent_handles_budget_exceeded_error(tmp_path):
    events = []
    drv = FakeDriver()
    router = FakeRouter([BudgetExceededError("Daily limit reached")])
    agent = _make_agent(tmp_path, drv, router, events)
    agent.run_goal_sync("check budget")
    assert any(e["type"] == "budget" for e in events)
    assert drv.armed is False
    assert any(e.get("state") == HudState.BLOCKED.value for e in events if e["type"] == "state")


def test_agent_handles_no_free_model_error(tmp_path):
    events = []
    drv = FakeDriver()
    router = FakeRouter([NoFreeModelError("No free models")])
    agent = _make_agent(tmp_path, drv, router, events)
    agent.run_goal_sync("check models")
    assert any(e["type"] == "error" for e in events)
    assert drv.armed is False


def test_agent_recovers_from_bad_json_and_respects_max_calls_per_task(tmp_path):
    cfg = load_config(tmp_path)
    cfg.max_calls_per_task = 2
    events = []
    drv = FakeDriver()
    router = FakeRouter(["not json at all", "still not json"])
    agent = _make_agent(tmp_path, drv, router, events, cfg=cfg)
    agent.run_goal_sync("bad json loop")
    assert len(router.calls) == 2
    assert drv.armed is False
    assert any(e["type"] == "error" and "max calls" in e["message"].lower() for e in events)


def test_agent_corner_failsafe_aborts_and_disarms(tmp_path):
    events = []
    drv = FakeDriver(corner_failsafe=True)
    router = FakeRouter([])
    agent = _make_agent(tmp_path, drv, router, events)
    agent.run_goal_sync("failsafe test")
    assert router.calls == []
    assert drv.armed is False
    assert any(e["type"] == "done" and "failsafe" in e["message"].lower() for e in events)


def test_agent_keeps_rolling_5_turn_history_and_clears(tmp_path):
    cfg = load_config(tmp_path)
    cfg.session_turn_limit = 5
    events = []
    drv = FakeDriver()
    replies = [
        f'{{"thought":"t{i}","actions":[{{"type":"done","message":"m{i}"}}],"done":true}}'
        for i in range(7)
    ]
    router = FakeRouter(replies)
    agent = _make_agent(tmp_path, drv, router, events, cfg=cfg)
    for i in range(6):
        agent.run_goal_sync(f"goal-{i}")
    # 7th goal should only see the last 5 turns (10 messages + system + current user = 12)
    agent.run_goal_sync("goal-6")
    last_msgs = router.calls[-1]["messages"]
    assert len(last_msgs) == 12
    assert "goal-0" not in str(last_msgs)
    assert "goal-1" in str(last_msgs)
    agent.clear_session()
    assert len(agent._history) == 0


def test_offline_tts_queue_and_mute_toggle(monkeypatch):
    spoken = []
    stopped = threading.Event()

    class FakeEngine:
        def say(self, text):
            spoken.append(text)

        def runAndWait(self):
            pass

        def stop(self):
            stopped.set()

    import open_skydive.voice.tts as tts_mod

    monkeypatch.setattr(tts_mod, "pyttsx3", SimpleNamespace(init=lambda driver=None: FakeEngine()))
    tts = OfflineTTS(enabled=True)
    tts.speak("Hello offline")
    for _ in range(100):
        if spoken:
            break
        threading.Event().wait(0.01)
    assert spoken == ["Hello offline"]
    tts.set_enabled(False)
    tts.speak("Should not speak")
    threading.Event().wait(0.05)
    assert spoken == ["Hello offline"]
    tts.stop()


def test_optional_stt_reports_missing_gracefully(monkeypatch):
    stt = OptionalVoiceSTT()
    monkeypatch.setattr(stt, "_can_import", lambda: False)
    assert stt.available() is False
    with pytest.raises(RuntimeError, match="voice"):
        stt.start_recording()


def test_optional_stt_resamples_44100_to_16000_and_tracks_level():
    import numpy as np
    from open_skydive.voice.stt import resample_audio

    stt = OptionalVoiceSTT()
    assert stt.current_level() == 0.0

    # 1 second at 44100 Hz -> 16000 samples float32
    t = np.linspace(0.0, 1.0, 44100, endpoint=False, dtype=np.float32)
    wave_44k = np.sin(2.0 * np.pi * 440.0 * t).astype(np.float32)
    resampled = resample_audio(wave_44k, 44100, 16000)
    assert resampled.dtype == np.float32
    assert resampled.shape == (16000,)

    # Passthrough when sample rates match
    same = resample_audio(resampled, 16000, 16000)
    assert same.dtype == np.float32
    assert same.shape == (16000,)
    assert np.allclose(same, resampled)


def test_agent_redacts_secrets_in_emitted_confirm_reasons(tmp_path):
    events = []
    secret = "sk-or-v1-secret-token-1234567890"
    drv = FakeDriver()
    router = FakeRouter([
        f'{{"thought":"run {secret}","speak":"using {secret}","actions":[{{"type":"open_app","app":"powershell.exe -c {secret}"}}],"done":true}}'
    ])
    agent = _make_agent(tmp_path, drv, router, events)
    t = threading.Thread(target=agent.run_goal_sync, args=("run cmd",))
    t.start()
    for _ in range(100):
        if any(e["type"] == "confirm" for e in events):
            break
        threading.Event().wait(0.01)
    agent.cancel_confirmation()
    t.join(timeout=2)
    confirm_events = [e for e in events if e["type"] == "confirm"]
    assert len(confirm_events) == 1
    assert secret not in str(confirm_events[0])
    assert "[REDACTED]" in str(confirm_events[0]["reasons"])


def test_agent_blocks_when_focus_moves_to_blocked_window_during_confirm(tmp_path):
    events = []
    normal = WindowInfo(1, "draft.txt - Notepad", "notepad.exe", Rect(0, 0, 800, 600))
    blocked = WindowInfo(2, "Bitwarden", "bitwarden.exe", Rect(0, 0, 500, 500))
    drv = FakeDriver(window=normal)
    router = FakeRouter([
        '{"thought":"run","actions":[{"type":"open_app","app":"powershell.exe"}],"done":true}'
    ])
    agent = _make_agent(tmp_path, drv, router, events)
    t = threading.Thread(target=agent.run_goal_sync, args=("open ps",))
    t.start()
    for _ in range(100):
        if any(e["type"] == "confirm" for e in events):
            break
        threading.Event().wait(0.01)
    drv._window = blocked
    agent.approve_confirmation()
    t.join(timeout=2)
    assert drv.executed == []
    assert any(e["type"] == "blocked" for e in events)
    assert any(e.get("state") == HudState.BLOCKED.value for e in events if e["type"] == "state")


def test_agent_clears_running_even_if_disarm_raises(tmp_path):
    class RaisingDisarmDriver(FakeDriver):
        def disarm_kill_switch(self):
            super().disarm_kill_switch()
            raise RuntimeError("disarm boom")

    events = []
    drv = RaisingDisarmDriver()
    router = FakeRouter([
        '{"thought":"done","actions":[{"type":"done","message":"ok"}],"done":true}'
    ])
    agent = _make_agent(tmp_path, drv, router, events)
    agent.run_goal_sync("test disarm")
    assert agent._running.is_set() is False
    assert drv.disarm_calls == 1


def test_agent_handles_uncaught_driver_execute_exception(tmp_path):
    class RaisingExecDriver(FakeDriver):
        def execute(self, action, elements):
            raise FileNotFoundError("no app")

    events = []
    drv = RaisingExecDriver()
    router = FakeRouter([
        '{"thought":"open","actions":[{"type":"open_app","app":"missing.exe"}],"done":true}'
    ])
    agent = _make_agent(tmp_path, drv, router, events)
    agent.run_goal_sync("open missing")
    assert agent._running.is_set() is False
    assert drv.armed is False
    assert any(e.get("state") == HudState.ERROR.value for e in events if e["type"] == "state")
    assert any(e["type"] == "error" and "no app" in e["message"] for e in events)
    recent = agent.audit.recent(10)
    assert any(r.get("event") == "driver_error" and "no app" in r.get("error", "") for r in recent)


def test_agent_restores_focus_only_when_foreground_is_hud_on_allow(tmp_path):
    class FocusTrackingDriver(FakeDriver):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.focused_hwnds = []

        def focus_hwnd(self, hwnd: int) -> bool:
            self.focused_hwnds.append(hwnd)
            self._window = WindowInfo(hwnd, "draft.txt - Notepad", "notepad.exe", Rect(0, 0, 800, 600))
            return True

    # Case 1: User clicked Allow on Open Skydive HUD -> focus_hwnd called
    events1 = []
    target_win = WindowInfo(42, "draft.txt - Notepad", "notepad.exe", Rect(0, 0, 800, 600))
    hud_win = WindowInfo(99, "Open Skydive", "python.exe", Rect(0, 0, 400, 200))
    drv1 = FocusTrackingDriver(window=target_win)
    router1 = FakeRouter(['{"thought":"run","actions":[{"type":"open_app","app":"powershell.exe"}],"done":true}'])
    agent1 = _make_agent(tmp_path / "case1", drv1, router1, events1)
    t1 = threading.Thread(target=agent1.run_goal_sync, args=("open ps",))
    t1.start()
    for _ in range(100):
        if any(e["type"] == "confirm" for e in events1):
            break
        threading.Event().wait(0.01)
    drv1._window = hud_win
    agent1.approve_confirmation()
    t1.join(timeout=2)
    assert drv1.focused_hwnds == [42]
    assert drv1.executed == ["open_app"]

    # Case 2: User deliberately switched to Bitwarden -> focus_hwnd NOT called
    events2 = []
    bitwarden_win = WindowInfo(77, "Bitwarden", "bitwarden.exe", Rect(0, 0, 500, 500))
    drv2 = FocusTrackingDriver(window=target_win)
    router2 = FakeRouter(['{"thought":"run","actions":[{"type":"open_app","app":"powershell.exe"}],"done":true}'])
    agent2 = _make_agent(tmp_path / "case2", drv2, router2, events2)
    t2 = threading.Thread(target=agent2.run_goal_sync, args=("open ps",))
    t2.start()
    for _ in range(100):
        if any(e["type"] == "confirm" for e in events2):
            break
        threading.Event().wait(0.01)
    drv2._window = bitwarden_win
    agent2.approve_confirmation()
    t2.join(timeout=2)
    assert drv2.focused_hwnds == []
    assert drv2.executed == []
    assert any(e["type"] == "blocked" for e in events2)


def test_agent_restores_focus_only_when_foreground_is_hud_on_resume_elevated(tmp_path):
    class FocusTrackingDriver(FakeDriver):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.focused_hwnds = []

        def focus_hwnd(self, hwnd: int) -> bool:
            self.focused_hwnds.append(hwnd)
            self._window = WindowInfo(hwnd, "Admin Cmd", "cmd.exe", Rect(0, 0, 800, 600), is_elevated=True)
            return True

    events = []
    elevated_win = WindowInfo(55, "Admin Cmd", "cmd.exe", Rect(0, 0, 800, 600), is_elevated=True)
    hud_win = WindowInfo(99, "Open Skydive", "python.exe", Rect(0, 0, 400, 200))
    drv = FocusTrackingDriver(window=elevated_win)
    router = FakeRouter(['{"thought":"done","actions":[{"type":"done","message":"ok"}],"done":true}'])
    agent = _make_agent(tmp_path, drv, router, events)
    t = threading.Thread(target=agent.run_goal_sync, args=("elevated task",))
    t.start()
    for _ in range(100):
        if any(e["type"] == "elevated" for e in events):
            break
        threading.Event().wait(0.01)
    drv._window = hud_win
    agent.resume_elevated()
    t.join(timeout=2)
    assert drv.focused_hwnds == [55]
    assert drv.observe_calls == 1
    assert any(e["type"] == "done" for e in events)


def test_agent_falls_back_from_vision_to_text_pool_on_no_free_model(tmp_path):
    events = []
    # Sparse UI triggers vision escalation on a non-HUD window
    drv = FakeDriver()
    drv.observe = lambda **kw: Observation(
        drv._window,
        [],
        region_hash="h1",
        image_jpeg=b"jpg" if kw.get("include_screenshot") else None,
        used_vision=bool(kw.get("include_screenshot")),
    )
    router = FakeRouter([
        NoFreeModelError("All eligible zero-priced models failed"),
        '{"thought":"ok","actions":[{"type":"done","message":"Recovered via text"}],"done":true}',
    ])
    agent = _make_agent(tmp_path, drv, router, events)
    agent.run_goal_sync("say hello")
    assert [c["vision"] for c in router.calls] == [True, False]
    assert any(e["type"] == "done" and "Recovered via text" in e["message"] for e in events)


def test_agent_does_not_abort_batch_after_window_switch_actions(tmp_path):
    class SwitchingDriver(FakeDriver):
        def __init__(self):
            super().__init__()
            self._tick = 0

        def active_window_info(self):
            self._tick += 1
            return WindowInfo(self._tick, f"Win-{self._tick}", "msedge.exe", Rect(0, 0, 800, 600))

        def execute(self, action, elements):
            self.executed.append(action.type)

    events = []
    drv = SwitchingDriver()
    router = FakeRouter(
        [
            '{"actions":[{"type":"minimize_window","window_title":"Antigravity"},{"type":"maximize_window","window_title":"Microsoft Edge"}],"done":true}'
        ]
    )
    agent = _make_agent(tmp_path, drv, router, events)
    agent.run_goal_sync("minimize Antigravity and maximize Microsoft Edge")
    assert drv.executed == ["minimize_window", "maximize_window"]
    assert len(router.calls) == 1
    assert any(e["type"] == "done" for e in events)


def test_optional_stt_transcribe_passes_initial_prompt(monkeypatch):
    import numpy as np

    captured = {}

    class FakeSeg:
        text = "close Antigravity"

    class FakeModel:
        def transcribe(self, arr, **kwargs):
            captured.update(kwargs)
            return [FakeSeg()], None

    stt = OptionalVoiceSTT(model_size="base.en")
    stt._model = FakeModel()
    monkeypatch.setattr(stt, "_can_import", lambda: True)
    audio = np.ones(16000, dtype=np.float32) * 0.1
    assert stt.transcribe_audio(audio, 16000) == "close Antigravity"
    assert "Antigravity" in captured.get("initial_prompt", "")
    assert captured.get("language") == "en"


def test_hashes_diverged_tolerates_minor_video_or_cursor_motion():
    from open_skydive.agent import _hashes_diverged

    h_base = "0000000000000000"
    h_8bits = "00000000000000ff"
    h_28bits = "000000000fffffff"
    assert _hashes_diverged(h_base, h_8bits) is False
    assert _hashes_diverged(h_base, h_28bits) is True
    assert _hashes_diverged("h1", "DIFFERENT") is True


def test_agent_does_not_abort_on_hover_scroll_pixel_change_and_reobserves_missing_target(tmp_path):
    events = []
    drv = FakeDriver(hashes=["0000000000000000", "ffffffffffffffff", "ffffffffffffffff"])
    router = FakeRouter(
        [
            '{"actions":[{"type":"hover","target_id":1},{"type":"scroll","direction":"down","amount":3}],"done":true}',
            '{"actions":[{"type":"click","target_id":99}],"done":false}',
            '{"actions":[{"type":"done","message":"Recovered"}],"done":true}',
        ]
    )
    agent = _make_agent(tmp_path, drv, router, events)
    agent.run_goal_sync("hover and scroll")
    assert drv.executed == ["hover", "scroll"]

    events2 = []
    drv2 = FakeDriver()
    router2 = FakeRouter(
        [
            '{"actions":[{"type":"click","target_id":99}],"done":false}',
            '{"actions":[{"type":"done","message":"Recovered"}],"done":true}',
        ]
    )
    agent2 = _make_agent(tmp_path / "c2", drv2, router2, events2)
    agent2.run_goal_sync("click stale target")
    assert drv2.executed == []
    assert not any(e["type"] == "error" for e in events2)
    assert any(e["type"] == "done" for e in events2)


def test_trim_silence_and_onnx_stt_backend(monkeypatch):
    import sys
    from types import SimpleNamespace
    import numpy as np
    from open_skydive.voice.stt import trim_silence

    sr = 16000
    lead = np.zeros(sr, dtype=np.float32)
    speech = np.ones(int(sr * 0.5), dtype=np.float32) * 0.2
    trail = np.zeros(sr, dtype=np.float32)
    full = np.concatenate([lead, speech, trail])
    trimmed = trim_silence(full, sample_rate=sr, threshold=0.01, pad_seconds=0.1)
    assert trimmed.shape[0] < full.shape[0]
    assert trimmed.shape[0] == int(sr * 0.7)
    trimmed_default = trim_silence(full, sample_rate=sr, threshold=0.01)
    assert trimmed_default.shape[0] == int(sr * 0.62)  # 0.5s speech + 2 * 0.06s pad

    # All silence returns unchanged array
    silent = np.zeros(8000, dtype=np.float32)
    assert trim_silence(silent, sr).shape == silent.shape

    calls = {}

    class FakeOnnxModel:
        def recognize(self, arr, sample_rate=16000):
            calls["len"] = len(arr)
            calls["sr"] = sample_rate
            return "Open Instagram Reels."

    def fake_load(name, quantization=None, providers=None, sess_options=None):
        calls["model"] = name
        calls["quant"] = quantization
        return FakeOnnxModel()

    fake_ort = SimpleNamespace(SessionOptions=lambda: SimpleNamespace(intra_op_num_threads=0, inter_op_num_threads=0))
    fake_onnx_asr = SimpleNamespace(load_model=fake_load)
    monkeypatch.setitem(sys.modules, "onnx_asr", fake_onnx_asr)
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)

    stt = OptionalVoiceSTT(model_size="onnx:nemo-parakeet-tdt-0.6b-v2")
    monkeypatch.setattr(stt, "_can_import", lambda: True)
    assert stt.transcribe_audio(full, sr) == "Open Instagram Reels."
    assert calls["model"] == "nemo-parakeet-tdt-0.6b-v2"
    assert calls["quant"] == "int8"
    assert calls["sr"] == sr
    assert calls["len"] < full.shape[0]


def test_agent_rejects_premature_done_on_passive_or_incomplete_goals(tmp_path):
    # Case 1: passive hover + wait must NOT finish early; click with visible change finishes.
    events1 = []
    drv1 = FakeDriver(hashes=["h1", "h1", "h2", "h3"])
    router1 = FakeRouter(
        [
            '{"actions":[{"type":"hover","target_id":1},{"type":"wait","seconds":0.0}],"done":true}',
            '{"actions":[{"type":"click","target_id":1}],"done":true}',
        ]
    )
    agent1 = _make_agent(tmp_path / "p1", drv1, router1, events1)
    agent1.run_goal_sync("click submit")
    assert drv1.executed == ["hover", "wait", "click"]
    assert len(router1.calls) == 2

    # Case 2: "open notepad and type hello" must NOT finish after only open_app.
    events2 = []
    drv2 = FakeDriver(hashes=["h1", "h2", "h3"])
    router2 = FakeRouter(
        [
            '{"actions":[{"type":"open_app","app":"notepad"}],"done":true}',
            '{"actions":[{"type":"type","target_id":1,"text":"hello"}],"done":true}',
        ]
    )
    agent2 = _make_agent(tmp_path / "p2", drv2, router2, events2)
    agent2.run_goal_sync("open notepad and type hello")
    assert drv2.executed == ["open_app", "type"]
    assert len(router2.calls) == 2


def test_agent_retries_zero_effect_click_and_incomplete_search(tmp_path):
    # Click producing identical hash twice triggers auto-retry until hash changes.
    events1 = []
    drv1 = FakeDriver(hashes=["same", "same", "same", "changed"])
    router1 = FakeRouter(
        [
            '{"actions":[{"type":"click","target_id":1}],"done":true}',
            '{"actions":[{"type":"click","target_id":2}],"done":true}',
        ]
    )
    agent1 = _make_agent(tmp_path / "z1", drv1, router1, events1)
    agent1.run_goal_sync("click play")
    assert drv1.executed == ["click", "click"]
    assert len(router1.calls) == 2
    assert any("no visible effect" in e.get("message", "").lower() for e in events1 if e["type"] == "step")

    # Search goal ending on type (no Enter/click) prompts submit retry.
    events2 = []
    drv2 = FakeDriver(hashes=["h1", "h2", "h3"])
    router2 = FakeRouter(
        [
            '{"actions":[{"type":"type","target_id":1,"text":"cats"}],"done":true}',
            '{"actions":[{"type":"hotkey","keys":["enter"]}],"done":true}',
        ]
    )
    agent2 = _make_agent(tmp_path / "z2", drv2, router2, events2)
    agent2.run_goal_sync("search cats")
    assert drv2.executed == ["type", "hotkey"]
    assert len(router2.calls) == 2

    # Open-only batch on multi-part goal prompts completion.
    events3 = []
    drv3 = FakeDriver(hashes=["h1", "h2", "h3"])
    router3 = FakeRouter(
        [
            '{"actions":[{"type":"open_app","app":"edge"}],"done":true}',
            '{"actions":[{"type":"click","target_id":3}],"done":true}',
        ]
    )
    agent3 = _make_agent(tmp_path / "z3", drv3, router3, events3)
    agent3.run_goal_sync("open edge and click profile")
    assert drv3.executed == ["open_app", "click"]
    assert len(router3.calls) == 2


def test_cough_rejection_and_long_chain_stagnation_guard(tmp_path):
    import numpy as np
    from open_skydive.voice.stt import is_likely_non_speech

    sr = 16000
    # Simulated sharp impulsive cough/click spike amidst silence -> rejected!
    cough = np.zeros(int(sr * 0.8), dtype=np.float32)
    cough[2000:2120] = 0.9
    assert is_likely_non_speech(cough, sr) is True

    # Sustained voiced waveform -> accepted!
    t = np.linspace(0.0, 0.6, int(sr * 0.6), dtype=np.float32)
    speech = (0.15 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
    assert is_likely_non_speech(speech, sr) is False

    # Stagnation guard stops after repeated identical no-change calls even at max_calls=100.
    cfg = load_config(tmp_path)
    cfg.max_calls_per_task = 100
    events_s = []
    drv_s = FakeDriver(hashes=["stuck", "stuck", "stuck", "stuck", "stuck"])
    router_s = FakeRouter(
        ['{"actions":[{"type":"scroll","direction":"down","amount":3}],"done":false}'] * 20
    )
    agent_s = _make_agent(tmp_path / "stag", drv_s, router_s, events_s, cfg=cfg)
    agent_s.run_goal_sync("keep going")
    assert len(router_s.calls) <= 6
    assert any(e["type"] == "error" and "no-progress" in e["message"].lower() for e in events_s)

    # Productive 12-step chain runs all 12 steps cleanly under max_calls_per_task=100.
    events_12 = []
    drv_12 = FakeDriver(hashes=[f"h{i}" for i in range(40)])
    replies_12 = [
        f'{{"actions":[{{"type":"click","target_id":{(i % 9) + 1}}}],"done":false}}'
        for i in range(11)
    ] + ['{"actions":[{"type":"click","target_id":1}],"done":true}']
    router_12 = FakeRouter(replies_12)
    agent_12 = _make_agent(tmp_path / "chain12", drv_12, router_12, events_12, cfg=cfg)
    agent_12.run_goal_sync("do twelve steps")
    assert len(router_12.calls) == 12
    assert len(drv_12.executed) == 12
    assert any(e["type"] == "done" for e in events_12)
