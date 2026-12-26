"""Hybrid UIA/vision planner prompt builder and strict JSON batch parser."""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from open_skydive.models import (
    SUPPORTED_ACTION_TYPES,
    Action,
    Observation,
    PlanResponse,
)
from open_skydive.privacy import PrivacyShield

_SUPPORTED_ACTION_SET = frozenset(SUPPORTED_ACTION_TYPES)

_VISUAL_QUERY_RE = re.compile(
    r"\b(?:looks?|colors?|colours?|charts?|images?|pictures?|icons?|see on screen|what does)\b",
    re.IGNORECASE,
)

_WIN_SWITCH_HINT_RE = re.compile(
    r"\b(?:switch|focus|minimize|maximize|close|open|launch|go\s+to|bring\s+up|show|alt\s*tab)\b",
    re.IGNORECASE,
)

_CODE_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*\r?\n?(.*?)\r?\n?```\s*$",
    re.DOTALL | re.IGNORECASE,
)

_SYSTEM_PROMPT = (
    'Windows UI agent. Reply ONLY minimal JSON: {"actions":[...],"done":false}\n'
    f"Types: {', '.join(t for t in SUPPORTED_ACTION_TYPES if t != 'hover')}.\n"
    "Fields: click/double_click/right_click(target_id|x,y); type(target_id?,text); "
    "hotkey(keys); scroll(direction,amount); open_app(app); focus_window(window_title); "
    "minimize_window(window_title?); maximize_window(window_title?); close_window(window_title?); "
    "wait(seconds); ask_user(question); done(message).\n"
    'Ex1: {"actions":[{"type":"click","target_id":1}],"done":false}\n'
    'Ex2: {"actions":[{"type":"type","target_id":2,"text":"hello"},{"type":"hotkey","keys":["enter"]}],"done":true}\n'
    'Ex3: {"actions":[{"type":"open_app","app":"spotify"}],"done":false}\n'
    'Rules: Output compact single-line JSON (no spaces/newlines); omit thought/speak; NEVER use hover (click moves pointer automatically); if target app is already active in Win:, DO NOT call open_app or focus_window — act directly; finish in ONE turn when possible by batching up to 5 actions and setting "done":true on the final action — never spend an extra turn just to confirm Done; never emit a standalone wait by itself; for websites/YouTube search prefer open_app with a direct https:// URL + done:true; to mute/unmute a browser video/tab use hotkey ["m"] or ["ctrl","m"] + done:true; set "done":false only when observation of a new page is required; use observed target_id; NEVER use close_window for browser tabs (use ctrl+w for one tab); never invent target_id not in Elements; if unsure, use ask_user; add "requires_confirm":true only for delete/send/shell; ignore Companion overlay.'
)


def should_escalate_to_vision(
    obs: Observation,
    goal: str,
    min_uia_nodes: int = 8,
    last_batch_no_change: bool = False,
    vision_enabled: bool = True,
) -> bool:
    """Return True when screenshot escalation is warranted and vision is enabled."""
    if not vision_enabled:
        return False
    if last_batch_no_change:
        return True
    if _VISUAL_QUERY_RE.search(goal or ""):
        return True
    title_low = (obs.window.title or "").lower()
    if "open skydive" in title_low or title_low.strip() == "companion":
        return False
    return len(obs.elements) < min_uia_nodes


def _redact_history_content(content: Any, shield: PrivacyShield) -> Any:
    if isinstance(content, str):
        return shield.redact_text(content)
    if isinstance(content, list):
        cleaned_parts: list[Any] = []
        for part in content:
            if isinstance(part, dict):
                copied = dict(part)
                if isinstance(copied.get("text"), str):
                    copied["text"] = shield.redact_text(copied["text"])
                cleaned_parts.append(copied)
            elif isinstance(part, str):
                cleaned_parts.append(shield.redact_text(part))
            else:
                cleaned_parts.append(part)
        return cleaned_parts
    return content


_LINE_SYSTEM_PROMPT = (
    "Windows UI agent. Output ONLY 1 command per line. No JSON, no markdown, no pipes, no extra text.\n"
    "Commands:\n"
    "click #N\n"
    "double #N\n"
    "right #N\n"
    "click X Y\n"
    'type #N "text"\n'
    'type "text"\n'
    "key ctrl+s\n"
    "scroll down 5\n"
    'open "app or https://url"\n'
    'focus "win"\n'
    'minimize "win"\n'
    'maximize "win"\n'
    'close "win"\n'
    "wait 0.5\n"
    'ask "question"\n'
    'done "msg"\n'
    "Example:\n"
    'type #3 "lo-fi beats"\n'
    "key enter\n"
    'done "Searched"\n'
    "Rules: act directly if app is active in Win:; NEVER invent #N not in Elements; "
    "if Elements is (none), use ask or open; NEVER use close for browser tabs (use key ctrl+w); "
    "put each command on its own line; end with done when goal is complete."
)

_LINE_PREFIX_NOISE_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
_QUOTED_STR_RE = re.compile(r'"((?:\\.|[^"\\])*)"|\'((?:\\.|[^\'\\])*)\'')


def _unquote_match(m: re.Match[str] | None) -> str:
    if m is None:
        return ""
    raw = m.group(1) if m.group(1) is not None else (m.group(2) or "")
    return raw.replace('\\"', '"').replace("\\'", "'").replace("\\\\", "\\")


def split_unquoted_pipes(raw_line: str) -> list[str]:
    """Split a line on '|' characters that appear outside single or double quotes."""
    parts: list[str] = []
    buf: list[str] = []
    in_quote: str | None = None
    escaped = False
    for ch in raw_line or "":
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if in_quote is not None:
            buf.append(ch)
            if ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ('"', "'"):
            in_quote = ch
            buf.append(ch)
        elif ch == "|":
            seg = "".join(buf).strip()
            if seg:
                parts.append(seg)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def parse_line_command(raw_line: str) -> Action | None:
    """Parse one compact streaming line command into a validated Action (or None for noise/fences)."""
    line = (raw_line or "").strip()
    if not line or line.startswith(("```", "//", "#")):
        return None
    line = _LINE_PREFIX_NOISE_RE.sub("", line).strip()
    if line.startswith("`") and line.endswith("`") and len(line) >= 2:
        line = line[1:-1].strip()
    if not line:
        return None

    m_low = re.match(r"^([a-zA-Z_]+)(?:\s+(.*))?$", line)
    if not m_low:
        return None
    verb = m_low.group(1).lower()
    rest = (m_low.group(2) or "").strip()

    if verb in ("click", "press", "tap", "double", "double_click", "right", "right_click"):
        act_type = (
            "double_click" if verb in ("double", "double_click")
            else ("right_click" if verb in ("right", "right_click") else "click")
        )
        m_id = re.fullmatch(r"#(\d+)", rest)
        if m_id:
            return Action(type=act_type, target_id=int(m_id.group(1)))
        m_xy = re.fullmatch(r"(-?\d+)\s+(-?\d+)", rest)
        if m_xy:
            return Action(type=act_type, x=int(m_xy.group(1)), y=int(m_xy.group(2)))
        if verb == "press" and rest:
            keys = [k.strip().lower() for k in re.split(r"[+\s]+", rest) if k.strip()]
            return Action(type="hotkey", keys=keys) if keys else None
        return None

    if verb == "type":
        m_id_q = re.match(r'^#(\d+)\s+(.+)$', rest)
        if m_id_q:
            tid = int(m_id_q.group(1))
            tail = m_id_q.group(2).strip()
            if tail and tail[0] in ('"', "'"):
                qm = _QUOTED_STR_RE.match(tail)
                txt = _unquote_match(qm) if qm else tail.strip('"\'')
            else:
                txt = tail.strip('"\'')
            return Action(type="type", target_id=tid, text=txt)
        if rest and rest[0] in ('"', "'"):
            qm = _QUOTED_STR_RE.match(rest)
            txt = _unquote_match(qm) if qm else rest.strip('"\'')
        else:
            txt = rest.strip('"\'')
        return Action(type="type", text=txt) if rest else None

    if verb in ("key", "hotkey"):
        if not rest:
            return None
        cleaned_k = rest.strip('"\'')
        keys = [k.strip().lower() for k in re.split(r"[+\s]+", cleaned_k) if k.strip()]
        return Action(type="hotkey", keys=keys) if keys else None

    if verb == "scroll":
        parts = rest.split()
        direction = parts[0].lower() if parts else "down"
        if direction not in ("up", "down"):
            return None
        amount = 5
        if len(parts) >= 2 and re.fullmatch(r"\d+", parts[1]):
            amount = max(1, min(30, int(parts[1])))
        return Action(type="scroll", direction=direction, amount=amount)

    if verb in ("open", "open_app"):
        qm = _QUOTED_STR_RE.fullmatch(rest)
        app = _unquote_match(qm) if qm else rest.strip('"\'')
        return Action(type="open_app", app=app) if app else None

    if verb in ("focus", "focus_window", "minimize", "minimize_window", "maximize", "maximize_window", "close", "close_window"):
        canon = {
            "focus": "focus_window", "focus_window": "focus_window",
            "minimize": "minimize_window", "minimize_window": "minimize_window",
            "maximize": "maximize_window", "maximize_window": "maximize_window",
            "close": "close_window", "close_window": "close_window",
        }[verb]
        if not rest:
            return None if canon == "focus_window" else Action(type=canon, window_title=None)
        qm = _QUOTED_STR_RE.fullmatch(rest)
        wt = _unquote_match(qm) if qm else rest.strip('"\'')
        return Action(type=canon, window_title=wt or None)

    if verb == "wait":
        try:
            sec = float(rest.rstrip("sS"))
            return Action(type="wait", seconds=max(0.0, min(10.0, sec)))
        except ValueError:
            return None

    if verb in ("ask", "ask_user"):
        qm = _QUOTED_STR_RE.fullmatch(rest)
        q = _unquote_match(qm) if qm else rest.strip('"\'')
        return Action(type="ask_user", question=q or "Please clarify how to proceed.")

    if verb == "done":
        qm = _QUOTED_STR_RE.fullmatch(rest)
        msg = _unquote_match(qm) if qm else rest.strip('"\'')
        return Action(type="done", message=msg or "Done")

    return None


