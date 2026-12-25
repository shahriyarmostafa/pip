"""Win32 SendInput wrappers, virtual-desktop normalization, DPI setup, and F12 kill switch."""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

WHEEL_DELTA = 120

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000

_KILL_SWITCH_HOTKEY_ID = 0x51D1
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

_VK_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0x12,
    "menu": 0x12,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "shift": 0x10,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "win": 0x5B,
    "windows": 0x5B,
    "super": 0x5B,
    "meta": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "bs": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "capslock": 0x14,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "media_play_pause": 0xB3,
    "play_pause": 0xB3,
    "media_next": 0xB0,
    "next_track": 0xB0,
    "media_prev": 0xB1,
    "prev_track": 0xB1,
    "media_stop": 0xB2,
    "volume_mute": 0xAD,
    "mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    ";": 0xBA,
    "=": 0xBB,
    ",": 0xBC,
    "-": 0xBD,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
}
for _idx in range(1, 25):
    _VK_MAP[f"f{_idx}"] = 0x6F + _idx

_MOD_FLAGS: dict[str, int] = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "lctrl": MOD_CONTROL,
    "rctrl": MOD_CONTROL,
    "alt": MOD_ALT,
    "menu": MOD_ALT,
    "lalt": MOD_ALT,
    "ralt": MOD_ALT,
    "shift": MOD_SHIFT,
    "lshift": MOD_SHIFT,
    "rshift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "super": MOD_WIN,
    "meta": MOD_WIN,
    "lwin": MOD_WIN,
    "rwin": MOD_WIN,
}

_ULONG_PTR = wintypes.WPARAM
logger = logging.getLogger(__name__)
_dpi_lock = threading.Lock()
_dpi_initialized = False


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("union",)
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def _user32() -> ctypes.WinDLL:
    lib = ctypes.WinDLL("user32", use_last_error=True)
    lib.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    lib.SendInput.restype = wintypes.UINT
    lib.GetSystemMetrics.argtypes = (ctypes.c_int,)
    lib.GetSystemMetrics.restype = ctypes.c_int
    lib.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
    lib.GetCursorPos.restype = wintypes.BOOL
    lib.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
    lib.RegisterHotKey.restype = wintypes.BOOL
    lib.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
    lib.UnregisterHotKey.restype = wintypes.BOOL
    lib.PeekMessageW.argtypes = (
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    )
    lib.PeekMessageW.restype = wintypes.BOOL
    lib.GetMessageW.argtypes = (
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    )
    lib.GetMessageW.restype = ctypes.c_int
    lib.PostThreadMessageW.argtypes = (
        wintypes.DWORD,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )
    lib.PostThreadMessageW.restype = wintypes.BOOL
    return lib


def ensure_dpi_awareness() -> bool:
    """Enable Per-Monitor v2 DPI awareness safely once per process."""
    global _dpi_initialized
    with _dpi_lock:
        if _dpi_initialized:
            return True
        _dpi_initialized = True
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
            user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
            return bool(user32.SetProcessDpiAwarenessContext(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
        except Exception:
            return False


def normalize_virtual_desktop_coords(
    x: int,
    y: int,
    vx: int,
    vy: int,
    vw: int,
    vh: int,
) -> tuple[int, int]:
    """Map physical virtual-desktop pixel coordinates to Win32 absolute 0..65535 range."""
    span_x = max(1, vw - 1)
    span_y = max(1, vh - 1)
    nx = round((x - vx) * 65535 / span_x)
    ny = round((y - vy) * 65535 / span_y)
    nx = max(0, min(65535, nx))
    ny = max(0, min(65535, ny))
    return (nx, ny)


def parse_hotkey_vks(keys: list[str]) -> list[int]:
    """Convert key names like ['ctrl', 'shift', 'esc'] into Win32 virtual-key codes."""
    if not keys:
        raise ValueError("Hotkey list must not be empty")
    vks: list[int] = []
    for raw in keys:
        token = raw.strip().lower()
        if not token:
            raise ValueError("Hotkey token must not be empty")
        if token in _VK_MAP:
            vks.append(_VK_MAP[token])
        elif len(token) == 1 and token.isascii() and token.isalnum():
            vks.append(ord(token.upper()))
        else:
            raise ValueError(f"Unknown hotkey token: {raw!r}")
    return vks


def _parse_hotkey_spec(hotkey: str) -> tuple[int, int]:
    parts = [p.strip().lower() for p in hotkey.split("+") if p.strip()]
    if not parts:
        raise ValueError("Empty kill-switch hotkey")
    mods = MOD_NOREPEAT
    key_token = parts[-1]
    for mod in parts[:-1]:
        if mod not in _MOD_FLAGS:
            raise ValueError(f"Unknown hotkey modifier: {mod!r}")
        mods |= _MOD_FLAGS[mod]
    vk = parse_hotkey_vks([key_token])[0]
    return mods, vk


def _virtual_desktop_bounds() -> tuple[int, int, int, int]:
    user32 = _user32()
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return vx, vy, vw, vh


def _send_inputs(items: list[INPUT]) -> None:
    if not items:
        return
    user32 = _user32()
    arr = (INPUT * len(items))(*items)
    sent = user32.SendInput(len(items), arr, ctypes.sizeof(INPUT))
    if sent != len(items):
        err = ctypes.get_last_error()
        raise OSError(err, f"SendInput sent {sent}/{len(items)} events")


def _mouse_input(dx: int, dy: int, flags: int, mouse_data: int = 0) -> INPUT:
    return INPUT(
        type=INPUT_MOUSE,
        mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=mouse_data, dwFlags=flags, time=0, dwExtraInfo=0),
    )


def _key_input(vk: int, scan: int = 0, flags: int = 0) -> INPUT:
    return INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0),
    )


