"""Windows implementation of PlatformDriver composing UIA, capture, and SendInput."""

from __future__ import annotations

import difflib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from collections.abc import Callable
from ctypes import wintypes
from typing import Any

from open_skydive.driver import win32_capture, win32_input, win32_ocr, win32_uia
from open_skydive.driver.base import PlatformDriver
from open_skydive.models import Action, Observation, Rect, UIElement, WindowInfo


def _resolve_target_point(action: Action, elements: list[UIElement]) -> tuple[int, int]:
    if action.target_id is not None:
        for el in elements:
            if el.id == action.target_id:
                return el.rect.center
        raise ValueError(f"Unknown target_id: {action.target_id}")
    if action.x is not None and action.y is not None:
        return (action.x, action.y)
    raise ValueError(f"Action {action.type!r} requires target_id or (x, y)")


def _strip_outer_quotes(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
        return token[1:-1]
    return token


_SAFE_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "note pad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "task manager": "taskmgr.exe",
    "taskmgr": "taskmgr.exe",
    "snipping tool": "ms-screenclip:",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "vscode": "code.exe",
    "vs code": "code.exe",
    "visual studio code": "code.exe",
    "code": "code.exe",
    "spotify": "spotify",
    "discord": "discord.exe",
    "word": "winword.exe",
    "excel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "whatsapp": "whatsapp",
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "browser": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "reddit": "https://www.reddit.com",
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
}

_BARE_DOMAIN_RE = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s]*)?$", re.IGNORECASE)
_LOCAL_EXT_SUFFIXES = (".exe", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".py", ".sh", ".js", ".scr", ".dll")


def _find_app_path_registry(exe_name: str) -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                val, _ = winreg.QueryValueEx(key, None)
                if isinstance(val, str) and val.strip() and Path(val.strip().strip('"')).is_file():
                    return val.strip().strip('"')
        except OSError:
            continue
    return None


_START_APPS_LOCK = threading.Lock()
_START_APPS_CACHE: dict[str, tuple[str, str]] | None = None


def _load_start_apps(force: bool = False) -> dict[str, tuple[str, str]]:
    """Return cached mapping of lowercased Windows StartApps name -> (display_name, app_id)."""
    global _START_APPS_CACHE
    if sys.platform != "win32":
        return {}
    with _START_APPS_LOCK:
        if _START_APPS_CACHE is not None and not force:
            return _START_APPS_CACHE
    catalog: dict[str, tuple[str, str]] = {}
    try:
        kwargs: dict[str, object] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 8,
            "check": False,
        }
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if create_no_window:
            kwargs["creationflags"] = create_no_window
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress",
            ],
            **kwargs,  # type: ignore[arg-type]
        )
        raw = (proc.stdout or "").strip()
        if raw:
            parsed = json.loads(raw)
            items = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("Name") or "").strip()
                app_id = str(item.get("AppID") or "").strip()
                if not name or not app_id:
                    continue
                key = name.lower()
                # Prefer UWP/PWA AUMID or first seen entry cleanly.
                if key not in catalog or ("!" in app_id and "!" not in catalog[key][1]):
                    catalog[key] = (name, app_id)
    except Exception:
        pass
    with _START_APPS_LOCK:
        if catalog or _START_APPS_CACHE is None:
            _START_APPS_CACHE = catalog
        return _START_APPS_CACHE


def prewarm_start_apps() -> None:
    """Populate the Windows StartApps cache asynchronously on startup."""
    if sys.platform != "win32":
        return
    threading.Thread(target=_load_start_apps, name="start-apps-prewarm", daemon=True).start()


