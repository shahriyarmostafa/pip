"""Loopback-only local voice + Skydive computer-use sidecar for Companion Island."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
import ctypes
import difflib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

if sys.platform == "win32":
    import winreg
else:  # pragma: no cover
    winreg = None  # type: ignore[assignment]

from open_skydive.antigravity_client import (
    AntigravityError,
    AntigravityOfflineError,
    AntigravityQuotaError,
)
from open_skydive.config import (
    auto_pick_ollama_model,
    get_user_data_dir,
    list_ollama_models,
    load_config,
)
from open_skydive.router import is_complex_prompt
from open_skydive.driver import win32_input, win32_ocr, win32_uia
from open_skydive.driver.live_screen import LiveScreenCache
from open_skydive.driver.windows import WindowsDriver, prewarm_start_apps, resolve_start_app
from open_skydive.guardrails import _RISKY_LABEL_RE
from open_skydive.models import Action, Rect, WindowInfo
from open_skydive.skill_memory import SkillMemory
from open_skydive.ui.target_overlay import restore_system_cursor
from open_skydive.voice.stt import OptionalVoiceSTT
from open_skydive.web_search import format_snippets_for_prompt, search_web_snippets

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
    "instagram reels": "https://www.instagram.com/reels/",
    "reels": "https://www.instagram.com/reels/",
    "youtube shorts": "https://www.youtube.com/shorts/",
    "shorts": "https://www.youtube.com/shorts/",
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
    r"^(?:(?:okay|ok|alright|all\s+right|so|hey|hi|hello|um|uh|well|please|now|just|"
    r"can\s+you|could\s+you|would\s+you|will\s+you|"
    r"i\s+want\s+you\s+to|i\s+need\s+you\s+to|go\s+ahead\s+and)[,\s]+)+",
    re.IGNORECASE,
)
_TRAILING_FILLER_RE = re.compile(
    r"(?:[,\s]+(?:okay|ok|please|thanks|thank\s+you|for\s+me|right\s+now|now|there|uh+|um+|err+|hmm+|and|so|then))+[.!?,\s]*$|[.!?,\s]+$",
    re.IGNORECASE,
)


_WAKE_PIP_FIX_RE = re.compile(
    r"\b(hey|hi|hello|yo|okay|ok|alright)\s+(?:peep|bip|pipp|pipe|pip)\b",
    re.IGNORECASE,
)
_WAKE_ONLY_RE = re.compile(
    r"^(?:(?:hey|hi|hello|yo|okay|ok|alright)[,\s]+)?pip[!?.]*$",
    re.IGNORECASE,
)
_WAKE_PREFIX_RE = re.compile(
    r"^(?:(?:hey|hi|hello|yo|okay|ok|alright)[,\s]+)?pip[,\s:!-]+",
    re.IGNORECASE,
)


def _strip_conversational_filler(text: str) -> str:
    clean = (text or "").strip()
    for _ in range(4):
        prev = clean
        clean = _WAKE_PREFIX_RE.sub("", clean).strip()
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
    r"^(?:open|launch|go\s+to)\s+youtube\s+and\s+(search(?:\s+for)?|play)\s+(.+)$",
    re.IGNORECASE,
)
_FOCUS_RE = re.compile(r"^(?:switch\s+to|focus(?:\s+on)?|bring\s+up)\s+(.+)$", re.IGNORECASE)
_TYPE_RE = re.compile(r"^(?:type|write)\s+(.+)$", re.IGNORECASE)
_WRITE_PROMPT_RE = re.compile(r"^(?:me|a|an|about|some|the\s+code)\b", re.IGNORECASE)
_DESKTOP_GOAL_RE = re.compile(
    r"\b(?:click|tap|double\s+click|right\s+click|hover|drag|move|shift|nudge|slide|cursor|mouse|pointer|"
    r"type|write\s+into|press|hotkey|shortcut|"
    r"open|launch|start|close|quit|minimize|maximize|switch|focus|scroll|play|pause|resume|volume|"
    r"mute|unmute|tab|window|screen|desktop|button|link|menu|search|go\s+to|navigate|visit|folder|"
    r"file|app|browser|chrome|edge|youtube|spotify|whatsapp|discord|notepad|screenshot|copy|paste|"
    r"save|undo|submit|select|next\s+song|next\s+track|previous\s+song|prev\s+track|skip\s+song|"
    r"export|install|record|render|zoom|rename|reply|download|send|post|comment|"
    r"refresh|reload|go\s+back|louder|quieter|enable|disable|turn\s+on|turn\s+off|pair|connect|disconnect|toggle)\b",
    re.IGNORECASE,
)
_GENERIC_MUSIC_WORDS = frozenset({"music", "some music", "song", "songs", "a song", "something", "my music"})


_CONVERSATIONAL_Q_RE = re.compile(
    r"^(?:what|why|who|when|where|how|which|are\s+you|were\s+you|did\s+you|do\s+you|"
    r"have\s+you|is\s+it|is\s+this|tell\s+me|explain)\b",
    re.IGNORECASE,
)


def _is_desktop_goal(goal: str) -> bool:
    clean = _strip_conversational_filler(goal or "")
    if not clean:
        return False
    if _CONVERSATIONAL_Q_RE.match(clean):
        return False
    return bool(_DESKTOP_GOAL_RE.search(clean))


def _focus_target_desktop(driver: Any) -> None:
    if hasattr(driver, "focus_last_desktop_window"):
        try:
            driver.focus_last_desktop_window()
        except Exception:
            pass


_MINIMIZE_RE = re.compile(r"^minimize(?:\s+the)?(?:\s+(.+))?$", re.IGNORECASE)
_MAXIMIZE_RE = re.compile(r"^maximize(?:\s+the)?(?:\s+(.+))?$", re.IGNORECASE)
_CLOSE_CURRENT_TAB_RE = re.compile(
    r"^close\s+(?:the\s+|this\s+|current\s+|active\s+)?(?:current\s+|active\s+)?tab(?:\s+only)?$",
    re.IGNORECASE,
)
_CLOSE_RE = re.compile(r"^close(?:\s+the)?\s+(.+)$", re.IGNORECASE)
_CLICK_LABEL_RE = re.compile(
    r"^(?:click|press|tap|hit|select|push)(?:\s+on)?(?:\s+the)?\s+(.+?)(?:\s+(?:button|icon|link|tab|option))?$",
    re.IGNORECASE,
)
_IG_REELS_COMPOUND_RE = re.compile(
    r"^(?:open|launch|go\s+to)\s+instagram\s+and\s+(?:press|click|tap|open|go\s+to)\s+reels?$",
    re.IGNORECASE,
)
_YT_SHORTS_COMPOUND_RE = re.compile(
    r"^(?:open|launch|go\s+to)\s+youtube\s+and\s+(?:press|click|tap|open|go\s+to)\s+shorts?$",
    re.IGNORECASE,
)
_VIDEO_MUTE_RE = re.compile(
    r"^(?:unmute|mute)(?:\s+(?:my|the|this))?(?:\s+(?:instagram|youtube|tiktok|facebook|twitter|x))?\s+(?:reels?|video|shorts?|audio|sound|player|it|this)$",
    re.IGNORECASE,
)
_BATTERY_Q_RE = re.compile(
    r"\b(?:battery|charge|charging|power\s+left|how\s+much\s+battery|battery\s+life|battery\s+level|battery\s+percentage)\b",
    re.IGNORECASE,
)
_PC_SPECS_Q_RE = re.compile(
    r"\b(?:my\s+(?:laptop|pc|computer|gpu|cpu|ram|specs?|hardware|machine)|can\s+(?:my\s+laptop|my\s+pc|this\s+laptop|this\s+pc|i)\s+run|specs?\s+of|system\s+specs?)\b",
    re.IGNORECASE,
)


_PIP_BRAIN_CATALOG: tuple[dict[str, str], ...] = (
    {
        "id": "v1",
        "ollama_name": "pip-brain-v1",
        "label": "Pip Brain v1 (1.5B · Starter)",
        "size_label": "~986 MB",
        "desc": "Lightweight starter desktop brain.",
        "filename": "pip-brain-v1-q4_k_m.gguf",
        "url": "https://github.com/shahriyarmostafa/pip/releases/download/pip-brains/pip-brain-v1-q4_k_m.gguf",
    },
    {
        "id": "v2",
        "ollama_name": "pip-brain",
        "label": "Pip Brain v2 (1.5B · Fast)",
        "size_label": "~986 MB",
        "desc": "100% desktop benchmark — fastest on laptops & iGPUs.",
        "filename": "pip-brain-q4_k_m.gguf",
        "url": "https://github.com/shahriyarmostafa/pip/releases/download/pip-brains/pip-brain-q4_k_m.gguf",
    },
    {
        "id": "v3",
        "ollama_name": "pip-brain-v3",
        "label": "Pip Brain v3 (3B · Smartest SFT+DPO)",
        "size_label": "~1.93 GB",
        "desc": "Best reasoning, memory & PC-spec awareness (ideal for GPUs).",
        "filename": "pip-brain-v3-q4_k_m.gguf",
        "url": "https://github.com/shahriyarmostafa/pip/releases/download/pip-brains/pip-brain-v3-q4_k_m.gguf",
    },
)


def _find_ollama_exe() -> str | None:
    if sys.platform != "win32":
        return shutil.which("ollama")
    cands = [
        shutil.which("ollama"),
        r"D:\ollama\ollama.exe",
        str(Path(os.environ.get("LOCALAPPDATA") or "") / "Programs" / "Ollama" / "ollama.exe"),
    ]
    return next((c for c in cands if c and Path(c).is_file()), None)


def _ensure_ollama_running(base_url: str) -> bool:
    """Return True if Ollama responds on base_url; attempt hidden auto-start if installed."""
    if list_ollama_models(base_url, timeout=0.6):
        return True
    if sys.platform != "win32":
        return False
    exe = _find_ollama_exe()
    if not exe:
        return False
    try:
        subprocess.Popen(
            [exe, "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
        )
    except Exception:
        return False
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if list_ollama_models(base_url, timeout=0.4):
            return True
        time.sleep(0.15)
    return False


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


_PC_SPECS_CACHE: str | None = None


def _get_battery_status() -> str | None:
    """Return instant Windows battery percentage & charging status via GetSystemPowerStatus."""
    if sys.platform != "win32":
        return None
    try:
        sps = _SYSTEM_POWER_STATUS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
            return None
        bflag = int(sps.BatteryFlag) & 0xFF
        pct = int(sps.BatteryLifePercent) & 0xFF
        ac = int(sps.ACLineStatus) & 0xFF
        if (bflag & 128) or pct == 255:
            return "This PC is running on AC power (no battery detected)."
        if ac == 1:
            state = "plugged in and charging" if (bflag & 8) else "plugged in"
            return f"Your laptop battery is at {pct}% ({state})."
        life = int(sps.BatteryLifeTime)
        if 0 < life < 0xFFFFFFFF:
            hrs = life // 3600
            mins = (life % 3600) // 60
            rem = f"{hrs}h {mins}m remaining" if hrs > 0 else f"{mins}m remaining"
            return f"Your laptop battery is at {pct}% (on battery, about {rem})."
        return f"Your laptop battery is at {pct}% (on battery)."
    except Exception:
        return None


def _get_pc_specs() -> str:
    """Return cached CPU, RAM, and GPU summary for local hardware questions (<20 ms)."""
    global _PC_SPECS_CACHE
    if _PC_SPECS_CACHE is not None:
        return _PC_SPECS_CACHE
    cpu = ""
    ram = ""
    gpu = ""
    if sys.platform == "win32" and winreg is not None:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                cpu = str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except Exception:
            pass
        try:
            mem = _MEMORYSTATUSEX()
            mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                gb = round(float(mem.ullTotalPhys) / (1024.0 ** 3))
                ram = f"{gb} GB RAM"
        except Exception:
            pass
        try:
            gpu_key = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, gpu_key) as root_k:
                for idx in range(6):
                    try:
                        with winreg.OpenKey(root_k, f"{idx:04d}") as sub_k:
                            desc = str(winreg.QueryValueEx(sub_k, "DriverDesc")[0]).strip()
                            if desc and "basic display" not in desc.lower():
                                gpu = desc
                                break
                    except OSError:
                        continue
        except Exception:
            pass
    if not cpu:
        cpu = platform.processor() or "Unknown CPU"
    parts = [p for p in (cpu, ram, gpu) if p]
    _PC_SPECS_CACHE = ", ".join(parts) if parts else "Windows PC"
    return _PC_SPECS_CACHE
_CHAIN_SPLIT_RE = re.compile(
    r"\s*(?:,\s*(?:and\s+then|then|and|or)\s+|,\s+|\s+(?:and\s+then|then|and|or)\s+)",
    re.IGNORECASE,
)
_PRONOUNS = frozenset({"", "it", "that", "this", "window", "the window", "that window", "this window", "app"})
_BROWSER_PROCESSES = frozenset(
    {"msedge.exe", "chrome.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe"}
)
_SCROLL_DOWN_CMDS = frozenset(
    {
        "scroll", "scroll down", "scroll more", "keep scrolling", "scroll a bit",
        "next", "next reel", "next reels", "next short", "next shorts", "next video", "swipe down",
    }
)
_SCROLL_UP_CMDS = frozenset(
    {
        "scroll up", "scroll back", "previous", "previous reel", "prev reel",
        "last reel", "previous short", "prev short", "previous video", "swipe up",
    }
)
_SYSTEM_MUTE_CMDS = frozenset(
    {
        "mute pc", "mute system", "mute volume", "mute computer",
        "unmute pc", "unmute system", "unmute volume", "toggle system mute",
    }
)
_CMD_VERB_RE = re.compile(
    r"\b(?:open|close|minimize|maximize|focus|switch|quit|hide|show)\b",
    re.IGNORECASE,
)
_ANTIGRAVITY_FIX_RE = re.compile(
    r"\b(?:integriti|integravity|integrity|anti[- ]?gravity|and\s+the\s+gravity)\b",
    re.IGNORECASE,
)
_EDGE_FIX_RE = re.compile(r"\bmicrosoft\s+age\b", re.IGNORECASE)
_UNMUTE_FIX_RE = re.compile(r"\b(?:un\s+mute|on\s+mute)\b", re.IGNORECASE)
_REELS_FIX_RE = re.compile(r"\b(?:reals|riels|bills|wheels|deals|feels|heels)\b", re.IGNORECASE)
_PLAY_MEDIA_RE = re.compile(
    r"^play(?:\s+the)?\s+(.+?)(?:\s+on\s+(youtube|spotify))?$",
    re.IGNORECASE,
)
_STEP_VERB_START_RE = re.compile(
    r"^(?:open|launch|start|go\s+to|navigate\s+to|visit|minimize|maximize|close|"
    r"switch\s+to|focus|bring\s+up|play|pause|resume|search|google|type|write|"
    r"click|press|tap|hit|select|scroll|move|shift|nudge|slide|unmute|mute|volume|"
    r"louder|quieter|next|previous|prev|reopen|fullscreen|exit\s+fullscreen|zoom|reset\s+zoom|"
    r"copy|cut|paste|save|undo|redo|bold|snap|find|rewind|skip|wait|turn\s+on|turn\s+off)\b",
    re.IGNORECASE,
)
_STEP_SPLIT_RE = re.compile(
    r"\s*(?:;\s*|,\s*(?:and\s+then|after\s+that|then|next|finally|and)\s+|"
    r"\s+(?:and\s+then|after\s+that|then)\s+|\b(?:next|finally),\s+|"
    r"(?:^|\s)\d{1,3}\.\s+|,\s+|\s+and\s+)\s*",
    re.IGNORECASE,
)
_CONFIRM_DENY_RE = re.compile(
    r"\b(?:no|nah|nope|don'?t|do\s+not|cancel|decline|deny|stop|abort|reject|never\s+mind|skip)\b",
    re.IGNORECASE,
)
_CONFIRM_ALLOW_RE = re.compile(
    r"\b(?:yes|yeah|yep|yup|sure|ok|okay|alright|allow|approve|confirm|go\s+ahead|do\s+it|proceed|continue|resume|accept|grant)\b",
    re.IGNORECASE,
)
_STUTTER_RE = re.compile(r"\b([a-z0-9']+)\s+\1\b", re.IGNORECASE)
_MID_FILLER_RE = re.compile(r"\b(?:uh+|um+|er+|erm+|hmm+)\b[,\s]*", re.IGNORECASE)
_SPLIT_BRAND_FIXES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\byou\s+tube\b", re.IGNORECASE), "YouTube"),
    (re.compile(r"\binsta\s+gram\b", re.IGNORECASE), "Instagram"),
    (re.compile(r"\bwhats\s+app\b", re.IGNORECASE), "WhatsApp"),
    (re.compile(r"\bspot\s+ify\b", re.IGNORECASE), "Spotify"),
    (re.compile(r"\bsky\s+dive\b", re.IGNORECASE), "Skydive"),
    (re.compile(r"\bnote\s+pad\b", re.IGNORECASE), "Notepad"),
    (re.compile(r"\bour\s+peep\b", re.IGNORECASE), "our Pip"),
)


def parse_voice_confirm_decision(text: str) -> bool | None:
    """Parse spoken Allow/Decline reply; deny keywords always take safety precedence."""
    clean = (text or "").strip()
    if not clean:
        return None
    if _CONFIRM_DENY_RE.search(clean):
        return False
    if _CONFIRM_ALLOW_RE.search(clean):
        return True
    return None
_YT_VIDEO_ID_RE = re.compile(r'"videoId":"([A-Za-z0-9_-]{11})"')


def _resolve_youtube_watch_url(query: str) -> str:
    """Resolve top YouTube videoId for direct autoplay, falling back to search URL."""
    search_url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
    if httpx is None:
        return search_url
    try:
        resp = httpx.get(
            search_url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            timeout=2.5,
            follow_redirects=True,
        )
        if resp.status_code == 200:
            m = _YT_VIDEO_ID_RE.search(resp.text)
            if m:
                return f"https://www.youtube.com/watch?v={m.group(1)}"
    except Exception:
        pass
    return search_url


def _split_multi_steps(goal: str) -> list[str]:
    """Split a multi-task sentence into ordered sub-tasks without breaking phrases like 'rock and roll'."""
    clean = _strip_conversational_filler(_normalize_transcript((goal or "").strip()))
    if not clean:
        return []
    if (
        _KEEP_TAB_CLOSE_OTHERS_RE.match(clean)
        or _IG_REELS_COMPOUND_RE.match(clean)
        or _YT_SHORTS_COMPOUND_RE.match(clean)
        or _SPOTIFY_PLAY_RE.match(clean)
        or _YT_OPEN_AND_RE.match(clean)
    ):
        return [clean]
    raw_parts = [p.strip() for p in _STEP_SPLIT_RE.split(clean) if p.strip()]
    if len(raw_parts) < 2:
        return [clean]
    steps: list[str] = []
    prev_was_open = False
    for raw_p in raw_parts:
        p = _strip_conversational_filler(_normalize_transcript(raw_p))
        if not p:
            continue
        p_low = p.lower()
        if prev_was_open and p_low in _SAFE_SITES:
            p = f"open {p}"
        elif steps and not _STEP_VERB_START_RE.match(p):
            steps[-1] = f"{steps[-1]} and {p}"
            continue
        # Avoid opening YouTube home tab right before autoplaying a YouTube watch URL.
        if (
            steps
            and re.fullmatch(r"(?:open|launch|go\s+to|visit)\s+youtube", steps[-1].lower())
            and _PLAY_MEDIA_RE.match(p)
            and "spotify" not in p.lower()
        ):
            steps.pop()
        # Merge "open youtube, search <q>" or "open spotify, search <q>" into a single instant site search.
        m_sub_search = re.match(r"^search(?:\s+for)?\s+(.+)$", p, re.IGNORECASE)
        if m_sub_search and " on " not in p_low and steps:
            prev_low = steps[-1].lower()
            q_sub = _strip_conversational_filler(m_sub_search.group(1))
            if q_sub and re.fullmatch(r"(?:open|launch|go\s+to|visit)\s+youtube", prev_low):
                steps[-1] = f"open youtube and search {q_sub}"
                prev_was_open = False
                continue
            if q_sub and re.fullmatch(r"(?:open|launch|go\s+to|visit)\s+spotify", prev_low):
                steps[-1] = f"search {q_sub} on spotify"
                prev_was_open = False
                continue
        steps.append(p)
        prev_was_open = bool(_OPEN_RE.match(p))
    return steps[:100]


def _normalize_transcript(text: str) -> str:
    """Repair common ASR mishearings, stutters, and mid-sentence fillers locally."""
    raw = (text or "").strip()
    if not raw:
        return ""
    out = re.sub(r"\s+", " ", raw)
    # Bare "scrolls" / "scrolls." -> "scroll"
    if re.fullmatch(r"scrolls[.!?]*", out, re.IGNORECASE):
        return "scroll"
    out = _MID_FILLER_RE.sub(" ", out)
    out = _STUTTER_RE.sub(r"\1", out)
    out = re.sub(r"\s+", " ", out).strip()
    for pat, repl in _SPLIT_BRAND_FIXES:
        out = pat.sub(repl, out)
    out = _WAKE_PIP_FIX_RE.sub(lambda m: f"{m.group(1)} Pip", out)
    if _CMD_VERB_RE.search(out):
        out = re.sub(r"\bpeep\b", "Pip", out, flags=re.IGNORECASE)
    out = _EDGE_FIX_RE.sub("Microsoft Edge", out)
    word_count = len(out.split())
    if _CMD_VERB_RE.search(out) or word_count <= 3:
        out = _ANTIGRAVITY_FIX_RE.sub("Antigravity", out)
    if re.match(r"^(?:un\s+mute|on\s+mute)\b", out, re.IGNORECASE) or re.search(
        r"\b(?:un\s+mute|on\s+mute)\b.*\b(?:reels?|video|shorts?|it|this|audio|sound)\b|"
        r"\b(?:reels?|video|shorts?|audio|sound)\b.*\b(?:un\s+mute|on\s+mute)\b",
        out,
        re.IGNORECASE,
    ):
        out = _UNMUTE_FIX_RE.sub("unmute", out)
    if re.search(
        r"\b(?:instagram|unmute|mute|next|prev|previous|open|press|click|tap|scroll|my)\b",
        out,
        re.IGNORECASE,
    ):
        out = _REELS_FIX_RE.sub("reels", out)
    return out


def _top_desktop_window(driver: Any) -> WindowInfo | None:
    if isinstance(driver, WindowsDriver) and sys.platform == "win32":
        try:
            win = win32_uia.get_top_desktop_window_info()
            return win if (win and win.hwnd) else None
        except Exception:
            return None
    return None


def _is_browser_window(win: WindowInfo | None) -> bool:
    if win is None or not win.process_name:
        return False
    return win.process_name.strip().lower() in _BROWSER_PROCESSES


_CURSOR_MOVE_PREFIX_RE = re.compile(
    r"^(?:move|shift|nudge|slide|put)\s+(?:your\s+|the\s+|my\s+)?(?:cursor|mouse|pointer|it)\b(.*)$",
    re.IGNORECASE,
)
_CURSOR_DIR_RE = re.compile(
    r"\b(?P<dir>top[\s-]+left|top[\s-]+right|bottom[\s-]+left|bottom[\s-]+right|left|right|up|down|top|bottom|center|middle|away|side)\b",
    re.IGNORECASE,
)
_CURSOR_PX_RE = re.compile(r"\b(\d{1,4})\s*(?:px|pixels?)?\b", re.IGNORECASE)
_IDENTITY_Q_RE = re.compile(
    r"^(?:(?:hey|hi|hello|yo)\b[,\s]*)*"
    r"(?:what(?:'s|\s+is)\s+your\s+name|who\s+are\s+you|what\s+model|which\s+model|"
    r"what\s+ai|are\s+you\s+(?:running|cheating|local|an?\s+ai)|how\s+are\s+you|"
    r"what\s+can\s+you\s+do|say\s+hi|hi|hello|hey|good\s+(?:morning|afternoon|evening))\b",
    re.IGNORECASE,
)
_NEEDS_WEB_SEARCH_RE = re.compile(
    r"\b(?:price|cost|weather|news|score|latest|today|yesterday|tomorrow|current|rate|convert|exchange|"
    r"who\s+won|search\s+online|look\s+up|find\s+out|shortcut\s+for|hotkey\s+for|windows\s+11|windows\s+10)\b",
    re.IGNORECASE,
)
_LIVE_VOLATILE_RE = re.compile(
    r"\b(?:price|cost|weather|news|score|latest|today|yesterday|tomorrow|rate|convert|exchange|who\s+won)\b",
    re.IGNORECASE,
)
_LEARN_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "safe_uri": {"type": "string"},
        "hint": {"type": "string"},
        "answer": {"type": "string"},
    },
    "required": ["safe_uri", "hint", "answer"],
}
_SAFE_LEARN_URI_RE = re.compile(r"^(?:ms-settings:[a-z0-9-]+|https://[a-z0-9.-]+(?:/[^\s]*)?)$", re.IGNORECASE)
_REPEAT_CMD_RE = re.compile(
    r"^(?:repeat(?:\s+that|\s+again)?|do\s+(?:that|it)\s+again|try\s+again|again)$",
    re.IGNORECASE,
)
_WINDOWS_SETTINGS_URIS: dict[str, str] = {
    "wifi": "ms-settings:network-wifi",
    "wi-fi": "ms-settings:network-wifi",
    "bluetooth": "ms-settings:bluetooth",
    "display": "ms-settings:display",
    "brightness": "ms-settings:display",
    "sound": "ms-settings:sound",
    "audio": "ms-settings:sound",
    "volume mixer": "ms-settings:apps-volume",
    "dark mode": "ms-settings:colors",
    "colors": "ms-settings:colors",
    "battery": "ms-settings:batterysaver",
    "power": "ms-settings:powersleep",
    "storage": "ms-settings:storagepolicies",
    "windows update": "ms-settings:windowsupdate",
    "updates": "ms-settings:windowsupdate",
    "installed apps": "ms-settings:appsfeatures",
    "notifications": "ms-settings:notifications",
    "privacy": "ms-settings:privacy",
    "taskbar": "ms-settings:taskbar",
    "wallpaper": "ms-settings:personalization-background",
    "hotspot": "ms-settings:network-mobilehotspot",
    "vpn": "ms-settings:network-vpn",
    "keyboard": "ms-settings:keyboard",
    "mouse": "ms-settings:mousetouchpad",
    "startup apps": "ms-settings:startupapps",
    "about pc": "ms-settings:about",
}
_SETTINGS_OPEN_RE = re.compile(
    r"^(?:open|launch|go\s+to|show)\s+(?:the\s+)?(.+?)(?:\s+settings)?$",
    re.IGNORECASE,
)
_SITE_SEARCH_URLS: dict[str, str] = {
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "google": "https://www.google.com/search?q={q}",
    "amazon": "https://www.amazon.com/s?k={q}",
    "github": "https://github.com/search?q={q}",
    "wikipedia": "https://en.wikipedia.org/wiki/Special:Search?search={q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "spotify": "spotify:search:{q}",
}
_SITE_SEARCH_ON_RE = re.compile(
    r"^search(?:\s+for)?\s+(.+?)\s+on\s+(youtube|google|amazon|github|wikipedia|reddit|spotify)$",
    re.IGNORECASE,
)
_SITE_SEARCH_FOR_RE = re.compile(
    r"^search\s+(youtube|google|amazon|github|wikipedia|reddit|spotify)\s+(?:for\s+)?(.+)$",
    re.IGNORECASE,
)
_TYPE_AND_ENTER_RE = re.compile(
    r"^(?:type|write)\s+(.+?)(?:,?\s+(?:and\s+)?(?:then\s+)?(?:press|hit)\s+enter)$",
    re.IGNORECASE,
)
_SAFE_SINGLE_KEYS: dict[str, tuple[str, str]] = {
    "press space": ("space", "Pressed Space"),
    "hit space": ("space", "Pressed Space"),
    "spacebar": ("space", "Pressed Space"),
    "press tab": ("tab", "Pressed Tab"),
    "hit tab": ("tab", "Pressed Tab"),
    "press backspace": ("backspace", "Pressed Backspace"),
    "hit backspace": ("backspace", "Pressed Backspace"),
    "press up": ("up", "Pressed Up"),
    "press down": ("down", "Pressed Down"),
    "press left": ("left", "Pressed Left"),
    "press right": ("right", "Pressed Right"),
    "page down": ("pagedown", "Paged down"),
    "press page down": ("pagedown", "Paged down"),
    "page up": ("pageup", "Paged up"),
    "press page up": ("pageup", "Paged up"),
    "press f5": ("f5", "Pressed F5"),
}


def _match_windows_setting(text: str) -> tuple[str, str] | None:
    m = _SETTINGS_OPEN_RE.match((text or "").strip())
    if not m:
        return None
    raw_key = re.sub(r"\s+settings$", "", m.group(1).strip(), flags=re.IGNORECASE).strip().lower()
    uri = _WINDOWS_SETTINGS_URIS.get(raw_key)
    if uri is None:
        return None
    # Require explicit "settings" suffix for generic words like "mouse"/"keyboard"/"sound"/"display"/"colors".
    has_suffix = m.group(0).lower().endswith("settings")
    if has_suffix or raw_key in ("wifi", "wi-fi", "bluetooth", "windows update", "installed apps", "startup apps", "volume mixer", "about pc"):
        return (raw_key, uri)
    return None
_FORGET_MEMORY_RE = re.compile(r"^(?:forget(?:\s+about|\s+how\s+to)?|unlearn)\s+(.+)$", re.IGNORECASE)
_CLEAR_MEMORY_RE = re.compile(
    r"^(?:clear|wipe|reset)\s+(?:your\s+)?(?:learned\s+)?(?:memory|skills)$|^forget\s+everything(?:\s+you\s+learned)?$",
    re.IGNORECASE,
)
_MEMORY_STATUS_RE = re.compile(
    r"^(?:how\s+much\s+memory|what\s+have\s+you\s+learned|memory\s+status|learned\s+skills)$",
    re.IGNORECASE,
)
_SET_OFFLINE_RE = re.compile(
    r"^(?:switch\s+to\s+|enable\s+|turn\s+on\s+|go\s+)?offline(?:\s+mode)?$",
    re.IGNORECASE,
)
_SET_LOCAL_RE = re.compile(
    r"^(?:switch\s+to\s+|use\s+)?(?:local(?:\s+qwen)?|qwen)(?:\s+mode)?$",
    re.IGNORECASE,
)
_SET_SMART_RE = re.compile(
    r"^(?:switch\s+to\s+|use\s+|enable\s+)?smart(?:\s+mode)?$",
    re.IGNORECASE,
)
_SET_ONLINE_ONLY_RE = re.compile(
    r"^(?:switch\s+to\s+|use\s+|go\s+)?(?:online|helium)(?:\s+mode)?$",
    re.IGNORECASE,
)
_SET_AGY_RE = re.compile(
    r"^(?:switch\s+to\s+|use\s+|go\s+)?(?:antigravity|auto)(?:\s+mode)?$",
    re.IGNORECASE,
)
_SET_PIP_LITE_RE = re.compile(
    r"^(?:switch\s+to\s+|use\s+|enable\s+|turn\s+on\s+)?(?:pip\s+lite|lite(?:\s+mode)?|snapshot(?:\s+mode|\s+trick)?)$",
    re.IGNORECASE,
)
_SET_PIP_LIVE_RE = re.compile(
    r"^(?:switch\s+to\s+|use\s+|enable\s+|turn\s+on\s+)?(?:pip\s+live|full\s+pip|normal\s+pip|live\s+screen(?:\s+mode)?|live\s+mode)$",
    re.IGNORECASE,
)
_SET_GUIDE_ON_RE = re.compile(
    r"^(?:guide\s+mode\s+on|(?:enable|turn\s+on|start)\s+guide\s+mode|switch\s+to\s+guide\s+mode)$",
    re.IGNORECASE,
)
_SET_GUIDE_OFF_RE = re.compile(
    r"^(?:guide\s+mode\s+off|(?:disable|turn\s+off|stop|exit)\s+guide\s+mode)$",
    re.IGNORECASE,
)
_VALID_PIP_PROFILES = frozenset({"live", "lite"})


class WebSocketHub:
    """Thread-safe hub broadcasting JSON messages to connected local RFC 6455 clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: list[socket.socket] = []

    def add(self, sock: socket.socket) -> None:
        with self._lock:
            self._clients.append(sock)

    def remove(self, sock: socket.socket) -> None:
        with self._lock:
            try:
                self._clients.remove(sock)
            except ValueError:
                pass

    def broadcast(self, payload: dict[str, Any]) -> None:
        from open_skydive.ws_proto import encode_text_frame

        frame = encode_text_frame(json.dumps(payload))
        with self._lock:
            clients = list(self._clients)
        dead: list[socket.socket] = []
        for sock in clients:
            try:
                sock.sendall(frame)
            except OSError:
                dead.append(sock)
        if dead:
            with self._lock:
                for sock in dead:
                    try:
                        self._clients.remove(sock)
                    except ValueError:
                        pass
