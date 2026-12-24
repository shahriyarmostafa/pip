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
from urllib.parse import parse_qs, quote_plus, urlparse

from open_skydive.config import load_config
from open_skydive.driver import win32_uia
from open_skydive.driver.windows import WindowsDriver, prewarm_start_apps, resolve_start_app
from open_skydive.models import Action
from open_skydive.voice.stt import OptionalVoiceSTT

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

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


_SPOTIFY_PLAY_RE = re.compile(
    r"^(?:open|launch|start)\s+spotify\s+and\s+play(?:\s+(.+))?$",
    re.IGNORECASE,
)
_YT_OPEN_AND_RE = re.compile(
    r"^(?:open|launch|go\s+to)\s+youtube\s+and\s+(?:search(?:\s+for)?|play)\s+(.+)$",
    re.IGNORECASE,
)
_FOCUS_RE = re.compile(r"^(?:switch\s+to|focus(?:\s+on)?|bring\s+up)\s+(.+)$", re.IGNORECASE)
_TYPE_RE = re.compile(r"^type\s+(.+)$", re.IGNORECASE)
_DESKTOP_GOAL_RE = re.compile(
    r"\b(?:click|tap|double\s+click|right\s+click|hover|drag|type|write\s+into|press|hotkey|shortcut|"
    r"open|launch|start|close|quit|minimize|maximize|switch|focus|scroll|play|pause|resume|volume|"
    r"mute|unmute|tab|window|screen|desktop|button|link|menu|search|go\s+to|navigate|visit|folder|"
    r"file|app|browser|chrome|edge|youtube|spotify|whatsapp|discord|notepad|screenshot|copy|paste|"
    r"save|undo|submit|select|next\s+song|next\s+track|previous\s+song|prev\s+track|skip\s+song|"
    r"refresh|reload|go\s+back|louder|quieter)\b",
    re.IGNORECASE,
)
_GENERIC_MUSIC_WORDS = frozenset({"music", "some music", "song", "songs", "a song", "something", "my music"})


def _is_desktop_goal(goal: str) -> bool:
    return bool(_DESKTOP_GOAL_RE.search((goal or "").strip()))


def _focus_target_desktop(driver: Any) -> None:
    if hasattr(driver, "focus_last_desktop_window"):
        try:
            driver.focus_last_desktop_window()
        except Exception:
            pass


_MINIMIZE_RE = re.compile(r"^minimize(?:\s+the)?(?:\s+(.+))?$", re.IGNORECASE)
_MAXIMIZE_RE = re.compile(r"^maximize(?:\s+the)?(?:\s+(.+))?$", re.IGNORECASE)
_CHAIN_SPLIT_RE = re.compile(r"\s+(?:and\s+then|then|and|or)\s+", re.IGNORECASE)
_PRONOUNS = frozenset({"", "it", "that", "this", "window", "the window", "that window", "this window", "app"})


def _resolve_pronoun_target(raw_target: str, last_target: list[str] | None) -> str | None:
    cleaned = _strip_conversational_filler(raw_target or "")
    low = cleaned.lower()
    if low in _PRONOUNS:
        return last_target[0] if (last_target and last_target[0]) else None
    if last_target is not None:
        last_target[0] = cleaned
    return cleaned


