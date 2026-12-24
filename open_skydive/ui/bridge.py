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
        self._auto_listen = bool(getattr(agent.config, "auto_listen", True))
        self._auto_submit_voice = bool(getattr(agent.config, "auto_submit_voice", True))
        self._show_privacy_notice = bool(show_privacy_notice)
        self._recording = False
        self._auto_listening = False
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
        etype = event.get("type")
        if self._auto_listening:
            stt = getattr(self._agent, "stt", None)
            if etype == "state" and event.get("state") in ("thinking", "acting", "confirm"):
                if stt is not None and hasattr(stt, "pause_auto_listen"):
                    try:
                        stt.pause_auto_listen()
                    except Exception:
                        pass
            elif etype in ("done", "error", "blocked"):
                if stt is not None and hasattr(stt, "resume_auto_listen"):
                    def _resume() -> None:
                        if self._auto_listening:
                            try:
                                stt.resume_auto_listen()
                            except Exception:
                                pass
                    t = threading.Timer(0.9, _resume)
                    t.daemon = True
                    t.start()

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
            "auto_listen": self._auto_listen,
            "auto_submit_voice": self._auto_submit_voice,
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
        if not self._recording and not self._auto_listening:
            return 0.0
        stt = getattr(self._agent, "stt", None)
        if stt is None or not hasattr(stt, "current_level"):
            return 0.0
        try:
            return max(0.0, min(1.0, float(stt.current_level())))
        except Exception:
            return 0.0

    def is_auto_listening(self) -> bool:
        """Return True when hands-free auto-listen is currently active."""
        return bool(self._auto_listening)

    def start_auto_listen(self) -> dict[str, Any]:
        """Start continuous hands-free listening with silence auto-stop & auto-submit."""
        stt = getattr(self._agent, "stt", None)
        if stt is None or not stt.available():
            return {"ok": False, "error": _VOICE_MISSING_MSG}

        def _on_speech_start() -> None:
            running = getattr(self._agent, "_running", None)
            if running is not None and running.is_set():
                return
            self.push_event({"type": "state", "state": HudState.LISTENING.value})

        def _on_utterance(audio: Any, rec_rate: int) -> None:
            running = getattr(self._agent, "_running", None)
            if running is not None and running.is_set():
                return
            self.push_event({"type": "state", "state": HudState.THINKING.value})
            status_msg = "Loading voice model…" if getattr(stt, "_model", None) is None else "Transcribing…"
            self.push_event({"type": "step", "action": "voice", "message": status_msg})
            try:
                transcript = stt.transcribe_audio(audio, rec_rate)
            except Exception as exc:
                self.push_event({"type": "error", "message": str(exc)})
                self.push_event({"type": "state", "state": HudState.IDLE.value})
                return

            if not transcript:
                self.push_event({"type": "state", "state": HudState.IDLE.value})
                if self._auto_listening:
                    try:
                        stt.resume_auto_listen()
                    except Exception:
                        pass
                return

            if self._auto_submit_voice:
                self.push_event({"type": "voice_submitted", "text": transcript})
                self._agent.run_goal(transcript)
            else:
                self.push_event({"type": "draft", "text": transcript})
                self.push_event({"type": "state", "state": HudState.IDLE.value})
                if self._auto_listening:
                    try:
                        stt.resume_auto_listen()
                    except Exception:
                        pass

        try:
            stt.start_auto_listen(_on_speech_start, _on_utterance)
        except Exception as exc:
            msg = str(exc) or _VOICE_MISSING_MSG
            self._auto_listening = False
            self.push_event({"type": "error", "message": msg})
            return {"ok": False, "error": msg}
        self._auto_listening = True
        return {"ok": True}

    def stop_auto_listen(self) -> dict[str, Any]:
        """Stop continuous hands-free listening stream if running."""
        self._auto_listening = False
        stt = getattr(self._agent, "stt", None)
        if stt is not None and hasattr(stt, "stop_auto_listen"):
            try:
                stt.stop_auto_listen()
            except Exception:
                pass
        return {"ok": True}

    def list_mic_devices(self) -> list[dict[str, Any]]:
        """List available microphone input devices for the Control Center."""
        stt = getattr(self._agent, "stt", None)
        if stt is None or not hasattr(stt, "list_input_devices"):
            return [{"index": None, "name": "System Default", "samplerate": 16000, "channels": 1}]
        try:
            return list(stt.list_input_devices())
        except Exception:
            return [{"index": None, "name": "System Default", "samplerate": 16000, "channels": 1}]

    def start_mic_monitor(self) -> dict[str, Any]:
        """Start lightweight mic level monitoring without buffering audio."""
        stt = getattr(self._agent, "stt", None)
        if stt is None or not stt.available():
            return {"ok": False, "error": _VOICE_MISSING_MSG}
        try:
            stt.start_monitor()
        except Exception as exc:
            return {"ok": False, "error": str(exc) or _VOICE_MISSING_MSG}
        return {"ok": True}

    def stop_mic_monitor(self) -> dict[str, Any]:
        """Stop live mic level monitoring if active."""
        stt = getattr(self._agent, "stt", None)
        if stt is not None and hasattr(stt, "stop_monitor"):
            try:
                stt.stop_monitor()
            except Exception:
                pass
        return {"ok": True}

    def get_monitor_level(self) -> float:
        """Return normalized live monitor RMS level in [0.0, 1.0]."""
        stt = getattr(self._agent, "stt", None)
        if stt is None or not hasattr(stt, "monitor_level"):
            return 0.0
        try:
            return max(0.0, min(1.0, float(stt.monitor_level())))
        except Exception:
            return 0.0

    def test_tts(self, text: str = "Open Skydive voice check. Everything is ready.") -> dict[str, Any]:
        """Speak a short offline voice test line via local SAPI5 TTS."""
        tts = getattr(self._agent, "tts", None)
        if tts is None:
            return {"ok": False, "error": "TTS engine unavailable."}
        try:
            tts.speak(text)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def list_ollama_models(self) -> list[str]:
        """Return locally installed Ollama models from loopback 127.0.0.1."""
        router = getattr(self._agent, "router", None)
        if router is None or not hasattr(router, "list_ollama_models"):
            return []
        try:
            return list(router.list_ollama_models())
        except Exception:
            return []

    def get_model_catalog(self, force_refresh: bool = False) -> dict[str, Any]:
        """Return free OpenRouter text and vision model pools."""
        router = getattr(self._agent, "router", None)
        if router is None or not hasattr(router, "refresh_catalog"):
            return {"ok": False, "error": "Router unavailable.", "text_models": [], "vision_models": []}
        try:
            text_free, vision_free = router.refresh_catalog(force=bool(force_refresh))
            return {
                "ok": True,
                "text_models": list(text_free),
                "vision_models": list(vision_free),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc), "text_models": [], "vision_models": []}

    def get_settings(self) -> dict[str, Any]:
        """Return current runtime settings and budget snapshot for the Control Center."""
        cfg = self._agent.config
        count, limit = self._budget_snapshot()
        return {
            "mic_device_index": getattr(cfg, "mic_device_index", None),
            "mic_gain": float(getattr(cfg, "mic_gain", 1.0)),
            "stt_model_size": str(getattr(cfg, "stt_model_size", "tiny.en")),
            "auto_listen": self._auto_listen,
            "auto_submit_voice": self._auto_submit_voice,
            "text_only": self._text_only,
            "muted": self._muted,
            "confirm_gate_enabled": bool(getattr(cfg, "confirm_gate_enabled", True)),
            "vision_enabled": bool(getattr(cfg, "vision_enabled", True)),
            "wipe_logs_on_exit": bool(getattr(cfg, "wipe_logs_on_exit", False)),
            "daily_request_limit": int(getattr(cfg, "daily_request_limit", 50)),
            "max_calls_per_task": int(getattr(cfg, "max_calls_per_task", 8)),
            "session_turn_limit": int(getattr(cfg, "session_turn_limit", 5)),
            "active_avatar": self._active_avatar,
            "llm_provider": str(getattr(cfg, "llm_provider", "openrouter")),
            "ollama_base_url": str(getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")),
            "ollama_model": str(getattr(cfg, "ollama_model", "gemma4:e2b")),
            "text_model_priority": list(getattr(cfg, "text_model_priority", [])),
            "vision_model_priority": list(getattr(cfg, "vision_model_priority", [])),
            "blocked_processes": list(getattr(cfg, "blocked_processes", [])),
            "blocked_window_titles": list(getattr(cfg, "blocked_window_titles", [])),
            "count": count,
            "limit": limit,
        }

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Validate, apply, persist, and broadcast Control Center setting updates."""
        if not isinstance(updates, dict):
            raise ValueError("Settings updates must be a dict")

        cfg = self._agent.config
        stt = getattr(self._agent, "stt", None)
        persist: dict[str, Any] = {}
        stt_kwargs: dict[str, Any] = {}

        if "mic_device_index" in updates:
            val = updates["mic_device_index"]
            idx = None if val is None else int(val)
            cfg.mic_device_index = idx
            persist["mic_device_index"] = idx
            stt_kwargs["device_index"] = idx

        if "mic_gain" in updates:
            gain = max(0.2, min(4.0, round(float(updates["mic_gain"]), 2)))
            cfg.mic_gain = gain
            persist["mic_gain"] = gain
            stt_kwargs["gain"] = gain

        if "stt_model_size" in updates:
            model_size = str(updates["stt_model_size"]).strip()
            if model_size:
                cfg.stt_model_size = model_size
                persist["stt_model_size"] = model_size
                stt_kwargs["model_size"] = model_size

        if "auto_listen" in updates:
            self._auto_listen = bool(updates["auto_listen"])
            cfg.auto_listen = self._auto_listen
            persist["auto_listen"] = self._auto_listen
            if self._auto_listen:
                self.start_auto_listen()
            else:
                self.stop_auto_listen()

        if "auto_submit_voice" in updates:
            self._auto_submit_voice = bool(updates["auto_submit_voice"])
            cfg.auto_submit_voice = self._auto_submit_voice
            persist["auto_submit_voice"] = self._auto_submit_voice

        if stt_kwargs and stt is not None and hasattr(stt, "configure"):
            stt.configure(**stt_kwargs)

        if "text_only" in updates:
            self._text_only = bool(updates["text_only"])
            self._agent.set_text_only(self._text_only)

        if "muted" in updates:
            self._muted = bool(updates["muted"])
            cfg.tts_enabled = not self._muted
            persist["tts_enabled"] = cfg.tts_enabled
            self._agent.set_muted(self._muted)

        if "confirm_gate_enabled" in updates:
            cfg.confirm_gate_enabled = bool(updates["confirm_gate_enabled"])
            persist["confirm_gate_enabled"] = cfg.confirm_gate_enabled

        if "vision_enabled" in updates:
            cfg.vision_enabled = bool(updates["vision_enabled"])
            persist["vision_enabled"] = cfg.vision_enabled

        if "wipe_logs_on_exit" in updates:
            wipe = bool(updates["wipe_logs_on_exit"])
            cfg.wipe_logs_on_exit = wipe
            persist["wipe_logs_on_exit"] = wipe
            if hasattr(self._audit, "_wipe_on_exit"):
                self._audit._wipe_on_exit = wipe

        if "daily_request_limit" in updates:
            lim = max(1, min(1000, int(updates["daily_request_limit"])))
            cfg.daily_request_limit = lim
            persist["daily_request_limit"] = lim
            budget = getattr(self._agent.router, "budget", None)
            if budget is not None:
                budget.daily_limit = lim

        if "max_calls_per_task" in updates:
            mc = max(1, min(50, int(updates["max_calls_per_task"])))
            cfg.max_calls_per_task = mc
            persist["max_calls_per_task"] = mc

        if "session_turn_limit" in updates:
            st = max(0, min(30, int(updates["session_turn_limit"])))
            cfg.session_turn_limit = st
            persist["session_turn_limit"] = st

        if "llm_provider" in updates:
            prov = str(updates["llm_provider"]).strip().lower()
            if prov in ("ollama", "hybrid", "openrouter"):
                cfg.llm_provider = prov
                persist["llm_provider"] = prov

        if "ollama_model" in updates:
            om = str(updates["ollama_model"]).strip()
            if om:
                cfg.ollama_model = om
                persist["ollama_model"] = om

        if "ollama_base_url" in updates:
            url = str(updates["ollama_base_url"]).strip().rstrip("/")
            if url:
                cfg.ollama_base_url = url
                persist["ollama_base_url"] = url

        if "text_model_priority" in updates and isinstance(updates["text_model_priority"], list):
            clean = [str(m).strip() for m in updates["text_model_priority"] if str(m).strip()]
            cfg.text_model_priority = clean
            persist["text_model_priority"] = clean

        if "vision_model_priority" in updates and isinstance(updates["vision_model_priority"], list):
            clean = [str(m).strip() for m in updates["vision_model_priority"] if str(m).strip()]
            cfg.vision_model_priority = clean
            persist["vision_model_priority"] = clean

        if persist:
            _update_json_file(self._config_path, persist)

        settings = self.get_settings()
        count, limit = self._budget_snapshot()
        self.push_event({"type": "settings", "settings": settings, "count": count, "limit": limit})
        return {"ok": True, "settings": settings}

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
                    if self._auto_submit_voice:
                        self.push_event({"type": "voice_submitted", "text": transcript})
                        self._agent.run_goal(transcript)
                        return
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
