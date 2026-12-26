"""Build the standalone bundled Windows sidecar executable (pip-sidecar.exe)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "companion-island" / "src-tauri" / "sidecar"
DIST_TMP = ROOT / "dist"
BUILD_TMP = ROOT / "build"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--noconsole",
        "--clean",
        "--noconfirm",
        "--name",
        "pip-sidecar",
        "--distpath",
        str(OUT_DIR),
        "--workpath",
        str(BUILD_TMP),
        "--specpath",
        str(BUILD_TMP),
        "--add-data",
        f"{ROOT / 'config.default.json'};.",
        "--hidden-import",
        "pyttsx3.drivers.sapi5",
        "--hidden-import",
        "win32com.client",
        "--hidden-import",
        "comtypes",
        "--hidden-import",
        "open_skydive.main",
    ]
    if importlib.util.find_spec("onnx_asr") is not None:
        cmd.extend(["--collect-all", "onnx_asr"])
    if importlib.util.find_spec("onnxruntime") is not None:
        cmd.extend(["--collect-all", "onnxruntime"])
    if importlib.util.find_spec("huggingface_hub") is not None:
        cmd.extend(["--hidden-import", "huggingface_hub"])
    if importlib.util.find_spec("sounddevice") is not None:
        cmd.extend(["--collect-all", "sounddevice"])
    cmd.append(str(ROOT / "open_skydive" / "voice_server.py"))

    print("Running:", " ".join(cmd), flush=True)
    res = subprocess.run(cmd, cwd=str(ROOT), check=False)
    if res.returncode != 0:
        sys.exit(res.returncode)
    exe = OUT_DIR / "pip-sidecar.exe"
    if not exe.is_file():
        print(f"ERROR: Expected {exe} after PyInstaller build.")
        sys.exit(1)
    if DIST_TMP.is_dir():
        shutil.rmtree(DIST_TMP, ignore_errors=True)
    print(f"Built {exe} ({exe.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
