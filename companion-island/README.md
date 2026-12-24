# Companion Island

## Try it
Open `companion-demo.html` (or `dist-demo/index.html` after `npm run build:demo`) in a browser.
Hover over the creature, click it to talk, click the island to open the conversation. Click it again (or press Space)
while it is thinking or speaking to interrupt. Rub the cursor over it. Preview controls are hidden: press the backquote
key or Ctrl/⌘ + Shift + D (or add `#dev` to the address).

## Run
    npm install
    npm run dev          # browser
    npm run tauri dev    # desktop overlay (needs Rust and the Tauri 2 prerequisites)
    npm run tauri build  # release, without preview controls
    npm test             # state machine tests

## Your avatar
Drop images into `src/avatar/` (see the note there), or load them in the preview controls to try them.
The drawn creature is a stand-in and disappears once you add art. Your art is only scaled, rotated and moved.
Its eyes are not drawn over, so looking around becomes a small lean; blinking uses your `blink` frame. Blinking needs a `blink` image with closed eyes.
The accent color is taken from your `idle` image.

## Connect Gemma
1. Install Ollama and pull a Gemma model.
2. In the app: Settings > Model source > Ollama. Leave Model empty to use the first Gemma found.
3. If it stays offline in the desktop app or from a local file, add the app's origin to `OLLAMA_ORIGINS`
   (for Windows desktop builds that is `http://tauri.localhost`) and restart Ollama.

## Not included yet
- Speech-to-text. Listening is simulated; with Ollama selected it asks you to type.
  A local whisper.cpp sidecar would fit in `finishListening` in `src/useCompanion.ts`.
- Real voice amplitude for replies. The waveform is simulated; optional speech uses an on-device system voice.

## Layout
    src/machine.ts       events in, island shape out
    src/motion.ts        all springs and shapes
    src/membrane.ts      spring solver and the island outline
    src/Avatar.tsx       creature, expressions, idle life
    src/backend.ts       simulated and Ollama adapters
    src/useCompanion.ts  timers, interruption, chat
    src/Island.tsx       the single morphing surface
    src-tauri/           overlay, click-through, tray, shortcuts, displays
