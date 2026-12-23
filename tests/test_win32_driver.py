"""Unit tests for PlatformDriver ABC and Windows driver pure helpers."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from open_skydive.driver.base import PlatformDriver
from open_skydive.driver.win32_capture import compute_image_hash, downscale_and_encode_som
from open_skydive.driver.win32_input import (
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
    ):
        obs = driver.observe(include_screenshot=False)

    assert obs.used_vision is False
    assert obs.image_jpeg is None
    assert obs.elements == [fake_el]
    mock_cap.assert_not_called()
