"""Click-through layered Black Agent Cursor overlay (Antigravity / Codex style)."""

from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import sys
import threading
import time
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

EX_STYLE_FLAGS = (
    WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
)

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
BI_RGB = 0
DIB_RGB_COLORS = 0

_ERROR_CLASS_ALREADY_EXISTS = 1410
_CLASS_NAME = "OpenSkydiveAgentCursor"

CURSOR_W = 168
CURSOR_H = 96
HOTSPOT_X = 28
HOTSPOT_Y = 28
_SUPERSAMPLE = 2
_GLIDE_S = 0.15
_FADE_OUT_S = 0.18
_IDLE_HIDE_S = 2.2
_MAX_CURSOR_HIDE_S = 10.0

_SPI_SETCURSORS = 0x0057
_IMAGE_CURSOR = 2
_SYSTEM_CURSOR_IDS = (
    32512,  # OCR_NORMAL
    32513,  # OCR_IBEAM
    32514,  # OCR_WAIT
    32515,  # OCR_CROSS
    32642,  # OCR_SIZENWSE
    32643,  # OCR_SIZENESW
    32644,  # OCR_SIZEWE
    32645,  # OCR_SIZENS
    32646,  # OCR_SIZEALL
    32648,  # OCR_NO
    32649,  # OCR_HAND
    32650,  # OCR_APPSTARTING
)

_class_lock = threading.Lock()
_sigs_configured = False
_class_registered = False
_base_image_cache: Image.Image | None = None
_cache_lock = threading.Lock()
_sys_cursor_lock = threading.Lock()
_sys_cursor_hidden = False


def hide_system_cursor() -> bool:
    """Temporarily hide Windows system cursors while Pip's black cursor is visible."""
    global _sys_cursor_hidden
    if sys.platform != "win32":
        return False
    with _sys_cursor_lock:
        if _sys_cursor_hidden:
            return True
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            hinst = kernel32.GetModuleHandleW(None)
            and_mask = (ctypes.c_ubyte * 128)(*([0xFF] * 128))
            xor_mask = (ctypes.c_ubyte * 128)()
            user32.CreateCursor.argtypes = [
                wintypes.HINSTANCE, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
            ]
            user32.CreateCursor.restype = wintypes.HANDLE
            user32.CopyImage.argtypes = [
                wintypes.HANDLE, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ]
            user32.CopyImage.restype = wintypes.HANDLE
            user32.SetSystemCursor.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            user32.SetSystemCursor.restype = wintypes.BOOL
            user32.DestroyCursor.argtypes = [wintypes.HANDLE]
            user32.DestroyCursor.restype = wintypes.BOOL

            blank = user32.CreateCursor(hinst, 0, 0, 32, 32, and_mask, xor_mask)
            if not blank:
                return False
            applied = False
            try:
                for cid in _SYSTEM_CURSOR_IDS:
                    dup = user32.CopyImage(blank, _IMAGE_CURSOR, 0, 0, 0)
                    if dup:
                        if user32.SetSystemCursor(dup, cid):
                            applied = True
                        else:
                            user32.DestroyCursor(dup)
            finally:
                user32.DestroyCursor(blank)
            if applied:
                _sys_cursor_hidden = True
            return applied
        except Exception:
            return False


def restore_system_cursor() -> bool:
    """Restore the user's original Windows cursors cleanly via SPI_SETCURSORS."""
    global _sys_cursor_hidden
    if sys.platform != "win32":
        return False
    with _sys_cursor_lock:
        if not _sys_cursor_hidden:
            return True
        try:
            user32 = ctypes.windll.user32
            user32.SystemParametersInfoW.argtypes = [
                wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT,
            ]
            user32.SystemParametersInfoW.restype = wintypes.BOOL
            ok = bool(user32.SystemParametersInfoW(_SPI_SETCURSORS, 0, None, 0))
            _sys_cursor_hidden = False
            return ok
        except Exception:
            _sys_cursor_hidden = False
            return False


atexit.register(restore_system_cursor)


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


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", wintypes.BYTE),
        ("BlendFlags", wintypes.BYTE),
        ("SourceConstantAlpha", wintypes.BYTE),
        ("AlphaFormat", wintypes.BYTE),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


