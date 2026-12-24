@echo off
set "OLLAMA_MODELS=D:\ollama\models"
set "OLLAMA_HOST=127.0.0.1:11434"
set "OLLAMA_ORIGINS=http://tauri.localhost,https://tauri.localhost,http://localhost:*,http://127.0.0.1:*,*"
set "HF_HOME=D:\open-skydive\.cache\hf"
if exist "D:\ollama\ollama.exe" (
    powershell -NoProfile -Command "if (-not (Get-NetTCPConnection -LocalPort 11434 -ErrorAction SilentlyContinue)) { Start-Process -FilePath 'D:\ollama\ollama.exe' -ArgumentList 'serve' -WindowStyle Hidden }"
)
if exist "D:\open-skydive\.venv\Scripts\python.exe" (
    powershell -NoProfile -Command "if (-not (Get-NetTCPConnection -LocalPort 17420 -ErrorAction SilentlyContinue)) { Start-Process -FilePath 'D:\open-skydive\.venv\Scripts\python.exe' -WorkingDirectory 'D:\open-skydive' -ArgumentList '-m','open_skydive.voice_server' -WindowStyle Hidden }"
)
start "" "%~dp0src-tauri\target\release\companion-island.exe"
