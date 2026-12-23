# Open Skydive Design (Phase 1: Windows)

Date: 2026-12-23
Status: Approved

## 1. Intent & Why

Build an ultra-lightweight, fast, private, \$0 desktop computer-use agent inspired by OpenAI Skydive. The agent observes the active window, accepts voice and text commands from a floating HUD, executes mouse/keyboard/window actions across apps, and responds with concise text and offline speech. It runs solely on OpenRouter `:free` models (zero-spend enforced) with a single `OPENROUTER_API_KEY`, zero telemetry, and a low footprint suitable for modest hardware.

## 2. Phased Roadmap

- **Phase 1 (This Spec) — Windows Native Agent:** Ultra-lightweight Python 3.13 app (~40–60 MB RAM, <30 MB base install) using native Windows WebView2 (`pywebview`) + zero-bundler vanilla HTML/CSS/JS for a fluid 60fps floating pill, Windows UI Automation, `SendInput`, and offline SAPI5 TTS.
- **Phase 2 (Separate Spec After Phase 1) — Standalone Android App:** Native Kotlin app (~5–10 MB APK) using Android's built-in `AccessibilityService` (instant UI tree + taps/swipes/typing), built-in Android `SpeechRecognizer` / `TextToSpeech` (0 MB extra model download), and mirroring the same fluid 60fps pill animations natively with Jetpack Compose / Android `Canvas` + `ValueAnimator`. Reuses the exact same JSON action protocol, OpenRouter `:free` zero-spend router rules, and Privacy & Security Shield.

## 3. Goals, Non-Goals, Anti-Goals

### Goals
- Provide full Skydive-style capabilities on Windows: active-window awareness, voice and text commands, and live desktop control across apps.
- Run smoothly on low-end devices (~40–60 MB RAM, <30 MB base install, CPU-only, 60fps GPU-composited HUD animations via pre-installed Edge WebView2).
- Stay strictly at \$0 runtime cost with a single `OPENROUTER_API_KEY` on the 50 RPD / 20 RPM free tier.
- Protect user privacy and secrets with zero telemetry, offline TTS, pre-egress redaction, sensitive-window blocking, and strict local action guardrails.
- Feel fast despite free-tier limits via UIA-first grounding, multi-action batching, and automatic failover across `:free` models.
- Provide live daily budget visibility, an instant global kill switch, and inline confirmation prompts for risky actions.

### Non-Goals
- Paid LLM or voice APIs.
- macOS or Linux support in Phase 1.
- Local LLM hosting (target machine has an integrated AMD Radeon 512 MB iGPU without CUDA).
- Bypassing CAPTCHAs, 2FA prompts, or Windows UAC elevation prompts.
- Unattended full-desktop surveillance or background auto-start registration in v1.

### Anti-Goals
- Pure 1-click-per-screenshot loops that exhaust OpenRouter's 50 RPD free cap in 1–2 tasks.
- Heavy GUI frameworks (`PySide6`, Electron) or mandatory large local model downloads.
- Sending screenshots or UIA text from password managers, private browsers, or banking windows to external providers.
- Calling any model with non-zero prompt or completion pricing, even when the user's API key has a non-zero spend limit.
- Blocking the HUD UI thread during network, UIA, capture, or STT/TTS calls.

## 4. Environment & Constraints

- **OS:** Windows (active workspace: `c:\Users\SHAHRIYAR\Desktop\ai`, currently empty and not yet a git repository). Edge WebView2 Runtime `159.0.4402.78` is already pre-installed (0 MB browser runtime download).
- **Runtime:** Python 3.13.3 (`C:\Users\SHAHRIYAR\AppData\Local\Programs\Python\Python313\python.exe`). Node v26.4.0 and git 2.53.0 are also installed.
- **Hardware:** Integrated AMD Radeon(TM) Graphics (~512 MB adapter RAM) — no discrete CUDA GPU, so any local STT must run on CPU.
- **Account & OpenRouter `:free` Rate Limits:** User account currently has **\$0.000 credits** (**50 RPD / 20 RPM** shared across all `:free` models and `openrouter/free`). User's existing API key has a \$100 limit and no guardrails on OpenRouter's side, so local zero-price enforcement is mandatory (and setting the key limit to \$0 on OpenRouter is recommended).

