"""Event-driven local screen cache keeping UIA + WinRT OCR pre-warmed with low idle CPU."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import sys
import threading
import time
from typing import Any

from open_skydive.driver import win32_capture, win32_input, win32_ocr, win32_uia
from open_skydive.models import Rect, UIElement, WindowInfo

OCR_ENRICH_PROCESSES = frozenset(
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


@dataclass(frozen=True, slots=True)
class LiveSnapshot:
    """Cached UIA + OCR (+ optional rolling RAM JPEG) snapshot of the active non-overlay desktop window."""

    window: WindowInfo
    elements: list[UIElement]
    ocr_words: list[win32_ocr.OcrWord]
    region_hash: str
    captured_at: float
    image_jpeg: bytes | None = None
    image_size: tuple[int, int] | None = None
    recent_events: tuple[str, ...] = ()


def _window_key(win: WindowInfo) -> tuple[int, str, tuple[int, int, int, int]]:
    return (
        int(win.hwnd),
        str(win.title or ""),
        (int(win.rect.left), int(win.rect.top), int(win.rect.right), int(win.rect.bottom)),
    )


def _valid_rect(rect: Rect) -> bool:
    return rect.right > rect.left and rect.bottom > rect.top


class LiveScreenCache:
    """Background observer that refreshes UIA+OCR (+ delta-gated JPEG frame) on window/title changes or speech start."""

    def __init__(
        self,
        shield: Any = None,
        idle_poll_interval: float = 0.65,
        max_uia_nodes: int = 40,
        max_total_elements: int = 28,
        uia_budget_s: float = 0.14,
        capture_frames: bool = True,
        frame_max_width: int = 1024,
        frame_jpeg_quality: int = 60,
    ) -> None:
        self._shield = shield
        self._idle_poll_interval = max(0.25, float(idle_poll_interval))
        self.max_uia_nodes = max(1, int(max_uia_nodes))
        self.max_total_elements = max(1, int(max_total_elements))
        self._uia_budget_s = max(0.02, float(uia_budget_s))
        self._capture_frames = bool(capture_frames)
        self._frame_max_width = max(320, int(frame_max_width))
        self._frame_jpeg_quality = max(25, min(95, int(frame_jpeg_quality)))

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._dirty = True
        self._last_key: tuple[int, str, tuple[int, int, int, int]] | None = None
        self._snapshot: LiveSnapshot | None = None
        self._recent_events: deque[str] = deque(maxlen=4)
        self._last_frame_key: tuple[int, str, tuple[int, int, int, int]] | None = None
        self._last_frame_hash: str = ""
        self._last_frame_jpeg: bytes | None = None
        self._last_frame_size: tuple[int, int] | None = None
        self._capture_count: int = 0
        self._frame_count: int = 0
        self._thread: threading.Thread | None = None

    def _is_blocked(self, win: WindowInfo) -> bool:
        if self._shield is None:
            return False
        try:
            return self._shield.is_window_blocked(win) is not None
        except Exception:
            return True

    def _clear_locked(self) -> None:
        self._snapshot = None
        self._last_frame_key = None
        self._last_frame_hash = ""
        self._last_frame_jpeg = None
        self._last_frame_size = None
        self._recent_events.clear()

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            snap = self._snapshot
            return {
                "running": self._thread is not None and self._thread.is_alive(),
                "capture_frames": self._capture_frames,
                "captures": self._capture_count,
                "frames_encoded": self._frame_count,
                "has_snapshot": snap is not None,
                "has_frame": bool(snap is not None and snap.image_jpeg),
                "frame_bytes": len(snap.image_jpeg) if (snap is not None and snap.image_jpeg) else 0,
                "recent_events": list(self._recent_events),
            }

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._wake.clear()
            t = threading.Thread(target=self._loop, name="live-screen-cache", daemon=True)
            self._thread = t
            t.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        with self._lock:
            self._thread = None
            self._clear_locked()

    def invalidate(self) -> None:
        """Drop stale snapshot after UI mutations and wake background pre-scan."""
        with self._lock:
            self._snapshot = None
            self._last_frame_hash = ""
            self._last_frame_jpeg = None
            self._last_frame_size = None
            self._dirty = True
        self._wake.set()

    def trigger_refresh(self) -> None:
        """Schedule an immediate background refresh (e.g., when user starts speaking)."""
        with self._lock:
            self._dirty = True
        self._wake.set()

    def get_fresh(
        self,
        hwnd: int,
        title: str,
        rect: Rect | None = None,
        max_age: float = 2.5,
    ) -> LiveSnapshot | None:
        with self._lock:
            snap = self._snapshot
        if snap is None:
            return None
        if (time.monotonic() - snap.captured_at) > max_age:
            return None
        if snap.window.hwnd != hwnd or snap.window.title != title:
            return None
        if rect is not None and snap.window.rect != rect:
            return None
        if self._is_blocked(snap.window):
            with self._lock:
                self._clear_locked()
            return None
        return snap

    def capture_once(self) -> LiveSnapshot | None:
        if sys.platform == "win32":
            win32_input.ensure_dpi_awareness()
        win = win32_uia.get_top_desktop_window_info()
        key = _window_key(win)
        if not win.hwnd or win32_uia.is_overlay_window(win) or not _valid_rect(win.rect):
            with self._lock:
                self._clear_locked()
                self._last_key = key
            return None
        if self._is_blocked(win):
            with self._lock:
                self._clear_locked()
                self._last_key = key
            return None

        try:
            raw_elements = win32_uia.extract_interactive_elements(
                win.hwnd,
                max_nodes=self.max_uia_nodes,
                max_seconds=self._uia_budget_s,
            )
        except Exception:
            raw_elements = []

        proc_low = (win.process_name or "").strip().lower()
        uia_cap = max(0, self.max_total_elements - 12) if proc_low in OCR_ENRICH_PROCESSES else self.max_total_elements
        elements: list[UIElement] = list(raw_elements[:uia_cap])
        ocr_words: list[win32_ocr.OcrWord] = []
        need_ocr = (
            sys.platform == "win32"
            and (len(elements) <= 10 or proc_low in OCR_ENRICH_PROCESSES)
        )
        if need_ocr:
            try:
                ocr_words = win32_ocr.ocr_window(win.rect)
                budget = max(12 if proc_low in OCR_ENRICH_PROCESSES else 0, self.max_total_elements - len(elements))
                ocr_cap = min(budget, 14)
                if ocr_cap > 0 and ocr_words:
                    seen_names = {el.name.strip().lower() for el in elements if el.name.strip()}
                    for el in win32_ocr.group_words_into_elements(
                        ocr_words,
                        start_id=len(elements) + 1,
                        max_items=ocr_cap + 8,
                    ):
                        if len(elements) >= max(self.max_total_elements, uia_cap + ocr_cap):
                            break
                        el_key = el.name.strip().lower()
                        if el_key and el_key not in seen_names:
                            seen_names.add(el_key)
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
                ocr_words = []

        region_hash = ""
        image_jpeg: bytes | None = None
        image_size: tuple[int, int] | None = None
        encoded_new = False
        if self._capture_frames and sys.platform == "win32" and _valid_rect(win.rect):
            try:
                img = win32_capture.capture_region_image(win.rect)
                region_hash = win32_capture.compute_image_hash(img)
                with self._lock:
                    same_frame = (
                        key == self._last_frame_key
                        and bool(region_hash)
                        and region_hash == self._last_frame_hash
                        and self._last_frame_jpeg is not None
                    )
                    cached_jpeg = self._last_frame_jpeg if same_frame else None
                    cached_size = self._last_frame_size if same_frame else None
                if same_frame and cached_jpeg is not None:
                    image_jpeg = cached_jpeg
                    image_size = cached_size
                else:
                    image_jpeg, image_size = win32_capture.downscale_and_encode_som(
                        img,
                        elements,
                        win.rect,
                        max_width=self._frame_max_width,
                        quality=self._frame_jpeg_quality,
                    )
                    encoded_new = True
            except Exception:
                image_jpeg = None
                image_size = None
                region_hash = ""

        # Re-check PrivacyShield before committing frame/events to RAM.
        if self._is_blocked(win):
            with self._lock:
                self._clear_locked()
                self._last_key = key
            return None

        with self._lock:
            if key != self._last_key:
                label = f"{win.process_name or 'app'}: {(win.title or '').strip()[:60]}"
                if not self._recent_events or self._recent_events[-1] != label:
                    self._recent_events.append(label)
            if image_jpeg is not None:
                self._last_frame_key = key
                self._last_frame_hash = region_hash
                self._last_frame_jpeg = image_jpeg
                self._last_frame_size = image_size
                if encoded_new:
                    self._frame_count += 1
            self._capture_count += 1
            events_tuple = tuple(self._recent_events)
            snap = LiveSnapshot(
                window=win,
                elements=elements,
                ocr_words=ocr_words,
                region_hash=region_hash,
                captured_at=time.monotonic(),
                image_jpeg=image_jpeg,
                image_size=image_size,
                recent_events=events_tuple,
            )
            self._snapshot = snap
            self._last_key = key
        return snap

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                win = win32_uia.get_top_desktop_window_info()
                key = _window_key(win)
                with self._lock:
                    dirty = self._dirty
                    last_key = self._last_key
                if not win.hwnd or win32_uia.is_overlay_window(win) or not _valid_rect(win.rect):
                    with self._lock:
                        self._clear_locked()
                        self._last_key = key
                        self._dirty = False
                elif self._is_blocked(win):
                    with self._lock:
                        self._clear_locked()
                        self._last_key = key
                        self._dirty = False
                elif dirty or key != last_key:
                    with self._lock:
                        self._dirty = False
                    self.capture_once()
            except Exception:
                pass
            self._wake.wait(timeout=self._idle_poll_interval)
            self._wake.clear()