def _try_instant_clause(clause: str, driver: Any, last_target: list[str] | None = None) -> str | None:
    text = _strip_conversational_filler(clause)
    if not text:
        return None
    low_full = text.lower()
    if re.fullmatch(r"(?:open|launch|start|go\s+to|visit)", low_full):
        return "What would you like me to open?"

    # Compound fast-path: Open Spotify and play music / song
    m_sp = _SPOTIFY_PLAY_RE.match(text)
    if m_sp:
        raw_q = _strip_conversational_filler(m_sp.group(1) or "")
        if raw_q and raw_q.lower() not in _GENERIC_MUSIC_WORDS:
            _open_uri_safe(f"spotify:search:{quote_plus(raw_q)}", driver)
            return f"Done — I opened Spotify and searched for “{raw_q}”. What would you like me to do next?"
        driver.execute(Action(type="open_app", app="spotify"), [])
        time.sleep(1.5)
        driver.execute(Action(type="hotkey", keys=["media_play_pause"]), [])
        return "Done — I opened Spotify and hit play. What would you like me to do next?"

    # Compound fast-path: Open YouTube and search/play <query>
    m_yt_open = _YT_OPEN_AND_RE.match(text)
    if m_yt_open:
        query = _strip_conversational_filler(m_yt_open.group(1))
        if query:
            _open_uri_safe(f"https://www.youtube.com/results?search_query={quote_plus(query)}", driver)
            return f"Done — I opened YouTube search for “{query}”. What would you like me to do next?"

    # Media & volume instant controls
    if low_full in ("play music", "resume music", "pause", "pause music", "play pause", "resume"):
        driver.execute(Action(type="hotkey", keys=["media_play_pause"]), [])
        return "Done — toggled playback."
    if low_full in ("next song", "next track", "skip song", "skip track"):
        driver.execute(Action(type="hotkey", keys=["media_next"]), [])
        return "Done — skipped to the next track."
    if low_full in ("previous song", "previous track", "last song", "prev track"):
        driver.execute(Action(type="hotkey", keys=["media_prev"]), [])
        return "Done — went back to the previous track."
    if low_full in ("mute", "unmute", "toggle mute"):
        driver.execute(Action(type="hotkey", keys=["volume_mute"]), [])
        return "Done — toggled mute."
    if low_full in ("volume up", "turn volume up", "louder", "increase volume"):
        for _ in range(4):
            driver.execute(Action(type="hotkey", keys=["volume_up"]), [])
        return "Done — turned the volume up."
    if low_full in ("volume down", "turn volume down", "quieter", "lower volume", "decrease volume"):
        for _ in range(4):
            driver.execute(Action(type="hotkey", keys=["volume_down"]), [])
        return "Done — turned the volume down."

    # Desktop / browser / window instant controls
    m_min = _MINIMIZE_RE.match(text)
    if m_min:
        raw_t = (m_min.group(1) or "").strip()
        if not re.search(r"\b(?:and|then)\b", raw_t, re.IGNORECASE):
            target = _resolve_pronoun_target(raw_t, last_target)
            if low_full == "minimize all":
                driver.execute(Action(type="hotkey", keys=["win", "d"]), [])
                return "Done — showing desktop."
            driver.execute(Action(type="minimize_window", window_title=target), [])
            label = target or "active window"
            return f"Done — minimized {label}."

    m_max = _MAXIMIZE_RE.match(text)
    if m_max:
        raw_t = (m_max.group(1) or "").strip()
        if not re.search(r"\b(?:and|then)\b", raw_t, re.IGNORECASE):
            target = _resolve_pronoun_target(raw_t, last_target)
            driver.execute(Action(type="maximize_window", window_title=target), [])
            label = target or "active window"
            return f"Done — maximized {label}."

    if low_full in ("show desktop", "go to desktop", "minimize all"):
        driver.execute(Action(type="hotkey", keys=["win", "d"]), [])
        return "Done — showing desktop."
    if low_full in ("new tab", "open new tab"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "t"]), [])
        return "Done — opened a new tab."
    if low_full in ("close tab",):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "w"]), [])
        return "Done — closed the tab."
    if low_full in ("refresh", "reload", "refresh page", "reload page"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "r"]), [])
        return "Done — refreshed."
    if low_full in ("go back",):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["alt", "left"]), [])
        return "Done — went back."
    if low_full in ("scroll down",):
        _focus_target_desktop(driver)
        driver.execute(Action(type="scroll", direction="down", amount=5), [])
        return "Done — scrolled down."
    if low_full in ("scroll up",):
        _focus_target_desktop(driver)
        driver.execute(Action(type="scroll", direction="up", amount=5), [])
        return "Done — scrolled up."
    if low_full in ("take a screenshot", "screenshot"):
        driver.execute(Action(type="hotkey", keys=["win", "shift", "s"]), [])
        return "Done — screenshot snip opened."
    if low_full == "copy":
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "c"]), [])
        return "Done — copied."
    if low_full == "paste":
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "v"]), [])
        return "Done — pasted."
    if low_full == "undo":
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "z"]), [])
        return "Done — undone."
    if low_full == "save":
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "s"]), [])
        return "Done — saved."

    m_focus = _FOCUS_RE.match(text)
    if m_focus:
        win_name = _strip_conversational_filler(m_focus.group(1))
        if win_name:
            driver.execute(Action(type="focus_window", window_title=win_name), [])
            return f"Done — switched to {win_name}."

    m_type = _TYPE_RE.match(text)
    if m_type:
        payload = m_type.group(1).strip()
        if payload:
            _focus_target_desktop(driver)
            driver.execute(Action(type="type", text=payload), [])
            return f"Done — typed “{payload}”."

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
            if last_target is not None:
                last_target[0] = target
            if isinstance(driver, WindowsDriver) and sys.platform == "win32":
                existing = win32_uia.find_desktop_window(target)
                if existing is not None:
                    win32_uia.focus_hwnd_reliable(existing.hwnd)
                    return f"Done — brought {target} to the front."
            driver.execute(Action(type="open_app", app=_SAFE_APPS[low]), [])
            return f"Done — I just opened {target}. What would you like me to do next?"
        if low in _SAFE_SITES:
            if last_target is not None:
                last_target[0] = target
            _open_uri_safe(_SAFE_SITES[low], driver)
            return f"Done — I just opened {target}. What would you like me to do next?"
        if _DOMAIN_RE.match(target):
            if last_target is not None:
                last_target[0] = target
            url = target if target.lower().startswith(("http://", "https://")) else f"https://{target}"
            _open_uri_safe(url, driver)
            return f"Done — I just opened {target}. What would you like me to do next?"
        hit = resolve_start_app(target)
        if hit is not None:
            if last_target is not None:
                last_target[0] = hit[0]
            if isinstance(driver, WindowsDriver) and sys.platform == "win32":
                existing = win32_uia.find_desktop_window(hit[0])
                if existing is not None:
                    win32_uia.focus_hwnd_reliable(existing.hwnd)
                    return f"Done — brought {hit[0]} to the front."
            driver.execute(Action(type="open_app", app=target), [])
            return f"Done — I just opened {hit[0]}. What would you like me to do next?"

    return None


