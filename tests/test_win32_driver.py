"""Unit tests for PlatformDriver ABC and Windows driver pure helpers."""

from __future__ import annotations

import logging
import threading
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from open_skydive.driver import win32_uia
from open_skydive.driver.base import PlatformDriver
from open_skydive.driver.win32_capture import compute_image_hash, downscale_and_encode_som
from open_skydive.driver.win32_input import (
    KillSwitch,
    normalize_virtual_desktop_coords,
    parse_hotkey_vks,
)
from open_skydive.driver.windows import WindowsDriver
from open_skydive.models import Action, Rect, UIElement


def test_normalize_virtual_desktop_coords_handles_negative_origin():
    # Dual monitor: left monitor (-1920, 0) to primary (1920, 1080) -> total width 3840
    nx, ny = normalize_virtual_desktop_coords(0, 540, -1920, 0, 3840, 1080)
    assert 32700 <= nx <= 32800
    assert 32700 <= ny <= 32800
    assert normalize_virtual_desktop_coords(-9999, -9999, -1920, 0, 3840, 1080) == (0, 0)
    assert normalize_virtual_desktop_coords(9999, 9999, -1920, 0, 3840, 1080) == (65535, 65535)


def test_downscale_and_encode_som_caps_width_and_returns_jpeg():
    img = Image.new("RGB", (2560, 1440), (30, 40, 60))
    els = [UIElement(1, "Button", "Save", Rect(100, 100, 260, 160))]
    jpeg, (w, h) = downscale_and_encode_som(
        img, els, Rect(0, 0, 2560, 1440), max_width=1280, quality=70
    )
    assert jpeg.startswith(b"\xff\xd8")
    assert w == 1280 and h == 720


def test_downscale_and_encode_som_draws_grid_when_few_elements():
    img = Image.new("RGB", (800, 600), (20, 20, 20))
    jpeg, (w, h) = downscale_and_encode_som(
        img, [], Rect(0, 0, 800, 600), max_width=1280, quality=70
    )
    assert jpeg.startswith(b"\xff\xd8")
    assert w == 800 and h == 600


def test_compute_image_hash_detects_change():
    a = Image.new("RGB", (100, 100), (0, 0, 0))
    b = Image.new("RGB", (100, 100), (0, 0, 0))
    c = Image.new("RGB", (100, 100), (255, 255, 255))
    c.paste((0, 0, 0), (0, 0, 50, 100))
    assert compute_image_hash(a) == compute_image_hash(b)
    assert compute_image_hash(a) != compute_image_hash(c)


def test_parse_hotkey_vks_normalizes_aliases_and_rejects_unknown():
    vks = parse_hotkey_vks(["ctrl", "shift", "Esc"])
    assert vks == [0x11, 0x10, 0x1B]
    assert parse_hotkey_vks(["win", "r"]) == [0x5B, ord("R")]
    assert parse_hotkey_vks(["F12"]) == [0x7B]
    with pytest.raises(ValueError):
        parse_hotkey_vks(["nonexistent_key_xyz"])


def test_windows_driver_click_calls_before_pointer_hook_and_resolves_target():
    pointer_calls: list[tuple[int, int]] = []
    driver = WindowsDriver(
        on_before_pointer=lambda x, y: pointer_calls.append((x, y)),
        init_dpi=False,
    )
    assert isinstance(driver, PlatformDriver)
    els = [UIElement(7, "Button", "OK", Rect(100, 200, 300, 260))]

    with patch("open_skydive.driver.windows.win32_input.mouse_click") as mock_click:
        driver.execute(Action(type="click", target_id=7), els)

    assert pointer_calls == [(200, 230)]
    mock_click.assert_called_once_with(200, 230, button="left", double=False)


def test_windows_driver_open_app_never_uses_shell_true():
    driver = WindowsDriver(init_dpi=False)
    with patch("open_skydive.driver.windows.subprocess.Popen") as mock_popen:
        driver.execute(Action(type="open_app", app='notepad.exe "notes.txt"'), [])

    mock_popen.assert_called_once()
    args, kwargs = mock_popen.call_args
    assert args[0] == ["notepad.exe", "notes.txt"]
    assert kwargs.get("shell") is False


