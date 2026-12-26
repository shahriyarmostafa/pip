"""Register the Colab-trained pip-brain-v3 GGUF (Qwen2.5-3B SFT+DPO) in D:\\ollama\\models and smoke-test it."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import httpx

ROOT = Path(__file__).resolve().parent
EXPORT_DIR = ROOT / "export_v3"
GGUF_PATH = EXPORT_DIR / "pip-brain-v3-q4_k_m.gguf"
MODELFILE_PATH = EXPORT_DIR / "Modelfile"
OLLAMA_BIN = Path(r"D:\ollama\ollama.exe")
MODEL_NAME = "pip-brain-v3"


def main() -> None:
    if not GGUF_PATH.is_file():
        print(f"ERROR: Missing {GGUF_PATH}. Download pip-brain-v3-q4_k_m.gguf from Google Drive first.")
        sys.exit(1)
    if not MODELFILE_PATH.is_file():
        MODELFILE_PATH.write_text(
            f"FROM {GGUF_PATH.as_posix()}\n"
            "PARAMETER temperature 0.1\n"
            "PARAMETER num_ctx 1024\n"
            "PARAMETER repeat_penalty 1.1\n"
            "PARAMETER stop <|im_end|>\n",
            encoding="utf-8",
        )
    else:
        raw = MODELFILE_PATH.read_text(encoding="utf-8")
        if "./pip-brain-v3-q4_k_m.gguf" in raw:
            MODELFILE_PATH.write_text(
                raw.replace("./pip-brain-v3-q4_k_m.gguf", GGUF_PATH.as_posix()),
                encoding="utf-8",
            )

    if not OLLAMA_BIN.is_file():
        print(f"ERROR: Ollama binary not found at {OLLAMA_BIN}")
        sys.exit(1)

    env = os.environ.copy()
    env["OLLAMA_MODELS"] = r"D:\ollama\models"
    env["OLLAMA_HOST"] = "127.0.0.1:11434"
    print(f"Creating Ollama model '{MODEL_NAME}' on D:\\ollama\\models (keeping v2 'pip-brain' untouched)...")
    proc = subprocess.run(
        [str(OLLAMA_BIN), "create", MODEL_NAME, "-f", str(MODELFILE_PATH)],
        env=env,
        cwd=str(EXPORT_DIR),
        check=False,
    )
    if proc.returncode != 0:
        sys.exit(proc.returncode)

    tests = [
        (
            "reels_unmute",
            [
                {
                    "role": "system",
                    "content": "Windows UI agent. Output ONLY 1 command per line. No JSON, no markdown, no pipes, no extra text.",
                },
                {
                    "role": "user",
                    "content": (
                        "Goal: unmute the Instagram reels\n"
                        "Win: Instagram • Reels - Microsoft Edge (msedge.exe) 1920x1080\n"
                        "Elements (3):\n[1] button 'Audio is muted' @(1145,765)\n[2] button 'Like' @(1255,545)\n[3] button 'Close' @(1900,19)"
                    ),
                },
            ],
        ),
        (
            "close_tab",
            [
                {
                    "role": "system",
                    "content": "Windows UI agent. Output ONLY 1 command per line. No JSON, no markdown, no pipes, no extra text.",
                },
                {
                    "role": "user",
                    "content": (
                        "Goal: close the current tab only\n"
                        "Win: YouTube - Microsoft Edge (msedge.exe) 1920x1080\n"
                        "Elements (2):\n[1] tabitem 'YouTube' @(200,23) st='selected'\n[2] button 'Close' @(1900,19)"
                    ),
                },
            ],
        ),
        (
            "pc_specs_doom",
            [
                {
                    "role": "system",
                    "content": (
                        "You are Pip on local pip-brain-v3. Reply in 1-2 short plain-text sentences. "
                        "User's actual Windows PC specs: AMD Ryzen 5 7520U, 15 GB RAM, AMD Radeon 610M."
                    ),
                },
                {"role": "user", "content": "Can my laptop run Doom?"},
            ],
        ),
        (
            "summary",
            [
                {"role": "system", "content": "You are Pip on local pip-brain-v3. Reply in 1-2 short plain-text sentences."},
                {"role": "user", "content": "How much battery do I have left?"},
                {"role": "assistant", "content": "Your laptop battery is at 100% (plugged in)."},
                {"role": "user", "content": "Can my laptop run Doom?"},
                {"role": "assistant", "content": "Yes on 720p low settings around 35-45 FPS on your Ryzen 5 7520U and Radeon 610M."},
                {"role": "user", "content": "summarize our conversation"},
            ],
        ),
    ]

    print("Running 4-prompt smoke test against http://127.0.0.1:11434/api/chat ...")
    for name, msgs in tests:
        resp = httpx.post(
            "http://127.0.0.1:11434/api/chat",
            json={
                "model": MODEL_NAME,
                "messages": msgs,
                "stream": False,
                "options": {"num_ctx": 1024, "num_predict": 96, "num_thread": 4, "temperature": 0.1},
            },
            timeout=45.0,
        )
        resp.raise_for_status()
        content = (((resp.json().get("message") or {}).get("content")) or "").strip()
        print(f"[{name}] {content!r}")

    print(
        json.dumps(
            {
                "ok": True,
                "model": MODEL_NAME,
                "next_step": "Set ollama_model='pip-brain-v3' in D:\\open-skydive\\config.json when ready",
            }
        )
    )


if __name__ == "__main__":
    main()
