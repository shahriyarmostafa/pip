@echo off
set "HF_HOME=%~dp0.cache\hf"
"%~dp0.venv\Scripts\python.exe" -m open_skydive.main %*