def test_windows_driver_open_app_bare_name_uses_popen_without_shell():
    driver = WindowsDriver(init_dpi=False)
    with (
        patch("open_skydive.driver.windows.subprocess.Popen") as mock_popen,
        patch("os.startfile") as mock_startfile,
    ):
        driver.execute(Action(type="open_app", app="notepad.exe"), [])

    mock_popen.assert_called_once_with(["notepad.exe"], shell=False)
    mock_startfile.assert_not_called()


def test_windows_driver_drag_scroll_type_hotkey_and_wait():
    driver = WindowsDriver(init_dpi=False)
    els = [UIElement(2, "Edit", "Search", Rect(10, 10, 110, 50))]

    with (
        patch("open_skydive.driver.windows.win32_input.mouse_drag") as mock_drag,
        patch("open_skydive.driver.windows.win32_input.mouse_scroll") as mock_scroll,
        patch("open_skydive.driver.windows.win32_input.type_text") as mock_type,
        patch("open_skydive.driver.windows.win32_input.send_hotkey") as mock_hotkey,
        patch("open_skydive.driver.windows.win32_input.mouse_click") as mock_click,
        patch("open_skydive.driver.windows.time.sleep") as mock_sleep,
    ):
        driver.execute(Action(type="drag", x=10, y=20, end_x=300, end_y=400), [])
        driver.execute(Action(type="scroll", direction="down", amount=3), [])
        driver.execute(Action(type="type", target_id=2, text="hello"), els)
        driver.execute(Action(type="hotkey", keys=["ctrl", "s"]), [])
        driver.execute(Action(type="wait", seconds=0.25), [])

    mock_drag.assert_called_once_with(10, 20, 300, 400)
    mock_scroll.assert_called_once_with(-3)
    mock_click.assert_called_once_with(60, 30, button="left", double=False)
    mock_type.assert_called_once_with("hello")
    mock_hotkey.assert_called_once_with(["ctrl", "s"])
    mock_sleep.assert_called_once_with(0.25)


def test_windows_driver_observe_skips_capture_when_not_requested():
    driver = WindowsDriver(init_dpi=False)
    fake_win = MagicMock()
    fake_win.rect = Rect(0, 0, 800, 600)
    fake_el = UIElement(1, "Button", "Go", Rect(10, 10, 80, 40))

    with (
        patch("open_skydive.driver.windows.win32_uia.get_active_window_info", return_value=fake_win),
        patch("open_skydive.driver.windows.win32_uia.extract_interactive_elements", return_value=[fake_el]),
        patch("open_skydive.driver.windows.win32_capture.capture_region_image") as mock_cap,
        patch.object(driver, "_try_rust_observe", return_value=None),
    ):
        obs = driver.observe(include_screenshot=False)

    assert obs.used_vision is False
    assert obs.image_jpeg is None
    assert obs.elements == [fake_el]
    mock_cap.assert_not_called()


def test_kill_switch_early_disarm_skips_register_and_clears_thread_id():
    ks = KillSwitch()
    entered_peek = threading.Event()
    release_peek = threading.Event()

    fake_user32 = MagicMock()

    def _peek(*_args):
        entered_peek.set()
        release_peek.wait(timeout=2.0)
        return 0

    fake_user32.PeekMessageW.side_effect = _peek
    fake_user32.RegisterHotKey.return_value = 1

    with patch("open_skydive.driver.win32_input._user32", return_value=fake_user32):
        arm_thread = threading.Thread(target=ks.arm, args=(lambda: None, "F12"))
        arm_thread.start()
        assert entered_peek.wait(timeout=2.0)
        # Disarm before PeekMessageW returns and before RegisterHotKey runs
        ks.disarm()
        release_peek.set()
        arm_thread.join(timeout=2.0)

    fake_user32.PostThreadMessageW.assert_not_called()
    fake_user32.RegisterHotKey.assert_not_called()
    assert ks._thread_id is None
    assert ks._thread is None


