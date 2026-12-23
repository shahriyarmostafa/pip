"""100% offline Windows SAPI5 TTS worker backed by pyttsx3."""

from __future__ import annotations

import queue
import threading
from typing import Any

try:
    import pyttsx3
except ImportError:  # pragma: no cover - optional in non-Windows CI
    pyttsx3 = None  # type: ignore[assignment]


class OfflineTTS:
    """Non-blocking daemon-thread queue wrapper around local Windows SAPI5 TTS."""

    def __init__(self, enabled: bool = True) -> None:
        self._enabled = bool(enabled)
        self._lock = threading.Lock()
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._engine: Any = None
        self._closed = False

    @property
    def enabled(self) -> bool:
        """Return whether speech synthesis is currently unmuted."""
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        """Enable or mute speech output; muting clears pending utterances."""
        with self._lock:
            self._enabled = bool(enabled)
            should_stop = not self._enabled
        if should_stop:
            self._clear_queue()
            self._stop_engine()

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._closed or (self._worker is not None and self._worker.is_alive()):
                return
            self._worker = threading.Thread(
                target=self._run_loop,
                name="open-skydive-tts",
                daemon=True,
            )
            self._worker.start()

    def _init_engine(self) -> Any:
        if pyttsx3 is None:
            return None
        try:
            engine = pyttsx3.init("sapi5")
        except Exception:
            try:
                engine = pyttsx3.init()
            except Exception:
                return None
        with self._lock:
            self._engine = engine
        return engine

    def _clear_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def _stop_engine(self) -> None:
        with self._lock:
            engine = self._engine
        if engine is not None:
            try:
                engine.stop()
            except Exception:
                pass

    def _run_loop(self) -> None:
        engine = self._init_engine()
        while True:
            item = self._queue.get()
            if item is None:
                break
            if not self.enabled or not item:
                continue
            if engine is None:
                engine = self._init_engine()
                if engine is None:
                    continue
            try:
                engine.say(item)
                engine.runAndWait()
            except Exception:
                continue

    def speak(self, text: str) -> None:
        """Enqueue text for offline SAPI5 playback without blocking the caller."""
        cleaned = (text or "").strip()
        if not cleaned or not self.enabled or self._closed:
            return
        self._ensure_worker()
        self._queue.put(cleaned)

    def stop(self) -> None:
        """Clear queued speech and interrupt active playback."""
        self._clear_queue()
        self._stop_engine()

    def close(self) -> None:
        """Stop playback and signal the background worker thread to exit."""
        with self._lock:
            self._closed = True
            self._enabled = False
        self._clear_queue()
        self._stop_engine()
        self._queue.put(None)