def resolve_start_app(query: str, *, allow_refresh: bool = False) -> tuple[str, str] | None:
    """Find any installed Windows StartApps entry by exact, word/prefix, or fuzzy name."""
    norm = re.sub(r"\.exe$", "", (query or "").strip(), flags=re.IGNORECASE).strip().lower()
    if not norm:
        return None
    catalog = _load_start_apps(force=allow_refresh)
    if not catalog:
        return None
    if norm in catalog:
        return catalog[norm]
    word_re = re.compile(rf"(?:^|\b){re.escape(norm)}(?:\b|$)")
    word_hits = [k for k in catalog if word_re.search(k)]
    if word_hits:
        best = min(word_hits, key=lambda k: (len(k), not k.startswith(norm)))
        return catalog[best]
    prefix_hits = [k for k in catalog if k.startswith(norm)]
    if prefix_hits:
        best = min(prefix_hits, key=len)
        return catalog[best]
    close = difflib.get_close_matches(norm, catalog.keys(), n=1, cutoff=0.78)
    if close:
        return catalog[close[0]]
    return None


def _launch_spec_for_appid(app_id: str) -> tuple[str | None, list[str] | None]:
    cleaned = (app_id or "").strip()
    if not cleaned:
        return None, None
    if Path(cleaned).is_file():
        return None, [cleaned]
    return None, ["explorer.exe", f"shell:AppsFolder\\{cleaned}"]


def _resolve_windows_app(raw: str) -> tuple[str | None, list[str] | None]:
    """Resolve friendly aliases, URIs, Windows StartApps, and App Paths safely without shell=True."""
    cleaned = raw.strip()
    low = cleaned.lower()

    if low.startswith(("https://", "http://", "ms-settings:", "ms-screenclip:", "spotify:", "shell:")):
        return cleaned, None

    if " " not in cleaned and _BARE_DOMAIN_RE.match(cleaned) and not low.endswith(_LOCAL_EXT_SUFFIXES):
        return f"https://{cleaned}", None

    alias_val = _SAFE_APP_ALIASES.get(low)
    if alias_val and alias_val.lower().startswith(("https://", "http://", "ms-settings:", "ms-screenclip:")):
        return alias_val, None

    parts = [_strip_outer_quotes(tok) for tok in shlex.split(cleaned, posix=False)]
    if not parts:
        raise ValueError("open_app action parsed to empty command")

    if len(parts) == 1 and parts[0].lower() in _SAFE_APP_ALIASES:
        mapped = _SAFE_APP_ALIASES[parts[0].lower()]
        if mapped.lower().startswith(("https://", "http://", "ms-settings:", "ms-screenclip:")):
            return mapped, None
        parts[0] = mapped

    exe = parts[0]
    if Path(exe).is_file() or shutil.which(exe):
        return None, parts

    if len(parts) == 1 or (" -" not in cleaned and '"' not in cleaned and "'" not in cleaned):
        start_hit = resolve_start_app(cleaned)
        if start_hit is not None:
            return _launch_spec_for_appid(start_hit[1])

    cand_name = exe if exe.lower().endswith(".exe") else f"{exe}.exe"
    reg_hit = _find_app_path_registry(cand_name)
    if reg_hit:
        parts[0] = reg_hit
        return None, parts

    local_app = os.environ.get("LOCALAPPDATA", "")
    for base in (
        os.environ.get("ProgramFiles", ""),
        os.environ.get("ProgramFiles(x86)", ""),
        str(Path(local_app) / "Programs") if local_app else "",
    ):
        if not base:
            continue
        for rel in (
            f"Google/Chrome/Application/{cand_name}",
            f"Microsoft/Edge/Application/{cand_name}",
            f"Microsoft VS Code/{cand_name}",
            f"Spotify/{cand_name}",
        ):
            p = Path(base) / rel
            if p.is_file() and p.name.lower() == cand_name.lower():
                parts[0] = str(p)
                return None, parts

    if low == "spotify":
        return "https://open.spotify.com", None
    if low == "whatsapp":
        return "https://web.whatsapp.com", None

    return None, parts


_OCR_ENRICH_PROCESSES = frozenset(
    {
        "msedge.exe",
        "chrome.exe",
        "brave.exe",
        "firefox.exe",
        "opera.exe",
        "vivaldi.exe",
        "spotify.exe",
        "discord.exe",
    }
)