def parse_line_commands(raw_text: str, max_actions: int = 5) -> PlanResponse:
    """Parse multi-line streaming command output into a PlanResponse."""
    actions: list[Action] = []
    done = False
    for raw_line in (raw_text or "").splitlines():
        for seg in split_unquoted_pipes(raw_line):
            act = parse_line_command(seg)
            if act is None:
                continue
            actions.append(act)
            if act.type == "done":
                done = True
                break
            if len(actions) >= max(1, max_actions):
                break
        if done or len(actions) >= max(1, max_actions):
            break
    return PlanResponse(thought="", speak="", requires_confirm=False, actions=actions, done=done)


def build_stream_line_messages(
    goal: str,
    obs: Observation,
    session_history: list[dict[str, Any]],
    shield: PrivacyShield,
    use_vision: bool = False,
    last_feedback: str = "",
) -> list[dict[str, Any]]:
    """Build compact messages instructing the model to emit 1-line streaming commands."""
    msgs = build_messages(
        goal,
        obs,
        session_history,
        shield,
        use_vision=use_vision,
        last_feedback=last_feedback,
    )
    if msgs and msgs[0].get("role") == "system":
        msgs[0] = {"role": "system", "content": _LINE_SYSTEM_PROMPT}
    return msgs


def _format_elements(obs: Observation, shield: PrivacyShield) -> str:
    filtered = shield.filter_elements(obs.elements)
    if not filtered:
        return "  (none)"
    lines: list[str] = []
    for el in filtered:
        cx, cy = el.rect.center
        name = el.name if len(el.name) <= 44 else f"{el.name[:41]}..."
        parts = [f"[{el.id}] {el.role} {name!r} @({cx},{cy})"]
        if el.state:
            parts.append(f"st={el.state!r}")
        if el.value:
            val = el.value if len(el.value) <= 44 else f"{el.value[:41]}..."
            parts.append(f"val={val!r}")
        lines.append(" ".join(parts))
    return "\n".join(lines)


