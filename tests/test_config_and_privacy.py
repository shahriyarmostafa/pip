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


from open_skydive.privacy import AuditLogger, PrivacyShield


def test_privacy_shield_blocks_sensitive_windows(tmp_path: Path):
    shield = PrivacyShield(load_config(tmp_path))
    assert shield.is_window_blocked(WindowInfo(1, "Bitwarden Vault", "chrome.exe", Rect(0, 0, 100, 100))) is not None
    assert shield.is_window_blocked(WindowInfo(2, "New Tab - InPrivate", "msedge.exe", Rect(0, 0, 100, 100))) is not None
    assert shield.is_window_blocked(WindowInfo(3, "Notes", "keepassxc.exe", Rect(0, 0, 100, 100))) is not None
    assert shield.is_window_blocked(WindowInfo(4, "draft.txt - Notepad", "notepad.exe", Rect(0, 0, 100, 100))) is None


def test_privacy_shield_drops_password_and_scrubs_secrets(tmp_path: Path):
    secret_key = "sk-or-v1-deadbeef1234567890abcdef"
    shield = PrivacyShield(load_config(tmp_path), api_key=secret_key)
    raw = (
        f"key={secret_key} gh=ghp_1234567890abcdefghijklmnop "
        "openai=sk-abcdefghijklmnopqrstuvwxyz1234 "
        "jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcDEF123_- "
        "card=4111-1111-1111-1111\nAPI_SECRET=supersecretvalue"
    )
    cleaned = shield.redact_text(raw)
    for leaked in (secret_key, "ghp_1234567890", "sk-abcdefgh", "eyJhbGciOi", "4111-1111-1111-1111", "supersecretvalue"):
        assert leaked not in cleaned
    assert "[REDACTED]" in cleaned

    els = [
        UIElement(1, "Edit", "Password", Rect(0, 0, 10, 10), value="hunter2", is_password=True),
        UIElement(2, "Edit", f"Token {secret_key}", Rect(0, 0, 10, 10), value="ghp_1234567890abcdefghijklmnop"),
    ]
    filtered = shield.filter_elements(els)
    assert filtered[0].value == ""
    assert secret_key not in filtered[1].name
    assert "ghp_1234567890" not in filtered[1].value


def test_audit_logger_redacts_and_wipes_on_exit(tmp_path: Path):
    log_path = tmp_path / "logs" / "audit.jsonl"
    shield = PrivacyShield(load_config(tmp_path), api_key="sk-or-secret999")
    logger = AuditLogger(log_path, shield, wipe_on_exit=True)
    logger.record({"mode": "text", "note": "used sk-or-secret999 and PASSWORD=abc", "nested": ["ghp_1234567890abcdef"]})
    text = log_path.read_text(encoding="utf-8")
    assert "sk-or-secret999" not in text
    assert "abc" not in text
    assert "ghp_1234567890abcdef" not in text
    recent = logger.recent(5)
    assert len(recent) == 1
    assert recent[0]["mode"] == "text"
    logger.close()
    assert not log_path.exists()


def test_privacy_shield_scrubs_quoted_env_secrets_with_spaces(tmp_path: Path):
    shield = PrivacyShield(load_config(tmp_path))
    raw = 'API_SECRET="my secret value" DB_PASS=\'another secret value\'\nNORMAL=ok'
    cleaned = shield.redact_text(raw)
    assert "my secret value" not in cleaned
    assert "secret value" not in cleaned
    assert "another secret value" not in cleaned
    assert "API_SECRET=[REDACTED]" in cleaned
    assert "DB_PASS=[REDACTED]" in cleaned
    assert "NORMAL=ok" in cleaned