_FIND_ON_PAGE_RE = re.compile(
    r"^find(?:\s+on\s+page)?\s+(.+)$",
    re.IGNORECASE,
)
_QUICK_FOLDERS: dict[str, str] = {
    "downloads": "Downloads",
    "downloads folder": "Downloads",
    "desktop": "Desktop",
    "desktop folder": "Desktop",
    "documents": "Documents",
    "documents folder": "Documents",
}
_QUICK_FOLDER_OPEN_RE = re.compile(
    r"^(?:open|show|go\s+to)\s+(?:my\s+|the\s+)?(downloads|desktop|documents)(?:\s+folder)?$",
    re.IGNORECASE,
)
_MODEL_STATUS_RE = re.compile(
    r"^(?:what|which)\s+(?:model|ai|mode)\s+(?:are\s+you\s+(?:using|running(?:\s+on)?|in)|is\s+active)\??$",
    re.IGNORECASE,
)
_SCREEN_VISION_Q_RE = re.compile(
    r"\b(?:on\s+my\s+screen|see\s+(?:my|the)\s+screen|what(?:'s|\s+is)\s+on\s+(?:my|the)\s+screen|"
    r"look\s+at\s+(?:my|the)\s+screen|describe\s+(?:my|the)\s+screen|read\s+(?:my|the)\s+screen|"
    r"what\s+do\s+you\s+see)\b",
    re.IGNORECASE,
)
_VALID_ROUTING_PREFS = frozenset({"auto", "smart", "online", "offline", "local"})


def _parse_cursor_move(text: str) -> tuple[str, int] | None:
    m = _CURSOR_MOVE_PREFIX_RE.match((text or "").strip())
    if not m:
        return None
    tail = m.group(1).strip()
    low = tail.lower()
    if any(tok in low for tok in ("off the video", "off the reel", "off video", "off reel", "out of the way", "away")):
        return ("side", 0)
    # Ignore "from the top of the reels to the right" source phrase when picking target direction.
    if " to " in low:
        target_part = tail.split(" to ", 1)[-1]
        m_dir = _CURSOR_DIR_RE.search(target_part) or _CURSOR_DIR_RE.search(tail)
    else:
        m_dir = _CURSOR_DIR_RE.search(tail)
    if not m_dir:
        return None
    direction = re.sub(r"[\s-]+", "_", m_dir.group("dir").lower())
    m_px = _CURSOR_PX_RE.search(tail)
    if m_px:
        dist = max(20, min(1200, int(m_px.group(1))))
    elif "tiny" in low:
        dist = 60
    elif any(tok in low for tok in ("little", "bit", "slightly")):
        dist = 110
    elif any(tok in low for tok in ("lot", "way", "far", "more")):
        dist = 360
    else:
        dist = 180
    return (direction, dist)


