"""Tests for the loopback-only Companion Island voice sidecar."""

from __future__ import annotations

import json
import threading
from unittest.mock import MagicMock
from urllib.request import Request, urlopen

from open_skydive.voice_server import VoiceRuntime, create_server


def test_voice_server_health_cors_and_tts_endpoints() -> None:
    stt = MagicMock()
    stt.available.return_value = True
    stt.current_level.return_value = 0.25
    stt.start_recording.return_value = None
    stt.stop_and_transcribe.return_value = "hello gemma"

    tts = MagicMock()
    tts.speaking = False

    runtime = VoiceRuntime(stt=stt, tts=tts)
    server = create_server(runtime, host="127.0.0.1", port=0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urlopen(f"{base}/health") as resp:
            assert resp.status == 200
            assert resp.headers.get("Access-Control-Allow-Origin") == "*"
            data = json.loads(resp.read().decode("utf-8"))
            assert data["ok"] is True
            assert data["stt"] is True

        with urlopen(f"{base}/mic/status") as resp:
            st = json.loads(resp.read().decode("utf-8"))
            assert st["recording"] is False
            assert st["done"] is False

        req = Request(
            f"{base}/tts/speak",
            data=json.dumps({"text": "Ready"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req) as resp:
            assert resp.status == 200
        tts.speak.assert_called_once_with("Ready")

        req_stop = Request(f"{base}/tts/stop", method="POST")
        with urlopen(req_stop) as resp:
            assert resp.status == 200
        tts.stop.assert_called()
    finally:
        server.shutdown()
        server.server_close()