def _is_chainable_clause(clause: str) -> bool:
    text = _strip_conversational_filler(clause)
    if not text:
        return False
    low = text.lower()
    if low.startswith(("type ", "write ")):
        return False
    if _MINIMIZE_RE.match(text) or _MAXIMIZE_RE.match(text) or _FOCUS_RE.match(text) or _OPEN_RE.match(text):
        return True
    if low in (
        "play music", "resume music", "pause", "pause music", "play pause", "resume",
        "next song", "next track", "skip song", "skip track",
        "previous song", "previous track", "last song", "prev track",
        "mute", "unmute", "toggle mute", "volume up", "volume down",
        "show desktop", "go to desktop", "minimize all", "new tab", "close tab",
        "refresh", "reload", "go back", "scroll down", "scroll up",
    ):
        return True
    return False


def try_instant_action(goal: str, driver: Any) -> str | None:
    """Fast-path safe unambiguous desktop actions (apps, window min/max, chains, media) in <50ms."""
    raw = (goal or "").strip()
    if not raw or len(raw) > 240 or _SHELL_WORDS_RE.search(raw):
        return None

    # Compound safe window/app/media chain (e.g. "minimize Antigravity and then open Edge or maximize that").
    # Never intercept "open notepad and type hi" (kept for AgentController).
    chain_raw = _strip_conversational_filler(raw)
    if _CHAIN_SPLIT_RE.search(chain_raw) and not _SPOTIFY_PLAY_RE.match(chain_raw) and not _YT_OPEN_AND_RE.match(chain_raw):
        parts = [p.strip() for p in _CHAIN_SPLIT_RE.split(chain_raw) if p.strip()]
        if len(parts) >= 2 and all(_is_chainable_clause(p) for p in parts):
            last_target = [""]
            done_parts: list[str] = []
            for p in parts:
                res = _try_instant_clause(p, driver, last_target=last_target)
                if res is None:
                    done_parts = []
                    break
                short = re.sub(r"^Done\s*—\s*", "", res)
                short = re.sub(r"\s*What would you like me to do next\?$", "", short).strip().rstrip(".")
                done_parts.append(short)
            if done_parts:
                return "Done — " + ", ".join(done_parts) + "."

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
        self._cond = threading.Condition(self._lock)
        self._version = 0
        self._run_id = 0
        self._running = False
        self._state = "idle"
        self._steps: list[str] = []
        self._reply = ""
        self._confirm: dict[str, Any] | None = None
        self._done = False
        self._error = ""
        self._chat_cancel = threading.Event()
        self._http: Any = None

    def _bump_locked(self) -> None:
        self._version += 1
        self._cond.notify_all()

    def _http_client(self) -> Any:
        with self._lock:
            if self._http is None and httpx is not None:
                self._http = httpx.Client(timeout=httpx.Timeout(30.0, connect=2.0))
            return self._http

    def prewarm(self) -> None:
        """Build app graph and warm local Ollama model with matching ctx/thread options."""
        try:
            app = self._ensure_app()
            cfg = app.config
            if getattr(cfg, "llm_provider", "ollama") in ("ollama", "hybrid") and httpx is not None:
                base = str(getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
                model = str(getattr(cfg, "ollama_model", "qwen2.5:1.5b") or "qwen2.5:1.5b").strip()
                client = self._http_client()
                if client is not None:
                    client.post(
                        f"{base}/api/chat",
                        json={
                            "model": model,
                            "messages": [{"role": "user", "content": "hi"}],
                            "stream": False,
                            "think": False,
                            "keep_alive": "15m",
                            "options": {"num_ctx": 2048, "num_predict": 1, "num_thread": 4, "temperature": 0.1},
                        },
                        timeout=20.0,
                    )
        except Exception:
            pass

    def _status_locked(self) -> dict[str, Any]:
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

    def wait_update(self, last_version: int, timeout: float = 15.0) -> tuple[int, dict[str, Any]]:
        with self._cond:
            if self._version == last_version:
                self._cond.wait(timeout=timeout)
            return self._version, self._status_locked()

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
        _ACTION_LABELS = {
            "click": "Clicking element",
            "double_click": "Double-clicking element",
            "right_click": "Right-clicking element",
            "hover": "Moving pointer",
            "drag": "Dragging",
            "type": "Typing text",
            "hotkey": "Pressing shortcut",
            "scroll": "Scrolling",
            "open_app": "Opening app",
            "focus_window": "Switching window",
            "minimize_window": "Minimizing window",
            "maximize_window": "Maximizing window",
            "wait": "Waiting",
        }
        etype = evt.get("type")
        with self._cond:
            changed = False
            if etype == "state":
                self._state = str(evt.get("state") or "idle")
                changed = True
            elif etype == "step":
                raw_action = str(evt.get("action") or "").strip()
                msg = str(evt.get("speak") or evt.get("message") or _ACTION_LABELS.get(raw_action, raw_action)).strip()
                if msg.lower().startswith("retrying after invalid json"):
                    return
                if msg and (not self._steps or self._steps[-1] != msg):
                    self._steps.append(msg)
                    self._steps = self._steps[-12:]
                    changed = True
            elif etype == "confirm":
                self._confirm = {
                    "type": "confirm",
                    "thought": str(evt.get("thought") or ""),
                    "speak": str(evt.get("speak") or "Confirm proposed action?"),
                    "reasons": list(evt.get("reasons") or []),
                    "actions": list(evt.get("actions") or []),
                }
                self._state = "confirm"
                changed = True
            elif etype == "elevated":
                self._confirm = {
                    "type": "elevated",
                    "thought": "",
                    "speak": str(evt.get("message") or "Elevated window detected — resume?"),
                    "reasons": ["Elevated (Administrator) foreground window"],
                    "actions": [],
                }
                self._state = "confirm"
                changed = True
            elif etype == "blocked":
                self._reply = str(evt.get("reason") or "Blocked on protected window.")
                self._done = True
                self._running = False
                self._confirm = None
                self._state = "blocked"
                changed = True
            elif etype == "budget":
                self._reply = str(evt.get("message") or "Daily free request limit reached.")
                self._done = True
                self._running = False
                self._confirm = None
                self._state = "blocked"
                changed = True
            elif etype == "error":
                self._error = str(evt.get("message") or "Something went wrong.")
                self._done = True
                self._running = False
                self._confirm = None
                self._state = "error"
                changed = True
            elif etype == "done":
                self._reply = str(evt.get("message") or "Done.")
                self._done = True
                self._running = False
                self._confirm = None
                self._state = "idle" if evt.get("aborted") else "done"
                changed = True
            if changed:
                self._bump_locked()
        if etype in ("done", "error", "blocked") and self._app is not None:
            overlay = getattr(self._app, "overlay", None)
            if overlay is not None and hasattr(overlay, "fade_out"):
                try:
                    overlay.fade_out(delay_s=0.0 if evt.get("aborted") else 0.9)
                except Exception:
                    pass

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
            with self._cond:
                self._run_id += 1
                rid = self._run_id
                self._running = False
                self._state = "done"
                self._steps = [instant]
                self._reply = instant
                self._confirm = None
                self._done = True
                self._error = ""
                self._bump_locked()
            return {"ok": True, "run_id": rid, "instant_reply": instant}

        if not _is_desktop_goal(clean) and httpx is not None:
            provider = str(getattr(app.config, "llm_provider", "ollama") or "ollama").strip().lower()
            if provider in ("ollama", "hybrid"):
                self._chat_cancel.set()
                cancel = threading.Event()
                self._chat_cancel = cancel
                with self._cond:
                    self._run_id += 1
                    rid = self._run_id
                    self._running = True
                    self._state = "streaming"
                    self._steps = []
                    self._reply = ""
                    self._confirm = None
                    self._done = False
                    self._error = ""
                    self._bump_locked()
                threading.Thread(
                    target=self._run_fast_chat,
                    args=(rid, clean, cancel, app.config),
                    name="voice-sidecar-fastchat",
                    daemon=True,
                ).start()
                return {"ok": True, "run_id": rid, "instant_reply": None}

        with self._cond:
            self._run_id += 1
            rid = self._run_id
            self._running = True
            self._state = "thinking"
            self._steps = []
            self._reply = ""
            self._confirm = None
            self._done = False
            self._error = ""
            self._bump_locked()

        app.agent.run_goal(clean)
        return {"ok": True, "run_id": rid, "instant_reply": None}

    def _run_fast_chat(self, rid: int, text: str, cancel: threading.Event, cfg: Any) -> None:
        base = str(getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
        model = str(getattr(cfg, "ollama_model", "qwen2.5:1.5b") or "qwen2.5:1.5b").strip()
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": "Be a concise, warm, direct desktop companion. Answer briefly in plain text."},
                {"role": "user", "content": text},
            ],
            "stream": True,
            "think": False,
            "keep_alive": "15m",
            "options": {"num_ctx": 2048, "num_predict": 220, "num_thread": 4, "temperature": 0.4},
        }
        client = self._http_client()
        if client is None:
            return
        try:
            with client.stream("POST", f"{base}/api/chat", json=payload) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if cancel.is_set():
                        return
                    if not line:
                        continue
                    chunk = json.loads(line)
                    tok = ((chunk.get("message") or {}).get("content")) or ""
                    if tok:
                        with self._cond:
                            if self._run_id != rid:
                                return
                            self._reply += str(tok)
                            self._bump_locked()
                    if chunk.get("done"):
                        break
            with self._cond:
                if self._run_id == rid:
                    self._running = False
                    self._done = True
                    self._state = "done"
                    if not self._reply.strip():
                        self._reply = "I'm here — how can I help?"
                    self._bump_locked()
        except Exception as exc:
            with self._cond:
                if self._run_id == rid and not cancel.is_set():
                    self._running = False
                    self._done = True
                    self._state = "error"
                    self._error = f"Local model error: {exc}"
                    self._bump_locked()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self._status_locked()

    def stop(self) -> dict[str, Any]:
        app = self._ensure_app()
        self._chat_cancel.set()
        app.agent.stop()
        overlay = getattr(app, "overlay", None)
        if overlay is not None and hasattr(overlay, "fade_out"):
            try:
                overlay.fade_out(delay_s=0.0)
            except Exception:
                pass
        with self._cond:
            self._running = False
            self._confirm = None
            self._done = True
            if not self._reply:
                self._reply = "Stopped."
            self._state = "idle"
            self._bump_locked()
        return {"ok": True}

    def confirm(self, allow: bool) -> dict[str, Any]:
        app = self._ensure_app()
        with self._cond:
            kind = (self._confirm or {}).get("type", "confirm")
            self._confirm = None
            self._bump_locked()
        if allow:
            if kind == "elevated":
                app.agent.resume_elevated()
            else:
                app.agent.approve_confirmation()
        else:
            app.agent.cancel_confirmation()
            app.agent.stop()
        overlay = getattr(app, "overlay", None)
        if overlay is not None and hasattr(overlay, "fade_out"):
            try:
                overlay.fade_out(delay_s=0.0)
            except Exception:
                pass
        return {"ok": True}

    def resume(self) -> dict[str, Any]:
        app = self._ensure_app()
        with self._cond:
            self._confirm = None
            self._bump_locked()
        app.agent.resume_elevated()
        return {"ok": True}