def _load_badge_font(size_px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        r"C:\Windows\Fonts\seguisb.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        "DejaVuSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(candidate, size_px)
        except OSError:
            continue
    return ImageFont.load_default()


def _build_base_cursor_image() -> Image.Image:
    """Pre-render anti-aliased matte-black pointer with white stroke, shadow, and badge."""
    s = _SUPERSAMPLE
    w, h = CURSOR_W * s, CURSOR_H * s
    hx, hy = HOTSPOT_X * s, HOTSPOT_Y * s

    # Arrow polygon anchored exactly at (hx, hy).
    arrow = [
        (hx, hy),
        (hx, hy + 26 * s),
        (hx + 7 * s, hy + 20 * s),
        (hx + 12 * s, hy + 30 * s),
        (hx + 16 * s, hy + 28 * s),
        (hx + 11 * s, hy + 18 * s),
        (hx + 20 * s, hy + 18 * s),
    ]

    # Compact "Companion" pill badge slightly below-right of the pointer.
    font = _load_badge_font(12 * s)
    label = "Companion"
    tmp_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1), (0, 0, 0, 0)))
    bbox = tmp_draw.textbbox((0, 0), label, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = 9 * s, 5 * s
    bx0 = hx + 18 * s
    by0 = hy + 26 * s
    bx1 = bx0 + tw + pad_x * 2
    by1 = by0 + th + pad_y * 2
    radius = (by1 - by0) // 2

    # Soft drop shadow layer.
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    off_x, off_y = 1 * s, 3 * s
    sd.polygon([(px + off_x, py + off_y) for px, py in arrow], fill=(0, 0, 0, 125))
    sd.rounded_rectangle(
        [bx0 + off_x, by0 + off_y, bx1 + off_x, by1 + off_y],
        radius=radius,
        fill=(0, 0, 0, 110),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=3 * s))

    # Main crisp vector layer.
    fg = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(fg)
    # Crisp white outer stroke + matte-black fill (readable on dark and light backgrounds).
    d.polygon(arrow, fill=(14, 14, 18, 255), outline=(255, 255, 255, 255), width=2 * s)
    d.line(arrow + [arrow[0]], fill=(255, 255, 255, 255), width=2 * s, joint="curve")
    d.polygon(arrow, fill=(14, 14, 18, 255))

    # Badge pill.
    d.rounded_rectangle(
        [bx0, by0, bx1, by1],
        radius=radius,
        fill=(17, 18, 22, 236),
        outline=(255, 255, 255, 85),
        width=max(1, s),
    )
    text_x = bx0 + pad_x - bbox[0]
    text_y = by0 + pad_y - bbox[1]
    d.text((text_x, text_y), label, font=font, fill=(246, 247, 250, 255))

    composed = Image.alpha_composite(shadow, fg)
    return composed.resize((CURSOR_W, CURSOR_H), Image.Resampling.LANCZOS)


def _get_base_cursor_image() -> Image.Image:
    global _base_image_cache
    with _cache_lock:
        if _base_image_cache is None:
            _base_image_cache = _build_base_cursor_image()
        return _base_image_cache


def _premultiply_bgra(img: Image.Image) -> bytes:
    """Convert RGBA Image to Win32 premultiplied BGRA raw bytes."""
    raw = bytearray(img.tobytes("raw", "BGRA"))
    for i in range(0, len(raw), 4):
        a = raw[i + 3]
        if a == 0:
            raw[i] = 0
            raw[i + 1] = 0
            raw[i + 2] = 0
        elif a < 255:
            raw[i] = (raw[i] * a + 127) // 255
            raw[i + 1] = (raw[i + 1] * a + 127) // 255
            raw[i + 2] = (raw[i + 2] * a + 127) // 255
    return bytes(raw)


def render_agent_cursor_frame(
    ripple_progress: float | None = None,
    opacity: float = 1.0,
) -> bytes:
    """Render one premultiplied BGRA cursor frame (168x96x4 bytes), optionally with click ripple."""
    base = _get_base_cursor_image()
    if ripple_progress is not None and 0.0 <= ripple_progress <= 1.0:
        t = float(ripple_progress)
        eased = 1.0 - (1.0 - t) ** 3
        s = _SUPERSAMPLE
        ripple_hi = Image.new("RGBA", (CURSOR_W * s, CURSOR_H * s), (0, 0, 0, 0))
        rd = ImageDraw.Draw(ripple_hi)
        rad = (4.0 + 20.0 * eased) * s
        alpha = max(0, int(230 * (1.0 - t)))
        cx, cy = HOTSPOT_X * s, HOTSPOT_Y * s
        # Subtle warm coral outer ring + soft inner white accent.
        rd.ellipse(
            [cx - rad, cy - rad, cx + rad, cy + rad],
            outline=(255, 138, 101, alpha),
            width=max(2, int(2.6 * s)),
        )
        inner_r = max(1.0, rad - 3 * s)
        rd.ellipse(
            [cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r],
            outline=(255, 255, 255, max(0, int(alpha * 0.55))),
            width=max(1, s),
        )
        ripple = ripple_hi.resize((CURSOR_W, CURSOR_H), Image.Resampling.LANCZOS)
        frame = Image.alpha_composite(ripple, base)
    else:
        frame = base.copy()

    op = max(0.0, min(1.0, float(opacity)))
    if op < 0.999:
        r, g, b, a = frame.split()
        a = a.point(lambda px: int(px * op))
        frame = Image.merge("RGBA", (r, g, b, a))

    return _premultiply_bgra(frame)


