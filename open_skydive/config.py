"""Configuration and secret loading for Open Skydive."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
import json
import os
from pathlib import Path
import sys
from typing import Any
import urllib.request

from dotenv import dotenv_values

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent

_DEFAULT_BLOCKED_TITLES = [
    "bitwarden",
    "1password",
    "keepass",
    "lastpass",
    "dashlane",
    "inprivate",
    "incognito",
    "private browsing",
    "credential manager",
    "metamask",
    "phantom wallet",
    "bank",
    "online banking",
]

_DEFAULT_BLOCKED_PROCESSES = [
    "bitwarden.exe",
    "1password.exe",
    "keepass.exe",
    "keepassxc.exe",
    "lastpass.exe",
    "dashlane.exe",
]


@dataclass(slots=True)
class AppConfig:
    """Runtime settings loaded from config.default.json and optional config.json."""

    daily_request_limit: int = 50
    max_calls_per_task: int = 8
    max_actions_per_batch: int = 5
    catalog_cache_ttl_seconds: int = 21600
    session_turn_limit: int = 5
    vision_max_width: int = 1280
    vision_jpeg_quality: int = 70
    uia_max_nodes: int = 120
    vision_min_uia_nodes: int = 8
    kill_switch_hotkey: str = "F12"
    confirm_gate_enabled: bool = True
    vision_enabled: bool = True
    tts_enabled: bool = True
    wipe_logs_on_exit: bool = False
    mic_device_index: int | None = None
    mic_gain: float = 1.0
    stt_model_size: str = "tiny.en"
    auto_listen: bool = True
    auto_submit_voice: bool = True
    llm_provider: str = "openrouter"
    antigravity_model: str = "gemini-helium-low"
    routing_mode: str = "auto"
    pip_profile: str = "live"
    stream_line_commands: bool = False
    guide_mode: bool = False
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "gemma4:e2b"
    active_avatar: str = "sakura"
    text_model_priority: list[str] = field(default_factory=list)
    vision_model_priority: list[str] = field(default_factory=list)
    blocked_window_titles: list[str] = field(default_factory=lambda: list(_DEFAULT_BLOCKED_TITLES))
    blocked_processes: list[str] = field(default_factory=lambda: list(_DEFAULT_BLOCKED_PROCESSES))


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return raw


def get_user_data_dir() -> Path:
    """Return writable data dir: %LOCALAPPDATA%\\Pip when frozen, repo root in dev."""
    if getattr(sys, "frozen", False):
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Pip"
        base.mkdir(parents=True, exist_ok=True)
        return base
    return _PACKAGE_ROOT


def list_ollama_models(base_url: str, timeout: float = 1.2) -> list[str]:
    """Return installed Ollama model names from /api/tags without raising."""
    url = f"{(base_url or 'http://127.0.0.1:11434').rstrip('/')}/api/tags"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = data.get("models") or []
        names: list[str] = []
        for item in models:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                if name:
                    names.append(name)
        return names
    except Exception:
        return []


def auto_pick_ollama_model(base_url: str, configured: str) -> tuple[str, list[str]]:
    """Keep configured model if installed; otherwise pick the best local Ollama model."""
    models = list_ollama_models(base_url)
    clean_cfg = (configured or "").strip()
    if not models:
        return (clean_cfg, [])
    low_map = {m.lower(): m for m in models}
    if clean_cfg:
        if clean_cfg.lower() in low_map:
            return (low_map[clean_cfg.lower()], models)
        if f"{clean_cfg.lower()}:latest" in low_map:
            return (low_map[f"{clean_cfg.lower()}:latest"], models)
    for pref in ("pip-brain-v3", "pip-brain"):
        for m in models:
            if m.lower() == pref or m.lower().startswith(f"{pref}:"):
                return (m, models)
    for substr in ("qwen2.5", "gemma"):
        for m in models:
            if substr in m.lower():
                return (m, models)
    return (models[0], models)


def load_config(base_dir: Path | None = None) -> AppConfig:
    """Load default config and overlay optional user config.json without storing secrets."""
    root = Path(base_dir) if base_dir is not None else get_user_data_dir()
    default_path = root / "config.default.json"
    if not default_path.is_file():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cand = Path(meipass) / "config.default.json"
            if cand.is_file():
                default_path = cand
    if not default_path.is_file():
        default_path = _PACKAGE_ROOT / "config.default.json"

    merged: dict[str, Any] = {}
    merged.update(_read_json_dict(default_path))
    user_cfg = _read_json_dict(root / "config.json")
    merged.update(user_cfg)
    if getattr(sys, "frozen", False) and "llm_provider" not in user_cfg:
        merged["llm_provider"] = "ollama"

    valid_keys = {f.name for f in fields(AppConfig)}
    filtered = {k: v for k, v in merged.items() if k in valid_keys}
    return AppConfig(**filtered)


def load_api_key(base_dir: Path | None = None) -> str:
    """Return OPENROUTER_API_KEY from environment or .env without logging or storing on AppConfig."""
    env_val = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if env_val:
        return env_val

    root = Path(base_dir) if base_dir is not None else _PACKAGE_ROOT
    env_file = root / ".env"
    if not env_file.is_file():
        return ""

    values = dotenv_values(env_file)
    return (values.get("OPENROUTER_API_KEY") or "").strip()
