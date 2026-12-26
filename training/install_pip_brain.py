"""Register the Colab-trained pip-brain GGUF in local Ollama on D:\\ollama\\models and smoke-test it."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import httpx

ROOT = Path(__file__).resolve().parent
EXPORT_DIR = ROOT / "export"
GGUF_PATH = EXPORT_DIR / "pip-brain-q4_k_m.gguf"
MODELFILE_PATH = EXPORT_DIR / "Modelfile"
OLLAMA_BIN = Path(r"D:\ollama\ollama.exe")
MODEL_NAME = "pip-brain"


def main() -> None:
    if not GGUF_PATH.is_file():
        print(f"ERROR: Missing {GGUF_PATH}. Download pip-brain-q4_k_m.gguf from Google Drive first.")
        sys.exit(1)
    if not MODELFILE_PATH.is_file():
        MODELFILE_PATH.write_text(
            f"FROM {GGUF_PATH.as_posix()}\n"
            "PARAMETER temperature 0.1\n"
            "PARAMETER num_ctx 1536\n"
            "PARAMETER repeat_penalty 1.1\n"
            "PARAMETER stop <|im_end|>\n",
            encoding="utf-8",
        )
    else:
        raw = MODELFILE_PATH.read_text(encoding="utf-8")
        if "./pip-brain-q4_k_m.gguf" in raw:
            MODELFILE_PATH.write_text(
                raw.replace("./pip-brain-q4_k_m.gguf", GGUF_PATH.as_posix()),
                encoding="utf-8",
            )

    if not OLLAMA_BIN.is_file():
        print(f"ERROR: Ollama binary not found at {OLLAMA_BIN}")
        sys.exit(1)

    env = os.environ.copy()
    env["OLLAMA_MODELS"] = r"D:\ollama\models"
    env["OLLAMA_HOST"] = "127.0.0.1:11434"
    print(f"Creating Ollama model '{MODEL_NAME}' on D:\\ollama\\models from {GGUF_PATH.name}...")
    proc = subprocess.run(
        [str(OLLAMA_BIN), "create", MODEL_NAME, "-f", str(MODELFILE_PATH)],
        env=env,
        cwd=str(EXPORT_DIR),
        check=False,
    )
    if proc.returncode != 0:
        sys.exit(proc.returncode)

    print("Running smoke test against http://127.0.0.1:11434/api/chat ...")
    resp = httpx.post(
        "http://127.0.0.1:11434/api/chat",
        json={
            "model": MODEL_NAME,
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "Goal: scroll down on the feed\n"
                        "Win: Instagram - Microsoft Edge (msedge.exe) 1920x1080\n"
                        "Elements (2):\n[1] button 'Close tab' @(312,20)\n[2] button 'Close' @(1895,20)"
                    ),
                }
            ],
            "stream": False,
            "options": {"num_ctx": 1536, "num_predict": 96, "num_thread": 4, "temperature": 0.1},
        },
        timeout=30.0,
    )
    resp.raise_for_status()
    content = ((resp.json().get("message") or {}).get("content")) or ""
    print("SMOKE_TEST_REPLY:", content)
    print(json.dumps({"ok": True, "model": MODEL_NAME, "next_step": "Set ollama_model='pip-brain' in D:\\open-skydive\\config.json"}))


if __name__ == "__main__":
    main()
