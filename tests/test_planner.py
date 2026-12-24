"""Tests for the hybrid UIA/vision planner and strict JSON batch parser."""

from __future__ import annotations

import base64

import pytest

from open_skydive.config import load_config
from open_skydive.models import Observation, Rect, UIElement, WindowInfo
from open_skydive.planner import (
    build_messages,
    parse_plan_response,
    should_escalate_to_vision,
)
from open_skydive.privacy import PrivacyShield


def _obs(node_count: int, img: bytes | None = None, title: str = "App") -> Observation:
    els = [
        UIElement(i, "Button", f"Btn {i}", Rect(0, i * 10, 40, i * 10 + 10))
        for i in range(1, node_count + 1)
    ]
    return Observation(
        WindowInfo(1, title, "app.exe", Rect(0, 0, 800, 600)),
        els,
        image_jpeg=img,
    )


def test_should_escalate_to_vision_triggers_and_respects_text_only():
    assert should_escalate_to_vision(_obs(12), "click save") is False
    assert should_escalate_to_vision(_obs(3), "click save") is True
    assert should_escalate_to_vision(_obs(12), "what does this chart show?") is True
    assert should_escalate_to_vision(_obs(12), "click the red icon") is True
    assert should_escalate_to_vision(_obs(12), "open outlook") is False
    assert should_escalate_to_vision(_obs(12), "click save", last_batch_no_change=True) is True
    assert should_escalate_to_vision(_obs(2), "what color is it?", vision_enabled=False) is False
    assert should_escalate_to_vision(_obs(12), "click save", last_batch_no_change=True, vision_enabled=False) is False


def test_build_messages_redacts_and_attaches_image_only_in_vision_mode(tmp_path):
    shield = PrivacyShield(load_config(tmp_path), api_key="sk-or-secret-key")
    obs = _obs(2, img=b"\xff\xd8\xff\xd9", title="Doc - sk-or-secret-key")
    obs.elements[0] = UIElement(1, "Edit", "API", Rect(0, 10, 40, 20), value="token=sk-or-secret-key")
    obs.elements[1] = UIElement(2, "Edit", "Pass", Rect(0, 20, 40, 30), value="hunter2", is_password=True)

    history = [
        {"role": "user", "content": "previous sk-or-secret-key"},
        {"role": "assistant", "content": '{"thought":"ok ghp_1234567890abcdef"}'},
    ]

    msgs_text = build_messages(
        "save sk-or-secret-key",
        obs,
        history,
        shield,
        use_vision=False,
        last_feedback="failed with ghp_1234567890abcdef",
    )
    assert msgs_text[0]["role"] == "system"
    assert isinstance(msgs_text[-1]["content"], str)
    joined_text = "\n".join(str(m["content"]) for m in msgs_text)
    assert "sk-or-secret-key" not in joined_text
    assert "ghp_1234567890abcdef" not in joined_text
    assert "hunter2" not in joined_text
    # Caller's history list should not be mutated
    assert "sk-or-secret-key" in history[0]["content"]

    msgs_vis = build_messages("save", obs, [], shield, use_vision=True)
    assert isinstance(msgs_vis[-1]["content"], list)
    image_parts = [part for part in msgs_vis[-1]["content"] if part.get("type") == "image_url"]
    assert len(image_parts) == 1
    expected_b64 = base64.b64encode(b"\xff\xd8\xff\xd9").decode("ascii")
    assert image_parts[0]["image_url"]["url"] == f"data:image/jpeg;base64,{expected_b64}"

    # When use_vision=True but no screenshot was captured, fall back cleanly to text content
    obs_no_img = _obs(2, img=None)
    msgs_no_img = build_messages("save", obs_no_img, [], shield, use_vision=True)
    assert isinstance(msgs_no_img[-1]["content"], str)


def test_parse_plan_response_strips_fences_and_caps_actions():
    raw = (
        "```json\n"
        '{"thought":"ok","speak":"clicking","requires_confirm":false,'
        '"actions":['
        '{"type":"click","target_id":1},'
        '{"type":"click","target_id":2},'
        '{"type":"click","target_id":3},'
        '{"type":"click","target_id":4},'
        '{"type":"click","target_id":5},'
        '{"type":"click","target_id":6}'
        '],"done":false}\n'
        "```"
    )
    plan = parse_plan_response(raw, max_actions=5)
    assert len(plan.actions) == 5
    assert [a.target_id for a in plan.actions] == [1, 2, 3, 4, 5]
    assert plan.thought == "ok"
    assert plan.speak == "clicking"
    assert plan.requires_confirm is False
    assert plan.done is False

    plain_fenced = '```\n{"actions":[{"type":"done","message":"finished"}],"done":true}\n```'
    done_plan = parse_plan_response(plain_fenced)
    assert done_plan.done is True
    assert done_plan.actions[0].type == "done"
    assert done_plan.actions[0].message == "finished"


def test_parse_plan_response_rejects_bad_json_and_unknown_action():
    with pytest.raises(ValueError):
        parse_plan_response("not json at all")
    with pytest.raises(ValueError):
        parse_plan_response("[]")
    with pytest.raises(ValueError):
        parse_plan_response('{"thought":"missing actions"}')
    with pytest.raises(ValueError):
        parse_plan_response('{"actions":[{"type":"exec_bash","text":"rm -rf /"}]}')


def test_parse_plan_response_coerces_numeric_strings_and_rejects_bad_strings():
    plan = parse_plan_response(
        '{"thought":"ok","speak":"","requires_confirm":false,'
        '"actions":[{"type":"click","target_id":"3"},{"type":"wait","seconds":"1.5"}],"done":false}'
    )
    assert plan.actions[0].target_id == 3
    assert plan.actions[1].seconds == 1.5

    with pytest.raises(ValueError):
        parse_plan_response('{"actions":[{"type":"click","target_id":"abc"}]}')
    with pytest.raises(ValueError):
        parse_plan_response(
            '{"actions":['
            '{"type":"click","target_id":1},'
            '{"type":"click","target_id":2},'
            '{"type":"click","target_id":3},'
            '{"type":"click","target_id":4},'
            '{"type":"click","target_id":5},'
            '{"type":"exec_bash","text":"bad"}'
            ']}'
        )
    with pytest.raises(ValueError):
        parse_plan_response('{"actions":[{"type":"click","target_id":"not-an-int"}]}')
    with pytest.raises(ValueError):
        parse_plan_response('{"actions":[{"type":"hotkey","keys":"ctrl+c"}]}')


def test_should_not_escalate_to_vision_for_open_skydive_hud_on_non_visual_goal():
    from open_skydive.models import Observation, Rect, WindowInfo
    from open_skydive.planner import should_escalate_to_vision

    hud_obs = Observation(
        window=WindowInfo(1, "Open Skydive", "python.exe", Rect(0, 0, 494, 420)),
        elements=[],
    )
    assert should_escalate_to_vision(hud_obs, "open notepad") is False
    assert should_escalate_to_vision(hud_obs, "what colors are on screen?") is True
    assert should_escalate_to_vision(hud_obs, "open notepad", last_batch_no_change=True) is True