def test_kill_switch_logs_warning_and_clears_thread_id_on_register_failure(caplog):
    ks = KillSwitch()
    fake_user32 = MagicMock()
    fake_user32.PeekMessageW.return_value = 0
    fake_user32.RegisterHotKey.return_value = 0

    with (
        caplog.at_level(logging.WARNING, logger="open_skydive.driver.win32_input"),
        patch("open_skydive.driver.win32_input._user32", return_value=fake_user32),
    ):
        ks.arm(lambda: None, "F12")
        if ks._thread is not None:
            ks._thread.join(timeout=2.0)

    fake_user32.RegisterHotKey.assert_called_once()
    fake_user32.UnregisterHotKey.assert_not_called()
    assert ks._thread_id is None
    assert ks._thread is None
    assert any("F12" in rec.message for rec in caplog.records)


def test_resolve_windows_app_handles_websites_and_domains():
    from open_skydive.driver.windows import _resolve_windows_app

    uri, parts = _resolve_windows_app("youtube")
    assert uri == "https://www.youtube.com" and parts is None

    uri2, parts2 = _resolve_windows_app("youtube.com")
    assert uri2 == "https://youtube.com" and parts2 is None

    uri3, parts3 = _resolve_windows_app("notepad.exe")
    assert uri3 is None and parts3 == ["notepad.exe"]


def test_extract_interactive_elements_fails_closed_when_is_password_raises():
    class _BrokenRect:
        left, top, right, bottom = 10, 10, 120, 40

    class _FlakyEdit:
        IsOffscreen = False
        ControlTypeName = "EditControl"
        Name = "Secret"
        BoundingRectangle = _BrokenRect()
        IsEnabled = True
        HasKeyboardFocus = False
        get_value_called = False

        @property
        def IsPassword(self):
            raise RuntimeError("COM error")

        def GetValuePattern(self):
            self.get_value_called = True
            return MagicMock(Value="super-secret-value")

        def GetChildren(self):
            return []

    flaky = _FlakyEdit()
    fake_auto = MagicMock()
    fake_auto.UIAutomationInitializerInThread.return_value.__enter__ = lambda _s: None
    fake_auto.UIAutomationInitializerInThread.return_value.__exit__ = lambda *_a: False
    fake_auto.ControlFromHandle.return_value = flaky

    with patch.dict("sys.modules", {"uiautomation": fake_auto}):
        elements = win32_uia.extract_interactive_elements(12345, max_nodes=10)

    assert len(elements) == 1
    assert elements[0].is_password is True
    assert elements[0].value == ""
    assert flaky.get_value_called is False


def test_parse_hotkey_vks_supports_media_and_volume_keys():
    assert parse_hotkey_vks(["media_play_pause"]) == [0xB3]
    assert parse_hotkey_vks(["volume_up"]) == [0xAF]
    assert parse_hotkey_vks(["volume_mute"]) == [0xAD]


def test_resolve_start_app_exact_fuzzy_and_launch_spec(tmp_path):
    from open_skydive.driver import windows

    fake_exe = tmp_path / "MyTool.exe"
    fake_exe.write_bytes(b"")
    fake_catalog = {
        "spotify": ("Spotify", "open.spotify.com-D55111A4_nwqr74yvdh6rj!App"),
        "whatsapp": ("WhatsApp", "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"),
        "codeblocks": ("CodeBlocks", str(fake_exe)),
    }
    with patch("open_skydive.driver.windows._load_start_apps", return_value=fake_catalog):
        assert windows.resolve_start_app("spotify") == ("Spotify", "open.spotify.com-D55111A4_nwqr74yvdh6rj!App")
        assert windows.resolve_start_app("Spotfy") == ("Spotify", "open.spotify.com-D55111A4_nwqr74yvdh6rj!App")
        assert windows._launch_spec_for_appid("open.spotify.com-D55111A4_nwqr74yvdh6rj!App") == (
            None,
            ["explorer.exe", r"shell:AppsFolder\open.spotify.com-D55111A4_nwqr74yvdh6rj!App"],
        )
        assert windows._launch_spec_for_appid(str(fake_exe)) == (None, [str(fake_exe)])

        driver = WindowsDriver(init_dpi=False)
        with patch("open_skydive.driver.windows.subprocess.Popen") as mock_popen:
            driver.execute(Action(type="open_app", app="spotify"), [])
        mock_popen.assert_called_once_with(
            ["explorer.exe", r"shell:AppsFolder\open.spotify.com-D55111A4_nwqr74yvdh6rj!App"],
            shell=False,
        )


