"""Win32 foreground window inspection, elevation check, and UI Automation extraction."""

from __future__ import annotations

import ctypes
import difflib
import re
import time
from collections import deque
from ctypes import wintypes
from pathlib import Path

from open_skydive.models import Rect, UIElement, WindowInfo

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20
ERROR_ACCESS_DENIED = 5
SW_MAXIMIZE = 3
SW_MINIMIZE = 6
SW_RESTORE = 9
WM_CLOSE = 0x0010
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x80

_OVERLAY_TITLES = frozenset(
    {"companion", "companion caption", "program manager", "windows input experience"}
)
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_PROCESS_ALIASES: dict[str, tuple[str, ...]] = {
    "edge": ("msedge", "microsoft edge"),
    "microsoft edge": ("msedge", "microsoft edge"),
    "chrome": ("chrome", "google chrome"),
    "google chrome": ("chrome", "google chrome"),
    "antigravity": ("antigravity",),
    "anti gravity": ("antigravity",),
    "integriti": ("antigravity",),
    "integravity": ("antigravity",),
    "integrity": ("antigravity",),
    "antigravity ide": ("antigravity",),
    "vscode": ("code", "visual studio code"),
    "vs code": ("code", "visual studio code"),
    "visual studio code": ("code", "visual studio code"),
    "explorer": ("explorer", "file explorer"),
    "file explorer": ("explorer", "file explorer"),
    "notepad": ("notepad",),
    "spotify": ("spotify",),
    "whatsapp": ("whatsapp",),
    "discord": ("discord",),
    "codeblocks": ("codeblocks",),
}


def _norm_win_text(text: str) -> str:
    cleaned = _ZERO_WIDTH_RE.sub("", text or "")
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def is_overlay_window(win: WindowInfo) -> bool:
    """Return True for Companion / Open Skydive / Windows shell helper windows."""
    if not isinstance(win.title, str) or not isinstance(win.process_name, str):
        return False
    t_norm = _norm_win_text(win.title)
    p_norm = win.process_name.strip().lower()
    if p_norm == "companion-island.exe":
        return True
    if t_norm in _OVERLAY_TITLES or "open skydive" in t_norm:
        return True
    return False

_INTERACTIVE_CONTROL_TYPES = frozenset(
    {
        "ButtonControl",
        "CheckBoxControl",
        "ComboBoxControl",
        "DataItemControl",
        "DocumentControl",
        "EditControl",
        "HyperlinkControl",
        "ListItemControl",
        "MenuItemControl",
        "RadioButtonControl",
        "SliderControl",
        "SpinnerControl",
        "SplitButtonControl",
        "TabItemControl",
        "TreeItemControl",
    }
)

_VALUE_CONTROL_TYPES = frozenset(
    {"EditControl", "DocumentControl", "ComboBoxControl", "SliderControl", "SpinnerControl"}
)

_MAX_NAME_LEN = 120
_MAX_VALUE_LEN = 200


class _TOKEN_ELEVATION(ctypes.Structure):
    _fields_ = [("TokenIsElevated", wintypes.DWORD)]


def _user32() -> ctypes.WinDLL:
    lib = ctypes.WinDLL("user32", use_last_error=True)
    lib.GetForegroundWindow.argtypes = ()
    lib.GetForegroundWindow.restype = wintypes.HWND
    lib.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    lib.GetWindowTextLengthW.restype = ctypes.c_int
    lib.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    lib.GetWindowTextW.restype = ctypes.c_int
    lib.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    lib.GetWindowThreadProcessId.restype = wintypes.DWORD
    lib.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    lib.GetWindowRect.restype = wintypes.BOOL
    lib.IsWindowVisible.argtypes = (wintypes.HWND,)
    lib.IsWindowVisible.restype = wintypes.BOOL
    lib.IsIconic.argtypes = (wintypes.HWND,)
    lib.IsIconic.restype = wintypes.BOOL
    lib.IsZoomed.argtypes = (wintypes.HWND,)
    lib.IsZoomed.restype = wintypes.BOOL
    lib.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    lib.GetWindowLongW.restype = ctypes.c_long
    lib.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    lib.ShowWindow.restype = wintypes.BOOL
    lib.BringWindowToTop.argtypes = (wintypes.HWND,)
    lib.BringWindowToTop.restype = wintypes.BOOL
    lib.SetForegroundWindow.argtypes = (wintypes.HWND,)
    lib.SetForegroundWindow.restype = wintypes.BOOL
    lib.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
    lib.AttachThreadInput.restype = wintypes.BOOL
    lib.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    lib.PostMessageW.restype = wintypes.BOOL
    return lib


