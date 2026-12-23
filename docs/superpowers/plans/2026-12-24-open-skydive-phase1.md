# Open Skydive (Phase 1: Windows) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build an ultra-lightweight, private, \$0 Windows desktop computer-use agent inspired by OpenAI Skydive with a tiny top-center WebView2 pill HUD, reactive anime-girl companion avatar (supporting animated `.webp`/`.gif` loops and transparent `.png` fallbacks), zero-spend OpenRouter `:free` routing, UIA-first multi-action batching, and offline SAPI5 TTS.

**Architecture:** OS-agnostic core (`config`, `models`, `privacy`, `guardrails`, `router`, `planner`, `agent`) talks to Windows solely through a `PlatformDriver` ABC (`open_skydive/driver/base.py`), keeping Phase 2 (Android Kotlin) aligned on the same JSON action contract, zero-spend rules, and privacy shield. The UI runs zero-bundler vanilla HTML/CSS/JS inside Windows' pre-installed Edge WebView2 (`pywebview`), paired with a Win32 `ctypes` click-through target-highlight overlay and a task-scoped `F12` kill switch.

**Tech Stack:** Python 3.13, `pywebview` (pre-installed Edge WebView2 `159.0.4402.78`), `httpx==0.28.1`, `uiautomation`, `mss`, `pillow==11.3.0`, native Win32 `ctypes` (`SendInput`, `RegisterHotKey`, layered overlay), `pyttsx3==2.98` (offline SAPI5), `python-dotenv==1.2.2`, optional `sounddevice` + `faster-whisper` (`tiny.en`, `int8`, CPU), `pytest`.

**Spec:** [docs/superpowers/specs/2026-12-23-open-skydive-design.md](../../specs/2026-12-23-open-skydive-design.md)

## Global Constraints

- Platform: Windows 10/11, Python 3.13.3, pre-installed Edge WebView2 (no Electron/PySide6/React).
- Zero telemetry: outbound HTTP strictly restricted to `https://openrouter.ai/api/v1` (plus optional one-time Hugging Face download of `tiny.en` only when the user explicitly activates voice STT).
- Hard zero-spend enforcement: admit a model ONLY when `Decimal(pricing.prompt) == 0` AND `Decimal(pricing.completion) == 0` (also guard against missing/malformed pricing).
- Free-tier budget defaults: `daily_request_limit = 50`, `max_calls_per_task = 8`, `max_actions_per_batch = 5`, `catalog_cache_ttl_seconds = 21600` (6h), `session_turn_limit = 5`, vision JPEG width cap `1280px` at quality `70`, UIA node cap `120`, vision escalation threshold `< 8` interactive nodes.
- HUD: tiny top-center pill (`308x36px` collapsed), downward confirmation/log drawer, 60fps compositor-only `transform`/`opacity`/`filter` motion, exact curves `--ease-out: cubic-bezier(0.23, 1, 0.32, 1)`, `--ease-in-out: cubic-bezier(0.77, 0, 0.175, 1)`, `--ease-drawer: cubic-bezier(0.32, 0.72, 0, 1)`, `prefers-reduced-motion` respected, hover gated by `@media (hover: hover) and (pointer: fine)`.
- Avatar resolution priority in `assets/avatars/<pack>/{idle,listening,thinking,acting,confirm,done,blocked}`: `.webp` > `.gif` > `.png` > inline SVG fallback. Pre-populated packs: `sakura`, `crimson`, `sunny`, `nova`, `luna`. Clicking the avatar opens a 1-click switcher popover and persists `active_avatar` in `config.json`.
- Rock-steady avatar frame: crisp 180ms opacity-only crossfade and state-colored rim glow (no CSS wobbling/floating/bouncing/blur-zoom so animated `.webp`/`.gif` loops provide clean character motion).
- Kill switch: `F12` hooked **only while a task is actively running** (released when idle) plus primary monitor top-left `(0, 0)` corner failsafe.
- Voice PTT: optional lazy-loaded CPU `faster-whisper` (`tiny.en`, `int8`); releasing PTT **populates the text box for user review** before running.
- TTS: 100% offline Windows SAPI5 (`pyttsx3`) with mute toggle.
- Audit log: local `logs/audit.jsonl` (never contains raw `OPENROUTER_API_KEY` or unredacted secrets); optional `wipe_logs_on_exit` flag.
- Workspace note: `c:\Users\SHAHRIYAR\Desktop\ai` is not yet a git repository. Task 1 initializes `git init` after writing `.gitignore` so secrets (`.env`, `logs/`, `state/`) are never staged.

## Review Focus

1. **OpenRouter pricing edge cases:** `"0.0"`, `"0"`, `None`, missing `pricing` dict, or tiny non-zero `"0.0000001"` must never leak paid models into `text_free` or `vision_free` -> pinned in Task 3 (`test_router.py`).
2. **Prompt injection via screen text:** Untrusted UIA content coaxing the model to emit `cmd`/`powershell`/`wt`/`Win+R` or `open_app` with shell args while setting `requires_confirm: false` must still trigger the confirmation gate -> pinned in Task 2 (`test_guardrails.py`).
3. **Mid-batch UI divergence:** If the foreground window or screen-region hash changes unexpectedly between action 1 and action 2 of a batch, remaining queued actions must abort immediately and trigger re-observation -> pinned in Task 6 (`test_agent_loop.py`).
4. **Secret leakage in egress and audit log:** `IsPassword` UIA values and secret patterns (`sk-`, `sk-or-`, `ghp_`, JWTs, credit cards, `.env` `KEY=VALUE` lines, and `OPENROUTER_API_KEY`) must be dropped/scrubbed before leaving the device and before writing `logs/audit.jsonl` -> pinned in Task 2 (`test_config_and_privacy.py`).
5. **Missing optional voice dependencies or missing animated avatar loops:** Running without `faster-whisper`/`sounddevice` installed must keep text mode working cleanly with a friendly HUD notice; missing `.webp`/`.gif` loops must seamlessly fall back to `.png` (then SVG) -> pinned in Task 6 (`test_agent_loop.py`) and Task 7 (`test_ui_bridge.py`).

## File Structure

