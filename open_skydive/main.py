"""Entrypoint and dependency wiring for Open Skydive (Phase 1: Windows)."""

from __future__ import annotations

import ctypes
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from open_skydive.agent import AgentController
from open_skydive.config import AppConfig, load_api_key, load_config
from open_skydive.driver.windows import WindowsDriver
from open_skydive.privacy import AuditLogger, PrivacyShield
from open_skydive.router import OpenRouterClient
from open_skydive.ui.bridge import HudBridge
from open_skydive.ui.target_overlay import TargetOverlay
from open_skydive.voice.stt import OptionalVoiceSTT
from open_skydive.voice.tts import OfflineTTS

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent
_HUD_HTML = Path(__file__).resolve().parent / "ui" / "web" / "hud.html"
_HUD_WIDTH = 396
_HUD_COLLAPSED_HEIGHT = 82
_HUD_TOP_MARGIN = 10


@dataclass(slots=True)
class AppContainer:
    """Lightweight container holding wired Open Skydive runtime components."""

    base_dir: Path
    config: AppConfig
    config_path: Path
    state_dir: Path
    avatars_root: Path
    shield: PrivacyShield
    audit: AuditLogger
    router: OpenRouterClient
    tts: OfflineTTS
    stt: OptionalVoiceSTT
    overlay: TargetOverlay
    driver: WindowsDriver
    agent: AgentController
    bridge: HudBridge


def _should_show_privacy_notice(state_dir: Path) -> bool:
    ui_state_path = state_dir / "ui_state.json"
    if not ui_state_path.is_file():
        return True
    try:
        data = json.loads(ui_state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    return not bool(isinstance(data, dict) and data.get("privacy_notice_seen"))


def build_app(base_dir: Path | None = None) -> AppContainer:
    """Wire all Open Skydive services without launching a GUI loop or network request."""
    root = Path(base_dir) if base_dir is not None else _PACKAGE_ROOT
    config = load_config(root)
    api_key = load_api_key(root)
    config_path = root / "config.json"
    state_dir = root / "state"
    avatars_root = root / "assets" / "avatars"
    if not avatars_root.is_dir():
        avatars_root = _PACKAGE_ROOT / "assets" / "avatars"

    shield = PrivacyShield(config, api_key=api_key)
    audit = AuditLogger(root / "logs" / "audit.jsonl", shield, wipe_on_exit=config.wipe_logs_on_exit)
    router = OpenRouterClient(config, api_key, state_dir, audit=audit)
    tts = OfflineTTS(enabled=config.tts_enabled)
    stt = OptionalVoiceSTT()
    overlay = TargetOverlay()
    driver = WindowsDriver(on_before_pointer=overlay.pulse, init_dpi=False)

    bridge_ref: list[HudBridge] = []

    def _forward_event(event: dict) -> None:
        if bridge_ref:
            bridge_ref[0].push_event(event)

    agent = AgentController(
        config=config,
        driver=driver,
        router=router,
        shield=shield,
        audit=audit,
        tts=tts,
        stt=stt,
        on_event=_forward_event,
    )
    bridge = HudBridge(
        agent=agent,
        avatars_root=avatars_root,
        audit=audit,
        config_path=config_path,
        active_avatar=config.active_avatar,
        show_privacy_notice=_should_show_privacy_notice(state_dir),
        state_dir=state_dir,
    )
    bridge_ref.append(bridge)

    return AppContainer(
        base_dir=root,
        config=config,
        config_path=config_path,
        state_dir=state_dir,
        avatars_root=avatars_root,
        shield=shield,
        audit=audit,
        router=router,
        tts=tts,
        stt=stt,
        overlay=overlay,
        driver=driver,
        agent=agent,
        bridge=bridge,
    )


def _primary_screen_width() -> int:
    if sys.platform == "win32":
        try:
            return int(ctypes.windll.user32.GetSystemMetrics(0))
        except Exception:
            pass
    return 1920


def _apply_winforms_transparency(window: object) -> bool:
    """Apply WinForms TransparencyKey colorkey so the host Form is truly invisible."""
    form = getattr(window, "native", None)
    if form is None:
        return False
    try:
        import System
        from System.Drawing import Color

        key = Color.FromArgb(255, 1, 2, 3)

        def _apply() -> None:
            form.BackColor = key
            form.TransparencyKey = key
            wv = getattr(form, "webview", None)
            if wv is not None:
                wv.DefaultBackgroundColor = Color.Transparent

        if getattr(form, "InvokeRequired", False):
            form.Invoke(System.Action(_apply))
        else:
            _apply()
        return True
    except Exception:
        return False


def main(base_dir: Path | None = None) -> None:
    """Launch the top-center frameless transparent WebView2 HUD."""
    from open_skydive.driver import win32_input

    if sys.platform == "win32":
        win32_input.ensure_dpi_awareness()

    import webview

    app = build_app(base_dir=base_dir)
    screen_w = _primary_screen_width()
    x = max(0, (screen_w - _HUD_WIDTH) // 2)
    initial_height = 240 if app.bridge.get_initial_state()["show_privacy_notice"] else _HUD_COLLAPSED_HEIGHT

    window = webview.create_window(
        title="Open Skydive",
        url=_HUD_HTML.resolve().as_uri(),
        js_api=app.bridge,
        width=_HUD_WIDTH,
        height=initial_height,
        x=x,
        y=_HUD_TOP_MARGIN,
        frameless=True,
        transparent=True,
        shadow=False,
        on_top=True,
        easy_drag=False,
        resizable=False,
    )
    app.bridge.attach_window(window)
    window.events.shown += lambda: _apply_winforms_transparency(window)
    window.events.loaded += lambda: _apply_winforms_transparency(window)
    try:
        webview.start(debug=False)
    finally:
        app.agent.stop()
        worker = app.agent._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=1.5)
        app.tts.close()
        app.router.close()
        app.audit.close()


if __name__ == "__main__":
    main()
