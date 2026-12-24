"""Loopback-only local voice sidecar (faster-whisper STT + offline SAPI5 TTS) for Companion Island."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from typing import Any

from open_skydive.config import load_config
from open_skydive.voice.stt import OptionalVoiceSTT

try:
    import pyttsx3
except ImportError:  # pragma: no cover
    pyttsx3 = None  # type: ignore[assignment]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 17420


class _SpeechRunner:
    """Offline SAPI5 worker exposing accurate speaking state for the voice sidecar."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._speaking = False
        self._engine: Any = None
        self._generation = 0

    @property
    def speaking(self) -> bool:
        with self._lock:
            return self._speaking

    def speak(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned or pyttsx3 is None:
            return
        self.stop()
        with self._lock:
            gen = self._generation
            self._speaking = True

        def _worker() -> None:
            engine = None
            try:
                try:
                    engine = pyttsx3.init("sapi5")
                except Exception:
                    engine = pyttsx3.init()
                with self._lock:
                    if gen != self._generation:
                        return
                    self._engine = engine
                engine.say(cleaned)
                engine.runAndWait()
            except Exception:
                pass
            finally:
                with self._lock:
                    if gen == self._generation:
                        self._speaking = False
                        self._engine = None

        threading.Thread(target=_worker, name="voice-sidecar-tts", daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            self._speaking = False
            engine = self._engine
            self._engine = None
        if engine is not None:
            try:
                engine.stop()
            except Exception:
                pass


class VoiceRuntime:
    """Coordinates one active microphone recording with silence auto-stop + Whisper + TTS."""

    def __init__(
        self,
        stt: OptionalVoiceSTT,
        tts: _SpeechRunner | None = None,
        silence_seconds: float = 1.6,
        speech_threshold: float = 0.018,
        max_seconds: float = 15.0,
    ) -> None:
        self.stt = stt
        self.tts = tts if tts is not None else _SpeechRunner()
        self._silence_seconds = silence_seconds
        self._speech_threshold = speech_threshold
        self._max_seconds = max_seconds

        self._lock = threading.Lock()
        self._recording = False
        self._transcribing = False
        self._done = False
        self._text = ""
        self._error = ""
        self._session = 0

    def status(self) -> dict[str, Any]:
        with self._lock:
            rec = self._recording
            trans = self._transcribing
            done = self._done
            text = self._text
            err = self._error
        level = self.stt.current_level() if rec else 0.0
        return {
            "recording": rec,
            "transcribing": trans,
            "done": done,
            "level": round(float(level), 4),
            "text": text,
            "error": err,
        }

    def start(self) -> dict[str, Any]:
        if not self.stt.available():
            return {"ok": False, "error": "Voice dependencies not installed."}
        self.cancel()
        self.tts.stop()
        try:
            self.stt.start_recording()
        except Exception as exc:
            msg = str(exc) or "Could not open microphone."
            with self._lock:
                self._recording = False
                self._transcribing = False
                self._done = True
                self._text = ""
                self._error = msg
            return {"ok": False, "error": msg}

        with self._lock:
            self._session += 1
            session = self._session
            self._recording = True
            self._transcribing = False
            self._done = False
            self._text = ""
            self._error = ""

        threading.Thread(
            target=self._watch_silence,
            args=(session,),
            name="voice-sidecar-vad",
            daemon=True,
        ).start()
        return {"ok": True}

    def _watch_silence(self, session: int) -> None:
        started = time.monotonic()
        heard_speech = False
        speech_started = 0.0
        last_loud = started
        while True:
            time.sleep(0.05)
            with self._lock:
                if session != self._session or not self._recording:
                    return
            now = time.monotonic()
            lvl = self.stt.current_level()
            # current_level() is normalized rms * 14.0
            if lvl >= self._speech_threshold * 14.0:
                if not heard_speech:
                    heard_speech = True
                    speech_started = now
                last_loud = now
            done_silence = (
                heard_speech
                and (now - speech_started) >= 0.30
                and (now - last_loud) >= self._silence_seconds
            )
            done_timeout = (now - started) >= self._max_seconds
            if done_silence or done_timeout:
                self._finalize(session)
                return

    def _finalize(self, session: int) -> str:
        with self._lock:
            if session != self._session or not self._recording:
                return self._text
            self._recording = False
            self._transcribing = True

        text = ""
        err = ""
        try:
            text = self.stt.stop_and_transcribe()
        except Exception as exc:
            err = str(exc) or "Transcription failed."

        with self._lock:
            if session == self._session:
                self._transcribing = False
                self._done = True
                self._text = text
                self._error = err
        return text

    def stop_sync(self) -> dict[str, Any]:
        with self._lock:
            session = self._session
            recording = self._recording
            transcribing = self._transcribing
        if recording:
            self._finalize(session)
        elif transcribing:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                with self._lock:
                    if not self._transcribing or session != self._session:
                        break
                time.sleep(0.05)
        st = self.status()
        return {"ok": not bool(st["error"]), "text": st["text"], "error": st["error"]}

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            self._session += 1
            was_rec = self._recording
            self._recording = False
            self._transcribing = False
            self._done = False
            self._text = ""
            self._error = ""
        if was_rec:
            stream = getattr(self.stt, "_stream", None)
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
                self.stt._stream = None
            lock = getattr(self.stt, "_lock", None)
            if lock is not None:
                with lock:
                    self.stt._chunks = []
                    self.stt._level = 0.0
        return {"ok": True}


def make_handler(runtime: VoiceRuntime) -> type[BaseHTTPRequestHandler]:
    class VoiceHandler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._send_json(200, {"ok": True})

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/health"):
                self._send_json(
                    200,
                    {"ok": True, "stt": runtime.stt.available(), "tts": pyttsx3 is not None},
                )
            elif self.path.startswith("/mic/status"):
                self._send_json(200, runtime.status())
            elif self.path.startswith("/tts/status"):
                self._send_json(200, {"speaking": runtime.tts.speaking})
            else:
                self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path.startswith("/mic/start"):
                res = runtime.start()
                self._send_json(200 if res.get("ok") else 500, res)
            elif self.path.startswith("/mic/stop"):
                res = runtime.stop_sync()
                self._send_json(200, res)
            elif self.path.startswith("/mic/cancel"):
                self._send_json(200, runtime.cancel())
            elif self.path.startswith("/tts/speak"):
                body = self._read_json()
                runtime.tts.speak(str(body.get("text") or ""))
                self._send_json(200, {"ok": True})
            elif self.path.startswith("/tts/stop"):
                runtime.tts.stop()
                self._send_json(200, {"ok": True})
            else:
                self._send_json(404, {"ok": False, "error": "Not found"})

        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

    return VoiceHandler


def create_server(
    runtime: VoiceRuntime,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(runtime))


def main(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
    cfg = load_config()
    stt = OptionalVoiceSTT(
        model_size=cfg.stt_model_size,
        device_index=cfg.mic_device_index,
        gain=cfg.mic_gain,
    )
    runtime = VoiceRuntime(stt=stt)
    server = create_server(runtime, host=host, port=port)
    print(f"Voice sidecar listening on http://{host}:{port} (stt={stt.available()})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runtime.cancel()
        runtime.tts.stop()
        server.server_close()


if __name__ == "__main__":
    main()
