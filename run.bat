@echo off
set "HF_HOME=%~dp0.cache\hf"
set "OLLAMA_MODELS=D:\ollama\models"
set "OLLAMA_HOST=127.0.0.1:11434"
if exist "D:\ollama\ollama.exe" (
    powershell -NoProfile -Command "if (-not (Get-NetTCPConnection -LocalPort 11434 -ErrorAction SilentlyContinue)) { Start-Process -FilePath 'D:\ollama\ollama.exe' -ArgumentList 'serve' -WindowStyle Hidden }"
)
"%~dp0.venv\Scripts\python.exe" -m open_skydive.main %*
