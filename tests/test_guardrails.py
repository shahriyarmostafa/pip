from open_skydive.guardrails import evaluate_batch
from open_skydive.models import Action, Rect, UIElement


def test_prompt_injection_shell_and_win_r_always_require_confirm():
    win_r = evaluate_batch([Action(type="hotkey", keys=["win", "r"])], [], model_requires_confirm=False)
    assert win_r.requires_confirm is True
    assert win_r.reasons

    ps = evaluate_batch([Action(type="open_app", app="powershell.exe -enc AAA")], [], model_requires_confirm=False)
    assert ps.requires_confirm is True

    args = evaluate_batch([Action(type="open_app", app="notepad.exe /c whoami")], [], model_requires_confirm=False)
    assert args.requires_confirm is True


def test_risky_target_labels_trigger_confirm():
    els = [UIElement(1, "Button", "Delete account", Rect(0, 0, 50, 20))]
    res = evaluate_batch([Action(type="click", target_id=1)], els, model_requires_confirm=False)
    assert res.requires_confirm is True

    els2 = [UIElement(2, "Button", "Send Email", Rect(0, 0, 50, 20))]
    assert evaluate_batch([Action(type="click", target_id=2)], els2, False).requires_confirm is True


def test_benign_gui_click_passes_without_confirm():
    els = [UIElement(1, "Button", "Save", Rect(0, 0, 50, 20))]
    res = evaluate_batch([Action(type="click", target_id=1)], els, model_requires_confirm=False)
    assert res.requires_confirm is False
    assert res.hard_block is False


def test_confirm_gate_disabled_still_flags_shell_hard_block():
    res = evaluate_batch([Action(type="open_app", app="cmd.exe")], [], False, confirm_gate_enabled=False)
    assert res.requires_confirm is True


def test_dangerous_hotkeys_and_model_flag_and_click_variants():
    for keys in (["Ctrl", "Alt", "Delete"], ["Alt", "F4"], ["Shift", "Delete"]):
        res = evaluate_batch([Action(type="hotkey", keys=keys)], [], model_requires_confirm=False, confirm_gate_enabled=False)
        assert res.requires_confirm is True
        assert res.reasons

    model_flagged = evaluate_batch([Action(type="wait", seconds=0.5)], [], model_requires_confirm=True)
    assert model_flagged.requires_confirm is True

    els = [UIElement(3, "Button", "Purchase now", Rect(0, 0, 50, 20))]
    dbl = evaluate_batch([Action(type="double_click", target_id=3)], els, model_requires_confirm=False)
    assert dbl.requires_confirm is True


def test_benign_open_app_without_args_passes():
    assert evaluate_batch([Action(type="open_app", app="notepad.exe")], [], False).requires_confirm is False
    assert evaluate_batch([Action(type="open_app", app='"C:\\Program Files\\App\\app.exe"')], [], False).requires_confirm is False


def test_shell_script_extensions_and_env_var_shells_require_confirm():
    for app in (
        "C:\\temp\\payload.ps1",
        "setup.bat",
        "runner.cmd",
        "legacy.com",
        "script.vbs",
        "dropper.js",
        "evil.hta",
        "%COMSPEC%",
        "%SystemRoot%\\System32\\cmd.exe",
    ):
        res = evaluate_batch([Action(type="open_app", app=app)], [], False, confirm_gate_enabled=False)
        assert res.requires_confirm is True, f"Expected confirm for {app}"
        assert res.reasons


def test_hotkey_aliases_and_supersets_require_confirm():
    for keys in (
        ["lalt", "f4"],
        ["menu", "f4"],
        ["lshift", "delete"],
        ["win", "r", "enter"],
    ):
        res = evaluate_batch(
            [Action(type="hotkey", keys=keys)],
            [],
            model_requires_confirm=False,
            confirm_gate_enabled=False,
        )
        assert res.requires_confirm is True, f"Expected confirm for {keys}"
        assert res.reasons


def test_close_window_requires_confirm_when_gate_enabled():
    res = evaluate_batch([Action(type="close_window", window_title="Edge")], [], model_requires_confirm=False)
    assert res.requires_confirm is True
    assert any("window" in r.lower() for r in res.reasons)