- `pyproject.toml` — package metadata, core deps, optional `[voice]` extra, `pytest` config.
- `.gitignore` — ignores `.env`, `logs/`, `state/`, `__pycache__/`, `.venv/`.
- `.env.example` — placeholder `OPENROUTER_API_KEY=`.
- `config.default.json` — default budget, model priority, privacy blocklists, hotkeys, logging flags.
- `open_skydive/__init__.py` — package version marker.
- `open_skydive/models.py` — shared dataclasses/enums (`HudState`, `WindowInfo`, `UIElement`, `Observation`, `Action`, `PlanResponse`, `GuardrailDecision`).
- `open_skydive/config.py` — loads `config.default.json` + optional `config.json` + `.env` / env `OPENROUTER_API_KEY` (never logs key).
- `open_skydive/privacy.py` — `PrivacyShield` (`is_window_blocked`, `redact_text`, `filter_elements`, `AuditLogger`).
- `open_skydive/guardrails.py` — deterministic local action policy (`evaluate_batch`).
- `open_skydive/router.py` — `BudgetTracker` (UTC daily counter), zero-spend OpenRouter catalog fetcher/cache (`6h`), `OpenRouterClient` with cooldown rotation & privacy-rejection failover.
- `open_skydive/planner.py` — compact UIA prompt formatter, Set-of-Marks escalation predicate, strict JSON extractor/validator (capped at `5` actions).
- `open_skydive/driver/base.py` — `PlatformDriver` ABC for Phase 1 Windows and Phase 2 Android parity.
- `open_skydive/driver/win32_input.py` — `Per-Monitor v2` DPI awareness, `MOUSEEVENTF_VIRTUALDESK` `SendInput` wrappers, Unicode typing, corner failsafe, task-scoped `F12` kill switch.
- `open_skydive/driver/win32_uia.py` — foreground window metadata, `OpenProcessToken` elevation check, interactive UIA extraction capped at `120` nodes (dropping `IsPassword`).
- `open_skydive/driver/win32_capture.py` — active-window-only `mss` capture, max `1280px` downscale, JPEG q=`70`, Set-of-Marks rendering, region perceptual hash.
- `open_skydive/driver/windows.py` — `WindowsDriver(PlatformDriver)` composing input, UIA, and capture.
- `open_skydive/voice/tts.py` — 100% offline Windows SAPI5 TTS worker (`pyttsx3`) with mute/stop support.
- `open_skydive/voice/stt.py` — optional lazy-loaded `sounddevice` + `faster-whisper` (`tiny.en`, `int8`, CPU) push-to-talk recorder returning draft transcript.
- `open_skydive/agent.py` — `AgentController` orchestrating state machine, 5-turn rolling session, 8-call task cap, mid-batch hash abort, guardrails, elevation pause/resume, kill switch, and HUD event callbacks.
- `open_skydive/ui/target_overlay.py` — lightweight Win32 `ctypes` click-through layered window rendering a brief animated pulse ring over target coordinates before clicking.
- `open_skydive/ui/bridge.py` — `HudBridge` (`pywebview` JS-Python API), `resolve_avatar_assets` (`.webp > .gif > .png > svg`), state event push.
- `open_skydive/ui/web/{hud.html,hud.css,hud.js}` — zero-bundler tiny top-center pill (`308x36px`), downward confirmation/log/audit drawer, state-reactive glass-orb avatar slot supporting animated `.webp`/`.gif` loops, 60fps CSS motion & `<canvas>` waveform.
- `open_skydive/main.py` — entrypoint creating `pywebview` frameless transparent always-on-top top-center window, wiring `AgentController` + `HudBridge` + first-run privacy notice.
- `tests/test_config_and_privacy.py`, `tests/test_guardrails.py`, `tests/test_router.py`, `tests/test_planner.py`, `tests/test_win32_driver.py`, `tests/test_agent_loop.py`, `tests/test_ui_bridge.py`.

---

