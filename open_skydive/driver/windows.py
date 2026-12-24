"""Windows implementation of PlatformDriver composing UIA, capture, and SendInput."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from collections.abc import Callable
from ctypes import wintypes

from open_skydive.driver import win32_capture, win32_input, win32_uia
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
    "spotify": "spotify.exe",
    "discord": "discord.exe",
    "word": "winword.exe",
    "excel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "whatsapp": "https://web.whatsapp.com",
}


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


def _resolve_windows_app(raw: str) -> tuple[str | None, list[str] | None]:
    """Resolve friendly aliases, URIs, and Windows App Paths safely without shell=True."""
    cleaned = raw.strip()
    low = cleaned.lower()
    if low in _SAFE_APP_ALIASES:
        cleaned = _SAFE_APP_ALIASES[low]
        low = cleaned.lower()

    if low.startswith(("https://", "http://", "ms-settings:", "ms-screenclip:")):
        return cleaned, None

    parts = [_strip_outer_quotes(tok) for tok in shlex.split(cleaned, posix=False)]
    if not parts:
        raise ValueError("open_app action parsed to empty command")

    exe = parts[0]
    if len(parts) == 1 and exe.lower() in _SAFE_APP_ALIASES:
        mapped = _SAFE_APP_ALIASES[exe.lower()]
        if mapped.lower().startswith(("https://", "http://", "ms-settings:", "ms-screenclip:")):
            return mapped, None
        exe = mapped
        parts[0] = mapped

    if not Path(exe).is_file() and not shutil.which(exe):
        cand_name = exe if exe.lower().endswith(".exe") else f"{exe}.exe"
        reg_hit = _find_app_path_registry(cand_name)
        if reg_hit:
            parts[0] = reg_hit
        else:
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
                        break
                if Path(parts[0]).is_file():
                    break

    return None, parts


class WindowsDriver(PlatformDriver):
    """Concrete Windows driver using UI Automation, mss, and Win32 SendInput."""

    def __init__(
        self,
        on_before_pointer: Callable[[int, int], None] | None = None,
        init_dpi: bool = True,
    ) -> None:
        self._on_before_pointer = on_before_pointer
        self._kill_switch = win32_input.KillSwitch()
        if init_dpi:
            win32_input.ensure_dpi_awareness()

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
        elements = win32_uia.extract_interactive_elements(window.hwnd, max_nodes=max_nodes)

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
        if self._on_before_pointer is not None:
            self._on_before_pointer(x, y)

    def execute(self, action: Action, elements: list[UIElement]) -> None:
        kind = action.type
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
            win32_input.mouse_move(x, y)
        elif kind == "drag":
            if action.x is None or action.y is None or action.end_x is None or action.end_y is None:
                raise ValueError("drag action requires x, y, end_x, and end_y")
            self._notify_pointer(action.x, action.y)
            win32_input.mouse_drag(action.x, action.y, action.end_x, action.end_y)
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
            win32_input.mouse_scroll(notches)
        elif kind == "open_app":
            raw = (action.app or "").strip()
            if not raw:
                raise ValueError("open_app action requires non-empty app")
            uri, parts = _resolve_windows_app(raw)
            if uri is not None:
                if sys.platform == "win32":
                    os.startfile(uri)  # noqa: S606 - validated safe URI scheme only
                else:
                    subprocess.Popen(["xdg-open", uri], shell=False)
            elif parts:
                subprocess.Popen(parts, shell=False)
            else:
                raise ValueError("open_app action parsed to empty command")
        elif kind == "focus_window":
            title = (action.window_title or "").strip()
            if not title:
                raise ValueError("focus_window action requires non-empty window_title")
            win32_uia.focus_window_by_title(title)
        elif kind == "wait":
            time.sleep(max(0.0, float(action.seconds or 0.0)))
        elif kind in ("ask_user", "done"):
            return
        else:
            raise ValueError(f"Unsupported action type: {kind!r}")

    def arm_kill_switch(self, callback: Callable[[], None], hotkey: str = "F12") -> None:
        self._kill_switch.arm(callback, hotkey=hotkey)

    def disarm_kill_switch(self) -> None:
        self._kill_switch.disarm()

    def is_corner_failsafe(self) -> bool:
        return win32_input.is_corner_failsafe()

    def focus_hwnd(self, hwnd: int) -> bool:
        if not hwnd or hwnd <= 0:
            return False
        try:
            user32 = win32_uia._user32()
            return bool(user32.SetForegroundWindow(wintypes.HWND(hwnd)))
        except Exception:
            return False