def test_find_desktop_window_process_name_zero_width_and_observe_skips_overlay():
    from open_skydive.models import WindowInfo

    ag = WindowInfo(101, "Skydiving Simulation Idea...", "Antigravity.exe", Rect(0, 0, 1920, 1080))
    edge = WindowInfo(202, "(1) YouTube - Microsoft\u200b Edge", "msedge.exe", Rect(0, 0, 1920, 1080))
    comp = WindowInfo(303, "Companion", "companion-island.exe", Rect(528, 0, 1008, 640))

    assert win32_uia.is_overlay_window(comp) is True
    assert win32_uia.is_overlay_window(ag) is False
    assert win32_uia.find_desktop_window("Antigravity", windows=[ag, edge]) == ag
    assert win32_uia.find_desktop_window("Integriti", windows=[ag, edge]) == ag
    assert win32_uia.find_desktop_window("Microsoft Edge", windows=[ag, edge]) == edge

    driver = WindowsDriver(init_dpi=False)
    with (
        patch("open_skydive.driver.windows.win32_uia.get_active_window_info", return_value=comp),
        patch("open_skydive.driver.windows.win32_uia.get_top_desktop_window_info", return_value=edge),
        patch("open_skydive.driver.windows.win32_uia.extract_interactive_elements", return_value=[]) as mock_ext,
        patch("open_skydive.driver.windows.win32_ocr.extract_ocr_elements", return_value=[]),
        patch("open_skydive.driver.windows.win32_uia.minimize_window") as mock_min,
        patch("open_skydive.driver.windows.win32_uia.maximize_window") as mock_max,
        patch.object(driver, "_try_rust_observe", return_value=None),
    ):
        obs = driver.observe(include_screenshot=False)
        assert obs.window == edge
        mock_ext.assert_called_once_with(202, max_nodes=120)
        driver.execute(Action(type="minimize_window", window_title="Antigravity"), [])
        driver.execute(Action(type="maximize_window", window_title="Microsoft Edge"), [])
        mock_min.assert_called_once_with("Antigravity")
        mock_max.assert_called_once_with("Microsoft Edge")


def test_agent_cursor_overlay_renders_black_pointer_and_ripple():
    from open_skydive.ui.target_overlay import CURSOR_H, CURSOR_W, TargetOverlay, render_agent_cursor_frame

    idle_buf = render_agent_cursor_frame(ripple_progress=None, opacity=1.0)
    assert len(idle_buf) == CURSOR_W * CURSOR_H * 4
    # Must contain visible pixels (non-zero alpha).
    assert any(idle_buf[i + 3] > 200 for i in range(0, len(idle_buf), 4))

    ripple_buf = render_agent_cursor_frame(ripple_progress=0.4, opacity=1.0)
    assert len(ripple_buf) == CURSOR_W * CURSOR_H * 4
    assert ripple_buf != idle_buf

    overlay = TargetOverlay()
    overlay.fade_out(delay_s=0.0)
    overlay.close()


def test_win32_ocr_find_text_match_prefers_standalone_and_supports_phrases():
    from open_skydive.driver.win32_ocr import OcrWord, find_text_match, group_words_into_elements

    words = [
        OcrWord("Watch", Rect(200, 50, 250, 70), line=0),
        OcrWord("reels", Rect(256, 50, 295, 70), line=0),
        OcrWord("now", Rect(301, 50, 335, 70), line=0),
        OcrWord("Reels", Rect(20, 220, 75, 244), line=1),
        OcrWord("Sign", Rect(900, 20, 940, 40), line=2),
        OcrWord("in", Rect(946, 20, 965, 40), line=2),
    ]
    hit = find_text_match(words, "reels")
    assert hit == ("Reels", Rect(20, 220, 75, 244))

    phrase = find_text_match(words, "sign in")
    assert phrase == ("Sign in", Rect(900, 20, 965, 40))

    fuzzy = find_text_match(words, "reals")
    assert fuzzy == ("Reels", Rect(20, 220, 75, 244))

    grouped = group_words_into_elements(
        [
            OcrWord("Home", Rect(10, 10, 50, 26), line=0),
            OcrWord("Explore", Rect(160, 10, 220, 26), line=0),
        ]
    )
    assert [g.name for g in grouped] == ["Home", "Explore"]


