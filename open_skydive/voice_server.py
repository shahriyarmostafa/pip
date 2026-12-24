"""Loopback-only local voice + Skydive computer-use sidecar for Companion Island."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import sys
import threading
import time
from typing import Any
from urllib.parse import quote_plus

from open_skydive.config import load_config
from open_skydive.models import Action
from open_skydive.voice.stt import OptionalVoiceSTT

try:
    import pyttsx3
except ImportError:  # pragma: no cover
    pyttsx3 = None  # type: ignore[assignment]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 17420

_SHELL_WORDS_RE = re.compile(
    r"\b(?:cmd|powershell|pwsh|terminal|bash|wsl|regedit|format|shutdown|restart|delete|remove|rm|exec|script|\.bat|\.ps1|\.vbs|\.exe\s+-)\b",
    re.IGNORECASE,
)

_SAFE_SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "reddit": "https://www.reddit.com",
    "whatsapp": "https://web.whatsapp.com",
    "discord web": "https://discord.com/app",
    "spotify web": "https://open.spotify.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "netflix": "https://www.netflix.com",
    "twitch": "https://www.twitch.tv",
    "linkedin": "https://www.linkedin.com",
    "amazon": "https://www.amazon.com",
    "wikipedia": "https://www.wikipedia.org",
    "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com",
    "drive": "https://drive.google.com",
    "google drive": "https://drive.google.com",
    "docs": "https://docs.google.com",
    "google docs": "https://docs.google.com",
    "tiktok": "https://www.tiktok.com",
    "telegram": "https://web.telegram.org",
}

_SAFE_APPS: dict[str, str] = {
    "notepad": "notepad",
    "note pad": "notepad",
    "calculator": "calculator",
    "calc": "calculator",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "browser": "https://www.google.com",
    "file explorer": "file explorer",
    "explorer": "file explorer",
    "files": "file explorer",
    "settings": "settings",
    "windows settings": "settings",
    "paint": "paint",
    "mspaint": "paint",
    "vs code": "vscode",
    "vscode": "vscode",
    "visual studio code": "vscode",
    "code": "vscode",
    "spotify": "spotify",
    "discord": "discord",
    "task manager": "task manager",
    "snipping tool": "snipping tool",
    "word": "word",
    "excel": "excel",
    "powerpoint": "powerpoint",
}

_OPEN_RE = re.compile(
    r"^(?:please\s+)?(?:open|launch|start|go\s+to|navigate\s+to|visit)\s+(?:up\s+)?(?:the\s+)?(.+?)[.!?]*$",
    re.IGNORECASE,
)
_SEARCH_YT_RE = re.compile(
    r"^(?:please\s+)?(?:search\s+youtube\s+(?:for\s+)?|play\s+)(.+?)(?:\s+on\s+youtube)?[.!?]*$",
    re.IGNORECASE,
)
_SEARCH_WEB_RE = re.compile(
    r"^(?:please\s+)?(?:search(?:\s+for|\s+the\s+web\s+for|\s+google\s+for)?|google)\s+(.+?)[.!?]*$",
    re.IGNORECASE,
)
_DOMAIN_RE = re.compile(r"^(?:https?://)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)(/.*)?$", re.IGNORECASE)


def _open_uri_safe(uri: str, driver: Any) -> None:
    if hasattr(driver, "execute"):
        driver.execute(Action(type="open_app", app=uri), [])
    elif sys.platform == "win32":
        os.startfile(uri)  # noqa: S606


_LEADING_FILLER_RE = re.compile(
    r"^(?:(?:okay|ok|so|hey|hi|hello|um|uh|well|please|now|just|"
    r"can\s+you|could\s+you|would\s+you|will\s+you|"
    r"i\s+want\s+you\s+to|i\s+need\s+you\s+to|go\s+ahead\s+and)[,\s]+)+",
    re.IGNORECASE,
)
_TRAILING_FILLER_RE = re.compile(
    r"(?:[,\s]+(?:okay|ok|please|thanks|thank\s+you|for\s+me|right\s+now|now))+[.!?]*$|[.!?]+$",
    re.IGNORECASE,
)


def _strip_conversational_filler(text: str) -> str:
    clean = (text or "").strip()
    for _ in range(3):
        prev = clean
        clean = _LEADING_FILLER_RE.sub("", clean).strip()
        clean = _TRAILING_FILLER_RE.sub("", clean).strip()
        if clean == prev:
            break
    return clean


def _try_instant_clause(clause: str, driver: Any) -> str | None:
    text = _strip_conversational_filler(clause)
    if not text:
        return None

    m_yt = _SEARCH_YT_RE.match(text)
    if m_yt and ("youtube" in text.lower() or text.lower().startswith("search youtube")):
        query = m_yt.group(1).strip()
        if query:
            _open_uri_safe(f"https://www.youtube.com/results?search_query={quote_plus(query)}", driver)
            return f"Done — I opened YouTube search for “{query}”. What would you like me to do next?"

    m_web = _SEARCH_WEB_RE.match(text)
    if m_web:
        query = m_web.group(1).strip()
        if query:
            _open_uri_safe(f"https://www.google.com/search?q={quote_plus(query)}", driver)
            return f"Done — I'm searching Google for “{query}”. What would you like me to do next?"

    m_open = _OPEN_RE.match(text)
    if m_open:
        target = _strip_conversational_filler(m_open.group(1))
        # Don't intercept compound instructions ("open notepad and type hello").
        if re.search(r"\b(?:and|then)\b", target, re.IGNORECASE):
            return None
        low = target.lower()
        if low in _SAFE_APPS:
            driver.execute(Action(type="open_app", app=_SAFE_APPS[low]), [])
            return f"Done — I just opened {target}. What would you like me to do next?"
        if low in _SAFE_SITES:
            _open_uri_safe(_SAFE_SITES[low], driver)
            return f"Done — I just opened {target}. What would you like me to do next?"
        if _DOMAIN_RE.match(target):
            url = target if target.lower().startswith(("http://", "https://")) else f"https://{target}"
            _open_uri_safe(url, driver)
            return f"Done — I just opened {target}. What would you like me to do next?"

    return None


def try_instant_action(goal: str, driver: Any) -> str | None:
    """Fast-path safe unambiguous desktop actions (apps, known websites, web search) in <50ms."""
    raw = (goal or "").strip()
    if not raw or len(raw) > 240 or _SHELL_WORDS_RE.search(raw):
        return None

    clauses = [part.strip() for part in re.split(r"[.?!;\n]+", raw) if part.strip()]
    candidates = [*reversed(clauses), raw] if len(clauses) > 1 else [raw]
    for candidate in candidates:
        reply = _try_instant_clause(candidate, driver)
        if reply is not None:
            return reply
    return None


class _SpeechRunner:
    """Offline SAPI5 worker exposing accurate speaking state for the voice sidecar."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._speaking = False
        self._engine: Any = None
        self._generation = 0

    @property
    def speaking(self) -> bool:
        with self._lock:
            return self._speaking

    def speak(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned or pyttsx3 is None:
            return
        self.stop()
        with self._lock:
            gen = self._generation
            self._speaking = True

        def _worker() -> None:
            engine = None
            try:
                try:
                    engine = pyttsx3.init("sapi5")
                except Exception:
                    engine = pyttsx3.init()
                with self._lock:
                    if gen != self._generation:
                        return
                    self._engine = engine
                engine.say(cleaned)
                engine.runAndWait()
            except Exception:
                pass
            finally:
                with self._lock:
                    if gen == self._generation:
                        self._speaking = False
                        self._engine = None

        threading.Thread(target=_worker, name="voice-sidecar-tts", daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            self._speaking = False
            engine = self._engine
            self._engine = None
        if engine is not None:
            try:
                engine.stop()
            except Exception:
                pass


class AgentBridgeRuntime:
    """Bridges Companion Island HTTP calls to Open Skydive's full AgentController + safe fast-path."""

    def __init__(self, app_container: Any = None) -> None:
        self._app = app_container
        self._lock = threading.Lock()
        self._run_id = 0
        self._running = False
        self._state = "idle"
        self._steps: list[str] = []
        self._reply = ""
        self._confirm: dict[str, Any] | None = None
        self._done = False
        self._error = ""

    def _ensure_app(self) -> Any:
        if self._app is None:
            from open_skydive.main import build_app

            app = build_app()
            app.agent._on_event = self._on_event
            self._app = app
        return self._app

    @property
    def model_name(self) -> str:
        try:
            app = self._ensure_app()
            cfg = app.config
            if getattr(cfg, "llm_provider", "openrouter") in ("ollama", "hybrid"):
                return str(getattr(cfg, "ollama_model", "gemma4:e2b"))
            return "openrouter:free"
        except Exception:
            return "gemma4:e2b"

    def _on_event(self, evt: dict[str, Any]) -> None:
        etype = evt.get("type")
        with self._lock:
            if etype == "state":
                self._state = str(evt.get("state") or "idle")
            elif etype == "step":
                msg = str(evt.get("speak") or evt.get("message") or evt.get("action") or "").strip()
                if msg.lower().startswith("retrying after invalid json"):
                    return
                if msg and (not self._steps or self._steps[-1] != msg):
                    self._steps.append(msg)
                    self._steps = self._steps[-12:]
            elif etype == "confirm":
                self._confirm = {
                    "type": "confirm",
                    "thought": str(evt.get("thought") or ""),
                    "speak": str(evt.get("speak") or "Confirm proposed action?"),
                    "reasons": list(evt.get("reasons") or []),
                    "actions": list(evt.get("actions") or []),
                }
                self._state = "confirm"
            elif etype == "elevated":
                self._confirm = {
                    "type": "elevated",
                    "thought": "",
                    "speak": str(evt.get("message") or "Elevated window detected — resume?"),
                    "reasons": ["Elevated (Administrator) foreground window"],
                    "actions": [],
                }
                self._state = "confirm"
            elif etype == "blocked":
                self._reply = str(evt.get("reason") or "Blocked on protected window.")
                self._done = True
                self._running = False
                self._confirm = None
                self._state = "blocked"
            elif etype == "budget":
                self._reply = str(evt.get("message") or "Daily free request limit reached.")
                self._done = True
                self._running = False
                self._confirm = None
                self._state = "blocked"
            elif etype == "error":
                self._error = str(evt.get("message") or "Something went wrong.")
                self._done = True
                self._running = False
                self._confirm = None
                self._state = "error"
            elif etype == "done":
                self._reply = str(evt.get("message") or "Done.")
                self._done = True
                self._running = False
                self._confirm = None
                self._state = "idle" if evt.get("aborted") else "done"

    def run(self, goal: str) -> dict[str, Any]:
        clean = (goal or "").strip()
        if not clean:
            return {"ok": False, "error": "Goal cannot be empty."}
        app = self._ensure_app()
        # Instant safe fast-path for unambiguous app/site/search commands.
        try:
            instant = try_instant_action(clean, app.driver)
        except Exception as exc:
            instant = f"Couldn't launch that: {exc}"
        if instant is not None:
            with self._lock:
                self._run_id += 1
                rid = self._run_id
                self._running = False
                self._state = "done"
                self._steps = [instant]
                self._reply = instant
                self._confirm = None
                self._done = True
                self._error = ""
            return {"ok": True, "run_id": rid, "instant_reply": instant}

        with self._lock:
            self._run_id += 1
            rid = self._run_id
            self._running = True
            self._state = "thinking"
            self._steps = []
            self._reply = ""
            self._confirm = None
            self._done = False
            self._error = ""

        app.agent.run_goal(clean)
        return {"ok": True, "run_id": rid, "instant_reply": None}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "run_id": self._run_id,
                "running": self._running,
                "state": self._state,
                "steps": list(self._steps),
                "reply": self._reply,
                "confirm": dict(self._confirm) if self._confirm is not None else None,
                "done": self._done,
                "error": self._error,
            }

    def stop(self) -> dict[str, Any]:
        app = self._ensure_app()
        app.agent.stop()
        with self._lock:
            self._running = False
            self._confirm = None
            self._done = True
            if not self._reply:
                self._reply = "Stopped."
            self._state = "idle"
        return {"ok": True}

    def confirm(self, allow: bool) -> dict[str, Any]:
        app = self._ensure_app()
        with self._lock:
            kind = (self._confirm or {}).get("type", "confirm")
            self._confirm = None
        if allow:
            if kind == "elevated":
                app.agent.resume_elevated()
            else:
                app.agent.approve_confirmation()
        else:
            app.agent.cancel_confirmation()
            app.agent.stop()
        return {"ok": True}

    def resume(self) -> dict[str, Any]:
        app = self._ensure_app()
        with self._lock:
            self._confirm = None
        app.agent.resume_elevated()
        return {"ok": True}


class VoiceRuntime:
    """Coordinates one active microphone recording with silence auto-stop + Whisper + TTS."""

    def __init__(
        self,
        stt: OptionalVoiceSTT,
        tts: _SpeechRunner | None = None,
        silence_seconds: float = 1.6,
        speech_threshold: float = 0.018,
        max_seconds: float = 15.0,
    ) -> None:
        self.stt = stt
        self.tts = tts if tts is not None else _SpeechRunner()
        self._silence_seconds = silence_seconds
        self._speech_threshold = speech_threshold
        self._max_seconds = max_seconds

        self._lock = threading.Lock()
        self._recording = False
        self._transcribing = False
        self._done = False
        self._text = ""
        self._error = ""
        self._session = 0

    def status(self) -> dict[str, Any]:
        with self._lock:
            rec = self._recording
            trans = self._transcribing
            done = self._done
            text = self._text
            err = self._error
        level = self.stt.current_level() if rec else 0.0
        return {
            "recording": rec,
            "transcribing": trans,
            "done": done,
            "level": round(float(level), 4),
            "text": text,
            "error": err,
        }

    def start(self) -> dict[str, Any]:
        if not self.stt.available():
            return {"ok": False, "error": "Voice dependencies not installed."}
        self.cancel()
        self.tts.stop()
        try:
            self.stt.start_recording()
        except Exception as exc:
            msg = str(exc) or "Could not open microphone."
            with self._lock:
                self._recording = False
                self._transcribing = False
                self._done = True
                self._text = ""
                self._error = msg
            return {"ok": False, "error": msg}

        with self._lock:
            self._session += 1
            session = self._session
            self._recording = True
            self._transcribing = False
            self._done = False
            self._text = ""
            self._error = ""

        threading.Thread(
            target=self._watch_silence,
            args=(session,),
            name="voice-sidecar-vad",
            daemon=True,
        ).start()
        return {"ok": True}

    def _watch_silence(self, session: int) -> None:
        started = time.monotonic()
        heard_speech = False
        speech_started = 0.0
        last_loud = started
        while True:
            time.sleep(0.05)
            with self._lock:
                if session != self._session or not self._recording:
                    return
            now = time.monotonic()
            lvl = self.stt.current_level()
            if lvl >= self._speech_threshold * 14.0:
                if not heard_speech:
                    heard_speech = True
                    speech_started = now
                last_loud = now
            done_silence = (
                heard_speech
                and (now - speech_started) >= 0.30
                and (now - last_loud) >= self._silence_seconds
            )
            done_timeout = (now - started) >= self._max_seconds
            if done_silence or done_timeout:
                self._finalize(session)
                return

    def _finalize(self, session: int) -> str:
        with self._lock:
            if session != self._session or not self._recording:
                return self._text
            self._recording = False
            self._transcribing = True

        text = ""
        err = ""
        try:
            text = self.stt.stop_and_transcribe()
        except Exception as exc:
            err = str(exc) or "Transcription failed."

        with self._lock:
            if session == self._session:
                self._transcribing = False
                self._done = True
                self._text = text
                self._error = err
        return text

    def stop_sync(self) -> dict[str, Any]:
        with self._lock:
            session = self._session
            recording = self._recording
            transcribing = self._transcribing
        if recording:
            self._finalize(session)
        elif transcribing:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                with self._lock:
                    if not self._transcribing or session != self._session:
                        break
                time.sleep(0.05)
        st = self.status()
        return {"ok": not bool(st["error"]), "text": st["text"], "error": st["error"]}

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            self._session += 1
            was_rec = self._recording
            self._recording = False
            self._transcribing = False
            self._done = False
            self._text = ""
            self._error = ""
        if was_rec:
            stream = getattr(self.stt, "_stream", None)
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
                self.stt._stream = None
            lock = getattr(self.stt, "_lock", None)
            if lock is not None:
                with lock:
                    self.stt._chunks = []
                    self.stt._level = 0.0
        return {"ok": True}


def make_handler(
    runtime: VoiceRuntime,
    agent_bridge: AgentBridgeRuntime | None = None,
) -> type[BaseHTTPRequestHandler]:
    bridge = agent_bridge if agent_bridge is not None else AgentBridgeRuntime()

    class VoiceHandler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._send_json(200, {"ok": True})

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/health"):
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "stt": runtime.stt.available(),
                        "tts": pyttsx3 is not None,
                        "agent": True,
                        "model": bridge.model_name,
                    },
                )
            elif self.path.startswith("/mic/status"):
                self._send_json(200, runtime.status())
            elif self.path.startswith("/tts/status"):
                self._send_json(200, {"speaking": runtime.tts.speaking})
            elif self.path.startswith("/agent/status"):
                self._send_json(200, bridge.status())
            else:
                self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path.startswith("/mic/start"):
                res = runtime.start()
                self._send_json(200 if res.get("ok") else 500, res)
            elif self.path.startswith("/mic/stop"):
                self._send_json(200, runtime.stop_sync())
            elif self.path.startswith("/mic/cancel"):
                self._send_json(200, runtime.cancel())
            elif self.path.startswith("/tts/speak"):
                body = self._read_json()
                runtime.tts.speak(str(body.get("text") or ""))
                self._send_json(200, {"ok": True})
            elif self.path.startswith("/tts/stop"):
                runtime.tts.stop()
                self._send_json(200, {"ok": True})
            elif self.path.startswith("/agent/run"):
                body = self._read_json()
                res = bridge.run(str(body.get("goal") or ""))
                self._send_json(200 if res.get("ok") else 400, res)
            elif self.path.startswith("/agent/stop"):
                self._send_json(200, bridge.stop())
            elif self.path.startswith("/agent/confirm"):
                body = self._read_json()
                self._send_json(200, bridge.confirm(bool(body.get("allow", False))))
            elif self.path.startswith("/agent/resume"):
                self._send_json(200, bridge.resume())
            else:
                self._send_json(404, {"ok": False, "error": "Not found"})

        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

    return VoiceHandler


def create_server(
    runtime: VoiceRuntime,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    agent_bridge: AgentBridgeRuntime | None = None,
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(runtime, agent_bridge=agent_bridge))


def main(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
    cfg = load_config()
    stt = OptionalVoiceSTT(
        model_size=cfg.stt_model_size,
        device_index=cfg.mic_device_index,
        gain=cfg.mic_gain,
    )
    runtime = VoiceRuntime(stt=stt)
    agent_bridge = AgentBridgeRuntime()
    server = create_server(runtime, host=host, port=port, agent_bridge=agent_bridge)
    print(f"Skydive sidecar listening on http://{host}:{port} (stt={stt.available()}, agent=True)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runtime.cancel()
        runtime.tts.stop()
        server.server_close()


if __name__ == "__main__":
    main()
