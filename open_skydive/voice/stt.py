"""Optional lazy-loaded CPU push-to-talk STT via sounddevice + faster-whisper."""

from __future__ import annotations

import importlib
import importlib.util
import threading
from typing import Any

_INSTALL_HINT = "Optional voice dependencies not installed. Run: pip install -e .[voice]"
_UNSET = object()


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

    def __init__(
        self,
        model_size: str = "tiny.en",
        sample_rate: int = 16000,
        device_index: int | None = None,
        gain: float = 1.0,
    ) -> None:
        self._model_size = model_size
        self._sample_rate = sample_rate
        self._device_index = device_index
        self._gain = max(0.2, min(4.0, float(gain)))
        self._record_rate: int = sample_rate
        self._level: float = 0.0
        self._monitor_level: float = 0.0
        self._lock = threading.Lock()
        self._chunks: list[Any] = []
        self._stream: Any = None
        self._monitor_stream: Any = None
        self._model: Any = None

    def current_level(self) -> float:
        """Return latest normalized microphone RMS level in [0.0, 1.0]."""
        with self._lock:
            return float(self._level)

    def monitor_level(self) -> float:
        """Return latest normalized monitor RMS level in [0.0, 1.0]."""
        with self._lock:
            return float(self._monitor_level)

    def list_input_devices(self) -> list[dict[str, Any]]:
        """Enumerate available audio input devices with System Default first."""
        devices: list[dict[str, Any]] = [
            {"index": None, "name": "System Default", "samplerate": 16000, "channels": 1}
        ]
        if importlib.util.find_spec("sounddevice") is None:
            return devices
        try:
            sounddevice = importlib.import_module("sounddevice")
            hostapis = list(sounddevice.query_hostapis())
            for idx, dev in enumerate(sounddevice.query_devices()):
                max_in = int(dev.get("max_input_channels") or 0)
                if max_in <= 0:
                    continue
                hostapi_idx = int(dev.get("hostapi") or 0)
                hostapi_name = (
                    str(hostapis[hostapi_idx].get("name", ""))
                    if 0 <= hostapi_idx < len(hostapis)
                    else ""
                )
                raw_name = str(dev.get("name", f"Input {idx}")).strip()
                label = f"{raw_name} ({hostapi_name})" if hostapi_name else raw_name
                rate = int(round(float(dev.get("default_samplerate") or 16000)))
                devices.append(
                    {
                        "index": int(idx),
                        "name": label,
                        "samplerate": max(8000, rate),
                        "channels": max_in,
                    }
                )
        except Exception:
            pass
        return devices

    def configure(
        self,
        *,
        device_index: int | None | object = _UNSET,
        gain: float | None = None,
        model_size: str | None = None,
    ) -> None:
        """Update mic device, gain multiplier, or Whisper model size dynamically."""
        with self._lock:
            if device_index is not _UNSET:
                self._device_index = int(device_index) if device_index is not None else None
            if gain is not None:
                self._gain = max(0.2, min(4.0, float(gain)))
            if model_size is not None and model_size and model_size != self._model_size:
                self._model_size = str(model_size)
                self._model = None

    def _query_device_rate(self, sounddevice: Any, device_index: int | None) -> int:
        try:
            if device_index is not None:
                dev = sounddevice.query_devices(device_index)
            else:
                dev = sounddevice.query_devices(kind="input")
            native_rate = int(round(float(dev["default_samplerate"])))
            if native_rate > 0:
                return native_rate
        except Exception:
            pass
        return self._sample_rate

    def _open_input_stream(
        self,
        sounddevice: Any,
        device_index: int | None,
        callback: Any,
    ) -> tuple[Any, int]:
        rec_rate = self._query_device_rate(sounddevice, device_index)
        try:
            stream = sounddevice.InputStream(
                device=device_index,
                samplerate=rec_rate,
                channels=1,
                dtype="float32",
                callback=callback,
            )
            return stream, rec_rate
        except Exception:
            if rec_rate == self._sample_rate:
                raise
            stream = sounddevice.InputStream(
                device=device_index,
                samplerate=self._sample_rate,
                channels=1,
                dtype="float32",
                callback=callback,
            )
            return stream, self._sample_rate

    def start_monitor(self) -> None:
        """Open a lightweight input stream solely to compute live gain-adjusted RMS."""
        self._require_available()
        self.stop_monitor()
        sounddevice = importlib.import_module("sounddevice")
        numpy = importlib.import_module("numpy")

        with self._lock:
            device_index = self._device_index

        def _mon_cb(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
            with self._lock:
                gain = self._gain
            scaled = numpy.clip(indata * gain, -1.0, 1.0)
            rms = float(numpy.sqrt(numpy.mean(scaled * scaled)))
            level = min(1.0, rms * 14.0)
            with self._lock:
                self._monitor_level = level

        stream, _rate = self._open_input_stream(sounddevice, device_index, _mon_cb)
        with self._lock:
            self._monitor_level = 0.0
            stream.start()
            self._monitor_stream = stream

    def stop_monitor(self) -> None:
        """Stop and close the live mic monitor stream if running."""
        with self._lock:
            stream = self._monitor_stream
            self._monitor_stream = None
            self._monitor_level = 0.0
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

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
        self.stop_monitor()
        sounddevice = importlib.import_module("sounddevice")
        numpy = importlib.import_module("numpy")

        with self._lock:
            device_index = self._device_index

        def _callback(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
            with self._lock:
                gain = self._gain
            scaled = numpy.clip(indata * gain, -1.0, 1.0)
            rms = float(numpy.sqrt(numpy.mean(scaled * scaled)))
            level = min(1.0, rms * 14.0)
            with self._lock:
                self._chunks.append(indata.copy())
                self._level = level

        with self._lock:
            self._chunks = []
            self._level = 0.0
            stream, rec_rate = self._open_input_stream(sounddevice, device_index, _callback)
            self._record_rate = rec_rate
            stream.start()
            self._stream = stream

    def stop_and_transcribe(self) -> str:
        """Stop recording, apply gain, resample to 16kHz, transcribe, and return draft text."""
        self._require_available()
        with self._lock:
            stream = self._stream
            self._stream = None
            chunks = self._chunks
            self._chunks = []
            rec_rate = self._record_rate
            gain = self._gain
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
        audio = numpy.clip(audio * gain, -1.0, 1.0).astype(numpy.float32)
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