def test_win32_ocr_parse_json_scales_coordinates_to_physical_screen():
    import json
    from open_skydive.driver.win32_ocr import _parse_ocr_json

    raw = json.dumps([{"t": "Reels", "x": 100, "y": 50, "w": 40, "h": 20, "l": 1}])
    words = _parse_ocr_json(raw, offset_x=10, offset_y=20, scale_x=1.5, scale_y=1.25)
    assert len(words) == 1
    assert words[0].text == "Reels"
    assert words[0].rect == Rect(left=160, top=82, right=220, bottom=107)


def test_live_screen_cache_hit_invalidation_and_privacy_shield():
    from unittest.mock import MagicMock, patch

    from open_skydive.driver.live_screen import LiveScreenCache
    from open_skydive.driver.win32_ocr import OcrWord
    from open_skydive.driver.windows import WindowsDriver
    from open_skydive.models import Action, UIElement, WindowInfo

    edge = WindowInfo(101, "Instagram - Microsoft Edge", "msedge.exe", Rect(0, 0, 1200, 800))
    el = UIElement(1, "Button", "Reels", Rect(40, 200, 120, 240))
    ocr_words = [OcrWord("Reels", Rect(40, 200, 120, 240), line=0)]
    shield = MagicMock()
    shield.is_window_blocked.return_value = None

    cache = LiveScreenCache(shield=shield)
    with (
        patch("open_skydive.driver.live_screen.sys.platform", "win32"),
        patch("open_skydive.driver.live_screen.win32_uia.get_top_desktop_window_info", return_value=edge),
        patch("open_skydive.driver.live_screen.win32_uia.extract_interactive_elements", return_value=[el]) as mock_uia,
        patch("open_skydive.driver.live_screen.win32_ocr.ocr_window", return_value=ocr_words) as mock_ocr,
    ):
        snap = cache.capture_once()
        assert snap is not None
        assert len(snap.elements) == 1
        assert snap.ocr_words == ocr_words
        assert mock_uia.call_count == 1
        assert mock_ocr.call_count == 1

    # Fresh cache hit works; title change misses cleanly.
    assert cache.get_fresh(101, "Instagram - Microsoft Edge", edge.rect) is not None
    assert cache.get_fresh(101, "Other tab - Microsoft Edge", edge.rect) is None

    # WindowsDriver.observe() reuses cache without calling UIA again.
    on_click = MagicMock()
    on_hover = MagicMock()
    drv = WindowsDriver(on_before_pointer=on_click, on_before_hover=on_hover, init_dpi=False, live_cache=cache)
    with (
        patch("open_skydive.driver.windows.win32_uia.get_active_window_info", return_value=edge),
        patch("open_skydive.driver.windows.win32_uia.extract_interactive_elements") as mock_drv_uia,
    ):
        obs = drv.observe(include_screenshot=False)
        assert len(obs.elements) == 1 and obs.elements[0].name == "Reels"
        mock_drv_uia.assert_not_called()

    # Hover invokes on_before_hover (not click ripple) and invalidates cache.
    with patch("open_skydive.driver.windows.win32_input.mouse_move"):
        drv.execute(Action(type="hover", x=300, y=300), [])
    on_hover.assert_called_once_with(300, 300)
    on_click.assert_not_called()
    assert cache.get_fresh(101, "Instagram - Microsoft Edge", edge.rect) is None

    # PrivacyShield blocked window refuses caching and returns None.
    shield.is_window_blocked.return_value = "Blocked process: keepass.exe"
    with (
        patch("open_skydive.driver.live_screen.win32_uia.get_top_desktop_window_info", return_value=edge),
        patch("open_skydive.driver.live_screen.win32_uia.extract_interactive_elements") as mock_uia2,
    ):
        assert cache.capture_once() is None
        mock_uia2.assert_not_called()
