"""Deterministic local action guardrails evaluated before execution."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from open_skydive.models import Action, GuardrailDecision, UIElement

_SHELL_EXECUTABLES = frozenset({"cmd", "powershell", "pwsh", "wt", "bash", "wsl", "regedit"})
_SCRIPT_EXTENSIONS = frozenset({".ps1", ".bat", ".cmd", ".com", ".vbs", ".js", ".hta"})
_ENV_VAR_REF_RE = re.compile(r"%[^%\s]+%")

_DANGEROUS_HOTKEYS: tuple[frozenset[str], ...] = (
    frozenset({"win", "r"}),
    frozenset({"ctrl", "alt", "delete"}),
    frozenset({"alt", "f4"}),
    frozenset({"shift", "delete"}),
)

_KEY_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "menu": "alt",
    "lalt": "alt",
    "ralt": "alt",
    "lshift": "shift",
    "rshift": "shift",
    "windows": "win",
    "super": "win",
    "meta": "win",
    "lwin": "win",
    "rwin": "win",
    "del": "delete",
}

_RISKY_LABEL_RE = re.compile(
    r"\b(delete|remove|send|submit|publish|post|pay|buy|purchase|checkout|transfer|format|uninstall)\b",
    re.IGNORECASE,
)

_CLICK_ACTION_TYPES = frozenset({"click", "double_click", "right_click", "drag"})

_NON_DESTRUCTIVE_GOAL_RE = re.compile(
    r"\b(?:scroll|move|hover|read|look|find|unmute|mute|pause|play|volume|louder|quieter|"
    r"open|launch|start|switch|focus|show|maximize|minimize|type|write|copy|paste|save|"
    r"search|navigate|zoom|refresh|reload|snap)\b",
    re.IGNORECASE,
)
_DESTRUCTIVE_INTENT_RE = re.compile(
    r"\b(?:close|quit|exit|delete|remove|kill|shut\s*down|clear)\b",
    re.IGNORECASE,
)
_ACCIDENTAL_HOTKEYS: tuple[frozenset[str], ...] = (
    frozenset({"ctrl", "w"}),
    frozenset({"alt", "f4"}),
    frozenset({"shift", "delete"}),
    frozenset({"delete"}),
)


def check_goal_action_mismatch(goal: str, actions: list[Action]) -> str | None:
    """Block accidental destructive actions when the goal is strictly non-destructive."""
    clean = (goal or "").strip()
    if not clean or not _NON_DESTRUCTIVE_GOAL_RE.search(clean) or _DESTRUCTIVE_INTENT_RE.search(clean):
        return None
    for action in actions:
        if action.type == "close_window":
            return f"close_window does not match goal '{clean}'"
        if action.type == "hotkey":
            combo = _normalize_hotkey(action.keys)
            for bad in _ACCIDENTAL_HOTKEYS:
                if bad.issubset(combo):
                    return f"hotkey {'+'.join(sorted(combo))} does not match goal '{clean}'"
    return None


def _normalize_hotkey(keys: list[str] | None) -> frozenset[str]:
    if not keys:
        return frozenset()
    normalized = set()
    for key in keys:
        token = key.strip().lower()
        normalized.add(_KEY_ALIASES.get(token, token))
    return frozenset(normalized)


def _check_open_app(app: str | None) -> str | None:
    raw = (app or "").strip()
    if not raw:
        return None
    if any(token in raw for token in ("&", "|", ";", "`", "$(")):
        return f"Shell metacharacters in app launch require confirmation: {raw}"
    if _ENV_VAR_REF_RE.search(raw):
        return f"Environment variable reference in app launch requires confirmation: {raw}"
    try:
        parts = shlex.split(raw, posix=False)
    except ValueError:
        return f"Malformed app launch command requires confirmation: {raw}"
    if not parts:
        return None
    exe_path = Path(parts[0].strip("\"'"))
    exe_name = exe_path.name.lower()
    if exe_path.suffix.lower() in _SCRIPT_EXTENSIONS:
        return f"Script launch requires confirmation: {raw}"
    stem = exe_name[:-4] if exe_name.endswith(".exe") else exe_name
    if stem in _SHELL_EXECUTABLES:
        return f"Shell or registry launch requires confirmation: {raw}"
    if len(parts) > 1:
        return f"Application launch with arguments requires confirmation: {raw}"
    return None


def evaluate_batch(
    actions: list[Action],
    elements: list[UIElement],
    model_requires_confirm: bool,
    confirm_gate_enabled: bool = True,
) -> GuardrailDecision:
    """Evaluate proposed actions against deterministic local safety policies."""
    reasons: list[str] = []
    elements_by_id = {el.id: el for el in elements}

    if confirm_gate_enabled and model_requires_confirm:
        reasons.append("Planner flagged batch as requiring confirmation")

    for action in actions:
        if action.type == "hotkey":
            combo = _normalize_hotkey(action.keys)
            if any(d.issubset(combo) for d in _DANGEROUS_HOTKEYS):
                reasons.append(f"Dangerous hotkey requires confirmation: {'+'.join(sorted(combo))}")

        elif action.type == "open_app":
            app_reason = _check_open_app(action.app)
            if app_reason:
                reasons.append(app_reason)

        elif confirm_gate_enabled and action.type == "close_window":
            reasons.append(
                f"Closing entire window ({action.window_title or 'active window'}) requires confirmation"
            )

        elif confirm_gate_enabled and action.type in _CLICK_ACTION_TYPES and action.target_id is not None:
            target = elements_by_id.get(action.target_id)
            if target is not None:
                match = _RISKY_LABEL_RE.search(target.name)
                if match:
                    reasons.append(f"Risky target label '{target.name}' (matched '{match.group(1).lower()}')")

    return GuardrailDecision(
        requires_confirm=bool(reasons),
        reasons=reasons,
        hard_block=False,
    )