class WindowsDriver(PlatformDriver):
    """Concrete Windows driver using UI Automation, mss, and Win32 SendInput."""

    def __init__(
        self,
        on_before_pointer: Callable[[int, int], None] | None = None,
        on_before_hover: Callable[[int, int], None] | None = None,
        init_dpi: bool = True,
        live_cache: Any = None,
    ) -> None:
        self._on_before_pointer = on_before_pointer
        self._on_before_hover = on_before_hover
        self._live_cache = live_cache
        self._kill_switch = win32_input.KillSwitch()
        self._takeover = win32_input.UserTakeoverMonitor()
        self._rust_backoff_until = 0.0
        if init_dpi:
            win32_input.ensure_dpi_awareness()

    def _try_rust_observe(self, max_nodes: int) -> Observation | None:
        if sys.platform != "win32" or time.monotonic() < self._rust_backoff_until:
            return None
        try:
            import http.client

            conn = http.client.HTTPConnection("127.0.0.1", 17421, timeout=0.25)
            try:
                conn.request("GET", f"/observe?max_nodes={int(max_nodes)}&include_screenshot=0")
                resp = conn.getresponse()
                if resp.status != 200:
                    self._rust_backoff_until = time.monotonic() + 10.0
                    return None
                data = json.loads(resp.read().decode("utf-8"))
            finally:
                conn.close()
            w = data.get("window") or {}
            wr = w.get("rect") or {}
            win = WindowInfo(
                hwnd=int(w.get("hwnd") or 0),
                title=str(w.get("title") or ""),
                process_name=str(w.get("process_name") or ""),
                rect=Rect(
                    int(wr.get("left") or 0),
                    int(wr.get("top") or 0),
                    int(wr.get("right") or 0),
                    int(wr.get("bottom") or 0),
                ),
                is_elevated=bool(w.get("is_elevated", False)),
            )
            if not win.hwnd or win32_uia.is_overlay_window(win):
                return None
            els: list[UIElement] = []
            for raw_el in data.get("elements") or []:
                er = raw_el.get("rect") or {}
                els.append(
                    UIElement(
                        id=int(raw_el.get("id") or (len(els) + 1)),
                        role=str(raw_el.get("role") or "control"),
                        name=str(raw_el.get("name") or ""),
                        rect=Rect(
                            int(er.get("left") or 0),
                            int(er.get("top") or 0),
                            int(er.get("right") or 0),
                            int(er.get("bottom") or 0),
                        ),
                        state=str(raw_el.get("state") or ""),
                        value=str(raw_el.get("value") or ""),
                        is_password=bool(raw_el.get("is_password", False)),
                    )
                )
            return Observation(
                window=win,
                elements=els,
                image_jpeg=None,
                image_size=None,
                region_hash="",
                used_vision=False,
            )
        except Exception:
            self._rust_backoff_until = time.monotonic() + 10.0
            return None

    def active_window_info(self) -> WindowInfo:
        return win32_uia.get_active_window_info()

    def is_elevated(self, hwnd: int) -> bool:
        return win32_uia.is_window_elevated(hwnd)

    def observe(
        self,
        include_screenshot: bool = False,
        max_nodes: int = 120,
        max_width: int = 1280,
        jpeg_quality: int = 70,
    ) -> Observation:
        window = win32_uia.get_active_window_info()
        if win32_uia.is_overlay_window(window):
            window = win32_uia.get_top_desktop_window_info()
        elements: list[UIElement] | None = None
        cached_hash = ""
        if self._live_cache is not None:
            snap = self._live_cache.get_fresh(window.hwnd, window.title, window.rect)
            if snap is not None:
                elements = list(snap.elements)
                cached_hash = str(snap.region_hash or "")
                if not include_screenshot:
                    return Observation(
                        window=window,
                        elements=elements,
                        image_jpeg=None,
                        image_size=None,
                        region_hash=cached_hash,
                        used_vision=False,
                    )
                cached_jpeg = getattr(snap, "image_jpeg", None)
                if cached_jpeg:
                    return Observation(
                        window=window,
                        elements=elements,
                        image_jpeg=cached_jpeg,
                        image_size=getattr(snap, "image_size", None),
                        region_hash=cached_hash,
                        used_vision=True,
                    )
        if elements is None:
            if not include_screenshot:
                rust_obs = self._try_rust_observe(max_nodes=max_nodes)
                if rust_obs is not None and rust_obs.elements:
                    return rust_obs
            elements = win32_uia.extract_interactive_elements(window.hwnd, max_nodes=max_nodes)
            if (
                sys.platform == "win32"
                and isinstance(window.process_name, str)
                and window.rect.right > window.rect.left
                and window.rect.bottom > window.rect.top
                and (
                    len(elements) <= 10
                    or window.process_name.strip().lower() in _OCR_ENRICH_PROCESSES
                )
            ):
                try:
                    is_ocr_proc = window.process_name.strip().lower() in _OCR_ENRICH_PROCESSES
                    total_cap = max(max_nodes, 28)
                    budget = max(12, total_cap - len(elements)) if is_ocr_proc else max(0, 16 - len(elements))
                    ocr_cap = min(budget, 14)
                    if ocr_cap > 0:
                        seen_names = {el.name.strip().lower() for el in elements if el.name.strip()}
                        ocr_els = win32_ocr.extract_ocr_elements(
                            window.rect,
                            start_id=len(elements) + 1,
                            max_items=ocr_cap,
                        )
                        for el in ocr_els:
                            key = el.name.strip().lower()
                            if key and key not in seen_names:
                                seen_names.add(key)
                                elements.append(
                                    UIElement(
                                        id=len(elements) + 1,
                                        role=el.role,
                                        name=el.name,
                                        rect=el.rect,
                                        state=el.state,
                                        value=el.value,
                                        is_password=el.is_password,
                                    )
                                )
                except Exception:
                    pass

        image_jpeg: bytes | None = None
        image_size: tuple[int, int] | None = None
        region_hash = ""
        used_vision = False

        if include_screenshot and window.rect.right > window.rect.left and window.rect.bottom > window.rect.top:
            img = win32_capture.capture_region_image(window.rect)
            region_hash = win32_capture.compute_image_hash(img)
            image_jpeg, image_size = win32_capture.downscale_and_encode_som(
                img,
                elements,
                window.rect,
                max_width=max_width,
                quality=jpeg_quality,
            )
            used_vision = True

        return Observation(
            window=window,
            elements=elements,
            image_jpeg=image_jpeg,
            image_size=image_size,
            region_hash=region_hash,
            used_vision=used_vision,
        )

    def region_hash(self, rect: Rect | None = None) -> str:
        target = rect if rect is not None else win32_uia.get_active_window_info().rect
        if target.right <= target.left or target.bottom <= target.top:
            return ""
        img = win32_capture.capture_region_image(target)
        return win32_capture.compute_image_hash(img)

    def _notify_pointer(self, x: int, y: int) -> None:
        self._takeover.mark_agent_move(x, y)
        if self._on_before_pointer is not None:
            self._on_before_pointer(x, y)

    def _notify_hover(self, x: int, y: int) -> None:
        if self._on_before_hover is not None:
            self._on_before_hover(x, y)

    def preview_action(self, action: Action, elements: list[UIElement]) -> None:
        if action.type not in ("click", "double_click", "right_click", "hover", "type"):
            return
        if action.type == "type" and action.target_id is None and (action.x is None or action.y is None):
            return
        try:
            x, y = _resolve_target_point(action, elements)
        except Exception:
            return
        self._notify_hover(x, y)

    def execute(self, action: Action, elements: list[UIElement]) -> None:
        kind = action.type
        mutated = kind not in ("wait", "ask_user", "done")
        try:
            self._execute_inner(kind, action, elements)
        finally:
            if mutated and self._live_cache is not None:
                self._live_cache.invalidate()

    def _execute_inner(self, kind: str, action: Action, elements: list[UIElement]) -> None:
        if kind == "click":
            x, y = _resolve_target_point(action, elements)
            self._notify_pointer(x, y)
            win32_input.mouse_click(x, y, button="left", double=False)
        elif kind == "double_click":
            x, y = _resolve_target_point(action, elements)
            self._notify_pointer(x, y)
            win32_input.mouse_click(x, y, button="left", double=True)
        elif kind == "right_click":
            x, y = _resolve_target_point(action, elements)
            self._notify_pointer(x, y)
            win32_input.mouse_click(x, y, button="right", double=False)
        elif kind == "hover":
            x, y = _resolve_target_point(action, elements)
            self._notify_hover(x, y)
            win32_input.mouse_move(x, y)
        elif kind == "drag":
            if action.x is None or action.y is None or action.end_x is None or action.end_y is None:
                raise ValueError("drag action requires x, y, end_x, and end_y")
            self._notify_pointer(action.x, action.y)
            win32_input.mouse_drag(action.x, action.y, action.end_x, action.end_y)
            self._notify_pointer(action.end_x, action.end_y)
        elif kind == "type":
            if action.target_id is not None or (action.x is not None and action.y is not None):
                x, y = _resolve_target_point(action, elements)
                self._notify_pointer(x, y)
                win32_input.mouse_click(x, y, button="left", double=False)
            win32_input.type_text(action.text or "")
        elif kind == "hotkey":
            if not action.keys:
                raise ValueError("hotkey action requires non-empty keys list")
            win32_input.send_hotkey(action.keys)
        elif kind == "scroll":
            amount = action.amount if action.amount is not None else 3
            direction = (action.direction or "down").strip().lower()
            if direction == "up":
                notches = abs(amount)
            elif direction == "down":
                notches = -abs(amount)
            else:
                raise ValueError(f"Unsupported scroll direction: {action.direction!r}")
            if action.x is not None and action.y is not None:
                self._notify_pointer(action.x, action.y)
                win32_input.mouse_move(action.x, action.y)
            win32_input.mouse_scroll(notches)
        elif kind == "open_app":
            raw = (action.app or "").strip()
            if not raw:
                raise ValueError("open_app action requires non-empty app")
            uri, parts = _resolve_windows_app(raw)
            try:
                if uri is not None:
                    if sys.platform == "win32":
                        os.startfile(uri)  # noqa: S606 - validated safe URI scheme only
                    else:
                        subprocess.Popen(["xdg-open", uri], shell=False)
                elif parts:
                    subprocess.Popen(parts, shell=False)
                else:
                    raise ValueError("open_app action parsed to empty command")
            except FileNotFoundError as exc:
                hit = resolve_start_app(raw, allow_refresh=True)
                if hit is not None:
                    _u, retry_parts = _launch_spec_for_appid(hit[1])
                    if retry_parts:
                        subprocess.Popen(retry_parts, shell=False)
                        return
                raise FileNotFoundError(f"Could not find installed app '{raw}' on this PC.") from exc
        elif kind == "focus_window":
            title = (action.window_title or "").strip()
            if not title:
                raise ValueError("focus_window action requires non-empty window_title")
            win32_uia.focus_window_by_title(title)
        elif kind == "minimize_window":
            win32_uia.minimize_window(action.window_title)
        elif kind == "maximize_window":
            win32_uia.maximize_window(action.window_title)
        elif kind == "close_window":
            win32_uia.close_window(action.window_title)
        elif kind == "wait":
            time.sleep(max(0.0, float(action.seconds or 0.0)))
        elif kind in ("ask_user", "done"):
            return
        else:
            raise ValueError(f"Unsupported action type: {kind!r}")

    def arm_kill_switch(self, callback: Callable[[], None], hotkey: str = "F12") -> None:
        self._kill_switch.arm(callback, hotkey=hotkey)
        self._takeover.arm(lambda _reason: callback())

    def disarm_kill_switch(self) -> None:
        self._takeover.disarm()
        self._kill_switch.disarm()

    def is_corner_failsafe(self) -> bool:
        return win32_input.is_corner_failsafe()

    def focus_hwnd(self, hwnd: int) -> bool:
        return win32_uia.focus_hwnd_reliable(hwnd)

    def focus_last_desktop_window(self) -> bool:
        """Focus the top-most visible user window, skipping Companion / Open Skydive overlays."""
        if sys.platform != "win32":
            return False
        try:
            top = win32_uia.get_top_desktop_window_info()
            if top.hwnd and not win32_uia.is_overlay_window(top):
                return win32_uia.focus_hwnd_reliable(top.hwnd)
        except Exception:
            return False
        return False