## 5. Approaches Considered

### Approach 1 — Hybrid UIA + Vision Fast-Batch Agent (Picked)
Read the active window's Windows UI Automation tree first (instant, compact text) and route to a fast `:free` text model. Fall back to a downscaled Set-of-Marks screenshot (numbered boxes over clickable elements) sent to a `:free` vision model only when UIA is sparse, the target is missing, the user asks a visual question, or the previous batch produced no UI change. Prompt the model to emit 3–5 batched actions per call and rotate across `:free` models on failures.
- **Tradeoffs:** Fastest possible loop using OpenRouter alone, ~5x fewer daily requests, much higher click accuracy than raw pixels. Requires more Windows UIA plumbing than pure screenshots and remains bounded by OpenRouter's shared 50 RPD cap.

### Approach 2 — Pure Vision Screenshot Loop (Rejected)
Capture a compressed screenshot with a coordinate grid every step, send to a `:free` vision model, run one click/keystroke, and repeat.
- **Tradeoffs:** Simplest design and uniform across canvas/games, but slow (3–6s per single action), burns 50 RPD in 1–2 tasks, and misses small UI targets more often.

### Approach 3 — Hybrid Engine + Multi-Free-Provider Pool (Rejected for now)
Same UIA + Set-of-Marks engine as Approach 1, plus extra free providers (Groq, Gemini free tier, local Ollama) to offload fast text steps.
- **Tradeoffs:** Faster text steps and higher daily quota at \$0, but requires multiple provider accounts/keys rather than a single OpenRouter key.

## 6. Architecture & Design Decisions

### User Decisions
- Full Skydive-style desktop control, screen awareness, and voice/text interaction.
- Fast responsiveness while strictly staying at \$0 cost using OpenRouter `:free` models only (single API key, 50 RPD free tier).
- Approach 1: Hybrid UIA + Vision Fast-Batch Agent.
- Strong privacy/security so the app cannot steal or leak sensitive user data.
- Super optimized footprint so modest hardware runs it smoothly.
- Phased delivery: **Windows first (Phase 1), then standalone Android app (Phase 2)**.

### Proposed Defaults

#### Low-End Optimized Stack (Phase 1)
- **Language & GUI:** Python 3.13 with **`pywebview`** hosting a local zero-bundler `hud.html` / `hud.css` / `hud.js` on Windows' pre-installed Edge WebView2 (frameless, transparent, always-on-top, ~40–60 MB RAM, <30 MB base install, 60fps GPU-composited animations; zero Electron/React/PySide6 bloat) plus a lightweight Win32 `ctypes` click-through layered window for on-screen target highlight ripples.
- **HTTP & API:** `httpx` calling only `https://openrouter.ai/api/v1`.
- **Grounding & Capture:** `uiautomation` for the Windows UI Automation tree; `mss` + `Pillow` for active-window capture and Set-of-Marks rendering.
- **Input Injection:** Native Win32 `ctypes` `SendInput` with `Per-Monitor v2` DPI awareness and `MOUSEEVENTF_VIRTUALDESK` normalization.
- **Core Portability:** Isolate OS calls behind a clean `PlatformDriver` interface (`observe()`, `execute()`, `screenshot()`, `is_elevated()`, `active_window_info()`) so the agent loop, zero-spend router, JSON action schema, and Privacy & Security Shield remain OS-agnostic for Phase 2 (Android Kotlin).

#### Voice I/O
- **STT (Optional Push-to-Talk):** `sounddevice` + `faster-whisper` (`tiny.en`, `int8`, CPU) — strictly optional dependency and lazy-downloaded only on first mic use so base text mode stays <30 MB with instant startup. Activated via HUD button press-and-hold (or configurable global toggle hotkey; avoids `WH_KEYBOARD_LL`). Releasing PTT **populates the text box for user review** before running.
- **TTS (100% Offline Replies):** Windows built-in SAPI5 (`pyttsx3` / Win32 COM) speaks concise replies locally with a mute toggle on the pill. Zero audio or text leaves the device to any TTS service.