def _move_cursor_relative(spec: tuple[str, int], driver: Any) -> str:
    direction, dist = spec
    cur = win32_input.get_cursor_pos() if sys.platform == "win32" else None
    top = _top_desktop_window(driver)
    if sys.platform == "win32":
        vx, vy, vw, vh = win32_input.virtual_desktop_bounds()
        if vw <= 0 or vh <= 0:
            vx, vy, vw, vh = 0, 0, 1920, 1080
    else:
        vx, vy, vw, vh = 0, 0, 1920, 1080
    cx, cy = cur if cur is not None else (
        top.rect.center if (top is not None and top.rect.right > top.rect.left) else (vx + vw // 2, vy + vh // 2)
    )
    ref = top.rect if (top is not None and top.rect.right > top.rect.left and top.rect.bottom > top.rect.top) else Rect(vx, vy, vx + vw, vy + vh)
    if direction == "left":
        nx, ny = cx - dist, cy
    elif direction == "right":
        nx, ny = cx + dist, cy
    elif direction in ("up", "top"):
        nx, ny = cx, cy - dist
    elif direction in ("down", "bottom"):
        nx, ny = cx, cy + dist
    elif direction == "side":
        nx, ny = max(ref.left + 20, ref.right - 60), cy
    elif direction == "top_left":
        nx, ny = ref.left + 40, ref.top + 40
    elif direction == "top_right":
        nx, ny = max(ref.left + 40, ref.right - 60), ref.top + 40
    elif direction == "bottom_left":
        nx, ny = ref.left + 40, max(ref.top + 40, ref.bottom - 60)
    elif direction == "bottom_right":
        nx, ny = max(ref.left + 40, ref.right - 60), max(ref.top + 40, ref.bottom - 60)
    else:
        nx, ny = ref.center

    # Keep safely inside virtual desktop and away from (0..6, 0..6) corner failsafe.
    nx = max(vx + 8, min(vx + vw - 8, int(nx)))
    ny = max(vy + 8, min(vy + vh - 8, int(ny)))
    if 0 <= nx <= 6 and 0 <= ny <= 6:
        nx = 10
    driver.execute(Action(type="hover", x=nx, y=ny), [])
    nice = direction.replace("_", " ")
    if dist > 0:
        return f"Done — moved cursor {nice}."
    return f"Done — moved cursor to the {nice}."


def _scroll_viewport_center(driver: Any, direction: str, amount: int = 6) -> None:
    """Scroll in place when cursor is already inside the active window so Reels aren't interrupted."""
    _focus_target_desktop(driver)
    top = _top_desktop_window(driver)
    if top is not None and top.rect.right > top.rect.left and top.rect.bottom > top.rect.top:
        cur = win32_input.get_cursor_pos() if sys.platform == "win32" else None
        if cur is not None:
            px, py = cur
            if (
                top.rect.left + 12 <= px <= top.rect.right - 12
                and top.rect.top + 12 <= py <= top.rect.bottom - 12
            ):
                driver.execute(Action(type="scroll", direction=direction, amount=amount), [])
                return
        # Cursor is outside the active window: place on quiet right edge margin, never video center.
        edge_x = max(top.rect.left + 16, top.rect.right - 90)
        edge_y = max(top.rect.top + 16, min(top.rect.bottom - 16, (top.rect.top + top.rect.bottom) // 2))
        driver.execute(Action(type="scroll", direction=direction, amount=amount, x=edge_x, y=edge_y), [])
        return
    driver.execute(Action(type="scroll", direction=direction, amount=amount), [])


def _norm_label(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]+", " ", (text or "").lower())).strip()


def _match_uia_element(elements: list[Any], label: str) -> tuple[str, Rect] | None:
    q_norm = _norm_label(label)
    if not q_norm or not elements:
        return None
    best_score = -1
    best: tuple[str, Rect] | None = None
    for el in elements:
        name = (getattr(el, "name", "") or "").strip()
        rect = getattr(el, "rect", None)
        if not name or rect is None or rect.right <= rect.left or rect.bottom <= rect.top:
            continue
        n_norm = _norm_label(name)
        if not n_norm:
            continue
        if n_norm == q_norm:
            score = 115
        elif q_norm in n_norm:
            score = 85 - min(25, len(n_norm) - len(q_norm))
        else:
            ratio = difflib.SequenceMatcher(None, q_norm, n_norm).ratio()
            score = int(ratio * 75) if ratio >= 0.80 else -1
        if score > best_score:
            best_score = score
            best = (name, rect)
    return best


def _find_and_click_label(label: str, driver: Any, shield: Any = None) -> tuple[str, tuple[int, int]] | None:
    if not isinstance(driver, WindowsDriver) or sys.platform != "win32":
        return None
    top = _top_desktop_window(driver)
    if top is None or not top.hwnd:
        return None
    if shield is not None:
        try:
            if shield.is_window_blocked(top) is not None:
                return None
        except Exception:
            return None
    try:
        win32_uia.focus_hwnd_reliable(top.hwnd)
    except Exception:
        pass
    match: tuple[str, Rect] | None = None
    live_cache = getattr(driver, "_live_cache", None)
    if live_cache is not None:
        try:
            snap = live_cache.get_fresh(top.hwnd, top.title, top.rect, max_age=3.0)
            if snap is not None:
                match = _match_uia_element(snap.elements, label)
                if match is None and snap.ocr_words:
                    match = win32_ocr.find_text_match(snap.ocr_words, label)
        except Exception:
            match = None
    if match is None:
        try:
            els = win32_uia.extract_interactive_elements(top.hwnd, max_nodes=40, max_seconds=0.10)
            match = _match_uia_element(els, label)
        except Exception:
            match = None
    if match is None and top.rect.right > top.rect.left and top.rect.bottom > top.rect.top:
        try:
            match = win32_ocr.find_text_in_window(top.rect, label)
        except Exception:
            match = None
    if match is None:
        return None
    matched_name, rect = match
    if _RISKY_LABEL_RE.search(matched_name):
        return None
    cx, cy = rect.center
    driver.execute(Action(type="click", x=cx, y=cy), [])
    return (matched_name, (cx, cy))


def _resolve_pronoun_target(raw_target: str, last_target: list[str] | None) -> str | None:
    cleaned = _strip_conversational_filler(raw_target or "")
    low = cleaned.lower()
    if low in _PRONOUNS:
        return last_target[0] if (last_target and last_target[0]) else None
    if last_target is not None:
        last_target[0] = cleaned
    return cleaned


_KEEP_TAB_CLOSE_OTHERS_RE = re.compile(
    r"^(?:keep(?:\s+only)?(?:\s+(?:one|the|this))?\s+(?P<keep1>.+?)\s+tabs?\s+(?:and|then)\s+close\s+(?:all\s+)?(?:the\s+)?(?:other(?:s|\s+tabs?)?|rest)|"
    r"close\s+(?:all\s+)?(?:other\s+|the\s+other\s+)?tabs?\s+(?:except|but)\s+(?:for\s+)?(?:one\s+|the\s+)?(?P<keep2>.+?)(?:\s+tabs?)?|"
    r"close\s+(?:all\s+)?(?:the\s+)?(?:other\s+tabs?|other\s+tab|others|rest(?:\s+of\s+the\s+tabs?)?))$",
    re.IGNORECASE,
)
_SWITCH_TAB_RE = re.compile(
    r"^(?:switch\s+to|go\s+to|open)\s+(?:the\s+)?(.+?)\s+tab$",
    re.IGNORECASE,
)
_CLOSE_NAMED_TAB_RE = re.compile(
    r"^close\s+(?:the\s+)?(.+?)\s+tab$",
    re.IGNORECASE,
)
_TAB_WORD_RE = re.compile(r"\b(?:tabs?|others?|rest)\b", re.IGNORECASE)


def _find_browser_window(driver: Any) -> WindowInfo | None:
    top = _top_desktop_window(driver)
    if _is_browser_window(top):
        return top
    if isinstance(driver, WindowsDriver) and sys.platform == "win32":
        try:
            for win in win32_uia.list_desktop_windows(limit=12):
                if _is_browser_window(win):
                    return win
        except Exception:
            return None
    return None


def _list_browser_tabs(hwnd: int) -> list[Any]:
    try:
        els = win32_uia.extract_interactive_elements(hwnd, max_nodes=60, max_seconds=0.25)
    except Exception:
        return []
    return [
        el
        for el in els
        if getattr(el, "role", "").lower() == "tabitem"
        and el.rect.right > el.rect.left
        and el.rect.left > -10000
    ]


def _match_browser_tab(tabs: list[Any], query: str) -> Any | None:
    q_norm = _norm_label(query)
    if not q_norm or not tabs:
        return None
    for tab in tabs:
        if _norm_label(tab.name) == q_norm:
            return tab
    for tab in tabs:
        if q_norm in _norm_label(tab.name):
            return tab
    best_ratio = 0.0
    best_tab = None
    for tab in tabs:
        n_norm = _norm_label(tab.name)
        if not n_norm:
            continue
        for tok in [n_norm, *n_norm.split()]:
            ratio = difflib.SequenceMatcher(None, q_norm, tok).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_tab = tab
    return best_tab if best_ratio >= 0.72 else None


def _close_other_browser_tabs(keep_query: str | None, driver: Any) -> str:
    browser = _find_browser_window(driver)
    if browser is None or not browser.hwnd:
        return "I couldn't find an open browser window, so I didn't close anything."
    try:
        was_minimized = browser.rect.left < -10000
        win32_uia.focus_hwnd_reliable(browser.hwnd)
        if was_minimized:
            time.sleep(0.22)
    except Exception:
        pass
    tabs = _list_browser_tabs(browser.hwnd)
    if len(tabs) <= 1:
        return "There is only one tab open — I left it untouched."
    if keep_query:
        target_tab = _match_browser_tab(tabs, keep_query)
        if target_tab is None:
            return f"I couldn't find an open {keep_query} tab, so I left your browser tabs untouched."
    else:
        target_tab = _match_browser_tab(tabs, (browser.title or "").split("-")[0].strip()) or tabs[0]

    tx, ty = target_tab.rect.center
    driver.execute(Action(type="right_click", x=tx, y=ty), [])
    time.sleep(0.25)

    menu_hit: tuple[str, Rect] | None = None
    try:
        els = win32_uia.extract_interactive_elements(browser.hwnd, max_nodes=60, max_seconds=0.18)
        menu_hit = _match_uia_element(els, "Close other tabs")
    except Exception:
        menu_hit = None
    if menu_hit is None:
        try:
            br = browser.rect
            left = max(0, min(br.right - 220, tx - 40)) if br.right > br.left else max(0, tx - 40)
            top = max(0, ty)
            right = min(max(left + 420, br.right), left + 420) if br.right > br.left else left + 420
            bottom = min(max(top + 520, br.bottom), top + 520) if br.bottom > br.top else top + 520
            menu_hit = win32_ocr.find_text_in_window(Rect(left, top, right, bottom), "Close other tabs")
        except Exception:
            menu_hit = None

    if menu_hit is not None:
        mx, my = menu_hit[1].center
        driver.execute(Action(type="click", x=mx, y=my), [])
        label = keep_query or "this"
        return f"Done — kept {label} tab and closed the other tabs."

    driver.execute(Action(type="hotkey", keys=["escape"]), [])
    return "Couldn't find 'Close other tabs' in the tab menu — left your browser untouched."


def _focus_or_close_named_tab(query: str, *, close: bool, driver: Any) -> str:
    browser = _find_browser_window(driver)
    if browser is None or not browser.hwnd:
        return "I couldn't find an open browser window, so I didn't touch anything."
    try:
        was_minimized = browser.rect.left < -10000
        win32_uia.focus_hwnd_reliable(browser.hwnd)
        if was_minimized:
            time.sleep(0.22)
    except Exception:
        pass
    tabs = _list_browser_tabs(browser.hwnd)
    target = _match_browser_tab(tabs, query)
    if target is None:
        return f"I couldn't find an open {query} tab, so I left your browser open."
    tx, ty = target.rect.center
    driver.execute(Action(type="click", x=tx, y=ty), [])
    if close:
        time.sleep(0.08)
        driver.execute(Action(type="hotkey", keys=["ctrl", "w"]), [])
        return f"Done — closed the {query} tab."
    return f"Done — switched to the {query} tab."


def _try_instant_clause(
    clause: str,
    driver: Any,
    last_target: list[str] | None = None,
    shield: Any = None,
) -> str | None:
    raw_clause = _normalize_transcript((clause or "").strip())
    if _WAKE_ONLY_RE.match(raw_clause):
        return "Hey! I'm Pip — listening. What do you need?"
    text = _normalize_transcript(_strip_conversational_filler(raw_clause))
    if not text:
        return None
    low_full = text.lower()
    if re.fullmatch(r"(?:open|launch|start|go\s+to|visit)", low_full):
        return "What would you like me to open?"

    # Compound fast-path: Instagram Reels / YouTube Shorts
    if _IG_REELS_COMPOUND_RE.match(text):
        _open_uri_safe("https://www.instagram.com/reels/", driver)
        return "Done — I opened Instagram Reels."
    if _YT_SHORTS_COMPOUND_RE.match(text):
        _open_uri_safe("https://www.youtube.com/shorts/", driver)
        return "Done — I opened YouTube Shorts."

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
        verb = (m_yt_open.group(1) or "").strip().lower()
        query = _strip_conversational_filler(m_yt_open.group(2))
        if query:
            if verb == "play":
                watch_url = _resolve_youtube_watch_url(query)
                _open_uri_safe(watch_url, driver)
                return f"Done — playing “{query}” on YouTube."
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
    if low_full in ("mute tab", "unmute tab", "toggle tab mute"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "m"]), [])
        return "Done — toggled tab mute."
    if low_full in ("open comments", "show comments", "comments"):
        clicked = _find_and_click_label("Comments", driver, shield=shield)
        if clicked is not None:
            return f"Done — clicked {clicked[0]}."
        return None
    if low_full in ("like", "like this", "like video", "like reel"):
        clicked = _find_and_click_label("Like", driver, shield=shield)
        if clicked is not None:
            return f"Done — clicked {clicked[0]}."
        return None
    if low_full in ("subscribe",):
        clicked = _find_and_click_label("Subscribe", driver, shield=shield)
        if clicked is not None:
            return f"Done — clicked {clicked[0]}."
        return None
    if low_full in ("share", "share this", "share video"):
        clicked = _find_and_click_label("Share", driver, shield=shield)
        if clicked is not None:
            return f"Done — clicked {clicked[0]}."
        return None
    if low_full in _SYSTEM_MUTE_CMDS:
        driver.execute(Action(type="hotkey", keys=["volume_mute"]), [])
        return "Done — toggled system mute."
    if _VIDEO_MUTE_RE.match(text) or low_full in ("mute", "unmute", "toggle mute"):
        explicit_video = bool(_VIDEO_MUTE_RE.match(text))
        want_unmute = low_full.startswith("unmute")
        want_mute = low_full.startswith("mute")
        if explicit_video or _is_browser_window(_top_desktop_window(driver)):
            _focus_target_desktop(driver)
            if want_unmute:
                labels = ("Audio is muted", "Unmute", "Toggle audio", "Mute")
            elif want_mute:
                labels = ("Audio is playing", "Mute", "Toggle audio", "Unmute")
            else:
                labels = ("Toggle audio", "Audio is muted", "Audio is playing", "Unmute", "Mute")
            for lbl in labels:
                if _find_and_click_label(lbl, driver, shield=shield) is not None:
                    return "Done — unmuted." if want_unmute else "Done — toggled video audio."
            driver.execute(Action(type="hotkey", keys=["m"]), [])
            return "Done — unmuted." if want_unmute else "Done — toggled video audio."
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
    if low_full in ("close tab",) or _CLOSE_CURRENT_TAB_RE.match(text):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "w"]), [])
        return "Done — closed the current tab."
    if low_full in ("reopen tab", "reopen closed tab", "undo close tab", "restore closed tab"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "shift", "t"]), [])
        return "Done — reopened the last closed tab."
    if low_full in ("next tab", "switch tab"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "tab"]), [])
        return "Done — switched to the next tab."
    if low_full in ("previous tab", "prev tab"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "shift", "tab"]), [])
        return "Done — switched to the previous tab."
    m_keep_tabs = _KEEP_TAB_CLOSE_OTHERS_RE.match(text)
    if m_keep_tabs:
        keep_q = _strip_conversational_filler(m_keep_tabs.group("keep1") or m_keep_tabs.group("keep2") or "")
        return _close_other_browser_tabs(keep_q or None, driver)
    m_sw_tab = _SWITCH_TAB_RE.match(text)
    if m_sw_tab:
        tab_q = _strip_conversational_filler(m_sw_tab.group(1))
        if tab_q:
            return _focus_or_close_named_tab(tab_q, close=False, driver=driver)
    m_cl_tab = _CLOSE_NAMED_TAB_RE.match(text)
    if m_cl_tab:
        tab_q = _strip_conversational_filler(m_cl_tab.group(1))
        if tab_q:
            return _focus_or_close_named_tab(tab_q, close=True, driver=driver)
    if low_full in ("close window", "close this", "close this window"):
        driver.execute(Action(type="close_window", window_title=None), [])
        return "Done — closed the active window."
    m_close = _CLOSE_RE.match(text)
    if m_close:
        raw_t = (m_close.group(1) or "").strip()
        if _TAB_WORD_RE.search(raw_t):
            return "Tell me which tab to keep or close — I won't close the whole browser window."
        if not re.search(r"\b(?:and|then)\b", raw_t, re.IGNORECASE):
            target = _resolve_pronoun_target(raw_t, last_target)
            if target:
                driver.execute(Action(type="close_window", window_title=target), [])
                return f"Done — closed {target}."
    if low_full in ("refresh", "reload", "refresh page", "reload page"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "r"]), [])
        return "Done — refreshed."
    if low_full in ("go back",):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["alt", "left"]), [])
        return "Done — went back."
    if low_full in ("go forward", "forward"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["alt", "right"]), [])
        return "Done — went forward."
    if low_full in ("snap left", "snap window left", "split screen left"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["win", "left"]), [])
        return "Done — snapped window left."
    if low_full in ("snap right", "snap window right", "split screen right"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["win", "right"]), [])
        return "Done — snapped window right."
    if low_full in ("focus address bar", "address bar", "url bar"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "l"]), [])
        return "Done — focused the address bar."
    if low_full in ("reset zoom",):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "0"]), [])
        return "Done — reset zoom."
    if low_full in ("open downloads", "downloads tab"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "j"]), [])
        return "Done — opened downloads."
    if low_full in ("open history", "browser history"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "h"]), [])
        return "Done — opened history."
    if low_full in ("open bookmarks", "bookmarks"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "shift", "o"]), [])
        return "Done — opened bookmarks."
    m_find = _FIND_ON_PAGE_RE.match(text)
    if m_find:
        query = m_find.group(1).strip()
        is_explicit = low_full.startswith("find on page ")
        if query and (is_explicit or not re.match(r"^(?:out|me|how|why|what|who|where|when|a\s+way)\b", query, re.IGNORECASE)):
            _focus_target_desktop(driver)
            driver.execute(Action(type="hotkey", keys=["ctrl", "f"]), [])
            time.sleep(0.04)
            driver.execute(Action(type="type", text=query), [])
            driver.execute(Action(type="hotkey", keys=["enter"]), [])
            return f"Done — finding “{query}” on page."
    if low_full in ("skip forward", "forward 10 seconds", "skip 10 seconds", "fast forward"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["l"]), [])
        return "Done — skipped forward 10 seconds."
    if low_full in ("rewind", "back 10 seconds", "rewind 10 seconds", "skip back"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["j"]), [])
        return "Done — rewound 10 seconds."
    if low_full in ("captions", "subtitles", "toggle captions", "turn on captions", "turn off captions"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["c"]), [])
        return "Done — toggled captions."
    if low_full in ("theater mode", "theatre mode"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["t"]), [])
        return "Done — toggled theater mode."
    if low_full in ("miniplayer", "mini player"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["i"]), [])
        return "Done — toggled miniplayer."
    if low_full in _SCROLL_DOWN_CMDS:
        _scroll_viewport_center(driver, "down", amount=6)
        return "Done — scrolled down."
    if low_full in _SCROLL_UP_CMDS:
        _scroll_viewport_center(driver, "up", amount=6)
        return "Done — scrolled up."
    if low_full in ("scroll to top", "go to top"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "home"]), [])
        return "Done — scrolled to top."
    if low_full in ("scroll to bottom", "go to bottom"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "end"]), [])
        return "Done — scrolled to bottom."
    move_spec = _parse_cursor_move(text)
    if move_spec is not None:
        return _move_cursor_relative(move_spec, driver)
    if low_full in ("select all",):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "a"]), [])
        return "Done — selected all."
    if low_full in ("fullscreen", "full screen", "exit fullscreen", "exit full screen"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["f11"]), [])
        return "Done — toggled fullscreen."
    if low_full in ("zoom in",):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "="]), [])
        return "Done — zoomed in."
    if low_full in ("zoom out",):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "-"]), [])
        return "Done — zoomed out."
    if low_full in ("press enter", "hit enter", "enter"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["enter"]), [])
        return "Done — pressed Enter."
    if low_full in ("press escape", "hit escape", "escape"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["escape"]), [])
        return "Done — pressed Escape."
    if low_full in ("switch window", "next window", "alt tab"):
        driver.execute(Action(type="hotkey", keys=["alt", "tab"]), [])
        return "Done — switched window."
    if low_full in _SAFE_SINGLE_KEYS:
        vk_name, label = _SAFE_SINGLE_KEYS[low_full]
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=[vk_name]), [])
        return f"Done — {label}."
    m_click = _CLICK_LABEL_RE.match(text)
    if m_click:
        label = _strip_conversational_filler(m_click.group(1))
        if label and not re.search(r"\b(?:and|then)\b", label, re.IGNORECASE):
            clicked = _find_and_click_label(label, driver, shield=shield)
            if clicked is not None:
                return f"Done — clicked {clicked[0]}."
            return None
    if low_full in ("take a screenshot", "screenshot"):
        driver.execute(Action(type="hotkey", keys=["win", "shift", "s"]), [])
        return "Done — screenshot snip opened."
    if low_full == "copy":
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "c"]), [])
        return "Done — copied."
    if low_full == "cut":
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "x"]), [])
        return "Done — cut."
    if low_full == "paste":
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "v"]), [])
        return "Done — pasted."
    if low_full == "undo":
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "z"]), [])
        return "Done — undone."
    if low_full == "redo":
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "y"]), [])
        return "Done — redone."
    if low_full in ("new file", "new document"):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "n"]), [])
        return "Done — created a new file."
    if low_full == "bold":
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "b"]), [])
        return "Done — toggled bold."
    if low_full in ("save",):
        _focus_target_desktop(driver)
        driver.execute(Action(type="hotkey", keys=["ctrl", "s"]), [])
        return "Done — saved."
    m_folder = _QUICK_FOLDER_OPEN_RE.match(text)
    if m_folder:
        folder_key = m_folder.group(1).lower()
        sub = _QUICK_FOLDERS.get(folder_key)
        if sub:
            folder_path = os.path.expanduser(f"~/{sub}")
            driver.execute(Action(type="open_app", app=f'explorer.exe "{folder_path}"'), [])
            return f"Done — opened {sub} folder."

    m_focus = _FOCUS_RE.match(text)
    if m_focus:
        win_name = _strip_conversational_filler(m_focus.group(1))
        if win_name:
            driver.execute(Action(type="focus_window", window_title=win_name), [])
            return f"Done — switched to {win_name}."

    m_type_enter = _TYPE_AND_ENTER_RE.match(text)
    if m_type_enter:
        payload = m_type_enter.group(1).strip()
        if payload and not (low_full.startswith("write ") and _WRITE_PROMPT_RE.match(payload)):
            _focus_target_desktop(driver)
            driver.execute(Action(type="type", text=payload), [])
            driver.execute(Action(type="hotkey", keys=["enter"]), [])
            return f"Done — typed “{payload}” and pressed Enter."

    m_type = _TYPE_RE.match(text)
    if m_type:
        payload = m_type.group(1).strip()
        if payload and not (low_full.startswith("write ") and _WRITE_PROMPT_RE.match(payload)):
            _focus_target_desktop(driver)
            driver.execute(Action(type="type", text=payload), [])
            return f"Done — typed “{payload}”."

    m_site_on = _SITE_SEARCH_ON_RE.match(text)
    if m_site_on:
        query, site = m_site_on.group(1).strip(), m_site_on.group(2).lower()
        if query and site in _SITE_SEARCH_URLS:
            _open_uri_safe(_SITE_SEARCH_URLS[site].format(q=quote_plus(query)), driver)
            return f"Done — searching {site.title()} for “{query}”."

    m_site_for = _SITE_SEARCH_FOR_RE.match(text)
    if m_site_for:
        site, query = m_site_for.group(1).lower(), m_site_for.group(2).strip()
        if query and site in _SITE_SEARCH_URLS:
            _open_uri_safe(_SITE_SEARCH_URLS[site].format(q=quote_plus(query)), driver)
            return f"Done — searching {site.title()} for “{query}”."

    setting_hit = _match_windows_setting(text)
    if setting_hit is not None:
        s_name, s_uri = setting_hit
        _open_uri_safe(s_uri, driver)
        return f"Done — opened {s_name} settings."

    m_yt = _SEARCH_YT_RE.match(text)
    if m_yt and text.lower().startswith("search youtube"):
        query = m_yt.group(1).strip()
        if query:
            _open_uri_safe(f"https://www.youtube.com/results?search_query={quote_plus(query)}", driver)
            return f"Done — I opened YouTube search for “{query}”. What would you like me to do next?"

    if low_full in ("play", "play this", "play it", "play video", "play song"):
        _focus_target_desktop(driver)
        if _is_browser_window(_top_desktop_window(driver)):
            driver.execute(Action(type="hotkey", keys=["k"]), [])
        else:
            driver.execute(Action(type="hotkey", keys=["media_play_pause"]), [])
        return "Done — toggled playback."

    m_play = _PLAY_MEDIA_RE.match(text)
    if m_play:
        query = _strip_conversational_filler(m_play.group(1) or "")
        platform = (m_play.group(2) or "").strip().lower()
        q_low = query.lower()
        if query and q_low not in _GENERIC_MUSIC_WORDS and q_low not in ("this", "it", "video", "song"):
            top_win = _top_desktop_window(driver)
            on_spotify = bool(
                platform == "spotify"
                or (
                    not platform
                    and top_win is not None
                    and (
                        (top_win.process_name or "").strip().lower() == "spotify.exe"
                        or "spotify" in (top_win.title or "").lower()
                    )
                )
            )
            if on_spotify:
                if top_win is not None and (top_win.process_name or "").strip().lower() == "spotify.exe":
                    _focus_target_desktop(driver)
                    driver.execute(Action(type="hotkey", keys=["ctrl", "k"]), [])
                    time.sleep(0.25)
                    driver.execute(Action(type="type", text=query), [])
                    time.sleep(0.55)
                    driver.execute(Action(type="hotkey", keys=["enter"]), [])
                else:
                    _open_uri_safe(f"spotify:search:{quote_plus(query)}", driver)
                return f"Done — playing “{query}” on Spotify."
            watch_url = _resolve_youtube_watch_url(query)
            _open_uri_safe(watch_url, driver)
            return f"Done — playing “{query}” on YouTube."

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
    text = _normalize_transcript(_strip_conversational_filler(clause))
    if not text:
        return False
    low = text.lower()
    if low.startswith(("type ", "write ")):
        return False
    if (
        _MINIMIZE_RE.match(text)
        or _MAXIMIZE_RE.match(text)
        or _CLOSE_RE.match(text)
        or _FOCUS_RE.match(text)
        or _OPEN_RE.match(text)
        or _CLICK_LABEL_RE.match(text)
        or _VIDEO_MUTE_RE.match(text)
        or _parse_cursor_move(text) is not None
        or _match_windows_setting(text) is not None
        or _SITE_SEARCH_ON_RE.match(text) is not None
        or _SITE_SEARCH_FOR_RE.match(text) is not None
    ):
        return True
    if (
        low in _SCROLL_DOWN_CMDS
        or low in _SCROLL_UP_CMDS
        or low in _SYSTEM_MUTE_CMDS
        or low in _SAFE_SINGLE_KEYS
        or low in (
            "play music", "resume music", "pause", "pause music", "play pause", "resume",
            "next song", "next track", "skip song", "skip track",
            "previous song", "previous track", "last song", "prev track",
            "mute", "unmute", "toggle mute", "volume up", "volume down",
            "show desktop", "go to desktop", "minimize all", "new tab", "close tab",
            "close window", "refresh", "reload", "go back", "go forward", "forward",
            "snap left", "snap window left", "split screen left",
            "snap right", "snap window right", "split screen right",
            "focus address bar", "address bar", "url bar", "reset zoom",
            "open downloads", "downloads tab", "open history", "browser history",
            "open bookmarks", "bookmarks",
            "skip forward", "forward 10 seconds", "skip 10 seconds", "fast forward",
            "rewind", "back 10 seconds", "rewind 10 seconds", "skip back",
            "captions", "subtitles", "toggle captions", "turn on captions", "turn off captions",
            "theater mode", "theatre mode", "miniplayer", "mini player",
            "copy", "cut", "paste", "undo", "redo", "new file", "new document", "bold", "save",
            "scroll to top", "scroll to bottom",
            "select all", "fullscreen", "full screen", "exit fullscreen", "exit full screen",
            "zoom in", "zoom out", "press enter", "hit enter", "enter",
            "press escape", "hit escape", "escape", "switch window", "next window", "alt tab",
        )
        or _FIND_ON_PAGE_RE.match(text) is not None
        or _QUICK_FOLDER_OPEN_RE.match(text) is not None
    ):
        return True
    return False


