"""Entrypoint and dependency wiring for Open Skydive (Phase 1: Windows)."""

from __future__ import annotations

import ctypes
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from open_skydive.agent import AgentController
from open_skydive.antigravity_client import AntigravityClient, ConnectivityCache
from open_skydive.config import AppConfig, get_user_data_dir, load_api_key, load_config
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
    antigravity: AntigravityClient | None = None
    connectivity: ConnectivityCache | None = None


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
    root = Path(base_dir) if base_dir is not None else get_user_data_dir()
    config = load_config(root)
    api_key = load_api_key(root)
    config_path = root / "config.json"
    state_dir = root / "state"
    avatars_root = root / "assets" / "avatars"
    if not avatars_root.is_dir():
        avatars_root = _PACKAGE_ROOT / "assets" / "avatars"

    shield = PrivacyShield(config, api_key=api_key)
    audit = AuditLogger(root / "logs" / "audit.jsonl", shield, wipe_on_exit=config.wipe_logs_on_exit)
    connectivity = ConnectivityCache()
    antigravity = (
        AntigravityClient(
            model=config.antigravity_model,
            vision_image_path=state_dir / "live_screen.jpg",
        )
        if str(getattr(config, "llm_provider", "") or "").strip().lower() == "antigravity"
        else None
    )
    router = OpenRouterClient(
        config,
        api_key,
        state_dir,
        audit=audit,
        antigravity_client=antigravity,
        connectivity=connectivity,
    )
    tts = OfflineTTS(enabled=config.tts_enabled)
    stt = OptionalVoiceSTT(
        model_size=config.stt_model_size,
        device_index=config.mic_device_index,
        gain=config.mic_gain,
    )
    overlay = TargetOverlay()
    driver = WindowsDriver(
        on_before_pointer=overlay.pulse,
        on_before_hover=overlay.move_to,
        init_dpi=False,
    )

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
        antigravity=antigravity,
        connectivity=connectivity,
    )


def _primary_screen_width() -> int:
    if sys.platform == "win32":
        try:
            return int(ctypes.windll.user32.GetSystemMetrics(0))
        except Exception:
            pass
    return 1920


def main(base_dir: Path | None = None) -> None:
    """Launch the top-center frameless truly transparent PySide6 (Qt 6) HUD."""
    from open_skydive.driver import win32_input

    if sys.platform == "win32":
        win32_input.ensure_dpi_awareness()

    from PySide6.QtWidgets import QApplication
    from open_skydive.ui.qt_hud import SkydiveHudWindow

    qt_app = QApplication.instance() or QApplication(sys.argv)
    qt_app.setQuitOnLastWindowClosed(False)
    app = build_app(base_dir=base_dir)
    hud = SkydiveHudWindow(app)
    hud.show()
    try:
        qt_app.exec()
    finally:
        app.agent.stop()
        worker = app.agent._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=1.5)
        app.tts.close()
        app.router.close()
        if app.antigravity is not None:
            app.antigravity.close()
        app.audit.close()


if __name__ == "__main__":
    main()