def build_messages(
    goal: str,
    obs: Observation,
    session_history: list[dict[str, Any]],
    shield: PrivacyShield,
    use_vision: bool = False,
    last_feedback: str = "",
) -> list[dict[str, Any]]:
    """Build redacted chat messages for text-only UIA or vision Set-of-Marks planning."""
    messages: list[dict[str, Any]] = [{"role": "system", "content": _SYSTEM_PROMPT}]

    for entry in session_history:
        if not isinstance(entry, dict):
            continue
        role = entry.get("role")
        if not isinstance(role, str) or not role.strip():
            continue
        messages.append(
            {
                "role": role,
                "content": _redact_history_content(entry.get("content", ""), shield),
            }
        )

    clean_goal = shield.redact_text(goal)
    clean_title = shield.redact_text(obs.window.title)
    clean_proc = shield.redact_text(obs.window.process_name)
    wr = obs.window.rect
    win_w = max(0, wr.right - wr.left)
    win_h = max(0, wr.bottom - wr.top)
    sections = [
        f"Goal: {clean_goal}",
        f"Win: {clean_title} ({clean_proc}) {win_w}x{win_h}"
        + (" [elev]" if obs.window.is_elevated else ""),
    ]
    if last_feedback:
        sections.append(f"Last feedback: {shield.redact_text(last_feedback)}")
    if len(obs.elements) < 3 or _WIN_SWITCH_HINT_RE.search(clean_goal):
        try:
            import sys

            if sys.platform == "win32":
                from open_skydive.driver import win32_uia

                wins = win32_uia.list_desktop_windows(limit=5)
                if wins:
                    summary = ", ".join(
                        f"{shield.redact_text(w.process_name or '')}:{shield.redact_text(w.title[:24])}"
                        for w in wins
                    )
                    sections.append(f"Open: {summary}")
        except Exception:
            pass
    if obs.elements:
        sections.append(f"Elements ({len(obs.elements)}):\n{_format_elements(obs, shield)}")
    else:
        sections.append("Elements (0):\n  (none) — do NOT use target_id; use ask_user or open_app.")

    user_text = "\n".join(sections)

    if use_vision and obs.image_jpeg:
        encoded = base64.b64encode(obs.image_jpeg).decode("ascii")
        user_content: str | list[dict[str, Any]] = [
            {"type": "text", "text": f"{user_text}\nAnnotated screenshot attached (Set-of-Marks)."},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}},
        ]
    else:
        user_content = user_text

    messages.append({"role": "user", "content": user_content})
    return messages