### Task 1: Project Scaffolding, Config & Shared Models

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`, `config.default.json`
- Create: `open_skydive/__init__.py`, `open_skydive/models.py`, `open_skydive/config.py`
- Test: `tests/test_config_and_privacy.py`

**Interfaces:**
- Produces:
  - `HudState` (`StrEnum`: `IDLE`, `LISTENING`, `THINKING`, `ACTING`, `CONFIRM`, `DONE`, `BLOCKED`, `ERROR`)
  - `Rect(left: int, top: int, right: int, bottom: int)` with `.center -> tuple[int, int]`
  - `WindowInfo(hwnd: int, title: str, process_name: str, rect: Rect, is_elevated: bool = False)`
  - `UIElement(id: int, role: str, name: str, rect: Rect, state: str = "", value: str = "", is_password: bool = False)`
  - `Observation(window: WindowInfo, elements: list[UIElement], image_jpeg: bytes | None = None, image_size: tuple[int, int] | None = None, region_hash: str = "", used_vision: bool = False)`
  - `Action(type: str, target_id: int | None = None, x: int | None = None, y: int | None = None, end_x: int | None = None, end_y: int | None = None, text: str | None = None, keys: list[str] | None = None, direction: str | None = None, amount: int | None = None, app: str | None = None, window_title: str | None = None, seconds: float | None = None, question: str | None = None, message: str | None = None)`
  - `PlanResponse(thought: str, speak: str, requires_confirm: bool, actions: list[Action], done: bool)`
  - `GuardrailDecision(requires_confirm: bool, reasons: list[str], hard_block: bool = False)`
  - `AppConfig` dataclass with `load_config(base_dir: Path | None = None) -> AppConfig` and `load_api_key(base_dir: Path | None = None) -> str`

- [ ] **Step 1: Write the failing test in `tests/test_config_and_privacy.py`**

```python
from pathlib import Path
from open_skydive.config import load_config, load_api_key
from open_skydive.models import HudState, Rect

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

    (tmp_path / "config.json").write_text('{"daily_request_limit": 1000, "wipe_logs_on_exit": true}', encoding="utf-8")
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_config_and_privacy.py -v` (first install `pytest` if absent: `python -m pip install -q pytest`).
Expected: FAIL with `ModuleNotFoundError: No module named 'open_skydive'`.

- [ ] **Step 3: Create scaffolding files and implement `models.py` and `config.py`**

- `pyproject.toml`: name `open-skydive`, `requires-python = ">=3.13"`, core deps `httpx`, `pillow`, `pywebview`, `uiautomation`, `mss`, `pyttsx3`, `python-dotenv`; optional extra `voice = ["sounddevice", "faster-whisper"]`; dev extra `dev = ["pytest"]`; `[tool.pytest.ini_options] testpaths = ["tests"]`.
- `.gitignore`: `.env`, `.env.*`, `!.env.example`, `logs/`, `state/`, `config.json`, `__pycache__/`, `*.pyc`, `.pytest_cache/`, `.venv/`.
- `.env.example`: `OPENROUTER_API_KEY=`.
- `config.default.json`: exact spec defaults (`daily_request_limit: 50`, `max_calls_per_task: 8`, `max_actions_per_batch: 5`, `catalog_cache_ttl_seconds: 21600`, `session_turn_limit: 5`, `vision_max_width: 1280`, `vision_jpeg_quality: 70`, `uia_max_nodes: 120`, `vision_min_uia_nodes: 8`, `kill_switch_hotkey: "F12"`, `confirm_gate_enabled: true`, `vision_enabled: true`, `tts_enabled: true`, `wipe_logs_on_exit: false`, `active_avatar: "sakura"`, `text_model_priority: []`, `vision_model_priority: []`, `blocked_window_titles`: `["bitwarden", "1password", "keepass", "lastpass", "dashlane", "inprivate", "incognito", "private browsing", "credential manager", "metamask", "phantom wallet", "bank", "online banking"]`, `blocked_processes`: `["bitwarden.exe", "1password.exe", "keepass.exe", "keepassxc.exe", "lastpass.exe", "dashlane.exe"]`).
- `open_skydive/models.py`: dataclasses/StrEnum matching **Interfaces** above plus `SUPPORTED_ACTION_TYPES` tuple (`click`, `double_click`, `right_click`, `hover`, `drag`, `type`, `hotkey`, `scroll`, `open_app`, `focus_window`, `wait`, `ask_user`, `done`).
- `open_skydive/config.py`: `AppConfig` (no `api_key` field stored on it so `repr`/`asdict` can never leak secrets), `load_config(base_dir: Path | None = None) -> AppConfig`, `load_api_key(base_dir: Path | None = None) -> str` (reads env first, then `.env` via `dotenv_values`, never mutating logs).

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_config_and_privacy.py -v`
Expected: PASS (3 passed).

- [ ] **Step 5: Initialize git repo & commit**

Run: `git init; git add .gitignore .env.example pyproject.toml config.default.json open_skydive/__init__.py open_skydive/models.py open_skydive/config.py tests/test_config_and_privacy.py docs/ assets/; git commit -m "chore: scaffold open-skydive config and models"`

---

### Task 2: Privacy & Security Shield + Deterministic Guardrails

**Files:**
- Create: `open_skydive/privacy.py`, `open_skydive/guardrails.py`
- Modify: `tests/test_config_and_privacy.py`
- Create: `tests/test_guardrails.py`

**Interfaces:**
- Consumes: `AppConfig`, `WindowInfo`, `UIElement`, `Action`, `GuardrailDecision`
- Produces:
  - `PrivacyShield(config: AppConfig, api_key: str = "")`
    - `.is_window_blocked(window: WindowInfo) -> str | None` (returns matching reason or `None`)
    - `.redact_text(text: str) -> str`
    - `.filter_elements(elements: list[UIElement]) -> list[UIElement]`
  - `AuditLogger(log_path: Path, shield: PrivacyShield, wipe_on_exit: bool = False)`
    - `.record(event: dict) -> None` (recursively redacts string values, writes JSONL line)
    - `.recent(limit: int = 20) -> list[dict]`
    - `.close() -> None` (unlinks `log_path` when `wipe_on_exit=True`)
  - `evaluate_batch(actions: list[Action], elements: list[UIElement], model_requires_confirm: bool, confirm_gate_enabled: bool = True) -> GuardrailDecision`

- [ ] **Step 1: Write failing privacy & guardrail tests**

Add to `tests/test_config_and_privacy.py`:
```python
from open_skydive.privacy import PrivacyShield, AuditLogger
from open_skydive.models import WindowInfo, UIElement, Rect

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

    els = [UIElement(1, "Edit", "Password", Rect(0, 0, 10, 10), value="hunter2", is_password=True)]
    filtered = shield.filter_elements(els)
    assert filtered[0].value == ""

def test_audit_logger_redacts_and_wipes_on_exit(tmp_path: Path):
    log_path = tmp_path / "logs" / "audit.jsonl"
    shield = PrivacyShield(load_config(tmp_path), api_key="sk-or-secret999")
    logger = AuditLogger(log_path, shield, wipe_on_exit=True)
    logger.record({"mode": "text", "note": "used sk-or-secret999 and PASSWORD=abc"})
    assert "sk-or-secret999" not in log_path.read_text(encoding="utf-8")
    assert "abc" not in log_path.read_text(encoding="utf-8")
    assert len(logger.recent(5)) == 1
    logger.close()
    assert not log_path.exists()
```

