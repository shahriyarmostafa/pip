"""Optional lazy-loaded CPU push-to-talk STT via sounddevice + faster-whisper."""

from __future__ import annotations

import importlib
import importlib.util
import threading
from typing import Any

_INSTALL_HINT = "Optional voice dependencies not installed. Run: pip install -e .[voice]"


def resample_audio(audio: Any, src_rate: int, dst_rate: int = 16000) -> Any:
    """Resample 1D float32 audio from src_rate to dst_rate using linear interpolation."""
    numpy = importlib.import_module("numpy")
    flat = numpy.asarray(audio, dtype=numpy.float32).reshape(-1)
    if flat.size == 0 or src_rate <= 0 or src_rate == dst_rate:
        return flat
    target_len = max(1, int(round(flat.size * dst_rate / src_rate)))
    x_old = numpy.arange(flat.size, dtype=numpy.float64)
    x_new = numpy.linspace(0.0, flat.size - 1, target_len, dtype=numpy.float64)
    return numpy.interp(x_new, x_old, flat).astype(numpy.float32)


class OptionalVoiceSTT:
    """Lazy push-to-talk recorder that never imports or downloads STT models until used."""

    def __init__(self, model_size: str = "tiny.en", sample_rate: int = 16000) -> None:
        self._model_size = model_size
        self._sample_rate = sample_rate
        self._record_rate: int = sample_rate
        self._level: float = 0.0
        self._lock = threading.Lock()
        self._chunks: list[Any] = []
        self._stream: Any = None
        self._model: Any = None

    def current_level(self) -> float:
        """Return latest normalized microphone RMS level in [0.0, 1.0]."""
        with self._lock:
            return float(self._level)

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
        """Begin capturing mono float32 microphone audio at native device rate into memory."""
        self._require_available()
        sounddevice = importlib.import_module("sounddevice")
        numpy = importlib.import_module("numpy")

        rec_rate = self._sample_rate
        try:
            dev = sounddevice.query_devices(kind="input")
            native_rate = int(round(float(dev["default_samplerate"])))
            if native_rate > 0:
                rec_rate = native_rate
        except Exception:
            rec_rate = self._sample_rate

        def _callback(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
            rms = float(numpy.sqrt(numpy.mean(indata * indata)))
            level = min(1.0, rms * 14.0)
            with self._lock:
                self._chunks.append(indata.copy())
                self._level = level

        with self._lock:
            self._chunks = []
            self._level = 0.0
            try:
                stream = sounddevice.InputStream(
                    samplerate=rec_rate,
                    channels=1,
                    dtype="float32",
                    callback=_callback,
                )
            except Exception:
                if rec_rate == self._sample_rate:
                    raise
                rec_rate = self._sample_rate
                stream = sounddevice.InputStream(
                    samplerate=rec_rate,
                    channels=1,
                    dtype="float32",
                    callback=_callback,
                )
            self._record_rate = rec_rate
            stream.start()
            self._stream = stream

    def stop_and_transcribe(self) -> str:
        """Stop recording, resample to 16kHz, lazily load WhisperModel, and return draft text."""
        self._require_available()
        with self._lock:
            stream = self._stream
            self._stream = None
            chunks = self._chunks
            self._chunks = []
            rec_rate = self._record_rate
            self._level = 0.0

        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

        if not chunks:
            return ""

        numpy = importlib.import_module("numpy")
        audio = numpy.concatenate(chunks, axis=0).reshape(-1)
        audio = resample_audio(audio, rec_rate, self._sample_rate)
        if audio.size < int(self._sample_rate * 0.1) or float(numpy.max(numpy.abs(audio))) < 1e-4:
            return ""

        if self._model is None:
            faster_whisper = importlib.import_module("faster_whisper")
            self._model = faster_whisper.WhisperModel(
                self._model_size,
                device="cpu",
                compute_type="int8",
            )

        transcribe_kwargs: dict[str, Any] = {"vad_filter": False}
        if self._model_size.endswith(".en"):
            transcribe_kwargs["language"] = "en"
        segments, _info = self._model.transcribe(audio, **transcribe_kwargs)
        return " ".join(seg.text.strip() for seg in segments if getattr(seg, "text", "").strip()).strip()
