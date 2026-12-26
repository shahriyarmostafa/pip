# Pip Beta

A fast, private Windows desktop AI companion built with **Tauri 2 + React + local Ollama** (plus optional Antigravity CLI routing).

## Download & Install (Plug and Play)

1. Go to **[Releases](https://github.com/shahriyarmostafa/pip/releases)** and download **`Pip-Beta-Setup.exe`**.
2. Install **[Ollama](https://ollama.com/download)** and pull any model you want (for example `ollama pull qwen2.5:3b` — or install the custom `pip-brain-v3` GGUF with `training/install_pip_brain_v3.py`).
3. Run **`Pip Beta`**. It auto-starts its bundled backend, auto-detects Ollama models on your PC, and lets you switch models right inside **Settings → Local model**.

No Python, Node, or Rust setup required.

## Updating Releases

Push any tag starting with `v` (e.g. `git tag v0.1.0-beta.2 && git push --tags`) — GitHub Actions builds and publishes a fresh `Pip-Beta-Setup.exe` automatically.