#### Hybrid Grounding Pipeline
1. Check foreground window against the Privacy & Security Shield before touching UIA or pixels.
2. Extract foreground window metadata and its interactive UIA control tree, indexed `[1..N]` and capped at ~120 interactive controls (role, name, bounding rect, state).
3. Default path: send the compact, redacted UIA text snapshot (plus goal, last 5 in-memory session turns, and recent action summary) to the active `text_free` model.
4. Vision escalation triggers (skipped entirely if HUD `Text-Only` toggle is ON):
   - UIA returns fewer than 8 interactive nodes (e.g., games, canvas apps, custom-drawn UIs).
   - The target element cannot be found in the UIA list.
   - The user asks a visual/inspection question.
   - The previous action batch failed to change screen state.
5. Vision path: capture the **active window only** (never the full desktop unless explicitly requested) with `mss`, downscale to max 1280px wide, overlay numbered Set-of-Marks boxes for known UIA rects (or a coordinate grid when none exist), encode as JPEG quality 70, and send to the active `vision_free` model.

#### Multi-Action Batching & Local Verification
- Model returns strict JSON (shared contract with Phase 2 Android):
  ```json
  {
    "thought": "short reasoning",
    "speak": "optional short spoken status",
    "requires_confirm": false,
    "actions": [],
    "done": false
  }
  ```
- Up to **5 actions per call**. Supported action types: `click`, `double_click`, `right_click`, `hover`, `drag`, `type`, `hotkey`, `scroll`, `open_app`, `focus_window`, `wait`, `ask_user`, `done`.
- Between actions in a batch, perform a fast local foreground-window / screen-region hash check. If the UI changes unexpectedly mid-batch, abort the remaining queued actions and re-observe on the next turn.
- Render a brief non-blocking highlight box/pulse on target coordinates before clicking so the user can follow actions live.

#### Dynamic OpenRouter `:free` Router & Zero-Spend Budget
- Fetch `GET https://openrouter.ai/api/v1/models` and cache the catalog locally for 6 hours.
- **Hard zero-spend enforcement:** Only admit models whose catalog metadata satisfies **both** `pricing.prompt == "0"` and `pricing.completion == "0"` (plus `:free` suffix fallback check). Never call paid models or silently fall back to non-free endpoints.
- Partition eligible models into `text_free` and `vision_free` pools based on modality metadata, with a user-editable priority order in `config.json`. Respect the user's OpenRouter privacy/ZDR account settings automatically by rotating past any disallowed model.
- On HTTP `429`, `5xx`, timeout, privacy-policy rejection, or unparseable JSON, place the model on cooldown and rotate to the next eligible free model.
- Track daily UTC request counts in a local JSON state file and show `X/50` in the HUD (daily limit configurable in `config.json`, default `50`; per-task cap default **`8` API calls**). Hard-stop when the daily cap is hit unless explicitly overridden.

#### Privacy & Security Shield
- **Zero telemetry, OpenRouter-only egress:** No analytics, crash reporting, update pings, or external TTS servers. Only outbound endpoint is `https://openrouter.ai/api/v1` (plus one-time Hugging Face model download if the user explicitly installs/activates optional voice STT).
- **First-run privacy notice:** Inform the user to disable prompt logging / enable ZDR at `openrouter.ai/settings/privacy` and recommend capping their OpenRouter API key limit to \$0.
- **Sensitive-window blocking:** Built-in + user-configurable `blocked_window_titles` and `blocked_processes` (password managers like Bitwarden/1Password/KeePass, Private/Incognito browser windows, Windows Credential Manager, banking/crypto wallet keywords) skip both UIA extraction and screenshot capture with a clear HUD notice.
- **Pre-egress redaction:** Always drop `IsPassword` UIA values and regex-scrub API keys/tokens/secrets (`sk-`, `sk-or-`, `ghp_`, JWTs, credit card patterns, `.env` `KEY=VALUE` lines) from UIA text and action history before any request leaves the device.
- **Active-window-only + `Text-Only` toggle:** Default captures stay scoped to the foreground window. Toggling `Text-Only` in the HUD forbids screenshots completely while working on sensitive screens.
- **Local inspectable audit log:** Write outbound request summaries (timestamp, model, mode `text`/`vision`, redacted payload metadata/size, action list — never raw API keys) to `logs/audit.jsonl`, with an optional `wipe_logs_on_exit` config flag.
- **Secrets handling:** Read `OPENROUTER_API_KEY` only from environment or local `.env` (gitignored); never log, echo, or include it in prompts or UIA context.