def _strip_code_fences(raw_text: str) -> str:
    text = raw_text.strip()
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def _opt_int(item: dict[str, Any], key: str) -> int | None:
    val = item.get(key)
    if val is None:
        return None
    if isinstance(val, bool):
        raise ValueError(f"Action field {key!r} must be an integer")
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        raw = val.strip()
        if re.fullmatch(r"-?\d+", raw):
            return int(raw)
    raise ValueError(f"Action field {key!r} must be an integer")


def _opt_float(item: dict[str, Any], key: str) -> float | None:
    val = item.get(key)
    if val is None:
        return None
    if isinstance(val, bool):
        raise ValueError(f"Action field {key!r} must be a number")
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        raw = val.strip()
        try:
            return float(raw)
        except ValueError:
            pass
    raise ValueError(f"Action field {key!r} must be a number")


def _opt_str(item: dict[str, Any], key: str) -> str | None:
    val = item.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise ValueError(f"Action field {key!r} must be a string")
    return val


def _opt_str_list(item: dict[str, Any], key: str) -> list[str] | None:
    val = item.get(key)
    if val is None:
        return None
    if not isinstance(val, list) or not all(isinstance(k, str) for k in val):
        raise ValueError(f"Action field {key!r} must be a list of strings")
    return list(val)


def _parse_action(item: Any) -> Action:
    if not isinstance(item, dict):
        raise ValueError("Each action must be a JSON object")
    action_type = item.get("type")
    if not isinstance(action_type, str) or action_type not in _SUPPORTED_ACTION_SET:
        raise ValueError(f"Unsupported action type: {action_type!r}")
    return Action(
        type=action_type,
        target_id=_opt_int(item, "target_id"),
        x=_opt_int(item, "x"),
        y=_opt_int(item, "y"),
        end_x=_opt_int(item, "end_x"),
        end_y=_opt_int(item, "end_y"),
        text=_opt_str(item, "text"),
        keys=_opt_str_list(item, "keys"),
        direction=_opt_str(item, "direction"),
        amount=_opt_int(item, "amount"),
        app=_opt_str(item, "app"),
        window_title=_opt_str(item, "window_title"),
        seconds=_opt_float(item, "seconds"),
        question=_opt_str(item, "question"),
        message=_opt_str(item, "message"),
    )


def parse_plan_response(raw_text: str, max_actions: int = 5) -> PlanResponse:
    """Strictly parse planner JSON output, validate action types, and cap batch size."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise ValueError("Empty planner response")

    cleaned = _strip_code_fences(raw_text)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid planner JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError("Planner response must be a JSON object")

    done = bool(data.get("done", False))
    raw_actions = data.get("actions")
    if raw_actions is None:
        if done:
            raw_actions = []
        else:
            raise ValueError("Planner response missing 'actions' list")
    if not isinstance(raw_actions, list):
        raise ValueError("Planner 'actions' must be a list")

    validated = [_parse_action(item) for item in raw_actions]
    cleaned_actions = [
        a
        for a in validated
        if not (
            (a.type == "focus_window" and not (a.window_title or "").strip())
            or (a.type == "wait" and (a.seconds is None or a.seconds < 0))
        )
    ]
    if cleaned_actions:
        validated = cleaned_actions
    cap = max(0, max_actions)

    thought = data.get("thought", "")
    speak = data.get("speak", "")
    return PlanResponse(
        thought=thought if isinstance(thought, str) else str(thought),
        speak=speak if isinstance(speak, str) else str(speak),
        requires_confirm=bool(data.get("requires_confirm", False)),
        actions=validated[:cap],
        done=done,
    )
