"""Win32 foreground window inspection, elevation check, and UI Automation extraction."""

from __future__ import annotations

import ctypes
import time
from collections import deque
from ctypes import wintypes
from pathlib import Path

from open_skydive.models import Rect, UIElement, WindowInfo

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20
ERROR_ACCESS_DENIED = 5
SW_RESTORE = 9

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
    lib.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    lib.ShowWindow.restype = wintypes.BOOL
    lib.SetForegroundWindow.argtypes = (wintypes.HWND,)
    lib.SetForegroundWindow.restype = wintypes.BOOL
    return lib


def _kernel32() -> ctypes.WinDLL:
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


def focus_window_by_title(title_substr: str) -> bool:
    """Bring the first visible window whose title contains title_substr to the foreground."""
    needle = (title_substr or "").strip().lower()
    if not needle:
        return False

    user32 = _user32()
    found: list[int] = []

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (enum_proc_type, wintypes.LPARAM)
    user32.EnumWindows.restype = wintypes.BOOL

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        title = _window_title(user32, hwnd)
        if needle in title.lower():
            found.append(int(hwnd))
            return False
        return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    if not found:
        return False
    target = found[0]
    if user32.IsIconic(target):
        user32.ShowWindow(target, SW_RESTORE)
    return bool(user32.SetForegroundWindow(target))