#### Safety, Guardrails & Kill Switch
- **Global kill switch:** `F12` is hooked **only while a task is actively running** (released when idle so browser/VS Code DevTools keep working; hotkey configurable in `config.json`). Moving the mouse to primary monitor `(0, 0)` also halts execution immediately and clears pending actions.
- **Confirmation gate & local guardrails:** Enabled by default. Beyond the model's `requires_confirm` flag, deterministic local checks pause for inline HUD `Allow` / `Cancel` on risky target labels (delete, send, submit, pay/buy), shell launches (`cmd`, `powershell`, `wt`, `Win+R`), and arbitrary `open_app` arguments.
- **Elevated / blocked windows:** Detect elevated foreground processes (`OpenProcessToken` / UIPI check) and pause with a `Resume` / `Cancel` prompt instead of silently dropping `SendInput` events. Never attempt to bypass UAC, CAPTCHAs, or 2FA.

#### Floating Pill UI, Fluid Animations & Lifecycle
- Docked **top-center** (Skydive / Dynamic Island placement), draggable, frameless dark glass **tiny bar (~308x36px collapsed)**, expanding **downward** smoothly with spring easing when showing live logs, audit peeks, or confirmation prompts.
- **Swappable anime-girl bot companion packs:** Rock-steady circular avatar frame docked beside the tiny pill with a crisp 180ms opacity crossfade and state-colored rim glow. Discovers character packs in `assets/avatars/<pack_name>/{idle,listening,thinking,acting,confirm,done,blocked}.{webp|gif|png}` (priority **animated `.webp` > `.gif` > `.png`** > inline SVG fallback). Pre-populated with 5 ready packs: **`sakura`**, **`crimson`**, **`sunny`**, **`nova`**, and **`luna`**. Clicking the avatar opens a compact 1-click switcher popover and persists `active_avatar` in `config.json` (drop any new folder into `assets/avatars/` to add more; mirrored natively in Phase 2 Android).
- **60fps GPU-composited state choreography** (composite-only `transform`/`opacity`, interruptible mid-flight, respecting `prefers-reduced-motion`):
  - **Idle:** Compact dark translucent pill with subtle rim highlight and smooth hover response.
  - **Listening:** Spring-widened pill, live 60fps `<canvas>` reactive mic waveform bars, and pulsing cyan/blue mic halo.
  - **Thinking:** Fluid animated conic-gradient iridescent border sweep, soft breathing status orb, and smooth crossfading phase text ("Reading window..." / "Planning...").
  - **Acting:** Active pulse indicator, spring-sliding live step ticker chip (e.g., "Click Save -> Type filename"), plus a brief animated highlight ring on the actual screen target before each click.
  - **Confirming / Guardrail:** Smooth downward drawer expansion with warm amber accent rim and crisp `Allow` / `Cancel` buttons.
  - **Done / Blocked / Error:** Clean settle flash (emerald / amber / rose) and auto-collapse back to Idle.
- Controls: `[Mic PTT] [Text input] [Run/Stop] [Text-Only] [Mute TTS] [RPD X/50]`.
- Short in-memory rolling session (last 5 turns, cleared on `Clear` or exit).
- Minimal system-tray / taskbar lifecycle (`Show/Hide`, `Quit`), launched via Python reading `OPENROUTER_API_KEY` from env or `.env`.

## 7. Left to the Builder

- Internal package/module layout, entrypoint script, and Phase-2-friendly `PlatformDriver` base class.
- Exact system prompts, JSON extraction/repair, and per-model cooldown/backoff timings.
- `pywebview` JS-Python bridge, CSS spring/keyframe tokens, `<canvas>` mic waveform, and lightweight Win32 `ctypes` wrappers for DPI awareness, click-through target-ring overlay, task-scoped `F12` hotkey, and `SendInput`.
- Exact redaction regexes, default `blocked_window_titles` / `blocked_processes` lists, and `logs/audit.jsonl` schema.
- Unit test suite layout covering zero-spend filtering, redaction, window blocking, action guardrails, batch abort on UI change, and mocked OpenRouter failover.
