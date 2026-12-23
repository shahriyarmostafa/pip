"""Privacy shield, PII/secret redaction, and local JSONL audit logging."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from open_skydive.config import AppConfig
from open_skydive.models import UIElement, WindowInfo

_REDACTION_MARKER = "[REDACTED]"

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-or-[A-Za-z0-9_-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"ghp_[A-Za-z0-9]{12,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"),
    re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)"),
)

_ENV_SECRET_RE = re.compile(
    r'(?i)\b([A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASS)[A-Z0-9_]*)(\s*=\s*)(?:"[^"]*"|\'[^\']*\'|[^\s]+)'
)


class PrivacyShield:
    """Blocks sensitive windows and scrubs secrets before egress or logging."""

    def __init__(self, config: AppConfig, api_key: str = "") -> None:
        self._blocked_titles = [t.strip().lower() for t in config.blocked_window_titles if t.strip()]
        self._blocked_processes = {p.strip().lower() for p in config.blocked_processes if p.strip()}
        self._api_key = api_key.strip()

    def is_window_blocked(self, window: WindowInfo) -> str | None:
        """Return a block reason if the window matches a sensitive process or title."""
        proc_raw = window.process_name.strip().lower()
        proc_base = Path(proc_raw).name if proc_raw else ""
        if proc_raw in self._blocked_processes or proc_base in self._blocked_processes:
            return f"Blocked process: {window.process_name}"

        title_lower = window.title.lower()
        for pattern in self._blocked_titles:
            if pattern in title_lower:
                return f"Blocked window title: {pattern}"
        return None

    def redact_text(self, text: str) -> str:
        """Scrub API keys, tokens, JWTs, payment card numbers, and .env secrets."""
        if not text:
            return text

        cleaned = text
        if self._api_key:
            cleaned = cleaned.replace(self._api_key, _REDACTION_MARKER)

        for pattern in _SECRET_PATTERNS:
            cleaned = pattern.sub(_REDACTION_MARKER, cleaned)

        cleaned = _ENV_SECRET_RE.sub(rf"\1\2{_REDACTION_MARKER}", cleaned)
        return cleaned

    def filter_elements(self, elements: list[UIElement]) -> list[UIElement]:
        """Return new UIElement instances with password values dropped and text redacted."""
        filtered: list[UIElement] = []
        for el in elements:
            new_value = "" if el.is_password else self.redact_text(el.value)
            filtered.append(
                replace(
                    el,
                    name=self.redact_text(el.name),
                    state=self.redact_text(el.state),
                    value=new_value,
                )
            )
        return filtered


class AuditLogger:
    """Append-only local JSONL logger with automatic secret redaction."""

    def __init__(self, log_path: Path, shield: PrivacyShield, wipe_on_exit: bool = False) -> None:
        self._log_path = Path(log_path)
        self._shield = shield
        self._wipe_on_exit = wipe_on_exit

    def _scrub(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._shield.redact_text(value)
        if isinstance(value, dict):
            return {
                (self._shield.redact_text(k) if isinstance(k, str) else k): self._scrub(v)
                for k, v in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self._scrub(item) for item in value]
        return value

    def record(self, event: dict[str, Any]) -> None:
        """Redact and append a structured audit event as one JSON line."""
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        scrubbed = self._scrub(event)
        with self._log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(scrubbed, ensure_ascii=False) + "\n")

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return up to the most recent `limit` logged events."""
        if limit <= 0 or not self._log_path.is_file():
            return []
        lines = [line for line in self._log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [json.loads(line) for line in lines[-limit:]]

    def close(self) -> None:
        """Delete the local audit log when configured with wipe_on_exit."""
        if self._wipe_on_exit:
            self._log_path.unlink(missing_ok=True)