Create `tests/test_guardrails.py`:
```python
from open_skydive.guardrails import evaluate_batch
from open_skydive.models import Action, UIElement, Rect

def test_prompt_injection_shell_and_win_r_always_require_confirm():
    win_r = evaluate_batch([Action(type="hotkey", keys=["win", "r"])], [], model_requires_confirm=False)
    assert win_r.requires_confirm is True
    assert win_r.reasons

    ps = evaluate_batch([Action(type="open_app", app="powershell.exe -enc AAA")], [], model_requires_confirm=False)
    assert ps.requires_confirm is True

    args = evaluate_batch([Action(type="open_app", app="notepad.exe /c whoami")], [], model_requires_confirm=False)
    assert args.requires_confirm is True

def test_risky_target_labels_trigger_confirm():
    els = [UIElement(1, "Button", "Delete account", Rect(0, 0, 50, 20))]
    res = evaluate_batch([Action(type="click", target_id=1)], els, model_requires_confirm=False)
    assert res.requires_confirm is True

    els2 = [UIElement(2, "Button", "Send Email", Rect(0, 0, 50, 20))]
    assert evaluate_batch([Action(type="click", target_id=2)], els2, False).requires_confirm is True

def test_benign_gui_click_passes_without_confirm():
    els = [UIElement(1, "Button", "Save", Rect(0, 0, 50, 20))]
    res = evaluate_batch([Action(type="click", target_id=1)], els, model_requires_confirm=False)
    assert res.requires_confirm is False
    assert res.hard_block is False

def test_confirm_gate_disabled_still_flags_shell_hard_block():
    res = evaluate_batch([Action(type="open_app", app="cmd.exe")], [], False, confirm_gate_enabled=False)
    assert res.requires_confirm is True
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_config_and_privacy.py tests/test_guardrails.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `open_skydive/privacy.py` and `open_skydive/guardrails.py`**

- `privacy.py`:
  - Regexes covering `sk-or-[A-Za-z0-9_-]{8,}`, `sk-[A-Za-z0-9_-]{12,}`, `ghp_[A-Za-z0-9]{12,}`, JWTs (`eyJ...`), 13–19 digit card numbers with optional spaces/dashes, `.env`-style `(?i)\b[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASS)[A-Z0-9_]*\s*=\s*\S+`, plus literal `self.api_key` replacement when non-empty.
  - `is_window_blocked` matches lowercased `process_name` against `blocked_processes` and lowercased `title` against `blocked_window_titles`.
  - `filter_elements` replaces `value` with `""` when `el.is_password` is True and redacts `name`/`value`.
  - `AuditLogger` creates parent dirs, recursively scrubs strings in dicts/lists, appends JSONL, reads tail in `recent(limit)`, deletes file on `close()` if `wipe_on_exit`.
- `guardrails.py`:
  - Blocks/confirms: model `requires_confirm=True`; `hotkey` matching `win+r`, `ctrl+alt+del`, `alt+f4`, `shift+delete`; `open_app` containing shells (`cmd`, `powershell`, `pwsh`, `wt`, `bash`, `wsl`, `regedit`) or extra CLI flags/whitespace arguments (always requires confirm even if `confirm_gate_enabled=False` for shells); clicking elements whose name matches risky keywords (`delete`, `remove`, `send`, `submit`, `publish`, `post`, `pay`, `buy`, `purchase`, `checkout`, `transfer`, `format`, `uninstall`).

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_config_and_privacy.py tests/test_guardrails.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

Run: `git add open_skydive/privacy.py open_skydive/guardrails.py tests/test_config_and_privacy.py tests/test_guardrails.py; git commit -m "feat: add privacy shield, audit logger, and action guardrails"`

---

### Task 3: Zero-Spend OpenRouter `:free` Router & UTC Budget Tracker

**Files:**
- Create: `open_skydive/router.py`
- Create: `tests/test_router.py`

**Interfaces:**
- Consumes: `AppConfig`, `AuditLogger` (optional)
- Produces:
  - `BudgetExceededError(RuntimeError)`, `NoFreeModelError(RuntimeError)`
  - `is_zero_priced(model: dict) -> bool` (uses `Decimal`, requires BOTH `pricing.prompt` and `pricing.completion` present, parseable, and `== 0`)
  - `partition_free_models(raw_models: list[dict], text_priority: list[str], vision_priority: list[str]) -> tuple[list[str], list[str]]`
  - `BudgetTracker(state_path: Path, daily_limit: int)`
    - `.count -> int`, `.remaining -> int`
    - `.consume(override: bool = False) -> int` (rolls over automatically on UTC date change, raises `BudgetExceededError` when at/over limit unless `override=True`)
  - `OpenRouterClient(config: AppConfig, api_key: str, state_dir: Path, audit: AuditLogger | None = None, http_client: httpx.Client | None = None)`
    - `.BASE_URL = "https://openrouter.ai/api/v1"`
    - `.refresh_catalog(force: bool = False) -> tuple[list[str], list[str]]` (6h cache in `state_dir / "models_cache.json"`)
    - `.chat(messages: list[dict], vision: bool = False, override_budget: bool = False) -> tuple[str, str]` (returns `(content, model_id)`; places model on cooldown on `429`, `5xx`, `httpx.TimeoutException`, `403`/`404` privacy/ZDR policy rejection, or empty content, and rotates to next eligible free model; consumes 1 budget unit per outbound API attempt)

- [ ] **Step 1: Write failing tests in `tests/test_router.py`**

```python
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import httpx
import pytest
from open_skydive.config import load_config
from open_skydive.router import (
    BudgetExceededError,
    BudgetTracker,
    NoFreeModelError,
    OpenRouterClient,
    is_zero_priced,
    partition_free_models,
)

def test_is_zero_priced_strict_decimal():
    assert is_zero_priced({"id": "a:free", "pricing": {"prompt": "0", "completion": "0"}}) is True
    assert is_zero_priced({"id": "b:free", "pricing": {"prompt": "0.0", "completion": "0.00"}}) is True
    assert is_zero_priced({"id": "c:free", "pricing": {"prompt": "0.0000001", "completion": "0"}}) is False
    assert is_zero_priced({"id": "d:free", "pricing": {"prompt": "0"}}) is False
    assert is_zero_priced({"id": "e:free", "pricing": None}) is False
    assert is_zero_priced({"id": "f:free", "pricing": {"prompt": "invalid", "completion": "0"}}) is False

def test_partition_free_models_honors_priority_and_modality():
    raw = [
        {"id": "paid/gpt:free", "pricing": {"prompt": "0.01", "completion": "0"}, "architecture": {"input_modalities": ["text", "image"]}},
        {"id": "meta/t1:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        {"id": "meta/t2:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        {"id": "nv/v1:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text", "image"]}},
    ]
    text_pool, vision_pool = partition_free_models(raw, ["meta/t2:free"], [])
    assert text_pool[0] == "meta/t2:free"
    assert "paid/gpt:free" not in text_pool and "paid/gpt:free" not in vision_pool
    assert vision_pool == ["nv/v1:free"]

def test_budget_tracker_cap_and_utc_rollover(tmp_path: Path):
    p = tmp_path / "budget.json"
    b = BudgetTracker(p, daily_limit=2)
    assert b.consume() == 1
    assert b.consume() == 2
    with pytest.raises(BudgetExceededError):
        b.consume()
    assert b.consume(override=True) == 3
    p.write_text(json.dumps({"date": "1999-01-01", "count": 50}), encoding="utf-8")
    assert BudgetTracker(p, daily_limit=2).count == 0