_active_takeover_monitor: UserTakeoverMonitor | None = None


def _mark_synthetic_move(x: int, y: int) -> None:
    mon = _active_takeover_monitor
    if mon is not None:
        mon.mark_agent_move(x, y)


def mouse_move(x: int, y: int) -> None:
    """Move the cursor to physical virtual-desktop coordinates."""
    _mark_synthetic_move(x, y)
    vx, vy, vw, vh = _virtual_desktop_bounds()
    nx, ny = normalize_virtual_desktop_coords(x, y, vx, vy, vw, vh)
    _send_inputs([_mouse_input(nx, ny, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)])


def mouse_click(x: int, y: int, button: str = "left", double: bool = False) -> None:
    """Move to (x, y) and click or double-click the specified button."""
    _mark_synthetic_move(x, y)
    vx, vy, vw, vh = _virtual_desktop_bounds()
    nx, ny = normalize_virtual_desktop_coords(x, y, vx, vy, vw, vh)
    if button == "right":
        down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    elif button == "left":
        down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    else:
        raise ValueError(f"Unsupported mouse button: {button!r}")

    events = [_mouse_input(nx, ny, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)]
    clicks = 2 if double else 1
    for _ in range(clicks):
        events.append(_mouse_input(nx, ny, down | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK))
        events.append(_mouse_input(nx, ny, up | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK))
    _send_inputs(events)


def mouse_drag(x: int, y: int, end_x: int, end_y: int, steps: int = 8) -> None:
    """Press left button at (x, y), interpolate smoothly to (end_x, end_y), and release."""
    _mark_synthetic_move(x, y)
    vx, vy, vw, vh = _virtual_desktop_bounds()
    sx, sy = normalize_virtual_desktop_coords(x, y, vx, vy, vw, vh)
    move_flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    _send_inputs(
        [
            _mouse_input(sx, sy, move_flags),
            _mouse_input(sx, sy, MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK),
        ]
    )
    total_steps = max(1, steps)
    for i in range(1, total_steps + 1):
        ix = round(x + (end_x - x) * i / total_steps)
        iy = round(y + (end_y - y) * i / total_steps)
        _mark_synthetic_move(ix, iy)
        nx, ny = normalize_virtual_desktop_coords(ix, iy, vx, vy, vw, vh)
        _send_inputs([_mouse_input(nx, ny, move_flags)])
        time.sleep(0.01)
    _mark_synthetic_move(end_x, end_y)
    ex, ey = normalize_virtual_desktop_coords(end_x, end_y, vx, vy, vw, vh)
    _send_inputs([_mouse_input(ex, ey, MOUSEEVENTF_LEFTUP | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)])


def mouse_scroll(notches: int) -> None:
    """Scroll vertically by wheel notches (positive=up, negative=down)."""
    if notches == 0:
        return
    delta = int(notches * WHEEL_DELTA) & 0xFFFFFFFF
    _send_inputs([_mouse_input(0, 0, MOUSEEVENTF_WHEEL, mouse_data=delta)])


