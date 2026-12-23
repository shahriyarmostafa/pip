"""pywebview JS-Python bridge and avatar asset resolver for Open Skydive."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from open_skydive.agent import AgentController
from open_skydive.models import HudState
from open_skydive.privacy import AuditLogger

AVATAR_STATES: tuple[str, ...] = (
    "idle",
    "listening",
    "thinking",
    "acting",
    "confirm",
    "done",
    "blocked",
)

_AVATAR_EXTENSIONS: tuple[str, ...] = (".webp", ".gif", ".png")
_VOICE_MISSING_MSG = "Optional voice dependencies not installed. Run: pip install -e .[voice]"


def resolve_avatar_assets(avatar_dir: Path) -> dict[str, str | None]:
    """Resolve state asset URLs in priority order: .webp > .gif > .png > None."""
    root = Path(avatar_dir)
    resolved: dict[str, str | None] = {}
    for state in AVATAR_STATES:
        chosen: str | None = None
        for ext in _AVATAR_EXTENSIONS:
            candidate = root / f"{state}{ext}"
            if candidate.is_file():
                chosen = candidate.resolve().as_uri()
                break
        resolved[state] = chosen
    return resolved


def list_avatar_packs(avatars_root: Path) -> list[dict[str, str | None]]:
    """Discover direct child avatar pack folders sorted alphabetically."""
    root = Path(avatars_root)
    if not root.is_dir():
        return []
    packs: list[dict[str, str | None]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        assets = resolve_avatar_assets(entry)
        preview = assets.get("idle") or next((val for val in assets.values() if val), None)
        packs.append(
            {
                "id": entry.name,
                "label": entry.name.replace("_", " ").replace("-", " ").title(),
                "preview": preview,
            }
        )
    return packs


def _update_json_file(path: Path, updates: dict[str, Any]) -> None:
    existing: dict[str, Any] = {}
    if path.is_file():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"Expected JSON object in {path}")
        existing = loaded
    existing.update(updates)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")


class HudBridge:
    """JS-callable API exposed to the zero-bundler WebView2 HUD."""

    def __init__(
        self,
        agent: AgentController,
        avatars_root: Path,
        audit: AuditLogger,
        config_path: Path,
        active_avatar: str = "sakura",
        show_privacy_notice: bool = False,
        state_dir: Path | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        self._agent = agent
        self._avatars_root = Path(avatars_root)
        self._audit = audit
        self._config_path = Path(config_path)
        self._state_dir = Path(state_dir) if state_dir is not None else self._config_path.parent / "state"
        self._on_quit = on_quit
        self._window: Any = None
        self._event_sink: Callable[[dict[str, Any]], None] | None = None
        self._lock = threading.Lock()
        self._text_only = False
        self._muted = not bool(getattr(agent.config, "tts_enabled", True))
        self._show_privacy_notice = bool(show_privacy_notice)
        self._recording = False
        self._active_avatar = self._normalize_initial_avatar(active_avatar)

    def _normalize_initial_avatar(self, requested: str) -> str:
        packs = list_avatar_packs(self._avatars_root)
        valid_ids = {p["id"] for p in packs if p["id"]}
        if requested in valid_ids:
            return requested
        if "sakura" in valid_ids:
            return "sakura"
        if packs and packs[0]["id"]:
            return packs[0]["id"]
        return requested or "sakura"

    def _attach_window(self, window: Any) -> None:
        with self._lock:
            self._window = window

    def attach_window(self, window: Any) -> None:
        """Attach the live pywebview window so Python events can push to JS."""
        self._attach_window(window)

    def set_event_sink(self, sink: Callable[[dict[str, Any]], None] | None) -> None:
        """Attach a native UI callback (e.g., Qt Signal.emit) receiving event dicts."""
        with self._lock:
            self._event_sink = sink

    def push_event(self, event: dict[str, Any]) -> None:
        """Push a structured event dict from AgentController/bridge to the live HUD."""
        with self._lock:
            sink = self._event_sink
            window = self._window
        if sink is not None:
            try:
                sink(event)
            except Exception:
                pass
            return
        if window is None:
            return
        payload = json.dumps(event, ensure_ascii=False)
        try:
            window.evaluate_js(f"window.__onSkydiveEvent && window.__onSkydiveEvent({payload})")
        except Exception:
            pass

    def _budget_snapshot(self) -> tuple[int, int]:
        budget = getattr(self._agent.router, "budget", None)
        count = int(getattr(budget, "count", 0)) if budget is not None else 0
        limit = (
            int(getattr(budget, "daily_limit", self._agent.config.daily_request_limit))
            if budget is not None
            else int(self._agent.config.daily_request_limit)
        )
        return count, limit

    def get_initial_state(self) -> dict[str, Any]:
        """Return initial HUD configuration, avatar URLs, packs, and budget."""
        count, limit = self._budget_snapshot()
        stt = getattr(self._agent, "stt", None)
        voice_available = bool(stt is not None and stt.available())
        return {
            "state": HudState.IDLE.value,
            "text_only": self._text_only,
            "muted": self._muted,
            "count": count,
            "limit": limit,
            "active_avatar": self._active_avatar,
            "avatars": resolve_avatar_assets(self._avatars_root / self._active_avatar),
            "avatar_packs": list_avatar_packs(self._avatars_root),
            "voice_available": voice_available,
            "show_privacy_notice": self._show_privacy_notice,
        }

    def submit_goal(self, text: str) -> dict[str, Any]:
        """Start an agent task for the submitted goal string."""
        clean = (text or "").strip()
        if not clean:
            return {"ok": False, "error": "Goal cannot be empty."}
        self._agent.run_goal(clean)
        return {"ok": True}

    def stop(self) -> dict[str, Any]:
        """Immediately stop any running task."""
        self._agent.stop()
        return {"ok": True}

    def allow_action(self) -> dict[str, Any]:
        """Approve a paused confirmation guardrail gate."""
        self._agent.approve_confirmation()
        return {"ok": True}

    def cancel_action(self) -> dict[str, Any]:
        """Cancel a paused confirmation or elevated-window gate."""
        self._agent.cancel_confirmation()
        self._agent.stop()
        return {"ok": True}

    def resume_elevated(self) -> dict[str, Any]:
        """Resume execution after user acknowledges an elevated foreground window."""
        self._agent.resume_elevated()
        return {"ok": True}

    def toggle_text_only(self) -> dict[str, Any]:
        """Toggle screenshot-free UIA-only mode."""
        self._text_only = not self._text_only
        self._agent.set_text_only(self._text_only)
        return {"ok": True, "text_only": self._text_only}

    def toggle_mute(self) -> dict[str, Any]:
        """Toggle offline SAPI5 speech output."""
        self._muted = not self._muted
        self._agent.set_muted(self._muted)
        return {"ok": True, "muted": self._muted}

    def mic_start(self) -> dict[str, Any]:
        """Start optional local push-to-talk recording when voice extras are installed."""
        stt = getattr(self._agent, "stt", None)
        if stt is None or not stt.available():
            self.push_event({"type": "error", "message": _VOICE_MISSING_MSG})
            return {"ok": False, "error": _VOICE_MISSING_MSG}
        try:
            stt.start_recording()
        except Exception as exc:
            msg = str(exc) or _VOICE_MISSING_MSG
            self.push_event({"type": "error", "message": msg})
            return {"ok": False, "error": msg}
        self._recording = True
        self.push_event({"type": "state", "state": HudState.LISTENING.value})
        return {"ok": True}

    def is_recording(self) -> bool:
        """Return True while the microphone is actively recording."""
        return bool(self._recording)

    def get_mic_level(self) -> float:
        """Return normalized live microphone RMS level in [0.0, 1.0]."""
        if not self._recording:
            return 0.0
        stt = getattr(self._agent, "stt", None)
        if stt is None or not hasattr(stt, "current_level"):
            return 0.0
        try:
            return max(0.0, min(1.0, float(stt.current_level())))
        except Exception:
            return 0.0

    def mic_stop(self) -> dict[str, Any]:
        """Stop recording and transcribe draft text on a background thread."""
        if not self._recording:
            return {"ok": True}
        stt = getattr(self._agent, "stt", None)
        if stt is None or not stt.available():
            self._recording = False
            self.push_event({"type": "state", "state": HudState.IDLE.value})
            return {"ok": False, "error": _VOICE_MISSING_MSG}
        self._recording = False
        self.push_event({"type": "state", "state": HudState.THINKING.value})
        status_msg = "Loading voice model…" if getattr(stt, "_model", None) is None else "Transcribing…"
        self.push_event({"type": "step", "action": "voice", "message": status_msg})

        def _transcribe() -> None:
            try:
                transcript = stt.stop_and_transcribe()
                if transcript:
                    self.push_event({"type": "draft", "text": transcript})
                else:
                    self.push_event(
                        {
                            "type": "error",
                            "message": "Didn't catch that — try speaking a bit louder or check your mic.",
                        }
                    )
            except Exception as exc:
                self.push_event({"type": "error", "message": str(exc)})
            finally:
                self.push_event({"type": "state", "state": HudState.IDLE.value})

        threading.Thread(target=_transcribe, name="open-skydive-stt", daemon=True).start()
        return {"ok": True}

    def get_recent_audit(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent redacted entries from logs/audit.jsonl."""
        return self._audit.recent(limit=max(1, min(100, int(limit))))

    def clear_session(self) -> dict[str, Any]:
        """Clear the in-memory rolling session history."""
        self._agent.clear_session()
        return {"ok": True}

    def dismiss_privacy_notice(self) -> dict[str, Any]:
        """Persist that the user dismissed the first-run privacy notice."""
        self._show_privacy_notice = False
        try:
            _update_json_file(self._state_dir / "ui_state.json", {"privacy_notice_seen": True})
        except OSError:
            pass
        return {"ok": True}

    def set_avatar(self, pack_id: str) -> dict[str, Any]:
        """Validate pack_id against discovered subfolders, persist active_avatar, return URLs."""
        if not isinstance(pack_id, str) or not pack_id or pack_id != pack_id.strip():
            raise ValueError(f"Invalid avatar pack: {pack_id!r}")
        if "/" in pack_id or "\\" in pack_id or ".." in pack_id:
            raise ValueError(f"Invalid avatar pack: {pack_id!r}")

        packs = list_avatar_packs(self._avatars_root)
        valid_ids = {p["id"] for p in packs if p["id"]}
        if pack_id not in valid_ids:
            raise ValueError(f"Unknown avatar pack: {pack_id!r}")

        pack_dir = (self._avatars_root / pack_id).resolve()
        if pack_dir.parent != self._avatars_root.resolve():
            raise ValueError(f"Invalid avatar pack path: {pack_id!r}")

        _update_json_file(self._config_path, {"active_avatar": pack_id})
        self._active_avatar = pack_id
        avatars = resolve_avatar_assets(pack_dir)
        return {
            "ok": True,
            "active_avatar": pack_id,
            "avatars": avatars,
        }

    def resize_window(self, height: int) -> dict[str, Any]:
        """Resize the top-center HUD window height cleanly when drawers open or close."""
        with self._lock:
            window = self._window
        if window is None:
            return {"ok": False}
        clamped_h = max(80, min(460, int(height)))
        try:
            window.resize(396, clamped_h)
        except Exception:
            return {"ok": False}
        return {"ok": True, "height": clamped_h}

    def quit_app(self) -> dict[str, Any]:
        """Stop active work and close the HUD window."""
        self._agent.stop()
        if self._on_quit is not None:
            self._on_quit()
        with self._lock:
            window = self._window
        if window is not None:
            try:
                window.destroy()
            except Exception:
                pass
        return {"ok": True}