def _configure_win32_sigs(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    kernel32: ctypes.WinDLL,
) -> None:
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
    kernel32.GetLastError.argtypes = []
    kernel32.GetLastError.restype = wintypes.DWORD

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND,
        wintypes.HDC,
        ctypes.POINTER(_POINT),
        ctypes.POINTER(_SIZE),
        wintypes.HDC,
        ctypes.POINTER(_POINT),
        wintypes.COLORREF,
        ctypes.POINTER(_BLENDFUNCTION),
        wintypes.DWORD,
    ]
    user32.UpdateLayeredWindow.restype = wintypes.BOOL

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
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
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(user32.DefWindowProcW, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = _CLASS_NAME
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom and kernel32.GetLastError() != _ERROR_CLASS_ALREADY_EXISTS:
            return 0
        _class_registered = True
    return hinst


class TargetOverlay:
    """Persistent click-through Black Agent Cursor with smooth glide, ripple, and auto-fade."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._thread: threading.Thread | None = None
        self._closing = False
        self._visible = False
        self._cur_x = 0.0
        self._cur_y = 0.0
        self._start_x = 0.0
        self._start_y = 0.0
        self._target_x = 0.0
        self._target_y = 0.0
        self._glide_start = 0.0
        self._ripple_start: float | None = None
        self._ripple_dur = 0.32
        self._last_action = 0.0
        self._fade_at: float | None = None
        self._fade_start: float | None = None

    def _ensure_worker(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._run_loop,
                name="open-skydive-agent-cursor",
                daemon=True,
            )
            self._thread.start()

    def move_to(self, x: int, y: int) -> None:
        """Smoothly glide the black agent cursor to (x, y) without a click ripple."""
        if sys.platform != "win32":
            return
        now = time.monotonic()
        with self._cond:
            if not self._visible:
                self._cur_x = float(x) + 64.0
                self._cur_y = float(y) + 64.0
                self._visible = True
            self._start_x = self._cur_x
            self._start_y = self._cur_y
            self._target_x = float(x)
            self._target_y = float(y)
            self._glide_start = now
            self._last_action = now
            self._fade_at = now + _IDLE_HIDE_S
            self._fade_start = None
            self._closing = False
            self._ensure_worker()
            self._cond.notify_all()

    def pulse(
        self,
        x: int,
        y: int,
        width: int = 56,
        height: int = 36,
        duration_ms: int = 320,
    ) -> None:
        """Glide the black agent cursor to (x, y) and trigger a click ripple ring."""
        del width, height  # kept for signature compatibility
        if sys.platform != "win32" or duration_ms <= 0:
            return
        now = time.monotonic()
        with self._cond:
            if not self._visible:
                self._cur_x = float(x) + 64.0
                self._cur_y = float(y) + 64.0
                self._visible = True
            self._start_x = self._cur_x
            self._start_y = self._cur_y
            self._target_x = float(x)
            self._target_y = float(y)
            self._glide_start = now
            self._ripple_start = now
            self._ripple_dur = max(0.15, float(duration_ms) / 1000.0)
            self._last_action = now
            self._fade_at = now + _IDLE_HIDE_S
            self._fade_start = None
            self._closing = False
            self._ensure_worker()
            self._cond.notify_all()

    def fade_out(self, delay_s: float = 0.85) -> None:
        """Fade out and hide the cursor after delay_s (0.0 for immediate hide)."""
        if sys.platform != "win32":
            return
        now = time.monotonic()
        with self._cond:
            if not self._visible:
                return
            target = now + max(0.0, float(delay_s))
            if self._fade_at is None or target < self._fade_at:
                self._fade_at = target
            if delay_s <= 0.0:
                self._fade_start = now
            self._cond.notify_all()

    def close(self) -> None:
        """Destroy the cursor window cleanly and always restore the OS cursor."""
        with self._cond:
            self._closing = True
            self._visible = False
            self._cond.notify_all()
        restore_system_cursor()

    def _run_loop(self) -> None:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32

        hwnd = 0
        mem_dc = 0
        hbmp = 0
        old_bmp = 0
        bits_ptr = ctypes.c_void_p()

        try:
            hinst = _ensure_window_class(user32, gdi32, kernel32)
            if not hinst:
                return

            hwnd = user32.CreateWindowExW(
                EX_STYLE_FLAGS,
                _CLASS_NAME,
                "",
                WS_POPUP,
                0,
                0,
                CURSOR_W,
                CURSOR_H,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                return

            screen_dc = user32.GetDC(None)
            mem_dc = gdi32.CreateCompatibleDC(screen_dc)
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = CURSOR_W
            bmi.bmiHeader.biHeight = -CURSOR_H  # top-down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            hbmp = gdi32.CreateDIBSection(
                screen_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0
            )
            user32.ReleaseDC(None, screen_dc)
            if not hbmp or not bits_ptr.value:
                return
            old_bmp = gdi32.SelectObject(mem_dc, hbmp)

            size = _SIZE(CURSOR_W, CURSOR_H)
            src_pt = _POINT(0, 0)
            blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            buf_size = CURSOR_W * CURSOR_H * 4
            shown = False
            idle_frame = render_agent_cursor_frame(ripple_progress=None, opacity=1.0)
            last_was_idle = False

            while True:
                with self._cond:
                    if self._closing:
                        break
                    if not self._visible:
                        if shown:
                            user32.ShowWindow(hwnd, SW_HIDE)
                            restore_system_cursor()
                            shown = False
                            last_was_idle = False
                        self._cond.wait(timeout=5.0)
                        continue
                    now = time.monotonic()
                    start_x, start_y = self._start_x, self._start_y
                    target_x, target_y = self._target_x, self._target_y
                    glide_start = self._glide_start
                    ripple_start = self._ripple_start
                    ripple_dur = self._ripple_dur
                    fade_at = self._fade_at
                    fade_start = self._fade_start
                    last_action = self._last_action

                # Safety cap so a hung task can never keep the user's cursor hidden.
                if fade_start is None and (now - last_action) >= _MAX_CURSOR_HIDE_S:
                    fade_start = now
                    with self._cond:
                        self._fade_start = now

                # Smooth cubic ease-out glide.
                gt = min(1.0, max(0.0, (now - glide_start) / _GLIDE_S))
                g_eased = 1.0 - (1.0 - gt) ** 3
                cx = start_x + (target_x - start_x) * g_eased
                cy = start_y + (target_y - start_y) * g_eased

                # Ripple state.
                ripple_t: float | None = None
                if ripple_start is not None:
                    rt = (now - ripple_start) / ripple_dur
                    if rt <= 1.0:
                        ripple_t = max(0.0, rt)
                    else:
                        with self._cond:
                            if self._ripple_start == ripple_start:
                                self._ripple_start = None

                # Opacity fade-out after idle or explicit fade_out().
                opacity = 1.0
                if fade_start is None and fade_at is not None and now >= fade_at:
                    with self._cond:
                        self._fade_start = now
                        fade_start = now
                if fade_start is not None:
                    ft = (now - fade_start) / _FADE_OUT_S
                    if ft >= 1.0:
                        with self._cond:
                            self._visible = False
                            self._fade_start = None
                            self._fade_at = None
                        user32.ShowWindow(hwnd, SW_HIDE)
                        restore_system_cursor()
                        shown = False
                        last_was_idle = False
                        continue
                    opacity = max(0.0, 1.0 - ft)

                with self._cond:
                    self._cur_x = cx
                    self._cur_y = cy

                # Render frame only when animated or entering idle state.
                need_blit = (ripple_t is not None) or (opacity < 0.999) or (not last_was_idle)
                if need_blit:
                    frame_bytes = (
                        idle_frame
                        if (ripple_t is None and opacity >= 0.999)
                        else render_agent_cursor_frame(ripple_progress=ripple_t, opacity=opacity)
                    )
                    ctypes.memmove(bits_ptr.value, frame_bytes, buf_size)
                    last_was_idle = ripple_t is None and opacity >= 0.999

                dst_pt = _POINT(int(round(cx)) - HOTSPOT_X, int(round(cy)) - HOTSPOT_Y)
                screen_dc = user32.GetDC(None)
                user32.UpdateLayeredWindow(
                    hwnd,
                    screen_dc,
                    ctypes.byref(dst_pt),
                    ctypes.byref(size),
                    mem_dc,
                    ctypes.byref(src_pt),
                    0,
                    ctypes.byref(blend),
                    ULW_ALPHA,
                )
                user32.ReleaseDC(None, screen_dc)

                if not shown:
                    hide_system_cursor()
                    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                    shown = True

                # Sleep cleanly when resting; tick at ~60fps when gliding/rippling/fading.
                if gt < 1.0 or ripple_t is not None or fade_start is not None:
                    time.sleep(0.016)
                elif fade_at is not None:
                    wait_s = max(0.01, min(0.25, fade_at - time.monotonic()))
                    with self._cond:
                        self._cond.wait(timeout=wait_s)
                else:
                    with self._cond:
                        self._cond.wait(timeout=0.25)
        except Exception:
            pass
        finally:
            restore_system_cursor()
            if old_bmp and mem_dc:
                gdi32.SelectObject(mem_dc, old_bmp)
            if hbmp:
                gdi32.DeleteObject(hbmp)
            if mem_dc:
                gdi32.DeleteDC(mem_dc)
            if hwnd:
                try:
                    user32.DestroyWindow(hwnd)
                except Exception:
                    pass
