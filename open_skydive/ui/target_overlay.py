"""Lightweight Win32 click-through layered target-highlight pulse overlay."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000

WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

EX_STYLE_FLAGS = (
    WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
)

LWA_COLORKEY = 0x00000001
LWA_ALPHA = 0x00000002
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
PS_SOLID = 0
HOLLOW_BRUSH = 5

_ERROR_CLASS_ALREADY_EXISTS = 1410
_COLOR_KEY = 0x00010001  # Near-black BGR colorkey (avoids pure black aliasing issues).
_RING_COLOR = 0x0099D334  # Emerald #34d399 in Win32 COLORREF (0x00BBGGRR).
_CLASS_NAME = "OpenSkydiveTargetOverlay"

_class_lock = threading.Lock()
_sigs_configured = False
_class_registered = False


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


def _configure_win32_sigs(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    kernel32: ctypes.WinDLL,
) -> None:
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
    kernel32.GetLastError.argtypes = []
    kernel32.GetLastError.restype = wintypes.DWORD

    user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.SetLayeredWindowAttributes.argtypes = [
        wintypes.HWND,
        wintypes.COLORREF,
        wintypes.BYTE,
        wintypes.DWORD,
    ]
    user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
    user32.FillRect.restype = ctypes.c_int
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
    gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
    gdi32.CreatePen.restype = wintypes.HPEN
    gdi32.GetStockObject.argtypes = [ctypes.c_int]
    gdi32.GetStockObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.RoundRect.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    gdi32.RoundRect.restype = wintypes.BOOL
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL


def _ensure_window_class(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    kernel32: ctypes.WinDLL,
) -> int:
    global _sigs_configured, _class_registered
    with _class_lock:
        if not _sigs_configured:
            _configure_win32_sigs(user32, gdi32, kernel32)
            _sigs_configured = True

        hinst = kernel32.GetModuleHandleW(None)
        if _class_registered:
            return hinst

        wnd_proc = ctypes.cast(user32.DefWindowProcW, ctypes.c_void_p)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wnd_proc
        wc.hInstance = hinst
        wc.lpszClassName = _CLASS_NAME
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom and kernel32.GetLastError() != _ERROR_CLASS_ALREADY_EXISTS:
            return 0
        _class_registered = True
    return hinst


class TargetOverlay:
    """Renders a brief non-blocking emerald pulse ring at target screen coordinates."""

    def pulse(
        self,
        x: int,
        y: int,
        width: int = 56,
        height: int = 36,
        duration_ms: int = 320,
    ) -> None:
        """Spawn a click-through layered pulse ring centered at (x, y) without blocking."""
        if sys.platform != "win32" or duration_ms <= 0:
            return
        thread = threading.Thread(
            target=self._run_pulse,
            args=(int(x), int(y), max(16, int(width)), max(16, int(height)), int(duration_ms)),
            name="open-skydive-overlay",
            daemon=True,
        )
        thread.start()

    def _run_pulse(self, cx: int, cy: int, width: int, height: int, duration_ms: int) -> None:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32

        hwnd = 0
        try:
            hinst = _ensure_window_class(user32, gdi32, kernel32)
            if not hinst:
                return
            pad = 18
            win_w = width + pad * 2
            win_h = height + pad * 2
            left = cx - win_w // 2
            top = cy - win_h // 2

            hwnd = user32.CreateWindowExW(
                EX_STYLE_FLAGS,
                _CLASS_NAME,
                "",
                WS_POPUP,
                left,
                top,
                win_w,
                win_h,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                return

            user32.SetLayeredWindowAttributes(hwnd, _COLOR_KEY, 235, LWA_COLORKEY | LWA_ALPHA)
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)

            start = time.perf_counter()
            total_s = duration_ms / 1000.0
            bg_brush = gdi32.CreateSolidBrush(_COLOR_KEY)
            hollow = gdi32.GetStockObject(HOLLOW_BRUSH)
            pen = gdi32.CreatePen(PS_SOLID, 3, _RING_COLOR)
            try:
                while True:
                    elapsed = time.perf_counter() - start
                    t = min(1.0, elapsed / total_s)
                    # Cubic ease-out expansion with clean opacity fade.
                    eased = 1.0 - (1.0 - t) ** 3
                    cur_w = int(width * (0.85 + 0.45 * eased))
                    cur_h = int(height * (0.85 + 0.45 * eased))
                    alpha = max(0, int(235 * (1.0 - t)))

                    hdc = user32.GetDC(hwnd)
                    if hdc:
                        try:
                            rect = wintypes.RECT(0, 0, win_w, win_h)
                            user32.FillRect(hdc, ctypes.byref(rect), bg_brush)
                            old_pen = gdi32.SelectObject(hdc, pen)
                            old_brush = gdi32.SelectObject(hdc, hollow)
                            try:
                                rx0 = (win_w - cur_w) // 2
                                ry0 = (win_h - cur_h) // 2
                                rx1 = rx0 + cur_w
                                ry1 = ry0 + cur_h
                                gdi32.RoundRect(hdc, rx0, ry0, rx1, ry1, 14, 14)
                            finally:
                                gdi32.SelectObject(hdc, old_pen)
                                gdi32.SelectObject(hdc, old_brush)
                        finally:
                            user32.ReleaseDC(hwnd, hdc)

                    user32.SetLayeredWindowAttributes(hwnd, _COLOR_KEY, alpha, LWA_COLORKEY | LWA_ALPHA)
                    user32.SetWindowPos(
                        hwnd,
                        wintypes.HWND(HWND_TOPMOST),
                        left,
                        top,
                        win_w,
                        win_h,
                        SWP_NOACTIVATE | SWP_SHOWWINDOW,
                    )
                    if t >= 1.0:
                        break
                    time.sleep(0.016)
            finally:
                gdi32.DeleteObject(pen)
                gdi32.DeleteObject(bg_brush)
        except Exception:
            # Never allow visual target feedback errors to interrupt agent actions.
            pass
        finally:
            if hwnd:
                try:
                    user32.DestroyWindow(hwnd)
                except Exception:
                    pass