def try_instant_action(goal: str, driver: Any, shield: Any = None) -> str | None:
    """Fast-path safe unambiguous desktop actions (apps, window min/max/close, OCR clicks, scroll, media)."""
    raw = _normalize_transcript((goal or "").strip())
    if not raw or len(raw) > 240 or _SHELL_WORDS_RE.search(raw):
        return None

    # Compound safe window/app/media/click chain (e.g. "minimize Antigravity and then open Edge or maximize that").
    # Never intercept "open notepad and type hi" (kept for AgentController).
    if _WAKE_ONLY_RE.match(raw):
        return "Hey! I'm Pip — listening. What do you need?"
    chain_raw = _strip_conversational_filler(raw)
    if (
        _IG_REELS_COMPOUND_RE.match(chain_raw)
        or _YT_SHORTS_COMPOUND_RE.match(chain_raw)
        or _KEEP_TAB_CLOSE_OTHERS_RE.match(chain_raw)
    ):
        return _try_instant_clause(chain_raw, driver, shield=shield)
    if _CHAIN_SPLIT_RE.search(chain_raw) and not _SPOTIFY_PLAY_RE.match(chain_raw) and not _YT_OPEN_AND_RE.match(chain_raw):
        parts = [p.strip() for p in _CHAIN_SPLIT_RE.split(chain_raw) if p.strip()]
        if len(parts) >= 2:
            norm_parts: list[str] = []
            saw_open = False
            all_ok = True
            for p in parts:
                p_clean = _normalize_transcript(_strip_conversational_filler(p))
                if saw_open and p_clean.lower() in _SAFE_SITES:
                    p_clean = f"open {p_clean}"
                if not _is_chainable_clause(p_clean):
                    all_ok = False
                    break
                if _OPEN_RE.match(p_clean):
                    saw_open = True
                norm_parts.append(p_clean)
            if all_ok:
                last_target = [""]
                done_parts: list[str] = []
                prev_opened = False
                pre_open_hwnd = 0
                for p_clean in norm_parts:
                    if prev_opened and _CLICK_LABEL_RE.match(p_clean):
                        waited = 0.0
                        appeared = False
                        while waited < 1.0:
                            try:
                                if pre_open_hwnd and hasattr(driver, "active_window_info") and driver.active_window_info().hwnd != pre_open_hwnd:
                                    appeared = True
                                    break
                            except Exception:
                                pass
                            time.sleep(0.08)
                            waited += 0.08
                        if appeared:
                            time.sleep(0.25)
                    try:
                        pre_open_hwnd = int(driver.active_window_info().hwnd or 0) if hasattr(driver, "active_window_info") else 0
                    except Exception:
                        pre_open_hwnd = 0
                    res = _try_instant_clause(p_clean, driver, last_target=last_target, shield=shield)
                    if res is None:
                        done_parts = []
                        break
                    prev_opened = bool(_OPEN_RE.match(p_clean))
                    short = re.sub(r"^Done\s*—\s*", "", res)
                    short = re.sub(r"\s*What would you like me to do next\?$", "", short).strip().rstrip(".")
                    done_parts.append(short)
                if done_parts:
                    return "Done — " + ", ".join(done_parts) + "."

    clauses = [part.strip() for part in re.split(r"[.?!;\n]+", raw) if part.strip()]
    candidates = [*reversed(clauses), raw] if len(clauses) > 1 else [raw]
    for candidate in candidates:
        reply = _try_instant_clause(candidate, driver, shield=shield)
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


_SPECULATIVE_APPS = (
    "youtube", "instagram", "microsoft edge", "edge", "chrome", "notepad",
    "spotify", "discord", "vs code", "vscode", "settings", "calculator",
    "file explorer", "whatsapp",
)


def _speculative_focus(goal: str, driver: Any, shield: Any = None) -> None:
    """Focus an already-open non-blocked target window while the planner is still thinking."""
    if not isinstance(driver, WindowsDriver) or sys.platform != "win32":
        return
    low = (goal or "").lower()
    for name in _SPECULATIVE_APPS:
        if re.search(rf"\b{re.escape(name)}\b", low):
            try:
                win = win32_uia.find_desktop_window(name)
                if win is None or not win.hwnd or win32_uia.is_overlay_window(win):
                    return
                if shield is not None and shield.is_window_blocked(win) is not None:
                    return
                win32_uia.focus_hwnd_reliable(win.hwnd)
                return
            except Exception:
                return