def _kernel32() -> ctypes.WinDLL:
    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    lib.GetCurrentThreadId.argtypes = ()
    lib.GetCurrentThreadId.restype = wintypes.DWORD
    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    lib.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    lib.OpenProcess.restype = wintypes.HANDLE
    lib.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    lib.QueryFullProcessImageNameW.restype = wintypes.BOOL
    lib.CloseHandle.argtypes = (wintypes.HANDLE,)
    lib.CloseHandle.restype = wintypes.BOOL
    return lib


def _advapi32() -> ctypes.WinDLL:
    lib = ctypes.WinDLL("advapi32", use_last_error=True)
    lib.OpenProcessToken.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    )
    lib.OpenProcessToken.restype = wintypes.BOOL
    lib.GetTokenInformation.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    lib.GetTokenInformation.restype = wintypes.BOOL
    return lib


def _window_title(user32: ctypes.WinDLL, hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _window_pid(user32: ctypes.WinDLL, hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _process_name(pid: int) -> str:
    if pid <= 0:
        return ""
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
        return ""
    finally:
        kernel32.CloseHandle(handle)


def is_window_elevated(hwnd: int) -> bool:
    """Return True if the process owning hwnd is elevated (or denies token inspection)."""
    if not hwnd:
        return False
    user32 = _user32()
    kernel32 = _kernel32()
    advapi32 = _advapi32()

    pid = _window_pid(user32, hwnd)
    if pid <= 0:
        return False

    proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not proc:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(proc, TOKEN_QUERY, ctypes.byref(token)):
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            elevation = _TOKEN_ELEVATION()
            ret_len = wintypes.DWORD(0)
            ok = advapi32.GetTokenInformation(
                token,
                TOKEN_ELEVATION,
                ctypes.byref(elevation),
                ctypes.sizeof(elevation),
                ctypes.byref(ret_len),
            )
            if not ok:
                return False
            return bool(elevation.TokenIsElevated)
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(proc)


def get_active_window_info() -> WindowInfo:
    """Return WindowInfo for the current foreground window."""
    user32 = _user32()
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return WindowInfo(hwnd=0, title="", process_name="", rect=Rect(0, 0, 0, 0), is_elevated=False)

    title = _window_title(user32, hwnd)
    pid = _window_pid(user32, hwnd)
    proc_name = _process_name(pid)

    rect = wintypes.RECT()
    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        win_rect = Rect(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    else:
        win_rect = Rect(0, 0, 0, 0)

    return WindowInfo(
        hwnd=hwnd,
        title=title,
        process_name=proc_name,
        rect=win_rect,
        is_elevated=is_window_elevated(hwnd),
    )


def _control_state(ctrl: object, ctrl_type: str = "") -> str:
    flags: list[str] = []
    try:
        if not getattr(ctrl, "IsEnabled", True):
            flags.append("disabled")
    except Exception:
        pass
    if ctrl_type in _VALUE_CONTROL_TYPES:
        try:
            if getattr(ctrl, "HasKeyboardFocus", False):
                flags.append("focused")
        except Exception:
            pass
    return ",".join(flags)


def _safe_control_value(ctrl: object, control_type: str, is_password: bool) -> str:
    if is_password or control_type not in _VALUE_CONTROL_TYPES:
        return ""
    try:
        pattern = ctrl.GetValuePattern()  # type: ignore[attr-defined]
        if pattern is None:
            return ""
        raw = pattern.Value
        if isinstance(raw, str):
            return raw.strip()[:_MAX_VALUE_LEN]
    except Exception:
        pass
    return ""


def extract_interactive_elements(hwnd: int, max_nodes: int = 120, max_seconds: float = 0.14) -> list[UIElement]:
    """Extract up to max_nodes visible interactive UIA controls, clearing password values."""
    if not hwnd or max_nodes <= 0:
        return []

    import uiautomation as auto

    results: list[UIElement] = []
    max_visits = max_nodes * 6
    visits = 0
    deadline = time.monotonic() + max(0.02, float(max_seconds))

    with auto.UIAutomationInitializerInThread():
        root = auto.ControlFromHandle(hwnd)
        if root is None:
            return []

        queue: deque[object] = deque([root])
        while queue and len(results) < max_nodes and visits < max_visits and time.monotonic() < deadline:
            ctrl = queue.popleft()
            visits += 1
            try:
                if getattr(ctrl, "IsOffscreen", False):
                    continue
            except Exception:
                continue

            try:
                ctrl_type = str(getattr(ctrl, "ControlTypeName", "") or "")
            except Exception:
                ctrl_type = ""

            if ctrl_type in _INTERACTIVE_CONTROL_TYPES:
                try:
                    br = ctrl.BoundingRectangle  # type: ignore[attr-defined]
                    rect = Rect(int(br.left), int(br.top), int(br.right), int(br.bottom))
                except Exception:
                    rect = Rect(0, 0, 0, 0)

                if rect.right > rect.left and rect.bottom > rect.top:
                    try:
                        name = str(getattr(ctrl, "Name", "") or "").strip()[:_MAX_NAME_LEN]
                    except Exception:
                        name = ""
                    try:
                        is_password = bool(getattr(ctrl, "IsPassword", False))
                    except Exception:
                        is_password = True
                    value = _safe_control_value(ctrl, ctrl_type, is_password)
                    role = ctrl_type[:-7] if ctrl_type.endswith("Control") else ctrl_type
                    results.append(
                        UIElement(
                            id=len(results) + 1,
                            role=role,
                            name=name,
                            rect=rect,
                            state=_control_state(ctrl, ctrl_type),
                            value=value,
                            is_password=is_password,
                        )
                    )

            try:
                children = ctrl.GetChildren()  # type: ignore[attr-defined]
                if children:
                    queue.extend(children)
            except Exception:
                continue

    return results


def list_desktop_windows(limit: int = 12) -> list[WindowInfo]:
    """Enumerate visible top-level user windows in Z-order, skipping overlay/shell windows."""
    if limit <= 0:
        return []
    user32 = _user32()
    results: list[WindowInfo] = []
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (enum_proc_type, wintypes.LPARAM)
    user32.EnumWindows.restype = wintypes.BOOL

    def _cb(hwnd: int, _lp: int) -> bool:
        if len(results) >= limit:
            return False
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        title = _window_title(user32, hwnd).strip()
        if not title:
            return True
        iconic = bool(user32.IsIconic(hwnd))
        rect = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            win_rect = Rect(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        else:
            win_rect = Rect(0, 0, 0, 0)
        if not iconic and ((win_rect.right - win_rect.left) < 120 or (win_rect.bottom - win_rect.top) < 80):
            return True
        pid = _window_pid(user32, hwnd)
        info = WindowInfo(
            hwnd=int(hwnd),
            title=_ZERO_WIDTH_RE.sub("", title),
            process_name=_process_name(pid),
            rect=win_rect,
            is_elevated=False,
        )
        if is_overlay_window(info):
            return True
        results.append(info)
        return True

    user32.EnumWindows(enum_proc_type(_cb), 0)
    return results


def get_top_desktop_window_info() -> WindowInfo:
    """Return active window if it is a real desktop app, otherwise the topmost visible user window."""
    active = get_active_window_info()
    if active.hwnd and not is_overlay_window(active):
        return active
    user32 = _user32()
    windows = list_desktop_windows(limit=12)
    for win in windows:
        if not user32.IsIconic(win.hwnd):
            return WindowInfo(
                hwnd=win.hwnd,
                title=win.title,
                process_name=win.process_name,
                rect=win.rect,
                is_elevated=is_window_elevated(win.hwnd),
            )
    if windows:
        w = windows[0]
        return WindowInfo(
            hwnd=w.hwnd,
            title=w.title,
            process_name=w.process_name,
            rect=w.rect,
            is_elevated=is_window_elevated(w.hwnd),
        )
    return active


def focus_hwnd_reliable(hwnd: int) -> bool:
    """Restore if minimized and reliably bring hwnd to the foreground across thread locks."""
    if not hwnd or hwnd <= 0:
        return False
    user32 = _user32()
    kernel32 = _kernel32()
    fg = int(user32.GetForegroundWindow() or 0)
    cur_tid = int(kernel32.GetCurrentThreadId())
    fg_tid = _window_pid_tid(user32, fg) if fg else 0
    attached = False
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        user32.BringWindowToTop(hwnd)
        return bool(user32.SetForegroundWindow(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)


def _window_pid_tid(user32: ctypes.WinDLL, hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    return int(user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)))


def find_desktop_window(query: str, windows: list[WindowInfo] | None = None) -> WindowInfo | None:
    """Match a desktop window by normalized title, process name, alias, or fuzzy token."""
    norm = _norm_win_text(query)
    if not norm:
        return None
    pool = windows if windows is not None else list_desktop_windows(limit=24)
    if not pool:
        return None
    terms = list(dict.fromkeys([norm, *_PROCESS_ALIASES.get(norm, ())]))

    # 1. Exact process stem or substring match on title/process (zero-width chars removed).
    for term in terms:
        for win in pool:
            proc_stem = _norm_win_text(Path(win.process_name).stem) if win.process_name else ""
            title_norm = _norm_win_text(win.title)
            if term == proc_stem or term == title_norm:
                return win
    for term in terms:
        for win in pool:
            proc_stem = _norm_win_text(Path(win.process_name).stem) if win.process_name else ""
            title_norm = _norm_win_text(win.title)
            if term in title_norm or (len(term) >= 3 and term in proc_stem):
                return win

    # 2. Fuzzy match across process stems and title words (handles STT slips like "integriti").
    token_map: dict[str, WindowInfo] = {}
    for win in pool:
        if win.process_name:
            stem = _norm_win_text(Path(win.process_name).stem)
            if stem and stem not in token_map:
                token_map[stem] = win
        title_norm = _norm_win_text(win.title)
        if title_norm and title_norm not in token_map:
            token_map[title_norm] = win
        for word in re.split(r"[\s\-–—|:.,]+", title_norm):
            if len(word) >= 4 and word not in token_map:
                token_map[word] = win
    close = difflib.get_close_matches(norm, token_map.keys(), n=1, cutoff=0.72)
    if close:
        return token_map[close[0]]
    return None


def minimize_window(query: str | None = None) -> WindowInfo | None:
    """Minimize the matched desktop window (or top visible desktop window if unspecified)."""
    q = _norm_win_text(query or "")
    target = get_top_desktop_window_info() if q in ("", "this", "window", "current", "it", "that") else find_desktop_window(q)
    if target is None or not target.hwnd or is_overlay_window(target):
        return None
    user32 = _user32()
    user32.ShowWindow(target.hwnd, SW_MINIMIZE)
    return target


def maximize_window(query: str | None = None) -> WindowInfo | None:
    """Maximize and bring to foreground the matched desktop window (or top visible window)."""
    q = _norm_win_text(query or "")
    target = get_top_desktop_window_info() if q in ("", "this", "window", "current", "it", "that") else find_desktop_window(q)
    if target is None or not target.hwnd or is_overlay_window(target):
        return None
    user32 = _user32()
    user32.ShowWindow(target.hwnd, SW_MAXIMIZE)
    focus_hwnd_reliable(target.hwnd)
    return target


def close_window(query: str | None = None) -> WindowInfo | None:
    """Politely close the matched desktop window via WM_CLOSE (prompts to save unsaved work)."""
    q = _norm_win_text(query or "")
    target = get_top_desktop_window_info() if q in ("", "this", "window", "current", "it", "that") else find_desktop_window(q)
    if target is None or not target.hwnd or is_overlay_window(target):
        return None
    if (target.process_name or "").strip().lower() == "explorer.exe" and _norm_win_text(target.title) in ("", "program manager"):
        return None
    user32 = _user32()
    user32.PostMessageW(target.hwnd, WM_CLOSE, 0, 0)
    return target


def focus_window_by_title(title_substr: str) -> bool:
    """Bring the first matching desktop window (by title, process, alias, or fuzzy match) to front."""
    target = find_desktop_window(title_substr)
    if target is None or not target.hwnd:
        return False
    return focus_hwnd_reliable(target.hwnd)
