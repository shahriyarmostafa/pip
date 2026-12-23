from pathlib import Path
from open_skydive.config import load_config, load_api_key
from open_skydive.models import (
    SUPPORTED_ACTION_TYPES,
    Action,
    GuardrailDecision,
    HudState,
    Observation,
    PlanResponse,
    Rect,
    UIElement,
    WindowInfo,
)


def test_load_config_defaults_and_override(tmp_path: Path):
    cfg = load_config(tmp_path)
    assert cfg.daily_request_limit == 50
    assert cfg.max_calls_per_task == 8
    assert cfg.max_actions_per_batch == 5
    assert cfg.catalog_cache_ttl_seconds == 21600
    assert cfg.session_turn_limit == 5
    assert cfg.kill_switch_hotkey == "F12"
    assert cfg.vision_enabled is True
    assert "bitwarden" in [t.lower() for t in cfg.blocked_window_titles]

    (tmp_path / "config.json").write_text(
        '{"daily_request_limit": 1000, "wipe_logs_on_exit": true}',
        encoding="utf-8",
    )
    overridden = load_config(tmp_path)
    assert overridden.daily_request_limit == 1000
    assert overridden.wipe_logs_on_exit is True
    assert overridden.max_calls_per_task == 8


def test_load_api_key_prefers_env_and_never_in_repr(tmp_path: Path, monkeypatch):
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=sk-or-from-file\n", encoding="utf-8")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert load_api_key(tmp_path) == "sk-or-from-file"
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-from-env")
    assert load_api_key(tmp_path) == "sk-or-from-env"
    assert "sk-or-from-env" not in repr(load_config(tmp_path))


def test_rect_center_and_hud_states():
    assert Rect(10, 20, 110, 60).center == (60, 40)
    assert HudState.BLOCKED.value == "blocked"


def test_shared_models_construction():
    rect = Rect(0, 0, 100, 50)
    win = WindowInfo(hwnd=1, title="Notepad", process_name="notepad.exe", rect=rect)
    elem = UIElement(id=1, role="Button", name="OK", rect=rect)
    obs = Observation(window=win, elements=[elem])
    action = Action(type="click", target_id=1)
    plan = PlanResponse(
        thought="Click OK",
        speak="Clicking OK",
        requires_confirm=False,
        actions=[action],
        done=True,
    )
    decision = GuardrailDecision(requires_confirm=False, reasons=[])

    assert obs.window.is_elevated is False
    assert obs.elements[0].is_password is False
    assert plan.actions[0].type in SUPPORTED_ACTION_TYPES
    assert decision.hard_block is False