class AgentBridgeRuntime:
    """Bridges Companion Island HTTP calls to Open Skydive's full AgentController + safe fast-path."""

    def __init__(
        self,
        app_container: Any = None,
        live_cache: LiveScreenCache | None = None,
        skill_memory: SkillMemory | None = None,
        on_confirm_hook: Callable[[], None] | None = None,
    ) -> None:
        self._app = app_container
        self._live_cache = live_cache
        self._skill_memory = skill_memory
        self._on_confirm_hook = on_confirm_hook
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
        self._active_goal = ""
        self._last_goal = ""
        self._learned_run_id = -1
        self._route_mode = "antigravity"
        self._routing_pref = "auto"
        self._pip_profile = "live"
        self._guide_mode = False
        self._ws_hub: WebSocketHub | None = None
        self._route_note = ""
        self._prefetched_goal = ""
        self._prefetched_rid = 0
        self._prefetched_reply: str | None = None
        self._prefetched_at = 0.0
        self._chat_cancel = threading.Event()
        self._queue_cancel = threading.Event()
        self._timings: deque[dict[str, Any]] = deque(maxlen=20)
        self._chat_history: deque[tuple[str, str]] = deque(maxlen=8)
        self._brain_dl: dict[str, Any] = {
            "active": False,
            "id": "",
            "stage": "idle",
            "percent": 0,
            "error": "",
        }
        self._http: Any = None
        if app_container is not None:
            self._sync_initial_route(app_container)

    def _agy_available(self, app: Any = None) -> bool:
        target = app if app is not None else self._app
        agy = getattr(target, "antigravity", None) if target is not None else None
        if agy is None:
            return False
        try:
            return bool(agy.available())
        except Exception:
            return False

    def _is_online(self, force: bool = False) -> bool:
        conn = getattr(self._app, "connectivity", None) if self._app is not None else None
        if conn is None:
            return True
        try:
            if not force and hasattr(conn, "cached_online"):
                return bool(conn.cached_online())
            return bool(conn.is_online(force=force))
        except Exception:
            return True

    def _mark_online(self, online: bool) -> None:
        conn = getattr(self._app, "connectivity", None) if self._app is not None else None
        if conn is not None and hasattr(conn, "mark"):
            try:
                conn.mark(online)
            except Exception:
                pass

    def _persist_config_key(self, app: Any, key: str, value: Any) -> None:
        cfg_path = getattr(app, "config_path", None)
        if cfg_path is None:
            return
        try:
            path = Path(cfg_path)
            raw: dict[str, Any] = {}
            if path.is_file():
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
            raw[key] = value
            path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass

    def list_local_models(self) -> dict[str, Any]:
        app = self._ensure_app()
        cfg = getattr(app, "config", None)
        base = str(getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
        active = str(getattr(cfg, "ollama_model", "") or "").strip()
        models = list_ollama_models(base)
        return {
            "ok": True,
            "active": active,
            "models": models,
            "ollama_running": bool(models),
        }

    def list_pip_brains(self) -> dict[str, Any]:
        app = self._ensure_app()
        cfg = getattr(app, "config", None)
        base = str(getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
        active_name = str(getattr(cfg, "ollama_model", "") or "").strip().lower()
        installed_models = list_ollama_models(base)
        inst_low = {m.lower() for m in installed_models}
        items: list[dict[str, Any]] = []
        for entry in _PIP_BRAIN_CATALOG:
            oname = entry["ollama_name"].lower()
            is_inst = oname in inst_low or f"{oname}:latest" in inst_low
            is_act = active_name == oname or active_name == f"{oname}:latest"
            items.append(
                {
                    "id": entry["id"],
                    "ollama_name": entry["ollama_name"],
                    "label": entry["label"],
                    "size_label": entry["size_label"],
                    "desc": entry["desc"],
                    "installed": is_inst,
                    "active": is_act,
                }
            )
        with self._lock:
            dl = dict(self._brain_dl)
        return {"ok": True, "brains": items, "download": dl}

    def install_pip_brain(self, brain_id: str) -> dict[str, Any]:
        clean_id = (brain_id or "").strip().lower()
        entry = next((b for b in _PIP_BRAIN_CATALOG if b["id"] == clean_id), None)
        if entry is None:
            return {"ok": False, "error": f"Unknown Pip Brain version: {brain_id!r}"}
        with self._lock:
            if self._brain_dl.get("active"):
                return {"ok": False, "error": "Another Pip Brain download is already running."}
            self._brain_dl = {
                "active": True,
                "id": clean_id,
                "stage": "downloading",
                "percent": 0,
                "error": "",
            }

        def _worker() -> None:
            dest_dir = get_user_data_dir() / "brains"
            dest_dir.mkdir(parents=True, exist_ok=True)
            gguf_path = dest_dir / entry["filename"]
            tmp_path = dest_dir / (entry["filename"] + ".part")
            modelfile_path = dest_dir / f"Modelfile.{clean_id}"
            try:
                if httpx is None:
                    raise RuntimeError("HTTP client (httpx) is unavailable.")
                with httpx.stream("GET", entry["url"], follow_redirects=True, timeout=60.0) as resp:
                    if resp.status_code == 404:
                        raise RuntimeError("Release asset not uploaded yet (tag: pip-brains).")
                    resp.raise_for_status()
                    total = int(resp.headers.get("Content-Length") or 0)
                    got = 0
                    with tmp_path.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            got += len(chunk)
                            if total > 0:
                                pct = min(90, int(round((got / total) * 90.0)))
                                with self._lock:
                                    self._brain_dl["percent"] = pct
                tmp_path.replace(gguf_path)

                with self._lock:
                    self._brain_dl["stage"] = "installing"
                    self._brain_dl["percent"] = 95

                modelfile_path.write_text(
                    f"FROM {gguf_path.as_posix()}\n"
                    "PARAMETER temperature 0.1\n"
                    "PARAMETER num_ctx 1024\n"
                    "PARAMETER repeat_penalty 1.1\n"
                    "PARAMETER stop <|im_end|>\n",
                    encoding="utf-8",
                )
                app = self._ensure_app()
                cfg = getattr(app, "config", None)
                base = str(getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
                _ensure_ollama_running(base)
                ollama_exe = _find_ollama_exe()
                if not ollama_exe:
                    raise RuntimeError("Ollama is not installed — install Ollama from ollama.com first.")
                kwargs: dict[str, Any] = {"check": False}
                if sys.platform == "win32":
                    kwargs["creationflags"] = 0x08000000
                proc = subprocess.run(
                    [ollama_exe, "create", entry["ollama_name"], "-f", str(modelfile_path)],
                    cwd=str(dest_dir),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    **kwargs,
                )
                if proc.returncode != 0:
                    err_txt = (proc.stderr or "").strip()[:180]
                    raise RuntimeError(f"ollama create failed: {err_txt or proc.returncode}")

                self.set_local_model(entry["ollama_name"])
                with self._lock:
                    self._brain_dl = {
                        "active": False,
                        "id": clean_id,
                        "stage": "done",
                        "percent": 100,
                        "error": "",
                    }
            except Exception as exc:
                try:
                    if tmp_path.is_file():
                        tmp_path.unlink()
                except OSError:
                    pass
                with self._lock:
                    self._brain_dl = {
                        "active": False,
                        "id": clean_id,
                        "stage": "error",
                        "percent": 0,
                        "error": str(exc)[:220],
                    }

        threading.Thread(target=_worker, name=f"pip-brain-dl-{clean_id}", daemon=True).start()
        return {"ok": True, "id": clean_id, "stage": "downloading"}

    def set_local_model(self, model_name: str) -> dict[str, Any]:
        clean = (model_name or "").strip()
        if not clean:
            return {"ok": False, "error": "Model name cannot be empty."}
        app = self._ensure_app()
        cfg = getattr(app, "config", None)
        if cfg is not None:
            cfg.ollama_model = clean
        self._persist_config_key(app, "ollama_model", clean)
        self._sync_initial_route(app)
        threading.Thread(
            target=self.prewarm_local_qwen,
            args=("10m",),
            name="ollama-model-prewarm",
            daemon=True,
        ).start()
        if self._ws_hub is not None:
            self._ws_hub.broadcast({"type": "route", "data": self.route_info})
        return {"ok": True, "model": clean, "route_note": self._route_note}

    def _persist_routing_pref(self, app: Any, pref: str) -> None:
        self._persist_config_key(app, "routing_mode", pref)

    def _persist_pip_profile(self, app: Any, profile: str) -> None:
        self._persist_config_key(app, "pip_profile", profile)

    def _live_screen_active(self) -> bool:
        lc = self._live_cache
        if lc is None:
            return False
        if hasattr(lc, "is_running"):
            try:
                return bool(lc.is_running())
            except Exception:
                return False
        return False

    def set_pip_profile(self, profile: str) -> dict[str, Any]:
        """Switch between 'live' (Pip real-time live screen engine) and 'lite' (Pip Lite snapshot trick)."""
        clean = (profile or "").strip().lower()
        if clean not in _VALID_PIP_PROFILES:
            return {"ok": False, "error": f"Invalid pip_profile: {profile!r}"}
        app = self._ensure_app()
        cfg = getattr(app, "config", None)
        if cfg is not None:
            cfg.pip_profile = clean
        self._persist_pip_profile(app, clean)
        with self._cond:
            self._pip_profile = clean
            self._bump_locked()
        if clean == "lite":
            self.stop_live_screen()
            if hasattr(app.driver, "_live_cache"):
                app.driver._live_cache = None
        else:
            self.start_live_screen()
        return {
            "ok": True,
            "pip_profile": clean,
            "live_screen_active": self._live_screen_active(),
        }

    def set_ws_hub(self, hub: WebSocketHub) -> None:
        self._ws_hub = hub

    def set_guide_mode(self, enabled: bool) -> dict[str, Any]:
        """Toggle non-destructive Guide mode (point/highlight without clicking or typing)."""
        flag = bool(enabled)
        app = self._ensure_app()
        cfg = getattr(app, "config", None)
        if cfg is not None:
            cfg.guide_mode = flag
        self._persist_config_key(app, "guide_mode", flag)
        with self._cond:
            self._guide_mode = flag
            self._bump_locked()
        if self._ws_hub is not None:
            self._ws_hub.broadcast({"type": "guide_mode", "enabled": flag})
        return {"ok": True, "guide_mode": flag}

    def _local_label(self, app: Any = None) -> str:
        target = app if app is not None else self._app
        cfg = getattr(target, "config", None) if target is not None else None
        model = str(getattr(cfg, "ollama_model", "") or "").lower()
        return "pip-brain" if "pip-brain" in model else "Local Qwen"

    def _local_short_label(self, app: Any = None) -> str:
        target = app if app is not None else self._app
        cfg = getattr(target, "config", None) if target is not None else None
        model = str(getattr(cfg, "ollama_model", "") or "").lower()
        return "pip-brain" if "pip-brain" in model else "Qwen"

    def _sync_initial_route(self, app: Any) -> None:
        cfg = getattr(app, "config", None)
        pref = str(getattr(cfg, "routing_mode", "auto") or "auto").strip().lower()
        if pref not in _VALID_ROUTING_PREFS:
            pref = "auto"
        pip_prof = str(getattr(cfg, "pip_profile", "live") or "live").strip().lower()
        if pip_prof not in _VALID_PIP_PROFILES:
            pip_prof = "live"
        provider = str(getattr(cfg, "llm_provider", "openrouter") or "openrouter").strip().lower()
        online = True
        conn = getattr(app, "connectivity", None)
        if conn is not None:
            try:
                online = bool(conn.is_online())
            except Exception:
                online = True
        local_lbl = self._local_label(app)
        local_short = self._local_short_label(app)
        with self._cond:
            self._routing_pref = pref
            self._pip_profile = pip_prof
            self._guide_mode = bool(getattr(cfg, "guide_mode", False))
            if pref == "offline":
                self._route_mode = "offline"
                self._route_note = f"Offline · {local_lbl}"
            elif pref == "local":
                self._route_mode = "local"
                self._route_note = f"{local_lbl} mode"
            elif pref == "online":
                if online and self._agy_available(app):
                    self._route_mode = "antigravity"
                    self._route_note = "Online · Antigravity"
                else:
                    self._route_mode = "offline"
                    self._route_note = "Offline — Online mode requires internet"
            elif pref == "smart":
                if online and self._agy_available(app):
                    self._route_mode = "antigravity"
                    self._route_note = f"Smart · {local_short} + Helium"
                else:
                    self._route_mode = "offline"
                    self._route_note = "Smart · Offline"
            elif provider == "antigravity" and self._agy_available(app):
                if online:
                    self._route_mode = "antigravity"
                    self._route_note = ""
                else:
                    self._route_mode = "offline"
                    self._route_note = f"Auto · Offline ({local_lbl})"
            else:
                self._route_mode = "local"
                self._route_note = ""

    def _record_timing(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self._timings.append(dict(entry))

    def timings(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._timings)

    def prewarm_local_qwen(self, keep_alive: str = "30m") -> None:
        """Warm local Ollama Qwen in RAM so Offline/Local/Smart simple turns reply in ~0.4s."""
        try:
            if self._app is None or httpx is None:
                return
            cfg = getattr(self._app, "config", None)
            base = str(getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
            model = str(getattr(cfg, "ollama_model", "qwen2.5:1.5b") or "qwen2.5:1.5b").strip()
            client = self._http_client()
            if client is None:
                return
            client.post(
                f"{base}/api/chat",
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": "hi"}],
                    "stream": False,
                    "think": False,
                    "keep_alive": keep_alive,
                    "options": {"num_ctx": 1024, "num_predict": 1, "num_thread": 4, "temperature": 0.1},
                },
                timeout=20.0,
            )
        except Exception:
            pass

    def unload_local_qwen(self) -> None:
        """Ask local Ollama to evict Qwen from RAM immediately when returning to Antigravity."""
        try:
            if self._app is None or httpx is None:
                return
            cfg = getattr(self._app, "config", None)
            base = str(getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
            model = str(getattr(cfg, "ollama_model", "qwen2.5:1.5b") or "qwen2.5:1.5b").strip()
            client = self._http_client()
            if client is None:
                return
            client.post(
                f"{base}/api/chat",
                json={"model": model, "messages": [], "keep_alive": 0},
                timeout=3.0,
            )
        except Exception:
            pass

    def close_antigravity(self) -> None:
        """Shut down the persistent official Antigravity CLI worker if wired."""
        agy = getattr(self._app, "antigravity", None) if self._app is not None else None
        if agy is not None and hasattr(agy, "close"):
            try:
                agy.close()
            except Exception:
                pass

    def set_routing_mode(self, mode: str) -> dict[str, Any]:
        """Switch routing preference between auto, smart, online, offline, and legacy local."""
        pref = (mode or "").strip().lower()
        if pref not in _VALID_ROUTING_PREFS:
            return {"ok": False, "error": f"Invalid routing mode: {mode!r}"}
        app = self._ensure_app()
        cfg = getattr(app, "config", None)
        if cfg is not None:
            cfg.routing_mode = pref
        self._persist_routing_pref(app, pref)
        agy = getattr(app, "antigravity", None)
        provider = str(getattr(cfg, "llm_provider", "openrouter") or "openrouter").strip().lower()
        online = self._is_online(force=(pref in ("auto", "smart", "online")))
        if pref == "auto":
            if agy is not None and hasattr(agy, "clear_cooldown"):
                try:
                    agy.clear_cooldown()
                except Exception:
                    pass
            if online and provider == "antigravity" and self._agy_available(app):
                threading.Thread(target=self.unload_local_qwen, name="ollama-unload", daemon=True).start()
                if agy is not None and hasattr(agy, "prewarm"):
                    threading.Thread(target=agy.prewarm, name="agy-prewarm", daemon=True).start()
                next_mode, note = "antigravity", ""
            elif not online:
                threading.Thread(target=self.prewarm_local_qwen, args=("10m",), name="ollama-prewarm", daemon=True).start()
                next_mode, note = "offline", f"Auto · Offline ({self._local_label(app)})"
            else:
                next_mode, note = "local", "Antigravity CLI unavailable — using local Qwen" if provider == "antigravity" else ""
        elif pref == "online":
            if agy is not None and hasattr(agy, "clear_cooldown"):
                try:
                    agy.clear_cooldown()
                except Exception:
                    pass
            threading.Thread(target=self.unload_local_qwen, name="ollama-unload", daemon=True).start()
            if online and self._agy_available(app):
                if agy is not None and hasattr(agy, "prewarm"):
                    threading.Thread(target=agy.prewarm, name="agy-prewarm", daemon=True).start()
                next_mode, note = "antigravity", "Online · Antigravity"
            else:
                next_mode, note = "offline", "Offline — Online mode requires internet"
        elif pref == "smart":
            if agy is not None and hasattr(agy, "clear_cooldown"):
                try:
                    agy.clear_cooldown()
                except Exception:
                    pass
            threading.Thread(target=self.prewarm_local_qwen, args=("10m",), name="ollama-prewarm", daemon=True).start()
            if online and self._agy_available(app):
                if agy is not None and hasattr(agy, "prewarm"):
                    threading.Thread(target=agy.prewarm, name="agy-prewarm", daemon=True).start()
                next_mode, note = "antigravity", f"Smart · {self._local_short_label(app)} + Helium"
            else:
                next_mode, note = "offline", "Smart · Offline"
        elif pref == "local":
            threading.Thread(target=self.prewarm_local_qwen, args=("10m",), name="ollama-prewarm", daemon=True).start()
            next_mode, note = "local", f"{self._local_label(app)} mode"
        else:
            threading.Thread(target=self.prewarm_local_qwen, args=("10m",), name="ollama-prewarm", daemon=True).start()
            next_mode, note = "offline", f"Offline · {self._local_label(app)}"
        with self._cond:
            self._routing_pref = pref
            self._route_mode = next_mode
            self._route_note = note
            self._bump_locked()
        return {
            "ok": True,
            "routing_pref": pref,
            "route_mode": next_mode,
            "route_note": note,
            "online": online,
            "agy_available": self._agy_available(app),
            "model": self.model_name,
        }

    def _bump_locked(self) -> None:
        self._version += 1
        self._cond.notify_all()

    def _http_client(self) -> Any:
        with self._lock:
            if self._http is None and httpx is not None:
                self._http = httpx.Client(timeout=httpx.Timeout(30.0, connect=2.0))
            return self._http

    def prewarm(self) -> None:
        """Warm Helium (0 tokens) when online; also warm Qwen in smart/offline/local modes."""
        try:
            app = self._ensure_app()
            cfg = app.config
            provider = str(getattr(cfg, "llm_provider", "ollama") or "ollama").strip().lower()
            with self._lock:
                pref = self._routing_pref
            conn = getattr(app, "connectivity", None)
            if conn is not None:
                threading.Thread(
                    target=lambda: conn.is_online(force=True),
                    name="conn-init",
                    daemon=True,
                ).start()
            online = self._is_online()
            if provider == "antigravity" and pref == "smart" and online:
                threading.Thread(
                    target=self.prewarm_local_qwen,
                    args=("10m",),
                    name="ollama-prewarm",
                    daemon=True,
                ).start()
                agy = getattr(app, "antigravity", None)
                if agy is not None and hasattr(agy, "prewarm"):
                    try:
                        agy.prewarm()
                    except Exception:
                        pass
                return
            if provider == "antigravity" and pref in ("auto", "online") and online:
                # Keep Qwen unloaded from RAM; pre-spawn `agy` until `init` at zero tokens.
                agy = getattr(app, "antigravity", None)
                if agy is not None and hasattr(agy, "prewarm"):
                    try:
                        agy.prewarm()
                    except Exception:
                        pass
                return
            if (provider in ("ollama", "hybrid") or pref in ("local", "offline") or not online) and httpx is not None:
                self.prewarm_local_qwen(keep_alive="10m")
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
            "route_mode": self._route_mode,
            "routing_pref": self._routing_pref,
            "route_note": self._route_note,
            "pip_profile": self._pip_profile,
            "guide_mode": self._guide_mode,
            "live_screen_active": self._live_screen_active(),
            "online": self._is_online(),
            "agy_available": self._agy_available(),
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
            _ensure_ollama_running(str(getattr(app.config, "ollama_base_url", "http://127.0.0.1:11434")))
            picked, installed = auto_pick_ollama_model(
                str(getattr(app.config, "ollama_base_url", "http://127.0.0.1:11434")),
                str(getattr(app.config, "ollama_model", "") or ""),
            )
            if installed and picked and picked != app.config.ollama_model:
                app.config.ollama_model = picked
            app.agent._on_event = self._on_event
            if self._live_cache is None and sys.platform == "win32":
                self._live_cache = LiveScreenCache(shield=getattr(app, "shield", None))
            if self._live_cache is not None and hasattr(app.driver, "_live_cache"):
                app.driver._live_cache = self._live_cache
            self._app = app
            self._sync_initial_route(app)
        return self._app

    def start_live_screen(self) -> None:
        """Start the event-driven LiveScreenCache background observer on Windows (Pip 'live' profile only)."""
        if sys.platform != "win32":
            return
        app = self._ensure_app()
        with self._lock:
            prof = self._pip_profile
        if prof == "lite":
            if hasattr(app.driver, "_live_cache"):
                app.driver._live_cache = None
            return
        cfg = getattr(app, "config", None)
        if self._live_cache is None:
            self._live_cache = LiveScreenCache(
                shield=getattr(app, "shield", None),
                capture_frames=True,
                frame_max_width=int(getattr(cfg, "vision_max_width", 1024)),
                frame_jpeg_quality=int(getattr(cfg, "vision_jpeg_quality", 60)),
            )
        if hasattr(app.driver, "_live_cache"):
            app.driver._live_cache = self._live_cache
        self._live_cache.start()

    def trigger_live_screen(self) -> None:
        with self._lock:
            if self._pip_profile == "lite":
                return
        if self._live_cache is not None:
            self._live_cache.trigger_refresh()

    def stop_live_screen(self) -> None:
        if self._live_cache is not None:
            self._live_cache.stop()

    def _record_chat_turn(self, user_text: str, assistant_text: str) -> None:
        u = (user_text or "").strip()[:300]
        a = (assistant_text or "").strip()[:300]
        if not u or not a:
            return
        with self._cond:
            self._chat_history.append((u, a))

    def _get_skill_memory(self) -> SkillMemory | None:
        if self._skill_memory is not None:
            return self._skill_memory
        if self._app is not None and hasattr(self._app, "state_dir"):
            self._skill_memory = SkillMemory(
                self._app.state_dir / "learned_skills.json",
                shield=getattr(self._app, "shield", None),
            )
            return self._skill_memory
        return None

    def memory_stats(self) -> dict[str, Any]:
        mem = self._get_skill_memory()
        if mem is not None:
            return mem.stats()
        return {"count": 0, "bytes": 0, "max_bytes": 131072}

    @property
    def route_info(self) -> dict[str, Any]:
        online = self._is_online()
        should_unload = False
        with self._cond:
            if self._routing_pref == "auto":
                provider = str(getattr(getattr(self._app, "config", None), "llm_provider", "") or "").strip().lower()
                if not online and self._route_mode == "antigravity":
                    self._route_mode = "offline"
                    self._route_note = f"Auto · Offline ({self._local_label()})"
                    self._bump_locked()
                elif (
                    online
                    and provider == "antigravity"
                    and self._agy_available()
                    and self._route_mode == "offline"
                    and self._route_note.startswith("Auto · Offline")
                ):
                    self._route_mode = "antigravity"
                    self._route_note = ""
                    self._bump_locked()
                    should_unload = True
            info = {
                "route_mode": self._route_mode,
                "routing_pref": self._routing_pref,
                "route_note": self._route_note,
                "pip_profile": self._pip_profile,
                "guide_mode": self._guide_mode,
                "live_screen_active": self._live_screen_active(),
                "online": online,
                "agy_available": self._agy_available(),
            }
        if should_unload:
            threading.Thread(target=self.unload_local_qwen, name="ollama-unload", daemon=True).start()
        return info

    @property
    def model_name(self) -> str:
        try:
            app = self._ensure_app()
            cfg = app.config
            provider = str(getattr(cfg, "llm_provider", "openrouter") or "openrouter").strip().lower()
            ollama_model = str(getattr(cfg, "ollama_model", "gemma4:e2b"))
            if provider == "antigravity":
                with self._lock:
                    pref = self._routing_pref
                    rmode = self._route_mode
                if pref in ("local", "offline") or rmode in ("local", "offline"):
                    return ollama_model
                agy = getattr(app, "antigravity", None)
                if agy is not None and self._agy_available(app):
                    return f"antigravity/{getattr(agy, 'model', getattr(cfg, 'antigravity_model', 'gemini-helium-low'))}"
                return ollama_model
            if provider in ("ollama", "hybrid"):
                return ollama_model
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
            "close_window": "Closing window",
            "wait": "Waiting",
        }
        etype = evt.get("type")
        if etype == "timing":
            self._record_timing(
                {
                    "kind": "agent_turn",
                    "model": str(evt.get("model") or ""),
                    "call": evt.get("call"),
                    "capture_ms": evt.get("capture_ms"),
                    "model_ms": evt.get("model_ms"),
                    "execute_ms": evt.get("execute_ms"),
                    "actions": evt.get("actions"),
                }
            )
            return
        with self._cond:
            changed = False
            if etype in ("step", "done") and self._app is not None:
                cfg_obj = getattr(self._app, "config", None)
                if str(getattr(cfg_obj, "llm_provider", "") or "").strip().lower() == "antigravity":
                    rtr = getattr(self._app, "router", None)
                    rm = getattr(rtr, "last_route_mode", None)
                    if isinstance(rm, str) and rm:
                        self._route_mode = rm
                        self._route_note = str(getattr(rtr, "last_route_reason", "") or "")
            if etype == "state":
                self._state = str(evt.get("state") or "idle")
                changed = True
            elif etype == "guide":
                msg = str(evt.get("message") or "").strip()
                if msg:
                    self._steps.append(msg)
                    if len(self._steps) > 40:
                        self._steps = self._steps[-40:]
                    self._reply = msg
                    changed = True
                if self._ws_hub is not None:
                    self._ws_hub.broadcast({"type": "guide", "data": dict(evt)})
            elif etype == "step":
                raw_action = str(evt.get("action") or "").strip()
                msg = str(evt.get("speak") or evt.get("message") or _ACTION_LABELS.get(raw_action, raw_action)).strip()
                msg_low = msg.lower()
                if msg_low.startswith(
                    ("retrying after invalid json", "batch aborted after step", "target id ")
                ):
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
                msg = str(evt.get("message") or "Something went wrong.")
                msg_low = msg.lower()
                if (
                    self._app is not None
                    and httpx is not None
                    and self._active_goal
                    and self._learned_run_id != self._run_id
                    and any(k in msg_low for k in ("max calls", "could not find", "unknown target"))
                ):
                    self._learned_run_id = self._run_id
                    rid = self._run_id
                    goal_copy = self._active_goal
                    self._state = "thinking"
                    self._steps.append("Searching the web to learn how…")
                    self._steps = self._steps[-12:]
                    self._bump_locked()
                    threading.Thread(
                        target=self._try_search_and_learn,
                        args=(rid, goal_copy, msg, self._app),
                        name="voice-sidecar-learn",
                        daemon=True,
                    ).start()
                    return
                self._error = msg
                self._done = True
                self._running = False
                self._confirm = None
                self._state = "error"
                changed = True
            elif etype == "done":
                msg = str(evt.get("message") or "Done.")
                if (
                    evt.get("ask_user")
                    and self._app is not None
                    and httpx is not None
                    and self._active_goal
                    and self._learned_run_id != self._run_id
                ):
                    self._learned_run_id = self._run_id
                    rid = self._run_id
                    goal_copy = self._active_goal
                    self._state = "thinking"
                    self._steps.append("Searching the web to learn how…")
                    self._steps = self._steps[-12:]
                    self._bump_locked()
                    threading.Thread(
                        target=self._try_search_and_learn,
                        args=(rid, goal_copy, msg, self._app),
                        name="voice-sidecar-learn",
                        daemon=True,
                    ).start()
                    return
                # 1-Shot Helium -> Local Skill Distillation: save successful Antigravity recipes locally.
                if (
                    not evt.get("aborted")
                    and not evt.get("ask_user")
                    and str(evt.get("model") or "").startswith("antigravity/")
                    and self._active_goal
                    and _is_desktop_goal(self._active_goal)
                ):
                    raw_recipe = evt.get("recipe")
                    recipe = [str(s).strip() for s in raw_recipe if isinstance(s, str) and s.strip()][:5] if isinstance(raw_recipe, list) else []
                    safe_uri = str(evt.get("safe_uri") or "").strip()
                    if recipe or (safe_uri and _SAFE_LEARN_URI_RE.match(safe_uri)):
                        mem_d = self._get_skill_memory()
                        if mem_d is not None:
                            mem_d.save(
                                goal=self._active_goal,
                                safe_uri=safe_uri if (safe_uri and _SAFE_LEARN_URI_RE.match(safe_uri)) else "",
                                hint=" -> ".join(recipe),
                                answer=msg[:160],
                                source="helium-distilled",
                                kind="action",
                                recipe=recipe,
                            )
                self._reply = msg
                self._done = True
                self._running = False
                self._confirm = None
                self._state = "idle" if evt.get("aborted") else "done"
                done_goal = self._active_goal
                if done_goal and not evt.get("aborted") and msg:
                    self._chat_history.append((done_goal.strip()[:300], msg.strip()[:300]))
                changed = True
            if changed:
                self._bump_locked()
        if etype in ("confirm", "elevated") and self._on_confirm_hook is not None:
            threading.Thread(
                target=self._on_confirm_hook,
                name="voice-confirm-resume",
                daemon=True,
            ).start()
        if etype in ("done", "error", "blocked") and self._app is not None:
            overlay = getattr(self._app, "overlay", None)
            if overlay is not None and hasattr(overlay, "fade_out"):
                try:
                    overlay.fade_out(delay_s=0.0 if evt.get("aborted") else 0.9)
                except Exception:
                    pass

    def prefetch_voice_goal(self, goal: str) -> None:
        """Start executing a transcribed voice goal immediately before UI poll catches up."""
        clean = _normalize_transcript((goal or "").strip())
        if not clean:
            return
        res = self.run(clean)
        if res.get("ok"):
            with self._cond:
                self._prefetched_goal = clean
                self._prefetched_rid = int(res.get("run_id") or 0)
                self._prefetched_reply = res.get("instant_reply")
                self._prefetched_at = time.monotonic()

    def has_pending_confirm(self) -> bool:
        with self._lock:
            return self._confirm is not None

    def handle_voice_confirm(self, text: str) -> str | None:
        """Approve/decline an active confirmation prompt via speech; returns allowed/declined/unclear/None."""
        if not self.has_pending_confirm():
            return None
        decision = parse_voice_confirm_decision(text)
        if decision is True:
            self.confirm(True)
            with self._cond:
                self._steps.append("Allowed by voice.")
                self._steps = self._steps[-12:]
                self._bump_locked()
            return "allowed"
        if decision is False:
            self.confirm(False)
            with self._cond:
                self._reply = "Declined by voice — I won't do that."
                self._done = True
                self._running = False
                self._state = "idle"
                self._bump_locked()
            return "declined"
        return "unclear"

    def run(self, goal: str) -> dict[str, Any]:
        clean = _normalize_transcript((goal or "").strip())
        if not clean:
            return {"ok": False, "error": "Goal cannot be empty."}
        if self.has_pending_confirm():
            v_res = self.handle_voice_confirm(clean)
            if v_res in ("allowed", "declined"):
                msg = "Allowed." if v_res == "allowed" else "Declined — I won't do that."
                with self._cond:
                    rid = self._run_id
                return {"ok": True, "run_id": rid, "instant_reply": msg}
        with self._cond:
            if (
                self._prefetched_goal
                and self._prefetched_goal == clean
                and (time.monotonic() - self._prefetched_at) <= 3.0
                and self._prefetched_rid == self._run_id
            ):
                rid = self._prefetched_rid
                rep = self._prefetched_reply
                self._prefetched_goal = ""
                return {"ok": True, "run_id": rid, "instant_reply": rep}
        if _REPEAT_CMD_RE.match(_strip_conversational_filler(clean)):
            with self._cond:
                prev = self._last_goal
            if not prev:
                msg = "Nothing to repeat yet — tell me what you'd like me to do."
                with self._cond:
                    self._run_id += 1
                    rid = self._run_id
                    self._active_goal = ""
                    self._running = False
                    self._state = "done"
                    self._steps = [msg]
                    self._reply = msg
                    self._confirm = None
                    self._done = True
                    self._error = ""
                    self._bump_locked()
                return {"ok": True, "run_id": rid, "instant_reply": msg}
            clean = prev
        else:
            with self._cond:
                self._last_goal = clean
        stripped = _strip_conversational_filler(clean)
        if _SET_PIP_LITE_RE.match(stripped):
            res_prof = self.set_pip_profile("lite")
            msg = "Switched to Pip Lite — snapshot-on-demand mode with zero background screen scanning."
            with self._cond:
                self._run_id += 1
                rid = self._run_id
                self._active_goal = ""
                self._running = False
                self._state = "done"
                self._steps = [msg]
                self._reply = msg
                self._confirm = None
                self._done = True
                self._error = ""
                self._bump_locked()
            return {
                "ok": True,
                "run_id": rid,
                "instant_reply": msg,
                "pip_profile": res_prof.get("pip_profile", "lite"),
                "live_screen_active": res_prof.get("live_screen_active", False),
            }
        if _SET_GUIDE_ON_RE.match(stripped):
            self.set_guide_mode(True)
            msg = "Guide mode on — I'll point and explain without clicking or typing."
            with self._cond:
                self._run_id += 1
                rid = self._run_id
                self._active_goal = ""
                self._running = False
                self._state = "done"
                self._steps = [msg]
                self._reply = msg
                self._confirm = None
                self._done = True
                self._error = ""
                self._bump_locked()
            return {"ok": True, "run_id": rid, "instant_reply": msg, "guide_mode": True}
        if _SET_GUIDE_OFF_RE.match(stripped):
            self.set_guide_mode(False)
            msg = "Guide mode off — I'm back to executing actions directly."
            with self._cond:
                self._run_id += 1
                rid = self._run_id
                self._active_goal = ""
                self._running = False
                self._state = "done"
                self._steps = [msg]
                self._reply = msg
                self._confirm = None
                self._done = True
                self._error = ""
                self._bump_locked()
            return {"ok": True, "run_id": rid, "instant_reply": msg, "guide_mode": False}
        if _SET_PIP_LIVE_RE.match(stripped):
            res_prof = self.set_pip_profile("live")
            msg = "Switched to Pip (Live Screen) — real-time event-driven screen tracking active."
            with self._cond:
                self._run_id += 1
                rid = self._run_id
                self._active_goal = ""
                self._running = False
                self._state = "done"
                self._steps = [msg]
                self._reply = msg
                self._confirm = None
                self._done = True
                self._error = ""
                self._bump_locked()
            return {
                "ok": True,
                "run_id": rid,
                "instant_reply": msg,
                "pip_profile": res_prof.get("pip_profile", "live"),
                "live_screen_active": res_prof.get("live_screen_active", False),
            }

        mode_switch: tuple[str, str] | None = None
        if _SET_SMART_RE.match(stripped):
            mode_switch = ("smart", "Switched to Smart mode — local Qwen for quick tasks, Antigravity Helium for complex or visual ones.")
        elif _SET_OFFLINE_RE.match(stripped):
            mode_switch = ("offline", "Switched to Offline mode — using local Qwen only, zero network.")
        elif _SET_LOCAL_RE.match(stripped):
            mode_switch = ("local", "Switched to local Qwen mode.")
        elif _SET_ONLINE_ONLY_RE.match(stripped):
            mode_switch = ("online", "Switched to Online mode — using Antigravity Helium only.")
        elif _SET_AGY_RE.match(stripped):
            mode_switch = ("auto", "Switched to Auto mode — Antigravity when online, local Qwen when offline.")
        if mode_switch is not None:
            target_pref, msg = mode_switch
            res_mode = self.set_routing_mode(target_pref)
            if target_pref == "auto" and res_mode.get("route_mode") == "offline":
                msg = "Switched to Auto mode — currently offline, using local Qwen."
            elif target_pref == "auto" and res_mode.get("route_mode") != "antigravity":
                msg = "Switched to Auto mode — Antigravity CLI unavailable, using local Qwen."
            elif target_pref == "online" and res_mode.get("route_mode") != "antigravity":
                msg = "Switched to Online mode — you appear offline right now."
            elif target_pref == "smart" and res_mode.get("route_mode") == "offline":
                msg = "Switched to Smart mode — offline right now, using local Qwen."
            with self._cond:
                self._run_id += 1
                rid = self._run_id
                self._active_goal = ""
                self._running = False
                self._state = "done"
                self._steps = [msg]
                self._reply = msg
                self._confirm = None
                self._done = True
                self._error = ""
                self._bump_locked()
            return {
                "ok": True,
                "run_id": rid,
                "instant_reply": msg,
                "route_mode": res_mode.get("route_mode", target_pref),
                "routing_pref": target_pref,
                "online": res_mode.get("online", True),
            }

        if _MODEL_STATUS_RE.match(stripped):
            info = self.route_info
            pref_now = str(info.get("routing_pref") or "auto")
            rm_now = str(info.get("route_mode") or "")
            if pref_now == "smart":
                mode_label = "Smart (Qwen + Helium)" if rm_now != "offline" else "Smart (Offline · Qwen)"
            elif pref_now == "online":
                mode_label = "Online (Antigravity)" if rm_now != "offline" else "Online (Offline)"
            else:
                mode_label = {
                    "antigravity": "Auto (Antigravity)",
                    "local": "Local Qwen",
                    "offline": "Offline",
                    "direct": "Direct",
                }.get(rm_now, pref_now)
            msg = f"I'm currently in {mode_label} mode using {self.model_name}."
            with self._cond:
                self._run_id += 1
                rid = self._run_id
                self._active_goal = ""
                self._running = False
                self._state = "done"
                self._steps = [msg]
                self._reply = msg
                self._confirm = None
                self._done = True
                self._error = ""
                self._route_mode = "direct"
                self._route_note = ""
                self._bump_locked()
            return {"ok": True, "run_id": rid, "instant_reply": msg, "route_mode": "direct"}

        if _BATTERY_Q_RE.search(stripped) and not _DESKTOP_GOAL_RE.search(stripped):
            batt_msg = _get_battery_status()
            if batt_msg is not None:
                with self._cond:
                    self._run_id += 1
                    rid = self._run_id
                    self._active_goal = ""
                    self._running = False
                    self._state = "done"
                    self._steps = [batt_msg]
                    self._reply = batt_msg
                    self._confirm = None
                    self._done = True
                    self._error = ""
                    self._route_mode = "direct"
                    self._route_note = ""
                    self._chat_history.append((clean[:300], batt_msg[:300]))
                    self._bump_locked()
                return {"ok": True, "run_id": rid, "instant_reply": batt_msg, "route_mode": "direct"}

        app = self._ensure_app()
        t_direct0 = time.perf_counter()
        # Instant safe fast-path for unambiguous app/site/search/scroll/unmute/click commands.
        try:
            instant = try_instant_action(clean, app.driver, shield=getattr(app, "shield", None))
        except Exception as exc:
            instant = f"Couldn't launch that: {exc}"
        if instant is not None:
            self._record_timing(
                {
                    "kind": "direct",
                    "route_mode": "direct",
                    "goal": clean[:60],
                    "total_ms": round((time.perf_counter() - t_direct0) * 1000.0, 2),
                }
            )
            with self._cond:
                self._run_id += 1
                rid = self._run_id
                self._active_goal = ""
                self._running = False
                self._state = "done"
                self._steps = [instant]
                self._reply = instant
                self._confirm = None
                self._done = True
                self._error = ""
                self._route_mode = "direct"
                self._route_note = ""
                self._chat_history.append((clean[:300], instant[:300]))
                self._bump_locked()
            return {"ok": True, "run_id": rid, "instant_reply": instant, "route_mode": "direct"}

        mem = self._get_skill_memory()
        if mem is not None:
            mem_reply: str | None = None
            if _MEMORY_STATUS_RE.match(stripped):
                st_m = mem.stats()
                kb = st_m["bytes"] / 1024.0
                cap_kb = int(st_m["max_bytes"] // 1024)
                mem_reply = f"I remember {st_m['count']} learned skills ({kb:.1f} KB of {cap_kb} KB max on D:)."
            elif _CLEAR_MEMORY_RE.match(stripped):
                n = mem.clear()
                mem_reply = f"Cleared {n} learned skills from memory."
            else:
                m_forget = _FORGET_MEMORY_RE.match(stripped)
                if m_forget:
                    target = _strip_conversational_filler(m_forget.group(1))
                    if target and mem.forget(target):
                        mem_reply = f"Forgot “{target}” from permanent memory."
                    elif target:
                        mem_reply = f"I didn't have “{target}” saved in memory."
            if mem_reply is not None:
                with self._cond:
                    self._run_id += 1
                    rid = self._run_id
                    self._active_goal = ""
                    self._running = False
                    self._state = "done"
                    self._steps = [mem_reply]
                    self._reply = mem_reply
                    self._confirm = None
                    self._done = True
                    self._error = ""
                    self._route_mode = "direct"
                    self._route_note = ""
                    self._bump_locked()
                return {"ok": True, "run_id": rid, "instant_reply": mem_reply, "route_mode": "direct"}

        remembered_hint = ""
        if _is_desktop_goal(clean) and mem is not None:
            skill = mem.lookup(clean, kind="action")
            if skill is not None:
                if skill.safe_uri and _SAFE_LEARN_URI_RE.match(skill.safe_uri):
                    try:
                        _open_uri_safe(skill.safe_uri, app.driver)
                        note = skill.answer or f"opened {skill.safe_uri}"
                        reply_mem = f"Done — {note} (remembered)."
                        with self._cond:
                            self._run_id += 1
                            rid = self._run_id
                            self._active_goal = ""
                            self._running = False
                            self._state = "done"
                            self._steps = [reply_mem]
                            self._reply = reply_mem
                            self._confirm = None
                            self._done = True
                            self._error = ""
                            self._route_mode = "direct"
                            self._route_note = ""
                            self._bump_locked()
                        return {"ok": True, "run_id": rid, "instant_reply": reply_mem, "route_mode": "direct"}
                    except Exception:
                        pass
                elif (skill.hint or skill.recipe) and len(_split_multi_steps(clean)) < 2:
                    remembered_hint = skill.hint or " -> ".join(skill.recipe)

        if not _is_desktop_goal(clean):
            provider = str(getattr(app.config, "llm_provider", "ollama") or "ollama").strip().lower()
            if (provider == "antigravity") or (provider in ("ollama", "hybrid") and httpx is not None):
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

        steps = _split_multi_steps(clean) if _is_desktop_goal(clean) else []
        if len(steps) >= 2:
            self._queue_cancel.set()
            cancel = threading.Event()
            self._queue_cancel = cancel
            with self._cond:
                self._run_id += 1
                rid = self._run_id
                self._active_goal = ""
                self._running = True
                self._state = "thinking"
                self._steps = []
                self._reply = ""
                self._confirm = None
                self._done = False
                self._error = ""
                self._bump_locked()
            threading.Thread(
                target=self._run_step_queue,
                args=(rid, steps, cancel, app),
                name="voice-sidecar-queue",
                daemon=True,
            ).start()
            return {"ok": True, "run_id": rid, "instant_reply": None}

        with self._cond:
            self._run_id += 1
            rid = self._run_id
            self._active_goal = clean
            self._running = True
            self._state = "thinking"
            self._steps = [f"Using remembered tip: {remembered_hint[:80]}"] if remembered_hint else []
            self._reply = ""
            self._confirm = None
            self._done = False
            self._error = ""
            self._bump_locked()

        # Auto-stop any stale running agent task so new commands never fail with "A task is already running."
        agent_running_ev = getattr(app.agent, "_running", None)
        if agent_running_ev is not None and hasattr(agent_running_ev, "is_set") and agent_running_ev.is_set():
            try:
                app.agent.stop()
            except Exception:
                pass
            wait_deadline = time.monotonic() + 0.40
            while agent_running_ev.is_set() and time.monotonic() < wait_deadline:
                time.sleep(0.02)

        _speculative_focus(clean, app.driver, shield=getattr(app, "shield", None))
        if remembered_hint:
            try:
                app.agent.run_goal(clean, learned_hint=remembered_hint)
            except TypeError:
                app.agent.run_goal(f"{clean} (Hint: {remembered_hint})")
        else:
            app.agent.run_goal(clean)
        return {"ok": True, "run_id": rid, "instant_reply": None}

    def _try_search_and_learn(self, rid: int, goal: str, fail_reason: str, app: Any) -> None:
        with self._lock:
            is_offline = self._routing_pref == "offline"
        if is_offline:
            with self._cond:
                if self._run_id == rid:
                    self._running = False
                    self._done = True
                    self._state = "done"
                    self._route_mode = "offline"
                    self._route_note = "Offline mode"
                    self._reply = f"I got stuck ({fail_reason}) and I'm in offline mode — switch to Auto to search the web."
                    self._bump_locked()
            return
        shield = getattr(app, "shield", None)
        snippets = search_web_snippets(f"{goal} windows 11", max_results=3, shield=shield)
        if not snippets:
            with self._cond:
                if self._run_id == rid:
                    self._running = False
                    self._done = True
                    self._state = "done"
                    self._reply = (
                        f"I got stuck ({fail_reason}) and couldn't reach free web search right now — "
                        "want me to open a Google search in Edge?"
                    )
                    self._bump_locked()
            return

        formatted = format_snippets_for_prompt(snippets)
        sources = ", ".join(dict.fromkeys(s.get("source") or "Web" for s in snippets))
        cfg = app.config
        base = str(getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
        model = str(getattr(cfg, "ollama_model", "qwen2.5:1.5b") or "qwen2.5:1.5b").strip()
        learned: dict[str, Any] = {}
        client = self._http_client()
        if client is not None:
            try:
                resp = client.post(
                    f"{base}/api/chat",
                    json={
                        "model": model,
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "You extract a safe Windows action from web snippets. "
                                    "Output JSON with safe_uri (only ms-settings:... or empty string), "
                                    "hint (short UI step to try, or empty), and answer (concise factual steps from snippets only)."
                                ),
                            },
                            {
                                "role": "user",
                                "content": f"Goal: {goal}\nSnippets:\n{formatted}",
                            },
                        ],
                        "format": _LEARN_JSON_SCHEMA,
                        "stream": False,
                        "think": False,
                        "keep_alive": "15m",
                        "options": {"num_ctx": 2048, "num_predict": 160, "num_thread": 4, "temperature": 0.1},
                    },
                    timeout=12.0,
                )
                if resp.status_code == 200:
                    raw_c = ((resp.json().get("message") or {}).get("content")) or ""
                    parsed = json.loads(raw_c)
                    if isinstance(parsed, dict):
                        learned = parsed
            except Exception:
                learned = {}

        safe_uri = str(learned.get("safe_uri") or "").strip()
        hint = str(learned.get("hint") or "").strip()
        answer = str(learned.get("answer") or "").strip()
        mem = self._get_skill_memory()
        if safe_uri and _SAFE_LEARN_URI_RE.match(safe_uri):
            try:
                _open_uri_safe(safe_uri, app.driver)
                note = answer or f"Opened {safe_uri} based on {sources}."
                if mem is not None:
                    mem.save(goal=goal, safe_uri=safe_uri, hint=hint, answer=note, source=sources, kind="action")
                with self._cond:
                    if self._run_id == rid:
                        self._running = False
                        self._done = True
                        self._state = "done"
                        tag = "learned & saved" if mem is not None else sources
                        self._reply = f"{note} ({tag})"
                        self._bump_locked()
                return
            except Exception:
                pass
        if hint and hasattr(app.agent, "run_goal_sync"):
            with self._cond:
                if self._run_id == rid:
                    self._steps.append(f"Retrying with tip: {hint[:80]}")
                    self._steps = self._steps[-12:]
                    self._bump_locked()
            orig_cb = getattr(app.agent, "_on_event", None)
            retry_ok = False

            def _track_retry(evt: dict[str, Any]) -> None:
                nonlocal retry_ok
                etype = evt.get("type")
                if etype == "done" and not evt.get("aborted") and not evt.get("ask_user"):
                    retry_ok = True
                if orig_cb is not None:
                    orig_cb(evt)
                else:
                    self._on_event(evt)

            app.agent._on_event = _track_retry
            try:
                app.agent.run_goal_sync(f"{goal} (Hint: {hint})")
                if retry_ok and mem is not None:
                    mem.save(goal=goal, hint=hint, answer=answer, source=sources, kind="action")
                return
            except Exception:
                pass
            finally:
                app.agent._on_event = orig_cb
        if answer and mem is not None and not _LIVE_VOLATILE_RE.search(goal):
            mem.save(goal=goal, answer=answer, source=sources, kind="fact")
        with self._cond:
            if self._run_id == rid:
                self._running = False
                self._done = True
                self._state = "done"
                if answer:
                    self._reply = f"{answer} ({sources})"
                else:
                    self._reply = f"From {sources}: {snippets[0].get('snippet', '')}"
                self._bump_locked()

    def _run_step_queue(self, rid: int, steps: list[str], cancel: threading.Event, app: Any) -> None:
        done_summaries: list[str] = []
        prev_opened = False
        pre_open_hwnd = 0
        shield = getattr(app, "shield", None)
        orig_on_event = getattr(app.agent, "_on_event", None)

        try:
            for idx, step in enumerate(steps):
                if cancel.is_set():
                    with self._cond:
                        if self._run_id == rid:
                            self._running = False
                            self._done = True
                            self._state = "idle"
                            self._reply = "Stopped."
                            self._bump_locked()
                    return
                if prev_opened:
                    waited = 0.0
                    while waited < 0.45:
                        if cancel.is_set():
                            return
                        try:
                            if pre_open_hwnd and app.driver.active_window_info().hwnd != pre_open_hwnd:
                                break
                        except Exception:
                            pass
                        time.sleep(0.04)
                        waited += 0.04
                with self._cond:
                    if self._run_id != rid:
                        return
                    self._state = "acting"
                    self._steps.append(f"Step {idx + 1}/{len(steps)}: {step}")
                    self._steps = self._steps[-12:]
                    self._bump_locked()

                try:
                    pre_open_hwnd = int(app.driver.active_window_info().hwnd or 0)
                except Exception:
                    pre_open_hwnd = 0

                try:
                    instant = try_instant_action(step, app.driver, shield=shield)
                except Exception as exc:
                    with self._cond:
                        if self._run_id == rid:
                            self._running = False
                            self._done = True
                            self._state = "error"
                            self._error = f"Step {idx + 1} failed: {exc}"
                            self._bump_locked()
                    return

                if instant is not None:
                    short = re.sub(r"^Done\s*—\s*", "", instant)
                    short = re.sub(r"\s*What would you like me to do next\?$", "", short).strip().rstrip(".")
                    done_summaries.append(short)
                    prev_opened = bool(_OPEN_RE.match(_strip_conversational_filler(step)))
                    continue

                # Delegate complex step to AgentController with 1 automatic retry on transient miss.
                step_outcome: dict[str, Any] = {"ok": False, "msg": "", "blocked": False}

                def _run_one(goal_text: str, *, emit_errors: bool) -> None:
                    def _step_event(evt: dict[str, Any]) -> None:
                        etype = evt.get("type")
                        if etype == "done":
                            step_outcome["ok"] = not bool(evt.get("aborted"))
                            step_outcome["msg"] = str(evt.get("message") or step)
                        elif etype in ("blocked", "budget"):
                            step_outcome["ok"] = False
                            step_outcome["blocked"] = True
                            step_outcome["msg"] = str(evt.get("message") or evt.get("reason") or "Step stopped.")
                            self._on_event(evt)
                        elif etype == "error":
                            step_outcome["ok"] = False
                            step_outcome["msg"] = str(evt.get("message") or "Step stopped.")
                            if emit_errors:
                                self._on_event(evt)
                        elif etype in ("confirm", "elevated", "state", "step"):
                            self._on_event(evt)

                    app.agent._on_event = _step_event
                    try:
                        app.agent.run_goal_sync(goal_text)
                    finally:
                        app.agent._on_event = orig_on_event

                _run_one(step, emit_errors=False)
                if not step_outcome["ok"] and not step_outcome["blocked"] and not cancel.is_set():
                    if self._live_cache is not None:
                        self._live_cache.invalidate()
                    with self._cond:
                        if self._run_id == rid:
                            self._steps.append(f"Retrying step {idx + 1}/{len(steps)}: {step}")
                            self._steps = self._steps[-12:]
                            self._bump_locked()
                    time.sleep(0.15)
                    step_outcome["ok"] = False
                    step_outcome["msg"] = ""
                    _run_one(
                        f"{step} (Hint: previous attempt did not complete — verify and finish it.)",
                        emit_errors=True,
                    )

                if not step_outcome["ok"] or cancel.is_set():
                    with self._cond:
                        if self._run_id == rid and not self._done:
                            self._running = False
                            self._done = True
                            self._state = "idle" if cancel.is_set() else "error"
                            if cancel.is_set():
                                self._reply = "Stopped."
                            else:
                                self._error = step_outcome["msg"] or f"Stopped at step {idx + 1}: {step}"
                            self._bump_locked()
                    return

                done_summaries.append(step_outcome["msg"].rstrip(".") or step)
                prev_opened = bool(_OPEN_RE.match(_strip_conversational_filler(step)))

            with self._cond:
                if self._run_id == rid:
                    self._running = False
                    self._done = True
                    self._state = "done"
                    self._reply = "Done — " + "; ".join(done_summaries) + "."
                    self._bump_locked()
        except Exception as exc:
            with self._cond:
                if self._run_id == rid and not cancel.is_set():
                    self._running = False
                    self._done = True
                    self._state = "error"
                    self._error = str(exc)
                    self._bump_locked()

    def _run_fast_chat(self, rid: int, text: str, cancel: threading.Event, cfg: Any) -> None:
        base = str(getattr(cfg, "ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
        model = str(getattr(cfg, "ollama_model", "qwen2.5:1.5b") or "qwen2.5:1.5b").strip()
        provider = str(getattr(cfg, "llm_provider", "ollama") or "ollama").strip().lower()
        with self._lock:
            pref = self._routing_pref
        shield = getattr(self._app, "shield", None) if self._app is not None else None

        web_context = ""
        sources = ""
        is_volatile = bool(_LIVE_VOLATILE_RE.search(text))
        is_screen_q = bool(_SCREEN_VISION_Q_RE.search(text))
        net_online = self._is_online() if pref in ("auto", "smart", "online") else False

        if pref == "online" and not net_online:
            with self._cond:
                if self._run_id == rid:
                    self._running = False
                    self._done = True
                    self._state = "error"
                    self._route_mode = "offline"
                    self._route_note = "Offline — Online mode requires internet"
                    self._error = "You appear offline — Online mode requires internet. Switch to Auto, Smart, or Offline for local Qwen."
                    self._bump_locked()
            return

        mem = self._get_skill_memory()
        needs_web = bool(
            pref != "offline"
            and net_online
            and not is_screen_q
            and _NEEDS_WEB_SEARCH_RE.search(text)
            and not _IDENTITY_Q_RE.match(text.strip())
        )
        if needs_web:
            if not is_volatile and mem is not None:
                cached = mem.lookup(text, kind="fact")
                if cached is not None and cached.answer:
                    with self._cond:
                        if self._run_id == rid:
                            self._running = False
                            self._done = True
                            self._state = "done"
                            self._route_mode = "direct"
                            self._route_note = ""
                            src_note = f"remembered — {cached.source}" if cached.source else "remembered"
                            self._reply = f"{cached.answer} ({src_note})"
                            self._bump_locked()
                    return
            with self._cond:
                if self._run_id == rid:
                    self._steps = ["Searching the web…"]
                    self._bump_locked()
            snippets = search_web_snippets(text, max_results=4, shield=shield)
            if cancel.is_set():
                return
            if not snippets:
                with self._cond:
                    if self._run_id == rid:
                        self._running = False
                        self._done = True
                        self._state = "done"
                        if _LIVE_VOLATILE_RE.search(text):
                            self._reply = (
                                "I couldn't verify live results via free search right now — "
                                "want me to open Google Search in Edge?"
                            )
                        else:
                            self._reply = (
                                "I couldn't find verified info online right now — "
                                "want me to open a Google search in Edge?"
                            )
                        self._bump_locked()
                return
            web_context = format_snippets_for_prompt(snippets)
            sources = ", ".join(dict.fromkeys(s.get("source") or "Web" for s in snippets))

        with self._cond:
            recent_turns = list(self._chat_history)[-5:]
        need_specs = bool(_PC_SPECS_Q_RE.search(text)) or (
            bool(recent_turns) and bool(_PC_SPECS_Q_RE.search(recent_turns[-1][0]))
        )
        specs_note = f" User's actual Windows PC specs: {_get_pc_specs()}." if need_specs else ""
        want_summary = bool(re.search(r"\b(?:summari[sz]e|summary|recap)\b", text, re.IGNORECASE))

        user_content = text
        if web_context:
            user_content = f"Question: {text}\n\n[Web results]\n{web_context}"

        fallback_mode: str | None = None
        fallback_note = ""
        smart_use_helium = pref == "smart" and (is_screen_q or is_complex_prompt(text))
        try_agy = provider == "antigravity" and (
            pref == "online"
            or (pref == "auto" and net_online)
            or (pref == "smart" and smart_use_helium and net_online)
        )
        if try_agy:
            agy = getattr(self._app, "antigravity", None) if self._app is not None else None
            if agy is not None and self._agy_available(self._app):
                agy_model = str(getattr(agy, "model", getattr(cfg, "antigravity_model", "gemini-helium-low")))
                agy_sys = (
                    f"You are Pip, a concise, warm Windows desktop assistant running on {agy_model} via "
                    "the official Antigravity CLI (with local Qwen fallback on this PC). "
                    "Do NOT call any tools, shell commands, or file operations. Reply briefly in plain text."
                    f"{specs_note}"
                )
                if web_context:
                    agy_sys += " Answer ONLY using the provided [Web results] snippets. Mention the source briefly."
                start_note = (
                    "Online · Antigravity" if pref == "online"
                    else ("Smart · Antigravity" if pref == "smart" else "")
                )
                with self._cond:
                    if self._run_id == rid:
                        self._route_mode = "antigravity"
                        self._route_note = start_note
                        self._bump_locked()

                def _on_agy_token(tok: str) -> None:
                    if cancel.is_set() or not tok:
                        return
                    with self._cond:
                        if self._run_id != rid:
                            return
                        self._reply += tok
                        self._bump_locked()

                try:
                    screen_handled = False
                    if is_screen_q and hasattr(agy, "answer_with_image"):
                        driver = getattr(self._app, "driver", None) if self._app is not None else None
                        if driver is not None and hasattr(driver, "observe"):
                            obs = driver.observe(
                                include_screenshot=True,
                                max_nodes=int(getattr(cfg, "uia_max_nodes", 16)),
                                max_width=int(getattr(cfg, "vision_max_width", 1024)),
                                jpeg_quality=int(getattr(cfg, "vision_jpeg_quality", 65)),
                            )
                            if shield is not None and shield.is_window_blocked(obs.window) is not None:
                                if hasattr(agy, "clear_vision_image"):
                                    agy.clear_vision_image()
                                with self._cond:
                                    if self._run_id == rid:
                                        self._running = False
                                        self._done = True
                                        self._state = "blocked"
                                        self._reply = "That window is protected by PrivacyShield, so I won't capture it."
                                        self._bump_locked()
                                return
                            if getattr(obs, "image_jpeg", None):
                                full_reply = agy.answer_with_image(
                                    f"Active window: {obs.window.title} ({obs.window.process_name}).\nQuestion: {text}",
                                    obs.image_jpeg,
                                    on_token=_on_agy_token,
                                )
                                screen_handled = True
                    if not screen_handled:
                        sturns = getattr(agy, "session_turns", 0)
                        agy_user_content = user_content
                        if recent_turns and (
                            not isinstance(sturns, int)
                            or sturns == 0
                            or want_summary
                            or re.search(r"\b(?:conversation|that|previous|earlier|chat)\b", text, re.IGNORECASE)
                        ):
                            hist_block = "\n".join(f"User: {u}\nPip: {a}" for u, a in recent_turns)
                            agy_user_content = f"[Recent conversation]\n{hist_block}\n\n{user_content}"
                        if isinstance(sturns, int) and sturns > 0 and not web_context and agy_user_content == user_content and not specs_note:
                            agy_prompt = f"Reply briefly in plain text without tools:\n{agy_user_content}"
                        else:
                            agy_prompt = f"{agy_sys}\n\n{agy_user_content}"
                        t_agy0 = time.perf_counter()
                        full_reply = agy.send_prompt(agy_prompt, on_token=_on_agy_token)
                        self._record_timing(
                            {
                                "kind": "chat",
                                "route_mode": "antigravity",
                                "goal": text[:60],
                                "total_ms": round((time.perf_counter() - t_agy0) * 1000.0, 1),
                            }
                        )
                    if cancel.is_set():
                        return
                    self._mark_online(True)
                    final_agy_reply = ""
                    with self._cond:
                        if self._run_id == rid:
                            raw_answer = (full_reply or self._reply).strip()
                            self._running = False
                            self._done = True
                            self._state = "done"
                            self._route_mode = "antigravity"
                            self._route_note = start_note
                            if not raw_answer:
                                self._reply = "I'm here — how can I help?"
                            elif sources and sources.split(",")[0].strip().lower() not in raw_answer.lower():
                                self._reply = f"{raw_answer} ({sources})"
                            else:
                                self._reply = raw_answer
                            final_agy_reply = self._reply
                            self._bump_locked()
                    if final_agy_reply:
                        self._record_chat_turn(text, final_agy_reply)
                    if not is_volatile and sources and raw_answer and mem is not None:
                        mem.save(goal=text, answer=raw_answer, source=sources, kind="fact")
                    return
                except AntigravityQuotaError:
                    if pref == "online":
                        with self._cond:
                            if self._run_id == rid:
                                self._running = False
                                self._done = True
                                self._state = "error"
                                self._route_mode = "antigravity"
                                self._route_note = "Antigravity quota reached"
                                self._error = "Antigravity quota reached — switch to Auto, Smart, or Offline for local Qwen (paid overages stay off)."
                                self._bump_locked()
                        return
                    fallback_mode, fallback_note = "local", "Quota reached — Local Qwen"
                except AntigravityOfflineError:
                    self._mark_online(False)
                    if pref == "online":
                        with self._cond:
                            if self._run_id == rid:
                                self._running = False
                                self._done = True
                                self._state = "error"
                                self._route_mode = "offline"
                                self._route_note = "Offline"
                                self._error = "Antigravity unreachable (offline) — switch to Auto or Offline for local Qwen."
                                self._bump_locked()
                        return
                    fallback_mode, fallback_note = "offline", "Offline — Local Qwen"
                except AntigravityError as exc:
                    if pref == "online":
                        with self._cond:
                            if self._run_id == rid:
                                self._running = False
                                self._done = True
                                self._state = "error"
                                self._route_mode = "antigravity"
                                self._route_note = "Antigravity error"
                                self._error = f"Antigravity error: {exc}"
                                self._bump_locked()
                        return
                    fallback_mode, fallback_note = "local", "Fallback — Local Qwen"
                with self._cond:
                    if self._run_id == rid:
                        self._reply = ""
                        self._route_mode = fallback_mode
                        self._route_note = fallback_note
                        self._bump_locked()
            elif pref == "online":
                with self._cond:
                    if self._run_id == rid:
                        self._running = False
                        self._done = True
                        self._state = "error"
                        self._route_mode = "offline"
                        self._route_note = "Antigravity CLI unavailable"
                        self._error = "Official Antigravity CLI is unavailable — switch to Auto, Smart, or Offline."
                        self._bump_locked()
                return
            else:
                fallback_mode, fallback_note = "local", "Antigravity CLI unavailable — Local Qwen"

        sys_prompt = f"You are Pip on local {model}. Reply in 1-2 short plain-text sentences.{specs_note}"
        if web_context:
            sys_prompt += " Use ONLY [Web results] snippets and cite source briefly."

        local_lbl = self._local_label()
        if pref == "offline":
            keep_alive = "30m"
            active_mode, active_note = "offline", f"Offline · {local_lbl}"
        elif pref == "local":
            keep_alive = "30m"
            active_mode, active_note = "local", f"{local_lbl} mode"
        elif pref == "smart":
            if not net_online:
                keep_alive = "30m"
                active_mode, active_note = "offline", f"Smart · Offline ({local_lbl})"
            elif fallback_mode is not None:
                keep_alive = "90s"
                active_mode, active_note = fallback_mode, fallback_note
            else:
                keep_alive = "30m"
                active_mode, active_note = "local", f"Smart · {local_lbl}"
        elif pref == "auto" and not net_online:
            keep_alive = "2m"
            active_mode, active_note = "offline", f"Auto · Offline ({local_lbl})"
        elif provider == "antigravity":
            keep_alive = "90s"
            active_mode = fallback_mode or "local"
            active_note = fallback_note or "Fallback — Local Qwen"
        else:
            keep_alive = "15m"
            active_mode, active_note = "local", ""

        with self._cond:
            if self._run_id == rid:
                self._route_mode = active_mode
                self._route_note = active_note
                self._bump_locked()

        local_messages: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]
        for u_prev, a_prev in recent_turns:
            local_messages.append({"role": "user", "content": u_prev})
            local_messages.append({"role": "assistant", "content": a_prev})
        local_messages.append({"role": "user", "content": user_content})

        payload = {
            "model": model,
            "messages": local_messages,
            "stream": True,
            "think": False,
            "keep_alive": keep_alive,
            "options": {
                "num_ctx": 1536 if web_context else 1024,
                "num_predict": 140 if web_context else (120 if want_summary else 80),
                "num_thread": 4,
                "temperature": 0.3 if web_context else 0.4,
            },
        }
        client = self._http_client()
        if client is None:
            with self._cond:
                if self._run_id == rid and not cancel.is_set():
                    self._running = False
                    self._done = True
                    self._state = "error"
                    self._error = "HTTP client unavailable for local Qwen fallback."
                    self._bump_locked()
            return
        try:
            t_q0 = time.perf_counter()
            first_tok_ms: float | None = None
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
                        if first_tok_ms is None:
                            first_tok_ms = (time.perf_counter() - t_q0) * 1000.0
                        with self._cond:
                            if self._run_id != rid:
                                return
                            self._reply += str(tok)
                            self._bump_locked()
                    if chunk.get("done"):
                        break
            total_ms = (time.perf_counter() - t_q0) * 1000.0
            self._record_timing(
                {
                    "kind": "chat",
                    "route_mode": active_mode,
                    "goal": text[:60],
                    "first_tok_ms": round(first_tok_ms if first_tok_ms is not None else total_ms, 1),
                    "total_ms": round(total_ms, 1),
                }
            )
            raw_answer = ""
            final_local_reply = ""
            with self._cond:
                if self._run_id == rid:
                    raw_answer = self._reply.strip()
                    self._running = False
                    self._done = True
                    self._state = "done"
                    if not raw_answer:
                        self._reply = "I'm here — how can I help?"
                    elif sources and sources.split(",")[0].strip().lower() not in raw_answer.lower():
                        self._reply = f"{raw_answer} ({sources})"
                    final_local_reply = self._reply
                    self._bump_locked()
            if final_local_reply:
                self._record_chat_turn(text, final_local_reply)
            if not is_volatile and sources and raw_answer and mem is not None:
                mem.save(goal=text, answer=raw_answer, source=sources, kind="fact")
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
        self._chat_cancel.set()
        self._queue_cancel.set()
        app = self._app
        if app is None:
            return {"ok": True}
        app.agent.stop()
        overlay = getattr(app, "overlay", None)
        if overlay is not None and hasattr(overlay, "fade_out"):
            try:
                overlay.fade_out(delay_s=0.0)
            except Exception:
                pass
        restore_system_cursor()
        with self._cond:
            self._active_goal = ""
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
    "blank audio", "silence", "hmm", "hm", "mm", "uh", "um",
    "oh", "ah", "eh", "huh", "mhm", "ugh", "cough", "achoo", "ha", "heh",
    "whoa", "wow", "so", "well", "like", "you know", "right",
    "yeah", "yep", "yes", "no", "nah", "okay", "ok", "alright", "and then",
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
        initial_seq: int = 0,
        on_speech_hook: Callable[[], None] | None = None,
        on_transcript_hook: Callable[[str], None] | None = None,
        on_confirm_voice: Callable[[str], str | None] | None = None,
        on_timing_hook: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.stt = stt
        self.tts = tts if tts is not None else _SpeechRunner()
        self._silence_seconds = silence_seconds
        self._speech_threshold = speech_threshold
        self._max_seconds = max_seconds
        self._on_speech_hook = on_speech_hook
        self._on_transcript_hook = on_transcript_hook
        self._on_confirm_voice = on_confirm_voice
        self._on_timing_hook = on_timing_hook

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
        self._auto_seq = int(initial_seq)
        self._auto_text = ""
        self._auto_partial = ""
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
            text = _normalize_transcript(self.stt.stop_and_transcribe())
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

    def list_devices(self) -> dict[str, Any]:
        devices: list[dict[str, Any]] = []
        if hasattr(self.stt, "list_input_devices"):
            try:
                devices = list(self.stt.list_input_devices())
            except Exception:
                devices = []
        if not devices:
            devices = [{"index": None, "name": "System Default", "samplerate": 16000, "channels": 1}]
        return {
            "ok": True,
            "active": getattr(self.stt, "_device_index", None),
            "devices": devices,
            "stt_available": bool(self.stt.available()),
        }

    def set_device(self, device_index: int | None) -> dict[str, Any]:
        if hasattr(self.stt, "configure"):
            self.stt.configure(device_index=device_index)
        with self._lock:
            was_auto = self._auto_enabled
        if was_auto:
            self.stop_auto()
            self.start_auto()
        return {"ok": True, "active": device_index}

    def auto_status(self) -> dict[str, Any]:
        with self._lock:
            enabled = self._auto_enabled
            paused = self._auto_paused
            hearing = self._auto_hearing
            trans = self._auto_transcribing
            seq = self._auto_seq
            text = self._auto_text
            partial = self._auto_partial
            err = self._auto_error
        level = self.stt.current_level() if (enabled and not paused) else 0.0
        return {
            "enabled": enabled,
            "paused": paused,
            "hearing": hearing,
            "transcribing": trans,
            "seq": seq,
            "text": text,
            "partial": partial,
            "level": round(float(level), 4),
            "error": err,
        }

    def _begin_auto_stream(self) -> None:
        def _on_speech_start() -> None:
            with self._lock:
                active = self._auto_enabled and not self._auto_paused
                if active:
                    self._auto_hearing = True
                    self._auto_partial = ""
            if active and self._on_speech_hook is not None:
                try:
                    self._on_speech_hook()
                except Exception:
                    pass

        def _on_partial(raw_text: str) -> None:
            clean = _normalize_transcript(raw_text)
            if not clean or _is_noise_transcript(clean):
                return
            with self._lock:
                if self._auto_enabled and self._auto_hearing and not self._auto_paused:
                    self._auto_partial = clean

        def _on_speech_abort() -> None:
            with self._lock:
                self._auto_hearing = False
                self._auto_partial = ""

        def _on_utterance(audio: Any, rec_rate: int) -> None:
            with self._lock:
                if not self._auto_enabled:
                    return
                self._auto_hearing = False
                self._auto_transcribing = True
                self._auto_partial = ""
            text = ""
            err = ""
            early_hit = False
            t_stt0 = time.perf_counter()
            try:
                early_txt = None
                if hasattr(self.stt, "consume_early_transcript"):
                    try:
                        early_txt = self.stt.consume_early_transcript(max_wait_s=0.18)
                    except Exception:
                        early_txt = None
                if isinstance(early_txt, str):
                    early_hit = True
                    text = _normalize_transcript(early_txt)
                else:
                    text = _normalize_transcript(self.stt.transcribe_audio(audio, rec_rate))
            except Exception as exc:
                err = str(exc) or "Transcription failed."
            stt_ms = round((time.perf_counter() - t_stt0) * 1000.0, 1)
            if self._on_timing_hook is not None:
                try:
                    self._on_timing_hook({"kind": "stt", "stt_ms": stt_ms, "early_hit": early_hit})
                except Exception:
                    pass
            with self._lock:
                self._auto_transcribing = False
                if not self._auto_enabled:
                    return
            # Check active Allow/Decline confirmation BEFORE _NOISE_PHRASES (which filters short "yes"/"no").
            if not err and text and self._on_confirm_voice is not None:
                try:
                    c_res = self._on_confirm_voice(text)
                except Exception:
                    c_res = None
                if c_res in ("allowed", "declined", "unclear"):
                    if c_res in ("declined", "unclear") and hasattr(self.stt, "resume_auto_listen"):
                        try:
                            self.stt.resume_auto_listen()
                        except Exception:
                            pass
                    return
            with self._lock:
                if not self._auto_enabled:
                    return
                if err:
                    self._auto_error = err
                    should_resume = not self._auto_paused
                elif _is_noise_transcript(text):
                    should_resume = not self._auto_paused
                else:
                    cleaned = text.strip()
                    self._auto_seq += 1
                    cur_seq = self._auto_seq
                    self._auto_text = cleaned
                    self._auto_error = ""
                    should_resume = False
                    prefetch_text = cleaned

                    def _watchdog(expected_seq: int = cur_seq) -> None:
                        with self._lock:
                            if not self._auto_enabled or self._auto_paused or self._auto_seq != expected_seq:
                                return
                        if hasattr(self.stt, "resume_auto_listen"):
                            try:
                                self.stt.resume_auto_listen()
                            except Exception:
                                pass

                    timer = threading.Timer(3.0, _watchdog)
                    timer.daemon = True
                    timer.start()
            if not should_resume and self._on_transcript_hook is not None and not err and not _is_noise_transcript(text):
                threading.Thread(
                    target=self._on_transcript_hook,
                    args=(prefetch_text,),
                    name="voice-prefetch",
                    daemon=True,
                ).start()
            if should_resume and hasattr(self.stt, "resume_auto_listen"):
                try:
                    self.stt.resume_auto_listen()
                except Exception:
                    pass

        try:
            self.stt.start_auto_listen(
                on_speech_start=_on_speech_start,
                on_utterance=_on_utterance,
                silence_seconds=0.36,
                short_silence_seconds=0.24,
                speech_threshold=0.011,
                on_partial=_on_partial,
                on_speech_abort=_on_speech_abort,
            )
        except TypeError:
            try:
                self.stt.start_auto_listen(
                    on_speech_start=_on_speech_start,
                    on_utterance=_on_utterance,
                    silence_seconds=0.36,
                    short_silence_seconds=0.24,
                    speech_threshold=0.011,
                    on_partial=_on_partial,
                )
            except TypeError:
                self.stt.start_auto_listen(
                    on_speech_start=_on_speech_start,
                    on_utterance=_on_utterance,
                    silence_seconds=0.36,
                    short_silence_seconds=0.24,
                    speech_threshold=0.011,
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
            self._auto_partial = ""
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
            self._auto_partial = ""
        if hasattr(self.stt, "pause_auto_listen"):
            try:
                self.stt.pause_auto_listen()
            except Exception:
                pass
        return {"ok": True}

    def cancel_auto(self) -> dict[str, Any]:
        with self._lock:
            self._auto_hearing = False
            self._auto_transcribing = False
            self._auto_paused = True
            self._auto_partial = ""
            self._auto_error = ""
        if hasattr(self.stt, "cancel_auto_utterance"):
            try:
                self.stt.cancel_auto_utterance()
            except Exception:
                pass
        elif hasattr(self.stt, "pause_auto_listen"):
            try:
                self.stt.pause_auto_listen()
            except Exception:
                pass
        return {"ok": True, "paused": True}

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
    ws_hub = WebSocketHub()
    if hasattr(bridge, "set_ws_hub"):
        bridge.set_ws_hub(ws_hub)

    class VoiceHandler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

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
                mstats = bridge.memory_stats()
                rinfo = bridge.route_info
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "stt": runtime.stt.available(),
                        "tts": pyttsx3 is not None,
                        "agent": True,
                        "model": bridge.model_name,
                        "route_mode": rinfo["route_mode"],
                        "routing_pref": rinfo["routing_pref"],
                        "route_note": rinfo["route_note"],
                        "pip_profile": rinfo["pip_profile"],
                        "guide_mode": bool(rinfo.get("guide_mode", False)),
                        "live_screen_active": rinfo["live_screen_active"],
                        "online": rinfo["online"],
                        "agy_available": rinfo["agy_available"],
                        "learned_skills": mstats["count"],
                        "learned_skills_bytes": mstats["bytes"],
                    },
                )
            elif self.path.startswith("/ws"):
                ws_key = self.headers.get("Sec-WebSocket-Key")
                upgrade = (self.headers.get("Upgrade") or "").lower()
                if upgrade != "websocket" or not ws_key:
                    self._send_json(400, {"ok": False, "error": "WebSocket upgrade required"})
                    return
                from open_skydive.ws_proto import (
                    OPCODE_CLOSE,
                    OPCODE_PING,
                    compute_accept_key,
                    encode_pong_frame,
                    encode_text_frame,
                    read_frame,
                )

                accept = compute_accept_key(ws_key)
                sock = self.connection
                try:
                    sock.sendall(
                        (
                            "HTTP/1.1 101 Switching Protocols\r\n"
                            "Upgrade: websocket\r\n"
                            "Connection: Upgrade\r\n"
                            f"Sec-WebSocket-Accept: {accept}\r\n"
                            "\r\n"
                        ).encode("ascii")
                    )
                    sock.settimeout(0.035)
                except OSError:
                    return
                ws_hub.add(sock)
                last_mic_sig: tuple[Any, ...] | None = None
                try:
                    initial_mic = runtime.auto_status()
                    sock.sendall(encode_text_frame(json.dumps({"type": "mic_auto", "data": initial_mic})))
                    sock.sendall(encode_text_frame(json.dumps({"type": "route", "data": bridge.route_info})))
                    last_mic_sig = (
                        initial_mic.get("enabled"),
                        initial_mic.get("paused"),
                        initial_mic.get("hearing"),
                        initial_mic.get("transcribing"),
                        initial_mic.get("seq"),
                        initial_mic.get("text"),
                        initial_mic.get("partial"),
                        initial_mic.get("error"),
                        round(float(initial_mic.get("level") or 0.0), 3),
                    )
                    while True:
                        try:
                            frame = read_frame(sock)
                            if frame is None:
                                break
                            opcode, payload = frame
                            if opcode == OPCODE_CLOSE:
                                break
                            if opcode == OPCODE_PING:
                                sock.sendall(encode_pong_frame(payload))
                        except socket.timeout:
                            pass
                        st = runtime.auto_status()
                        sig = (
                            st.get("enabled"),
                            st.get("paused"),
                            st.get("hearing"),
                            st.get("transcribing"),
                            st.get("seq"),
                            st.get("text"),
                            st.get("partial"),
                            st.get("error"),
                            round(float(st.get("level") or 0.0), 3),
                        )
                        if sig != last_mic_sig:
                            last_mic_sig = sig
                            sock.sendall(encode_text_frame(json.dumps({"type": "mic_auto", "data": st})))
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    ws_hub.remove(sock)
                return
            elif self.path.startswith("/mic/devices"):
                self._send_json(200, runtime.list_devices())
            elif self.path.startswith("/mic/auto/status"):
                self._send_json(200, runtime.auto_status())
            elif self.path.startswith("/mic/status"):
                self._send_json(200, runtime.status())
            elif self.path.startswith("/tts/status"):
                self._send_json(200, {"speaking": runtime.tts.speaking})
            elif self.path.startswith("/models"):
                self._send_json(200, bridge.list_local_models())
            elif self.path.startswith("/brains"):
                self._send_json(200, bridge.list_pip_brains())
            elif self.path.startswith("/agent/status"):
                self._send_json(200, bridge.status())
            elif self.path.startswith("/timings"):
                self._send_json(200, {"timings": bridge.timings()})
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
            elif self.path.startswith("/mic/device"):
                body = self._read_json()
                raw_idx = body.get("device_index")
                if raw_idx is None or raw_idx == "":
                    idx: int | None = None
                else:
                    try:
                        idx = int(raw_idx)
                    except (TypeError, ValueError):
                        self._send_json(400, {"ok": False, "error": "Invalid device_index"})
                        return
                res = runtime.set_device(idx)
                try:
                    bridge._persist_config_key(bridge._ensure_app(), "mic_device_index", idx)
                except Exception:
                    pass
                self._send_json(200 if res.get("ok") else 400, res)
            elif self.path.startswith("/mic/auto/cancel"):
                self._send_json(200, runtime.cancel_auto())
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
            elif self.path.startswith("/brains/install"):
                body = self._read_json()
                res = bridge.install_pip_brain(str(body.get("id") or ""))
                self._send_json(200 if res.get("ok") else 400, res)
            elif self.path.startswith("/model"):
                body = self._read_json()
                res = bridge.set_local_model(str(body.get("model") or ""))
                self._send_json(200 if res.get("ok") else 400, res)
            elif self.path.startswith("/mode"):
                body = self._read_json()
                res = bridge.set_routing_mode(str(body.get("mode") or ""))
                if res.get("ok") and body.get("profile"):
                    prof_res = bridge.set_pip_profile(str(body.get("profile") or ""))
                    res["pip_profile"] = prof_res.get("pip_profile")
                    res["live_screen_active"] = prof_res.get("live_screen_active")
                if res.get("ok"):
                    ws_hub.broadcast({"type": "route", "data": bridge.route_info})
                self._send_json(200 if res.get("ok") else 400, res)
            elif self.path.startswith("/profile"):
                body = self._read_json()
                res = bridge.set_pip_profile(str(body.get("profile") or ""))
                if res.get("ok"):
                    ws_hub.broadcast({"type": "route", "data": bridge.route_info})
                self._send_json(200 if res.get("ok") else 400, res)
            elif self.path.startswith("/guide"):
                body = self._read_json()
                res = bridge.set_guide_mode(bool(body.get("enabled", False)))
                self._send_json(200 if res.get("ok") else 400, res)
            elif self.path.startswith("/shutdown"):
                srv = self.server
                self._send_json(200, {"ok": True})

                def _graceful_shutdown() -> None:
                    time.sleep(0.05)
                    for fn in (
                        runtime.stop_auto,
                        runtime.cancel,
                        runtime.tts.stop,
                        bridge.stop,
                        bridge.close_antigravity,
                        bridge.stop_live_screen,
                        restore_system_cursor,
                        win32_ocr.shutdown_ocr,
                        srv.shutdown,
                    ):
                        try:
                            fn()
                        except Exception:
                            pass

                threading.Thread(target=_graceful_shutdown, name="sidecar-shutdown", daemon=True).start()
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
    if sys.platform == "win32":
        win32_input.ensure_dpi_awareness()
    cfg = load_config()
    stt = OptionalVoiceSTT(
        model_size=cfg.stt_model_size,
        device_index=cfg.mic_device_index,
        gain=cfg.mic_gain,
    )
    agent_bridge = AgentBridgeRuntime()
    runtime = VoiceRuntime(
        stt=stt,
        initial_seq=int(time.time()),
        on_speech_hook=agent_bridge.trigger_live_screen,
        on_transcript_hook=agent_bridge.prefetch_voice_goal,
        on_confirm_voice=agent_bridge.handle_voice_confirm,
        on_timing_hook=agent_bridge._record_timing,
    )
    agent_bridge._on_confirm_hook = runtime.resume_auto
    server = create_server(runtime, host=host, port=port, agent_bridge=agent_bridge)
    print(f"Skydive sidecar listening on http://{host}:{port} (stt={stt.available()}, agent=True)", flush=True)
    # Pre-warm app graph, Ollama model, Whisper, WinRT OCR, LiveScreenCache, and StartApps in parallel.
    def _prewarm_and_watch() -> None:
        agent_bridge.prewarm()
        agent_bridge.start_live_screen()

    threading.Thread(target=_prewarm_and_watch, name="agent-prewarm", daemon=True).start()
    if stt.available():
        threading.Thread(target=stt.prewarm, name="whisper-prewarm", daemon=True).start()
    win32_ocr.prewarm_ocr()
    prewarm_start_apps()
    if cfg.auto_listen and stt.available():
        try:
            runtime.start_auto()
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runtime.stop_auto()
        runtime.cancel()
        runtime.tts.stop()
        agent_bridge.close_antigravity()
        agent_bridge.stop_live_screen()
        restore_system_cursor()
        server.server_close()


if __name__ == "__main__":
    main()
