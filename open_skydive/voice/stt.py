"""Optional lazy-loaded CPU push-to-talk STT via sounddevice + faster-whisper."""

from __future__ import annotations

import importlib
import importlib.util
import threading
from typing import Any

_INSTALL_HINT = "Optional voice dependencies not installed. Run: pip install -e .[voice]"


class OptionalVoiceSTT:
    """Lazy push-to-talk recorder that never imports or downloads STT models until used."""

    def __init__(self, model_size: str = "tiny.en", sample_rate: int = 16000) -> None:
        self._model_size = model_size
        self._sample_rate = sample_rate
        self._lock = threading.Lock()
        self._chunks: list[Any] = []
        self._stream: Any = None
        self._model: Any = None

    def _can_import(self) -> bool:
        return (
            importlib.util.find_spec("sounddevice") is not None
            and importlib.util.find_spec("faster_whisper") is not None
        )

    def available(self) -> bool:
        """Return True when optional sounddevice and faster-whisper packages are installed."""
        return self._can_import()

    def _require_available(self) -> None:
        if not self.available():
            raise RuntimeError(_INSTALL_HINT)

    def start_recording(self) -> None:
        """Begin capturing mono float32 microphone audio into memory."""
        self._require_available()
        sounddevice = importlib.import_module("sounddevice")

        def _callback(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
            with self._lock:
                self._chunks.append(indata.copy())

        with self._lock:
            self._chunks = []
            stream = sounddevice.InputStream(
                samplerate=self._sample_rate,
                channels=1,
                dtype="float32",
                callback=_callback,
            )
            stream.start()
            self._stream = stream

    def stop_and_transcribe(self) -> str:
        """Stop recording, lazily load WhisperModel(tiny.en, int8, cpu), and return draft text."""
        self._require_available()
        with self._lock:
            stream = self._stream
            self._stream = None
            chunks = self._chunks
            self._chunks = []

        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

        if not chunks:
            return ""

        numpy = importlib.import_module("numpy")
        audio = numpy.concatenate(chunks, axis=0).reshape(-1)
        if audio.size == 0:
            return ""

        if self._model is None:
            faster_whisper = importlib.import_module("faster_whisper")
            self._model = faster_whisper.WhisperModel(
                self._model_size,
                device="cpu",
                compute_type="int8",
            )

        segments, _info = self._model.transcribe(audio, vad_filter=True)
        return " ".join(seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()).strip()