def type_text(text: str) -> None:
    """Type text using KEYEVENTF_UNICODE events, mapping newline and tab to virtual keys."""
    if not text:
        return
    events: list[INPUT] = []
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if ch == "\r":
            if idx + 1 < len(text) and text[idx + 1] == "\n":
                idx += 1
            events.append(_key_input(0x0D))
            events.append(_key_input(0x0D, flags=KEYEVENTF_KEYUP))
        elif ch == "\n":
            events.append(_key_input(0x0D))
            events.append(_key_input(0x0D, flags=KEYEVENTF_KEYUP))
        elif ch == "\t":
            events.append(_key_input(0x09))
            events.append(_key_input(0x09, flags=KEYEVENTF_KEYUP))
        else:
            raw = ch.encode("utf-16-le")
            for pos in range(0, len(raw), 2):
                code_unit = int.from_bytes(raw[pos : pos + 2], "little")
                events.append(_key_input(0, scan=code_unit, flags=KEYEVENTF_UNICODE))
                events.append(_key_input(0, scan=code_unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        idx += 1
    _send_inputs(events)


def send_hotkey(keys: list[str]) -> None:
    """Press all keys in order and release them in reverse order."""
    vks = parse_hotkey_vks(keys)
    events = [_key_input(vk) for vk in vks]
    events.extend(_key_input(vk, flags=KEYEVENTF_KEYUP) for vk in reversed(vks))
    _send_inputs(events)


def get_cursor_pos() -> tuple[int, int] | None:
    """Return current physical cursor position (x, y), or None on error."""
    try:
        user32 = _user32()
        pt = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return None
        return (int(pt.x), int(pt.y))
    except Exception:
        return None


def virtual_desktop_bounds() -> tuple[int, int, int, int]:
    """Return virtual desktop (x, y, width, height) in physical pixels."""
    return _virtual_desktop_bounds()


def is_corner_failsafe(margin: int = 2) -> bool:
    """Return True when the cursor is within the primary monitor top-left corner."""
    user32 = _user32()
    pt = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        return False
    return 0 <= pt.x <= margin and 0 <= pt.y <= margin


class UserTakeoverMonitor:
    """Detects physical user mouse movement or double-Esc to auto-pause Pip safely."""

    def __init__(
        self,
        move_threshold_px: int = 48,
        target_tolerance_px: int = 40,
        double_esc_window_s: float = 0.55,
    ) -> None:
        self._move_threshold_px = max(10, int(move_threshold_px))
        self._target_tolerance_px = max(8, int(target_tolerance_px))
        self._double_esc_window_s = max(0.15, float(double_esc_window_s))
        self._lock = threading.Lock()
        self._last_pos: tuple[int, int] | None = None
        self._agent_target: tuple[int, int] | None = None
        self._agent_grace_until: float = 0.0
        self._esc_was_down: bool = False
        self._last_esc_down_at: float = -10.0
        self._stop_event: threading.Event | None = None
        self._thread: threading.Thread | None = None

    def mark_agent_move(
        self,
        x: int,
        y: int,
        now: float | None = None,
        grace_s: float = 0.35,
    ) -> None:
        """Record a synthetic agent pointer move so it does not trigger user takeover."""
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            self._agent_target = (int(x), int(y))
            self._agent_grace_until = max(self._agent_grace_until, ts + max(0.0, float(grace_s)))
            self._last_pos = (int(x), int(y))

    def check_cursor_sample(self, pos: tuple[int, int] | None, now: float) -> str | None:
        """Return a takeover reason when physical cursor moves >= threshold outside agent grace."""
        if pos is None:
            return None
        px, py = int(pos[0]), int(pos[1])
        with self._lock:
            if self._last_pos is None:
                self._last_pos = (px, py)
                return None
            prev_x, prev_y = self._last_pos
            self._last_pos = (px, py)
            jump_sq = (px - prev_x) ** 2 + (py - prev_y) ** 2
            if jump_sq < self._move_threshold_px ** 2:
                return None
            if now <= self._agent_grace_until:
                return None
            if self._agent_target is not None:
                tx, ty = self._agent_target
                if (px - tx) ** 2 + (py - ty) ** 2 <= self._target_tolerance_px ** 2:
                    return None
        return "User moved mouse"

    def check_esc_edge(self, pressed: bool, now: float) -> str | None:
        """Return a takeover reason when Esc transitions up->down twice within double_esc_window_s."""
        with self._lock:
            was_down = self._esc_was_down
            self._esc_was_down = bool(pressed)
            if pressed and not was_down:
                if (now - self._last_esc_down_at) <= self._double_esc_window_s:
                    self._last_esc_down_at = -10.0
                    return "User pressed double-Esc"
                self._last_esc_down_at = float(now)
        return None

    def arm(self, callback: Callable[[str], None]) -> None:
        """Start 25ms daemon polling for mouse takeover and double-Esc on Windows."""
        global _active_takeover_monitor
        self.disarm()
        stop_event = threading.Event()
        with self._lock:
            self._last_pos = get_cursor_pos()
            self._agent_target = None
            self._agent_grace_until = 0.0
            self._esc_was_down = False
            self._last_esc_down_at = -10.0
            self._stop_event = stop_event
        _active_takeover_monitor = self

        def _poll() -> None:
            import sys

            user32 = None
            if sys.platform == "win32":
                try:
                    user32 = ctypes.WinDLL("user32", use_last_error=True)
                    user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
                    user32.GetAsyncKeyState.restype = ctypes.c_short
                except Exception:
                    user32 = None
            while not stop_event.is_set():
                now = time.monotonic()
                reason = self.check_cursor_sample(get_cursor_pos(), now)
                if reason is None and user32 is not None:
                    try:
                        esc_down = bool(user32.GetAsyncKeyState(0x1B) & 0x8000)
                    except Exception:
                        esc_down = False
                    reason = self.check_esc_edge(esc_down, now)
                if reason is not None:
                    stop_event.set()
                    try:
                        callback(reason)
                    except Exception:
                        pass
                    return
                stop_event.wait(0.025)

        thread = threading.Thread(target=_poll, name="skydive-takeover-monitor", daemon=True)
        with self._lock:
            self._thread = thread
        thread.start()

    def disarm(self) -> None:
        """Stop polling cleanly and detach module-level synthetic move hook."""
        global _active_takeover_monitor
        with self._lock:
            stop_event = self._stop_event
            thread = self._thread
            self._stop_event = None
            self._thread = None
        if _active_takeover_monitor is self:
            _active_takeover_monitor = None
        if stop_event is not None:
            stop_event.set()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=0.5)


class KillSwitch:
    """Task-scoped global hotkey listener backed by RegisterHotKey on a worker thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._stop_event: threading.Event | None = None

    def arm(self, callback: Callable[[], None], hotkey: str = "F12") -> None:
        """Register the global hotkey until disarm() is called."""
        self.disarm()
        mods, vk = _parse_hotkey_spec(hotkey)
        ready = threading.Event()
        stop_event = threading.Event()
        with self._lock:
            def _run() -> None:
                this_thread = threading.current_thread()
                user32 = _user32()
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.GetCurrentThreadId.argtypes = ()
                kernel32.GetCurrentThreadId.restype = wintypes.DWORD
                tid = int(kernel32.GetCurrentThreadId())
                msg = wintypes.MSG()
                registered = False
                try:
                    # Ensure the thread message queue exists before publishing tid for WM_QUIT.
                    user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
                    with self._lock:
                        if stop_event.is_set():
                            return
                        if self._stop_event is stop_event:
                            self._thread_id = tid
                    if stop_event.is_set():
                        return
                    registered = bool(user32.RegisterHotKey(None, _KILL_SWITCH_HOTKEY_ID, mods, vk))
                    if not registered:
                        logger.warning(
                            "Failed to register kill-switch hotkey %s (winerror=%s)",
                            hotkey,
                            ctypes.get_last_error(),
                        )
                        return
                    ready.set()
                    while not stop_event.is_set():
                        res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                        if res <= 0:
                            break
                        if msg.message == WM_HOTKEY and msg.wParam == _KILL_SWITCH_HOTKEY_ID:
                            callback()
                finally:
                    ready.set()
                    if registered:
                        user32.UnregisterHotKey(None, _KILL_SWITCH_HOTKEY_ID)
                    with self._lock:
                        if self._stop_event is stop_event:
                            self._stop_event = None
                        if self._thread is this_thread:
                            self._thread = None
                            self._thread_id = None

            thread = threading.Thread(target=_run, name="skydive-kill-switch", daemon=True)
            self._stop_event = stop_event
            self._thread = thread
            thread.start()
        ready.wait(timeout=1.0)

    def disarm(self) -> None:
        """Unregister the hotkey and stop the listener thread cleanly."""
        with self._lock:
            thread = self._thread
            tid = self._thread_id
            stop_event = self._stop_event
            self._thread = None
            self._thread_id = None
            self._stop_event = None
        if stop_event is not None:
            stop_event.set()
        if tid is not None and thread is not None and thread.is_alive():
            user32 = _user32()
            posted = bool(user32.PostThreadMessageW(tid, WM_QUIT, 0, 0))
            if not posted:
                logger.warning(
                    "PostThreadMessageW(WM_QUIT) failed for kill-switch thread %s (winerror=%s)",
                    tid,
                    ctypes.get_last_error(),
                )
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