_NOISE_PHRASES = frozenset({
    "you", "thank you", "thanks", "thanks for watching", "bye", "mbc",
    "blank audio", "silence", "hmm", "uh", "um",
})


def _is_noise_transcript(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or raw.lower().startswith("[blank"):
        return True
    alnum = re.sub(r"[^a-z0-9\s]", "", raw.lower()).strip()
    if len(alnum) < 2:
        return True
    return alnum in _NOISE_PHRASES


class VoiceRuntime:
    """Coordinates push-to-talk and continuous hands-free microphone capture + Whisper + TTS."""

    def __init__(
        self,
        stt: OptionalVoiceSTT,
        tts: _SpeechRunner | None = None,
        silence_seconds: float = 0.95,
        speech_threshold: float = 0.010,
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
        self._auto_enabled = False
        self._auto_paused = False
        self._auto_hearing = False
        self._auto_transcribing = False
        self._auto_seq = 0
        self._auto_text = ""
        self._auto_error = ""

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
            start_lvl = self._speech_threshold * 14.0
            keep_lvl = start_lvl * 0.55
            if not heard_speech:
                if lvl >= start_lvl:
                    heard_speech = True
                    speech_started = now
                    last_loud = now
            elif lvl >= keep_lvl:
                last_loud = now
            done_silence = (
                heard_speech
                and (now - speech_started) >= 0.35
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

    def auto_status(self) -> dict[str, Any]:
        with self._lock:
            enabled = self._auto_enabled
            paused = self._auto_paused
            hearing = self._auto_hearing
            trans = self._auto_transcribing
            seq = self._auto_seq
            text = self._auto_text
            err = self._auto_error
        level = self.stt.current_level() if (enabled and not paused) else 0.0
        return {
            "enabled": enabled,
            "paused": paused,
            "hearing": hearing,
            "transcribing": trans,
            "seq": seq,
            "text": text,
            "level": round(float(level), 4),
            "error": err,
        }

    def _begin_auto_stream(self) -> None:
        def _on_speech_start() -> None:
            with self._lock:
                if self._auto_enabled and not self._auto_paused:
                    self._auto_hearing = True

        def _on_utterance(audio: Any, rec_rate: int) -> None:
            with self._lock:
                if not self._auto_enabled:
                    return
                self._auto_hearing = False
                self._auto_transcribing = True
            text = ""
            err = ""
            try:
                text = self.stt.transcribe_audio(audio, rec_rate)
            except Exception as exc:
                err = str(exc) or "Transcription failed."
            with self._lock:
                self._auto_transcribing = False
                if not self._auto_enabled:
                    return
                if err:
                    self._auto_error = err
                    should_resume = not self._auto_paused
                elif _is_noise_transcript(text):
                    should_resume = not self._auto_paused
                else:
                    self._auto_seq += 1
                    self._auto_text = text.strip()
                    self._auto_error = ""
                    should_resume = False
            if should_resume and hasattr(self.stt, "resume_auto_listen"):
                try:
                    self.stt.resume_auto_listen()
                except Exception:
                    pass

        self.stt.start_auto_listen(
            on_speech_start=_on_speech_start,
            on_utterance=_on_utterance,
            silence_seconds=0.90,
            speech_threshold=0.012,
        )

    def start_auto(self) -> dict[str, Any]:
        if not self.stt.available():
            return {"ok": False, "error": "Voice dependencies not installed."}
        with self._lock:
            if self._auto_enabled and hasattr(self.stt, "is_auto_listening") and self.stt.is_auto_listening():
                self._auto_paused = False
                self._auto_error = ""
                if hasattr(self.stt, "resume_auto_listen"):
                    self.stt.resume_auto_listen()
                return {"ok": True}
        self.cancel()
        with self._lock:
            self._auto_enabled = True
            self._auto_paused = False
            self._auto_hearing = False
            self._auto_transcribing = False
            self._auto_error = ""
        try:
            self._begin_auto_stream()
        except Exception as exc:
            msg = str(exc) or "Could not open microphone for hands-free listening."
            with self._lock:
                self._auto_enabled = False
                self._auto_error = msg
            return {"ok": False, "error": msg}
        return {"ok": True}

    def stop_auto(self) -> dict[str, Any]:
        with self._lock:
            self._auto_enabled = False
            self._auto_paused = False
            self._auto_hearing = False
            self._auto_transcribing = False
        if hasattr(self.stt, "stop_auto_listen"):
            try:
                self.stt.stop_auto_listen()
            except Exception:
                pass
        return {"ok": True}

    def pause_auto(self) -> dict[str, Any]:
        with self._lock:
            self._auto_paused = True
            self._auto_hearing = False
        if hasattr(self.stt, "pause_auto_listen"):
            try:
                self.stt.pause_auto_listen()
            except Exception:
                pass
        return {"ok": True}

    def resume_auto(self) -> dict[str, Any]:
        with self._lock:
            enabled = self._auto_enabled
            self._auto_paused = False
            self._auto_hearing = False
            self._auto_error = ""
        if not enabled:
            return {"ok": True}
        if hasattr(self.stt, "is_auto_listening") and not self.stt.is_auto_listening():
            try:
                self._begin_auto_stream()
            except Exception as exc:
                msg = str(exc) or "Could not resume microphone."
                with self._lock:
                    self._auto_error = msg
                return {"ok": False, "error": msg}
        elif hasattr(self.stt, "resume_auto_listen"):
            self.stt.resume_auto_listen()
        return {"ok": True}


def make_handler(
    runtime: VoiceRuntime,
    agent_bridge: AgentBridgeRuntime | None = None,
) -> type[BaseHTTPRequestHandler]:
    bridge = agent_bridge if agent_bridge is not None else AgentBridgeRuntime()

    class VoiceHandler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return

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
            elif self.path.startswith("/mic/auto/status"):
                self._send_json(200, runtime.auto_status())
            elif self.path.startswith("/mic/status"):
                self._send_json(200, runtime.status())
            elif self.path.startswith("/tts/status"):
                self._send_json(200, {"speaking": runtime.tts.speaking})
            elif self.path.startswith("/agent/status"):
                self._send_json(200, bridge.status())
            elif self.path.startswith("/agent/stream"):
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                try:
                    target_rid = int((qs.get("run_id") or ["0"])[0])
                except ValueError:
                    target_rid = 0
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    ver, snap = bridge.wait_update(-1, timeout=0.01)
                    self.wfile.write(f"data: {json.dumps(snap)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    if snap.get("done") and (not target_rid or snap.get("run_id") == target_rid):
                        return
                    while True:
                        ver, snap = bridge.wait_update(ver, timeout=15.0)
                        self.wfile.write(f"data: {json.dumps(snap)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        if snap.get("done") and (not target_rid or snap.get("run_id") == target_rid):
                            return
                        if target_rid and snap.get("run_id", 0) > target_rid:
                            return
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    return
            else:
                self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path.startswith("/mic/auto/start"):
                res = runtime.start_auto()
                self._send_json(200 if res.get("ok") else 500, res)
            elif self.path.startswith("/mic/auto/stop"):
                self._send_json(200, runtime.stop_auto())
            elif self.path.startswith("/mic/auto/pause"):
                self._send_json(200, runtime.pause_auto())
            elif self.path.startswith("/mic/auto/resume"):
                res = runtime.resume_auto()
                self._send_json(200 if res.get("ok") else 500, res)
            elif self.path.startswith("/mic/start"):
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
    # Pre-warm app graph, Ollama model, Whisper, and Windows StartApps cache in parallel.
    threading.Thread(target=agent_bridge.prewarm, name="agent-prewarm", daemon=True).start()
    if stt.available():
        threading.Thread(target=stt.prewarm, name="whisper-prewarm", daemon=True).start()
    prewarm_start_apps()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runtime.stop_auto()
        runtime.cancel()
        runtime.tts.stop()
        server.server_close()


if __name__ == "__main__":
    main()