def test_router_rotates_on_429_and_enforces_openrouter_only(tmp_path: Path):
    calls = []
    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url).startswith("https://openrouter.ai/api/v1/")
        calls.append((req.method, req.url.path, json.loads(req.content)["model"] if req.content else None))
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": "m/one:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
                {"id": "m/two:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
            ]})
        if json.loads(req.content)["model"] == "m/one:free":
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"done": true, "actions": []}'}}]})

    cfg = load_config(tmp_path)
    client = OpenRouterClient(cfg, "sk-or-test", tmp_path / "state", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    content, model_id = client.chat([{"role": "user", "content": "hi"}], vision=False)
    assert model_id == "m/two:free"
    assert '"done": true' in content
    assert client.budget.count == 2
    # Second call skips cooled-down m/one:free
    _, model_id2 = client.chat([{"role": "user", "content": "hi"}], vision=False)
    assert model_id2 == "m/two:free"

def test_router_raises_when_no_free_vision_model(tmp_path: Path):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [
            {"id": "m/text:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        ]})
    client = OpenRouterClient(load_config(tmp_path), "sk-or-test", tmp_path / "state", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(NoFreeModelError):
        client.chat([{"role": "user", "content": "see"}], vision=True)
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_router.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `open_skydive/router.py`**

Enforce `BASE_URL = "https://openrouter.ai/api/v1"`, strict `Decimal` zero pricing check (also preferring models ending with `:free` when ordering ties), 6h disk cache, monotonic cooldown dict (e.g., 60s on `429`/ZDR error, 30s on `5xx`/timeout), UTC date rollover in `BudgetTracker`, and `AuditLogger` call recording only model/mode/status/byte-size (never API key or headers).

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_router.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

Run: `git add open_skydive/router.py tests/test_router.py; git commit -m "feat: add zero-spend openrouter free router and utc budget tracker"`

---

### Task 4: Hybrid UIA/Vision Planner & Strict JSON Batch Parser

**Files:**
- Create: `open_skydive/planner.py`
- Create: `tests/test_planner.py`

**Interfaces:**
- Consumes: `Observation`, `Action`, `PlanResponse`, `SUPPORTED_ACTION_TYPES`, `PrivacyShield`
- Produces:
  - `should_escalate_to_vision(obs: Observation, goal: str, min_uia_nodes: int = 8, last_batch_no_change: bool = False, vision_enabled: bool = True) -> bool`
  - `build_messages(goal: str, obs: Observation, session_history: list[dict], shield: PrivacyShield, use_vision: bool = False, last_feedback: str = "") -> list[dict]`
  - `parse_plan_response(raw_text: str, max_actions: int = 5) -> PlanResponse` (strips markdown code fences, validates JSON object & action types, caps `actions` to `max_actions`, raises `ValueError` on unparseable output or invalid action types)

- [ ] **Step 1: Write failing tests in `tests/test_planner.py`**

```python
import pytest
from open_skydive.config import load_config
from open_skydive.models import Observation, Rect, UIElement, WindowInfo
from open_skydive.planner import build_messages, parse_plan_response, should_escalate_to_vision
from open_skydive.privacy import PrivacyShield

def _obs(node_count: int, img: bytes | None = None) -> Observation:
    els = [UIElement(i, "Button", f"Btn {i}", Rect(0, i * 10, 40, i * 10 + 10)) for i in range(1, node_count + 1)]
    return Observation(WindowInfo(1, "App", "app.exe", Rect(0, 0, 800, 600)), els, image_jpeg=img)

def test_should_escalate_to_vision_triggers_and_respects_text_only():
    assert should_escalate_to_vision(_obs(12), "click save") is False
    assert should_escalate_to_vision(_obs(3), "click save") is True
    assert should_escalate_to_vision(_obs(12), "what does this chart show?") is True
    assert should_escalate_to_vision(_obs(12), "click save", last_batch_no_change=True) is True
    assert should_escalate_to_vision(_obs(2), "what color is it?", vision_enabled=False) is False

def test_build_messages_redacts_and_attaches_image_only_in_vision_mode(tmp_path):
    shield = PrivacyShield(load_config(tmp_path), api_key="sk-or-secret")
    obs = _obs(2, img=b"\xff\xd8\xff\xd9")
    obs.elements[0].value = "token=sk-or-secret"
    msgs_text = build_messages("save", obs, [], shield, use_vision=False)
    assert isinstance(msgs_text[-1]["content"], str)
    assert "sk-or-secret" not in msgs_text[-1]["content"]

    msgs_vis = build_messages("save", obs, [], shield, use_vision=True)
    assert isinstance(msgs_vis[-1]["content"], list)
    assert any(part.get("type") == "image_url" for part in msgs_vis[-1]["content"])

def test_parse_plan_response_strips_fences_and_caps_actions():
    raw = '```json\n{"thought":"ok","speak":"clicking","requires_confirm":false,"actions":[{"type":"click","target_id":1},{"type":"click","target_id":2},{"type":"click","target_id":3},{"type":"click","target_id":4},{"type":"click","target_id":5},{"type":"click","target_id":6}],"done":false}\n```'
    plan = parse_plan_response(raw, max_actions=5)
    assert len(plan.actions) == 5
    assert plan.speak == "clicking"

def test_parse_plan_response_rejects_bad_json_and_unknown_action():
    with pytest.raises(ValueError):
        parse_plan_response("not json at all")
    with pytest.raises(ValueError):
        parse_plan_response('{"actions":[{"type":"exec_bash","text":"rm -rf /"}]}')
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_planner.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `open_skydive/planner.py`**

Compact system prompt enforcing strict JSON schema `{thought, speak, requires_confirm, actions, done}`, instructing batching up to 5 actions and explicit `requires_confirm: true` for destructive/send/system actions. Visual question detection checks keywords (`look`, `color`, `chart`, `image`, `picture`, `icon`, `see on screen`, `what does`). `build_messages` filters elements through `shield.filter_elements` and redacts `goal`, `window.title`, and `session_history`.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_planner.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

Run: `git add open_skydive/planner.py tests/test_planner.py; git commit -m "feat: add hybrid UIA/vision planner and strict JSON batch parser"`

---

### Task 5: `PlatformDriver` ABC & Windows Driver

**Files:**
- Create: `open_skydive/driver/__init__.py`
- Create: `open_skydive/driver/base.py`
- Create: `open_skydive/driver/win32_input.py`
- Create: `open_skydive/driver/win32_uia.py`
- Create: `open_skydive/driver/win32_capture.py`
- Create: `open_skydive/driver/windows.py`
- Create: `tests/test_win32_driver.py`

**Interfaces:**
- Consumes: `WindowInfo`, `UIElement`, `Rect`, `Observation`, `Action`
- Produces:
  - `PlatformDriver(ABC)`:
    - `active_window_info() -> WindowInfo`
    - `is_elevated(hwnd: int) -> bool`
    - `observe(include_screenshot: bool = False, max_nodes: int = 120, max_width: int = 1280, jpeg_quality: int = 70) -> Observation`
    - `region_hash(rect: Rect | None = None) -> str`
    - `execute(action: Action, elements: list[UIElement]) -> None`
    - `arm_kill_switch(callback: Callable[[], None], hotkey: str = "F12") -> None`
    - `disarm_kill_switch() -> None`
    - `is_corner_failsafe() -> bool`
  - Pure testable helpers:
    - `normalize_virtual_desktop_coords(x: int, y: int, vx: int, vy: int, vw: int, vh: int) -> tuple[int, int]` (maps to `0..65535` clamped)
    - `downscale_and_encode_som(img: Image.Image, elements: list[UIElement], window_rect: Rect, max_width: int = 1280, quality: int = 70) -> tuple[bytes, tuple[int, int]]`
    - `compute_image_hash(img: Image.Image) -> str` (fast 8x8 grayscale dHash/average hash)
    - `WindowsDriver(PlatformDriver)`

- [ ] **Step 1: Write failing tests in `tests/test_win32_driver.py`**

```python
from PIL import Image
from open_skydive.driver.win32_input import normalize_virtual_desktop_coords
from open_skydive.driver.win32_capture import compute_image_hash, downscale_and_encode_som
from open_skydive.models import Rect, UIElement

def test_normalize_virtual_desktop_coords_handles_negative_origin():
    # Dual monitor: left monitor (-1920, 0) to primary (1920, 1080) -> total width 3840
    nx, ny = normalize_virtual_desktop_coords(0, 540, -1920, 0, 3840, 1080)
    assert 32700 <= nx <= 32800
    assert 32700 <= ny <= 32800
    assert normalize_virtual_desktop_coords(-9999, -9999, -1920, 0, 3840, 1080) == (0, 0)

def test_downscale_and_encode_som_caps_width_and_returns_jpeg():
    img = Image.new("RGB", (2560, 1440), (30, 40, 60))
    els = [UIElement(1, "Button", "Save", Rect(100, 100, 260, 160))]
    jpeg, (w, h) = downscale_and_encode_som(img, els, Rect(0, 0, 2560, 1440), max_width=1280, quality=70)
    assert jpeg.startswith(b"\xff\xd8")
    assert w == 1280 and h == 720

def test_compute_image_hash_detects_change():
    a = Image.new("RGB", (100, 100), (0, 0, 0))
    b = Image.new("RGB", (100, 100), (0, 0, 0))
    c = Image.new("RGB", (100, 100), (255, 255, 255))
    c.paste((0, 0, 0), (0, 0, 50, 100))
    assert compute_image_hash(a) == compute_image_hash(b)
    assert compute_image_hash(a) != compute_image_hash(c)
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_win32_driver.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `driver/base.py`, `win32_input.py`, `win32_uia.py`, `win32_capture.py`, `windows.py`**

- `win32_input.py`: call `SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)` safely once on init; `SendInput` ctypes structs using `MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK` with `normalize_virtual_desktop_coords`; Unicode `KEYEVENTF_UNICODE` typing; hotkey parser (`ctrl`, `alt`, `shift`, `win`, `enter`, `esc`, `tab`, etc.); `is_corner_failsafe()` checking primary monitor `(0..2, 0..2)`; `KillSwitch` helper thread using `RegisterHotKey` for task-scoped `F12` (`WM_HOTKEY` loop) and cleanly unregistering on `disarm_kill_switch()`.
- `win32_uia.py`: `GetForegroundWindow`, process image name via `QueryFullProcessImageNameW`, elevation check via `OpenProcessToken` + `GetTokenInformation(TokenElevation)`, interactive control walk via `uiautomation` capped at `max_nodes` with `is_password` populated from `control.IsPassword` and `value` cleared immediately if password.
- `win32_capture.py`: `mss` active-window crop only, Set-of-Marks numbered boxes over known UIA rects (or subtle 4x4 grid when `< 4` rects), Lanczos downscale to max `1280px`, JPEG quality `70`, `compute_image_hash` (8x8 grayscale average hash).
- `windows.py`: `WindowsDriver(PlatformDriver)` wiring `click`, `double_click`, `right_click`, `hover`, `drag`, `type`, `hotkey`, `scroll`, `open_app` (`os.startfile` or `subprocess.Popen(..., shell=False)`), `focus_window`, `wait`. Optional `on_before_pointer(x, y)` hook so Task 7 can pulse the target ring right before clicking.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_win32_driver.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

Run: `git add open_skydive/driver/ tests/test_win32_driver.py; git commit -m "feat: add PlatformDriver ABC and Windows UIA/capture/SendInput driver"`

---

### Task 6: Agent Controller + Offline SAPI5 TTS & Optional CPU STT

**Files:**
- Create: `open_skydive/voice/__init__.py`, `open_skydive/voice/tts.py`, `open_skydive/voice/stt.py`
- Create: `open_skydive/agent.py`
- Create: `tests/test_agent_loop.py`

**Interfaces:**
- Consumes: `AppConfig`, `HudState`, `Observation`, `Action`, `PlanResponse`, `PrivacyShield`, `AuditLogger`, `evaluate_batch`, `OpenRouterClient`, `PlatformDriver`, `should_escalate_to_vision`, `build_messages`, `parse_plan_response`
- Produces:
  - `OfflineTTS(enabled: bool = True)` with `.speak(text: str) -> None` (runs `pyttsx3` SAPI5 on a daemon thread queue, non-blocking), `.set_enabled(enabled: bool)`, `.stop() -> None`
  - `OptionalVoiceSTT(model_size: str = "tiny.en")` with `.available() -> bool`, `.start_recording() -> None`, `.stop_and_transcribe() -> str` (lazy-imports `sounddevice` + `faster_whisper`, raises `RuntimeError` with clear install hint if missing; never downloads model until user triggers mic)
  - `AgentController(config, driver, router, shield, audit, tts=None, stt=None, on_event=None)`
    - `.run_goal(goal: str, override_budget: bool = False) -> None` (runs on background worker thread; enforces `max_calls_per_task`, `is_window_blocked`, `is_elevated`, guardrails confirm wait, task-scoped kill switch, corner failsafe, mid-batch hash abort, 5-turn rolling session history)
    - `.approve_confirmation() -> None`, `.cancel_confirmation() -> None`
    - `.resume_elevated() -> None`, `.stop() -> None`
    - `.set_text_only(enabled: bool) -> None`, `.set_muted(muted: bool) -> None`, `.clear_session() -> None`
    - Event dict emitted to `on_event(event)`: `{"type": "state"|"step"|"confirm"|"done"|"blocked"|"error"|"budget"|"elevated"|"draft", ...}`

- [ ] **Step 1: Write failing tests in `tests/test_agent_loop.py`**

```python
import threading
import pytest
from open_skydive.agent import AgentController
from open_skydive.config import load_config
from open_skydive.models import HudState, Observation, Rect, UIElement, WindowInfo
from open_skydive.privacy import AuditLogger, PrivacyShield
from open_skydive.voice.stt import OptionalVoiceSTT

class FakeDriver:
    def __init__(self, hashes=None, window=None, elevated=False):
        self.executed = []
        self.armed = False
        self.hashes = list(hashes or ["h1", "h1", "h1"])
        self._window = window or WindowInfo(1, "draft.txt - Notepad", "notepad.exe", Rect(0, 0, 800, 600), is_elevated=elevated)
    def active_window_info(self): return self._window
    def is_elevated(self, hwnd): return self._window.is_elevated
    def observe(self, **kw):
        els = [UIElement(i, "Button", f"B{i}", Rect(0, i*10, 40, i*10+10)) for i in range(1, 10)]
        return Observation(self._window, els, region_hash=self.hashes[0])
    def region_hash(self, rect=None):
        return self.hashes.pop(0) if len(self.hashes) > 1 else self.hashes[0]
    def execute(self, action, elements): self.executed.append(action.type)
    def arm_kill_switch(self, cb, hotkey="F12"): self.armed = True
    def disarm_kill_switch(self): self.armed = False
    def is_corner_failsafe(self): return False

class FakeBudget:
    count = 1
    daily_limit = 50

class FakeRouter:
    def __init__(self, replies):
        self.replies = list(replies)
        self.budget = FakeBudget()
    def chat(self, messages, vision=False, override_budget=False):
        return self.replies.pop(0), "fake/model:free"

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
    assert drv.executed == []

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
    assert any(e["type"] == "confirm" for e in events)

def test_optional_stt_reports_missing_gracefully(monkeypatch):
    stt = OptionalVoiceSTT()
    monkeypatch.setattr(stt, "_can_import", lambda: False)
    assert stt.available() is False
    with pytest.raises(RuntimeError, match="voice"):
        stt.start_recording()
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/test_agent_loop.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `voice/tts.py`, `voice/stt.py`, and `agent.py`**

- `voice/tts.py`: offline `pyttsx3` SAPI5 worker thread reading from `queue.Queue`; never imports any HTTP client.
- `voice/stt.py`: lazy imports `sounddevice` + `faster_whisper` (`WhisperModel("tiny.en", device="cpu", compute_type="int8")`); `_can_import()` checks via `importlib.util.find_spec`; raises `RuntimeError("Optional voice dependencies not installed. Run: pip install -e .[voice]")` if missing.
- `agent.py`: `run_goal_sync` (called by `run_goal` on a daemon thread and directly in tests). Always arms kill switch in `try` and disarms in `finally`. Checks `shield.is_window_blocked` BEFORE calling `driver.observe()`. Pauses with `threading.Event` on `CONFIRM` or elevated window, wakes cleanly on `approve_confirmation()`, `cancel_confirmation()`, `resume_elevated()`, or `stop()`. Stores last `config.session_turn_limit` (5) turns in memory only. After each executed action (when more remain in batch), compares `driver.region_hash()` against pre-action hash/window hwnd; aborts remaining actions if changed unexpectedly.

- [ ] **Step 4: Run tests to verify pass**

Run: `pytest tests/test_agent_loop.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

Run: `git add open_skydive/voice/ open_skydive/agent.py tests/test_agent_loop.py; git commit -m "feat: add agent controller, offline SAPI5 TTS, and optional CPU STT"`

---

### Task 7: Top-Center Fluid WebView2 HUD, Avatar Resolver, Target Overlay & Entrypoint

**Files:**
- Create: `open_skydive/ui/__init__.py`, `open_skydive/ui/target_overlay.py`, `open_skydive/ui/bridge.py`
- Create: `open_skydive/ui/web/hud.html`, `open_skydive/ui/web/hud.css`, `open_skydive/ui/web/hud.js`
- Create: `open_skydive/main.py`
- Create: `tests/test_ui_bridge.py`

**Interfaces:**
- Consumes: `AgentController`, `AppConfig`, `AuditLogger`, `HudState`, `assets/avatars/`
- Produces:
  - `AVATAR_STATES = ("idle", "listening", "thinking", "acting", "confirm", "done", "blocked")`
  - `resolve_avatar_assets(avatar_dir: Path) -> dict[str, str | None]` (priority **`.webp` > `.gif` > `.png`**, returns file URL/data URI or `None` when absent so HUD falls back to inline SVG)
  - `list_avatar_packs(avatars_root: Path) -> list[dict]` (returns `[{"id": name, "label": name.title(), "preview": url_or_none}, ...]` sorted alphabetically for all subdirs in `assets/avatars/`)
  - `TargetOverlay` with `.pulse(x: int, y: int, width: int = 56, height: int = 36, duration_ms: int = 320) -> None` (lightweight Win32 `ctypes` click-through layered window, `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW`, non-blocking daemon thread)
  - `HudBridge(agent: AgentController, avatars_root: Path, audit: AuditLogger, config_path: Path, active_avatar: str = "sakura")` with JS-callable methods: `submit_goal(text)`, `stop()`, `allow_action()`, `cancel_action()`, `resume_elevated()`, `toggle_text_only()`, `toggle_mute()`, `mic_start()`, `mic_stop()`, `get_initial_state()`, `get_recent_audit()`, `clear_session()`, `set_avatar(pack_id: str) -> dict` (validates pack exists, updates `config.json`'s `active_avatar`, returns resolved asset URLs), `quit_app()`.
  - `main()` in `open_skydive/main.py` launching frameless transparent always-on-top `pywebview` window docked **top-center** of primary monitor, wiring `TargetOverlay` to `WindowsDriver.on_before_pointer`, and showing a one-time first-run privacy notice (reminding user to enable ZDR / disable prompt logging at `openrouter.ai/settings/privacy` and cap key limit at \$0).

- [ ] **Step 1: Write failing tests in `tests/test_ui_bridge.py`**

```python
from pathlib import Path
from open_skydive.ui.bridge import AVATAR_STATES, list_avatar_packs, resolve_avatar_assets

def test_resolve_avatar_assets_prefers_animated_webp_then_gif_then_png(tmp_path: Path):
    (tmp_path / "idle.png").write_bytes(b"png")
    (tmp_path / "idle.gif").write_bytes(b"gif")
    (tmp_path / "idle.webp").write_bytes(b"webp")
    (tmp_path / "thinking.png").write_bytes(b"png")
    (tmp_path / "thinking.gif").write_bytes(b"gif")
    (tmp_path / "done.png").write_bytes(b"png")

    resolved = resolve_avatar_assets(tmp_path)
    assert set(resolved.keys()) == set(AVATAR_STATES)
    assert resolved["idle"].endswith("idle.webp")
    assert resolved["thinking"].endswith("thinking.gif")
    assert resolved["done"].endswith("done.png")
    assert resolved["blocked"] is None

def test_list_avatar_packs_discovers_all_subfolders(tmp_path: Path):
    for name in ("sakura", "crimson"):
        d = tmp_path / name
        d.mkdir()
        (d / "idle.png").write_bytes(b"png")
    packs = list_avatar_packs(tmp_path)
    assert [p["id"] for p in packs] == ["crimson", "sakura"]
    assert all(p["preview"].endswith("idle.png") for p in packs)
```

- [ ] **Step 2: Run test to verify failure**

Run: `pytest tests/test_ui_bridge.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `ui/target_overlay.py`, `ui/bridge.py`, `ui/web/{hud.html,hud.css,hud.js}`, and `main.py`**

- Match the approved prototype design exactly:
  - Tiny **top-center** pill (`308x36px` collapsed), draggable, dark frosted glass, expanding **downward** for confirmation drawer (`Allow / Cancel`), elevated-window `Resume / Cancel`, live action log, audit peek, and first-run privacy notice.
  - Companion avatar badge docked left of the tiny pill loading `resolve_avatar_assets(assets/avatars/<active_avatar>)` so `.webp`/`.gif` animated loops play natively with zero CPU bloat; clicking the avatar opens a compact 1-click switcher popover populated by `list_avatar_packs(assets/avatars)`. Rock-steady frame with crisp 180ms opacity-only crossfade and state-colored rim glow.
  - Rotating conic-gradient iridescent Thinking rim, `<canvas>` reactive Listening waveform, emerald step-chip ticker in Acting, amber Confirm/Blocked shield sweep, Done sparkles, `prefers-reduced-motion` compliant, hover gated by `@media (hover: hover) and (pointer: fine)`.
  - Controls inside the tiny pill: `[Mic PTT] [Text input] [Text-Only] [Mute] [X/50]` + click-to-stop when active.

- [ ] **Step 4: Run full test suite & verify imports/UI load**

Run: `pytest -v`
Expected: ALL tests pass across all 7 test files.

Run: `python -c "from open_skydive.main import build_app; print('build_app ok')"`
Expected: `build_app ok` (confirming `pywebview`, `uiautomation`, `mss`, `pyttsx3`, `httpx`, `pillow` are importable).

- [ ] **Step 5: Commit**

Run: `git add open_skydive/ui/ open_skydive/main.py tests/test_ui_bridge.py; git commit -m "feat: add top-center WebView2 fluid HUD, animated avatar resolver, and entrypoint"`

---

## Self-Review Check

- **Spec coverage:** Phased Windows driver abstraction (`PlatformDriver`), tiny `308x36px` top-center WebView2 pill + downward drawer, animated `.webp > .gif > .png` avatar resolver, zero-spend `Decimal` OpenRouter `:free` router + 6h cache + 50 RPD UTC tracker + 8 calls/task cap, UIA-first + Set-of-Marks escalation + 5-action batching + mid-batch hash abort, Privacy & Security Shield (zero telemetry, ZDR first-run notice, window/process blocking, `IsPassword` drop, secret regex scrubbing, active-window-only + `Text-Only` toggle, `logs/audit.jsonl` + wipe-on-exit), task-scoped `F12` + `(0,0)` failsafe, deterministic guardrails + elevated window pause/resume, offline SAPI5 TTS + optional lazy CPU `faster-whisper` PTT review-first — all mapped to Tasks 1–7.
- **Type & signature consistency:** `HudState`, `Rect`, `WindowInfo`, `UIElement`, `Observation`, `Action`, `PlanResponse`, `GuardrailDecision`, `AppConfig`, `PrivacyShield`, `AuditLogger`, `OpenRouterClient`, `PlatformDriver`, `AgentController`, `HudBridge`, `resolve_avatar_assets` match identically across every task's `Interfaces` block.
- **Review Focus coverage:** All 5 failure modes have pinned failing-first tests in Tasks 2, 3, 6, and 7.
