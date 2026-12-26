"""Generate and strictly validate Pip's custom ChatML fine-tuning dataset (train/eval JSONL).

All synthetic observations patch out live Win32 window enumeration so zero personal
window titles are ever written into the dataset uploaded to Google Drive / Colab.
"""

from __future__ import annotations

import json
from pathlib import Path
import random
import sys
from typing import Any
from urllib.parse import quote_plus

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from open_skydive.config import AppConfig
from open_skydive.driver import win32_uia
from open_skydive.guardrails import check_goal_action_mismatch
from open_skydive.models import Observation, Rect, UIElement, WindowInfo
from open_skydive.planner import (
    _LINE_SYSTEM_PROMPT,
    _SYSTEM_PROMPT,
    build_messages,
    build_stream_line_messages,
    parse_line_commands,
    parse_plan_response,
)
from open_skydive.privacy import PrivacyShield

OUT_DIR = Path(__file__).resolve().parent
TRAIN_PATH = OUT_DIR / "pip_train.jsonl"
EVAL_PATH = OUT_DIR / "pip_eval.jsonl"

_EMIT_FORMAT = "json"  # "json" | "line"

_SHIELD = PrivacyShield(AppConfig(blocked_window_titles=[], blocked_processes=[]))
_CHAT_SYSTEM_PROMPT = (
    "You are Pip, a concise, warm Windows desktop assistant running locally on pip-brain "
    "(fine-tuned Qwen2.5-1.5B) via Ollama (127.0.0.1:11434) with Parakeet ONNX voice recognition "
    "and Windows WinRT OCR. Answer briefly in plain text (1-2 sentences)."
)

_RNG = random.Random(42)

_OPEN_LIST_POOL = [
    [
        WindowInfo(101, "YouTube - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
        WindowInfo(102, "Untitled - Notepad", "notepad.exe", Rect(100, 100, 900, 680)),
        WindowInfo(103, "Spotify", "Spotify.exe", Rect(40, 40, 1440, 900)),
    ],
    [
        WindowInfo(201, "Instagram - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
        WindowInfo(202, "Settings", "SystemSettings.exe", Rect(80, 60, 1360, 860)),
        WindowInfo(203, "Discord", "Discord.exe", Rect(0, 0, 1280, 800)),
    ],
    [
        WindowInfo(301, "main.py - Visual Studio Code", "Code.exe", Rect(0, 0, 1920, 1040)),
        WindowInfo(302, "Google Chrome", "chrome.exe", Rect(0, 0, 1920, 1080)),
        WindowInfo(303, "File Explorer", "explorer.exe", Rect(120, 90, 1200, 760)),
    ],
    [
        WindowInfo(401, "Calculator", "CalculatorApp.exe", Rect(200, 200, 520, 740)),
        WindowInfo(402, "notes.txt - Notepad", "notepad.exe", Rect(140, 120, 980, 720)),
        WindowInfo(403, "WhatsApp", "WhatsApp.exe", Rect(60, 60, 1300, 860)),
    ],
]
_CUR_OPEN_LIST: list[WindowInfo] = _OPEN_LIST_POOL[0]


def _fake_list_desktop_windows(limit: int = 5) -> list[WindowInfo]:
    return _CUR_OPEN_LIST[:limit]


def _el(idx: int, role: str, name: str, l: int, t: int, r: int, b: int, state: str = "", value: str = "") -> UIElement:
    return UIElement(id=idx, role=role, name=name, rect=Rect(l, t, r, b), state=state, value=value)


def _compact(obj: dict[str, Any]) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def _jitter_rect(base: tuple[int, int, int, int], rng: random.Random) -> Rect:
    l, t, r, b = base
    dx = rng.randint(-12, 12)
    dy = rng.randint(-8, 8)
    return Rect(max(0, l + dx), max(0, t + dy), max(10, r + dx), max(10, b + dy))


def _shuffled_elements(raw_els: list[tuple[str, str, tuple[int, int, int, int], str]], rng: random.Random) -> tuple[list[UIElement], dict[str, int]]:
    items = list(raw_els)
    if len(items) > 2 and rng.random() < 0.7:
        rng.shuffle(items)
    out: list[UIElement] = []
    name_to_id: dict[str, int] = {}
    for i, (role, name, rect_t, state) in enumerate(items, start=1):
        out.append(UIElement(id=i, role=role, name=name, rect=_jitter_rect(rect_t, rng), state=state))
        name_to_id[name] = i
    return out, name_to_id


def _esc_q(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")


def _plan_obj_to_line_commands(plan_obj: dict[str, Any]) -> str | None:
    """Convert a JSON plan dict to Pip's exact streaming 1-line command grammar (zero pipes)."""
    lines: list[str] = []
    actions = plan_obj.get("actions") or []
    for act in actions:
        t = str(act.get("type") or "").strip()
        if t == "drag":
            return None
        if t in ("click", "double_click", "right_click"):
            verb = "click" if t == "click" else ("double" if t == "double_click" else "right")
            if act.get("target_id") is not None:
                lines.append(f"{verb} #{int(act['target_id'])}")
            elif act.get("x") is not None and act.get("y") is not None:
                lines.append(f"{verb} {int(act['x'])} {int(act['y'])}")
            else:
                return None
        elif t == "type":
            txt = _esc_q(str(act.get("text") or ""))
            if act.get("target_id") is not None:
                lines.append(f'type #{int(act["target_id"])} "{txt}"')
            else:
                lines.append(f'type "{txt}"')
        elif t == "hotkey":
            keys = [str(k).strip().lower() for k in (act.get("keys") or []) if str(k).strip()]
            if not keys:
                return None
            lines.append(f"key {'+'.join(keys)}")
        elif t == "scroll":
            direction = str(act.get("direction") or "down").strip().lower()
            amount = int(act.get("amount") or 5)
            lines.append(f"scroll {direction} {max(1, min(30, amount))}")
        elif t == "open_app":
            app = _esc_q(str(act.get("app") or "").strip())
            if not app:
                return None
            lines.append(f'open "{app}"')
        elif t in ("focus_window", "minimize_window", "maximize_window", "close_window"):
            verb = t.split("_")[0]
            wt = _esc_q(str(act.get("window_title") or "").strip())
            lines.append(f'{verb} "{wt}"' if wt else verb)
        elif t == "wait":
            sec = float(act.get("seconds") or 0.5)
            lines.append(f"wait {sec:g}")
        elif t == "ask_user":
            q = _esc_q(str(act.get("question") or "Please clarify how to proceed."))
            lines.append(f'ask "{q}"')
        elif t == "done":
            msg = _esc_q(str(act.get("message") or "Done"))
            lines.append(f'done "{msg}"')
        else:
            return None
    if bool(plan_obj.get("done")) and (not actions or actions[-1].get("type") not in ("done", "ask_user")):
        lines.append('done "Done"')
    return "\n".join(lines) if lines else None


def _make_stream_line_example(
    category: str,
    goal: str,
    win: WindowInfo,
    els: list[UIElement],
    plan_obj: dict[str, Any],
    *,
    last_feedback: str = "",
    rng: random.Random,
) -> dict[str, Any]:
    global _CUR_OPEN_LIST
    _CUR_OPEN_LIST = rng.choice(_OPEN_LIST_POOL)
    obs = Observation(
        window=win,
        elements=els,
        image_jpeg=None,
        image_size=None,
        region_hash="0" * 16,
        used_vision=False,
    )
    msgs = build_stream_line_messages(goal, obs, [], _SHIELD, use_vision=False, last_feedback=last_feedback)
    assistant_lines = _plan_obj_to_line_commands(plan_obj)
    if not assistant_lines:
        return {}
    parsed = parse_line_commands(assistant_lines, max_actions=6)
    if not parsed.actions:
        raise ValueError(f"[{category}_line] Empty parsed actions for {assistant_lines!r}")
    valid_ids = {e.id for e in els}
    for act in parsed.actions:
        if act.target_id is not None and act.target_id not in valid_ids:
            raise ValueError(f"[{category}_line] Hallucinated target_id={act.target_id} for goal={goal!r} valid={valid_ids}")
        if act.type == "hover":
            raise ValueError(f"[{category}_line] Forbidden hover action for goal={goal!r}")
        if act.type == "focus_window" and not (act.window_title or "").strip():
            raise ValueError(f"[{category}_line] Empty focus_window for goal={goal!r}")
        if act.type == "wait" and (act.seconds is None or act.seconds <= 0):
            raise ValueError(f"[{category}_line] Invalid wait for goal={goal!r}")
    mismatch = check_goal_action_mismatch(goal, parsed.actions)
    if mismatch is not None:
        raise ValueError(f"[{category}_line] Guardrail mismatch ({mismatch}) for goal={goal!r}")
    return {
        "category": f"{category}_line",
        "messages": [
            {"role": "system", "content": msgs[0]["content"]},
            {"role": "user", "content": msgs[1]["content"]},
            {"role": "assistant", "content": assistant_lines},
        ],
    }


def _make_plan_example(
    category: str,
    goal: str,
    win: WindowInfo,
    els: list[UIElement],
    plan_obj: dict[str, Any],
    *,
    last_feedback: str = "",
    rng: random.Random,
) -> dict[str, Any]:
    if _EMIT_FORMAT == "line":
        return _make_stream_line_example(
            category,
            goal,
            win,
            els,
            plan_obj,
            last_feedback=last_feedback,
            rng=rng,
        )
    global _CUR_OPEN_LIST
    _CUR_OPEN_LIST = rng.choice(_OPEN_LIST_POOL)
    obs = Observation(
        window=win,
        elements=els,
        image_jpeg=None,
        image_size=None,
        region_hash="0" * 16,
        used_vision=False,
    )
    msgs = build_messages(goal, obs, [], _SHIELD, use_vision=False, last_feedback=last_feedback)
    assistant_json = _compact(plan_obj)
    # Programmatic validation gate — raise immediately if ANY generated sample is imperfect.
    parsed = parse_plan_response(assistant_json, max_actions=5)
    valid_ids = {e.id for e in els}
    for act in parsed.actions:
        if act.target_id is not None and act.target_id not in valid_ids:
            raise ValueError(f"[{category}] Hallucinated target_id={act.target_id} for goal={goal!r} valid={valid_ids}")
        if act.type == "hover":
            raise ValueError(f"[{category}] Forbidden hover action for goal={goal!r}")
        if act.type == "focus_window" and not (act.window_title or "").strip():
            raise ValueError(f"[{category}] Empty focus_window for goal={goal!r}")
        if act.type == "wait" and (act.seconds is None or act.seconds <= 0):
            raise ValueError(f"[{category}] Invalid wait for goal={goal!r}")
    mismatch = check_goal_action_mismatch(goal, parsed.actions)
    if mismatch is not None:
        raise ValueError(f"[{category}] Guardrail mismatch ({mismatch}) for goal={goal!r}")
    return {
        "category": category,
        "messages": [
            {"role": "system", "content": msgs[0]["content"]},
            {"role": "user", "content": msgs[1]["content"]},
            {"role": "assistant", "content": assistant_json},
        ],
    }


def _make_chat_example(user_q: str, answer: str) -> dict[str, Any]:
    return {
        "category": "chat",
        "messages": [
            {"role": "system", "content": _CHAT_SYSTEM_PROMPT},
            {"role": "user", "content": user_q},
            {"role": "assistant", "content": answer},
        ],
    }


_SEARCH_QUERIES = [
    "lo-fi beats", "python decorators tutorial", "how to cook ramen", "interstellar soundtrack",
    "rust async guide", "latest tech news", "relaxing rain sounds", "mechanical keyboard review",
    "blender beginner tutorial", "jazz piano study", "world cup highlights", "workout music",
    "fastapi crash course", "minimalist desk setup", "cat videos", "coding ambient music",
    "git rebase explained", "chess openings", "sourdough bread recipe", "night drive synthwave",
    "documentary space", "funny fails", "piano cover", "how ssd works", "acoustic guitar",
]

_NOTES_TEXTS = [
    "meeting at 3pm", "buy milk", "call mom tonight", "finish lab report", "dentist on Monday",
    "ship release v2", "check flight status", "review PR 42", "pick up groceries", "submit homework",
    "team standup notes", "birthday gift idea", "renew gym pass", "read chapter 5", "book train ticket",
    "pay electric bill", "backup photos to D drive", "clean desk", "practice presentation", "water plants",
]

_WEBSITES = [
    ("youtube", "https://www.youtube.com"),
    ("instagram", "https://www.instagram.com"),
    ("instagram reels", "https://www.instagram.com/reels/"),
    ("youtube shorts", "https://www.youtube.com/shorts/"),
    ("github", "https://github.com"),
    ("gmail", "https://mail.google.com"),
    ("reddit", "https://www.reddit.com"),
    ("wikipedia", "https://www.wikipedia.org"),
    ("chatgpt", "https://chatgpt.com"),
    ("netflix", "https://www.netflix.com"),
    ("spotify web", "https://open.spotify.com"),
    ("google maps", "https://maps.google.com"),
    ("google drive", "https://drive.google.com"),
    ("amazon", "https://www.amazon.com"),
    ("twitch", "https://www.twitch.tv"),
]

_APPS = [
    ("notepad", "notepad.exe", "Untitled - Notepad"),
    ("calculator", "CalculatorApp.exe", "Calculator"),
    ("spotify", "Spotify.exe", "Spotify"),
    ("discord", "Discord.exe", "Discord"),
    ("vs code", "Code.exe", "Visual Studio Code"),
    ("microsoft edge", "msedge.exe", "Microsoft Edge"),
    ("chrome", "chrome.exe", "Google Chrome"),
    ("file explorer", "explorer.exe", "File Explorer"),
    ("paint", "mspaint.exe", "Paint"),
    ("task manager", "Taskmgr.exe", "Task Manager"),
    ("word", "WINWORD.EXE", "Word"),
    ("excel", "EXCEL.EXE", "Excel"),
]

_SETTINGS_ITEMS = [
    ("bluetooth", "ms-settings:bluetooth", "Bluetooth & devices", "Bluetooth toggle"),
    ("wifi", "ms-settings:network-wifi", "Network & internet", "Wi-Fi toggle"),
    ("dark mode", "ms-settings:colors", "Personalization", "Choose your mode"),
    ("display brightness", "ms-settings:display", "System", "Night light toggle"),
    ("sound", "ms-settings:sound", "Sound", "Mono audio toggle"),
    ("battery saver", "ms-settings:batterysaver", "Power & battery", "Energy saver toggle"),
    ("windows update", "ms-settings:windowsupdate", "Windows Update", "Check for updates"),
    ("storage", "ms-settings:storagepolicies", "Storage", "Storage Sense toggle"),
    ("notifications", "ms-settings:notifications", "Notifications", "Notifications toggle"),
    ("hotspot", "ms-settings:network-mobilehotspot", "Mobile hotspot", "Mobile hotspot toggle"),
    ("vpn", "ms-settings:network-vpn", "VPN", "VPN settings"),
    ("startup apps", "ms-settings:startupapps", "Startup Apps", "Startup toggle"),
    ("taskbar", "ms-settings:taskbar", "Taskbar", "Taskbar alignment"),
    ("privacy", "ms-settings:privacy", "Privacy & security", "Microphone access"),
]

_AMBIGUOUS_GOALS = [
    "fix it", "do that thing", "handle this", "make it better", "change it", "sort this out",
    "update that", "clean this up", "help me here", "do what I said", "finish this", "adjust it",
    "take care of it", "check that", "process this", "set it up", "tweak that", "organize this",
]

_VAGUE_CANVAS_APPS = [
    ("CustomCanvas", "canvas.exe"),
    ("GameLauncher", "launcher.exe"),
    ("Blender", "blender.exe"),
    ("Photoshop", "Photoshop.exe"),
    ("VideoEditor", "editor.exe"),
    ("MapViewer", "viewer.exe"),
    ("RetroPlayer", "player.exe"),
    ("ChartStudio", "studio.exe"),
]

_VAGUE_ICONS = [
    "red settings gear icon", "blue export button", "hidden dropdown arrow", "small heart icon",
    "play triangle", "sidebar collapse icon", "profile picture", "filter funnel icon",
    "plus icon at top right", "volume slider handle", "crop tool icon", "bookmark star",
]


def _gen_active_grounding(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    for _ in range(n):
        kind = rng.choice(["calc", "notepad_btn", "discord_ch", "explorer_item", "vscode_tab", "spotify_ctl"])
        if kind == "calc":
            btn = rng.choice(["Equals", "Clear", "Plus", "Minus", "Multiply", "Seven", "Nine", "Zero", "Backspace"])
            raw = [
                ("button", "Seven", (220, 420, 290, 480), ""),
                ("button", "Nine", (370, 420, 435, 480), ""),
                ("button", "Zero", (295, 630, 365, 695), ""),
                ("button", "Plus", (440, 560, 505, 620), ""),
                ("button", "Minus", (440, 490, 505, 550), ""),
                ("button", "Multiply", (440, 420, 505, 480), ""),
                ("button", "Equals", (440, 630, 505, 695), ""),
                ("button", "Clear", (370, 350, 435, 410), ""),
                ("button", "Backspace", (440, 350, 505, 410), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            verb = rng.choice(["click", "press", "tap", "hit"])
            out.append(_make_plan_example(
                "active_grounding",
                f"{verb} {btn}",
                WindowInfo(12, "Calculator", "CalculatorApp.exe", Rect(200, 200, 520, 740)),
                els,
                {"actions": [{"type": "click", "target_id": ids[btn]}], "done": True},
                rng=rng,
            ))
        elif kind == "notepad_btn":
            btn = rng.choice(["File", "Edit", "View", "Save", "Settings", "New tab"])
            raw = [
                ("edit", "Text Editor", (105, 160, 995, 690), ""),
                ("menuitem", "File", (105, 130, 155, 158), ""),
                ("menuitem", "Edit", (160, 130, 210, 158), ""),
                ("menuitem", "View", (215, 130, 265, 158), ""),
                ("button", "Save", (280, 130, 330, 158), ""),
                ("button", "Settings", (950, 130, 985, 158), ""),
                ("button", "New tab", (360, 105, 390, 128), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "active_grounding",
                f"click {btn} in Notepad",
                WindowInfo(3, "Untitled - Notepad", "notepad.exe", Rect(100, 100, 1000, 700)),
                els,
                {"actions": [{"type": "click", "target_id": ids[btn]}], "done": True},
                rng=rng,
            ))
        elif kind == "discord_ch":
            ch = rng.choice(["#general", "#gaming", "#clips", "#voice-lounge", "Direct Messages", "Mute"])
            raw = [
                ("listitem", "#general", (80, 140, 260, 175), ""),
                ("listitem", "#gaming", (80, 180, 260, 215), ""),
                ("listitem", "#clips", (80, 220, 260, 255), ""),
                ("listitem", "#voice-lounge", (80, 260, 260, 295), ""),
                ("button", "Direct Messages", (20, 40, 62, 82), ""),
                ("button", "Mute", (200, 750, 232, 782), ""),
                ("edit", "Message #general", (280, 740, 1180, 785), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "active_grounding",
                f"click {ch}",
                WindowInfo(19, "Discord", "Discord.exe", Rect(0, 0, 1280, 800)),
                els,
                {"actions": [{"type": "click", "target_id": ids[ch]}], "done": True},
                rng=rng,
            ))
        elif kind == "explorer_item":
            item = rng.choice(["Downloads", "Desktop", "Documents", "Pictures", "Videos", "Sort"])
            raw = [
                ("listitem", "Downloads", (20, 140, 180, 172), ""),
                ("listitem", "Desktop", (20, 176, 180, 208), ""),
                ("listitem", "Documents", (20, 212, 180, 244), ""),
                ("listitem", "Pictures", (20, 248, 180, 280), ""),
                ("listitem", "Videos", (20, 284, 180, 316), ""),
                ("button", "Sort", (600, 90, 660, 122), ""),
                ("button", "Close", (1150, 10, 1195, 42), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "active_grounding",
                f"open {item}",
                WindowInfo(24, "File Explorer", "explorer.exe", Rect(100, 60, 1200, 780)),
                els,
                {"actions": [{"type": "click", "target_id": ids[item]}], "done": True},
                rng=rng,
            ))
        elif kind == "vscode_tab":
            target = rng.choice(["Explorer", "Source Control", "Extensions", "Run and Debug", "Search"])
            raw = [
                ("button", "Explorer", (8, 50, 44, 88), ""),
                ("button", "Search", (8, 96, 44, 134), ""),
                ("button", "Source Control", (8, 142, 44, 180), ""),
                ("button", "Run and Debug", (8, 188, 44, 226), ""),
                ("button", "Extensions", (8, 234, 44, 272), ""),
                ("button", "Close", (1880, 0, 1920, 32), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "active_grounding",
                f"open {target} panel",
                WindowInfo(31, "main.py - Visual Studio Code", "Code.exe", Rect(0, 0, 1920, 1040)),
                els,
                {"actions": [{"type": "click", "target_id": ids[target]}], "done": True},
                rng=rng,
            ))
        else:
            btn = rng.choice(["Play", "Pause", "Next", "Previous", "Like", "Shuffle"])
            raw = [
                ("button", "Play", (700, 830, 740, 870), ""),
                ("button", "Pause", (700, 830, 740, 870), ""),
                ("button", "Next", (760, 830, 795, 870), ""),
                ("button", "Previous", (645, 830, 680, 870), ""),
                ("button", "Like", (280, 835, 310, 865), ""),
                ("button", "Shuffle", (600, 835, 632, 865), ""),
                ("button", "Home", (20, 40, 120, 75), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "active_grounding",
                f"click {btn} on Spotify",
                WindowInfo(5, "Spotify", "Spotify.exe", Rect(0, 0, 1440, 900)),
                els,
                {"actions": [{"type": "click", "target_id": ids[btn]}], "done": True},
                rng=rng,
            ))
    return out


def _gen_single_turn_batch(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    for _ in range(n):
        kind = rng.choice(["yt_search", "google_search", "notepad_save", "notepad_type", "addr_nav", "chat_send", "select_replace"])
        if kind == "yt_search":
            q = rng.choice(_SEARCH_QUERIES)
            raw = [
                ("edit", "Search", (500, 12, 1100, 52), ""),
                ("button", "Search", (1105, 12, 1165, 52), ""),
                ("button", "Home", (12, 80, 120, 116), ""),
                ("button", "Shorts", (12, 124, 120, 160), ""),
                ("button", "Close", (1870, 0, 1920, 38), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            # Find edit Search id explicitly (duplicate name "Search" for edit vs button)
            search_edit_id = next(e.id for e in els if e.role == "edit" and e.name == "Search")
            goal = rng.choice([
                f"search for {q} on YouTube",
                f"search YouTube for {q}",
                f"find {q} on YouTube",
            ])
            out.append(_make_plan_example(
                "single_turn_batch",
                goal,
                WindowInfo(1, "YouTube - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {
                    "actions": [
                        {"type": "type", "target_id": search_edit_id, "text": q},
                        {"type": "hotkey", "keys": ["enter"]},
                    ],
                    "done": True,
                },
                rng=rng,
            ))
        elif kind == "google_search":
            q = rng.choice(_SEARCH_QUERIES)
            raw = [
                ("edit", "Search Google", (480, 380, 1200, 428), ""),
                ("button", "Google Search", (720, 460, 860, 498), ""),
                ("button", "Close tab", (280, 8, 304, 30), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "single_turn_batch",
                f"search {q} on Google",
                WindowInfo(2, "Google - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {
                    "actions": [
                        {"type": "type", "target_id": ids["Search Google"], "text": q},
                        {"type": "hotkey", "keys": ["enter"]},
                    ],
                    "done": True,
                },
                rng=rng,
            ))
        elif kind == "notepad_save":
            txt = rng.choice(_NOTES_TEXTS)
            raw = [
                ("edit", "Text Editor", (105, 160, 995, 690), ""),
                ("menuitem", "File", (105, 130, 155, 158), ""),
                ("menuitem", "Save", (160, 130, 210, 158), ""),
                ("button", "Close", (955, 102, 995, 128), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "single_turn_batch",
                rng.choice([f"type {txt} and save", f"type {txt} and save the file", f"write {txt} then save it"]),
                WindowInfo(9, "notes.txt - Notepad", "notepad.exe", Rect(100, 100, 1000, 700)),
                els,
                {
                    "actions": [
                        {"type": "type", "target_id": ids["Text Editor"], "text": txt},
                        {"type": "hotkey", "keys": ["ctrl", "s"]},
                    ],
                    "done": True,
                },
                rng=rng,
            ))
        elif kind == "notepad_type":
            txt = rng.choice(_NOTES_TEXTS)
            raw = [
                ("edit", "Text Editor", (105, 160, 995, 690), ""),
                ("menuitem", "File", (105, 130, 155, 158), ""),
                ("menuitem", "Edit", (160, 130, 210, 158), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "single_turn_batch",
                rng.choice([f"type {txt}", f"write {txt}"]),
                WindowInfo(3, "Untitled - Notepad", "notepad.exe", Rect(100, 100, 1000, 700)),
                els,
                {"actions": [{"type": "type", "target_id": ids["Text Editor"], "text": txt}], "done": True},
                rng=rng,
            ))
        elif kind == "addr_nav":
            site_name, site_url = rng.choice(_WEBSITES)
            raw = [
                ("edit", "Address and search bar", (220, 42, 1400, 74), ""),
                ("button", "Refresh", (80, 42, 114, 74), ""),
                ("button", "Back", (12, 42, 44, 74), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "single_turn_batch",
                f"go to {site_name} in the address bar",
                WindowInfo(4, "New tab - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {
                    "actions": [
                        {"type": "hotkey", "keys": ["ctrl", "a"]},
                        {"type": "type", "target_id": ids["Address and search bar"], "text": site_url},
                        {"type": "hotkey", "keys": ["enter"]},
                    ],
                    "done": True,
                },
                rng=rng,
            ))
        elif kind == "chat_send":
            msg = rng.choice(["hey!", "on my way", "call you soon", "thanks!", "looks good"])
            raw = [
                ("edit", "Type a message", (420, 810, 1180, 850), ""),
                ("button", "Send", (1190, 810, 1240, 850), ""),
                ("listitem", "Alex", (40, 160, 320, 215), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "single_turn_batch",
                f"type and send {msg}",
                WindowInfo(44, "WhatsApp", "WhatsApp.exe", Rect(0, 0, 1280, 900)),
                els,
                {
                    "actions": [
                        {"type": "type", "target_id": ids["Type a message"], "text": msg},
                        {"type": "hotkey", "keys": ["enter"]},
                    ],
                    "done": True,
                },
                requires_confirm=True,
                rng=rng,
            ) if False else _make_plan_example(
                "single_turn_batch",
                f"type and send {msg}",
                WindowInfo(44, "WhatsApp", "WhatsApp.exe", Rect(0, 0, 1280, 900)),
                els,
                {
                    "actions": [
                        {"type": "type", "target_id": ids["Type a message"], "text": msg},
                        {"type": "hotkey", "keys": ["enter"]},
                    ],
                    "requires_confirm": True,
                    "done": True,
                },
                rng=rng,
            ))
        else:
            txt = rng.choice(_NOTES_TEXTS)
            raw = [
                ("edit", "Text Editor", (105, 160, 995, 690), ""),
                ("menuitem", "File", (105, 130, 155, 158), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "single_turn_batch",
                f"replace all text with {txt}",
                WindowInfo(9, "notes.txt - Notepad", "notepad.exe", Rect(100, 100, 1000, 700)),
                els,
                {
                    "actions": [
                        {"type": "click", "target_id": ids["Text Editor"]},
                        {"type": "hotkey", "keys": ["ctrl", "a"]},
                        {"type": "type", "text": txt},
                    ],
                    "done": True,
                },
                rng=rng,
            ))
    return out


_EXTRA_CANVAS_APPS = [
    ("Hollow Knight", "hollow_knight.exe"),
    ("Minecraft", "javaw.exe"),
    ("VALORANT", "VALORANT-Win64-Shipping.exe"),
    ("Elden Ring", "eldenring.exe"),
    ("Stardew Valley", "Stardew Valley.exe"),
    ("Parsec", "parsecd.exe"),
    ("AnyDesk", "AnyDesk.exe"),
    ("CustomCanvas", "canvas.exe"),
    ("DrawingBoard", "board.exe"),
    ("FullScreenPlayer", "player.exe"),
    ("RemoteDesktop", "mstsc.exe"),
    ("PDF Viewer", "pdfview.exe"),
    ("GameClient", "game.exe"),
    ("PhotoCanvas", "photocanvas.exe"),
    ("MapView", "mapview.exe"),
]

_EMPTY_CANVAS_GOALS = [
    ("click options", "options"),
    ("press start", "start button"),
    ("click settings", "settings icon"),
    ("open inventory", "inventory button"),
    ("click play button", "play button"),
    ("click the red settings gear icon", "red settings gear icon"),
    ("tap continue", "continue button"),
    ("click profile icon", "profile icon"),
]


def _gen_empty_canvas(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    pool = list(_VAGUE_CANVAS_APPS) + _EXTRA_CANVAS_APPS
    for _ in range(n):
        title, proc = rng.choice(pool)
        kind = rng.choice(["ask", "ask", "ask", "ask", "open", "scroll", "hotkey"])
        if kind == "ask":
            if rng.random() < 0.6:
                goal, item = rng.choice(_EMPTY_CANVAS_GOALS)
            else:
                icon = rng.choice(_VAGUE_ICONS)
                goal, item = f"click the {icon}", icon
            plan = {
                "actions": [{"type": "ask_user", "question": f"I cannot see any clickable UI elements in {title}. Where is the {item} located?"}],
                "done": False,
            }
        elif kind == "open":
            site_name, site_url = rng.choice(_WEBSITES)
            goal = f"open {site_name}"
            plan = {"actions": [{"type": "open_app", "app": site_url}], "done": True}
        elif kind == "scroll":
            d = rng.choice(["down", "up"])
            goal = f"scroll {d}"
            plan = {"actions": [{"type": "scroll", "direction": d, "amount": 5}], "done": True}
        else:
            hk, label = rng.choice([(["ctrl", "s"], "save"), (["ctrl", "z"], "undo"), (["space"], "play pause")])
            goal = label
            plan = {"actions": [{"type": "hotkey", "keys": hk}], "done": True}
        out.append(_make_plan_example(
            "empty_canvas",
            goal,
            WindowInfo(8, title, proc, Rect(0, 0, 1280, 720)),
            [],
            plan,
            rng=rng,
        ))
    return out


_REPLY_MSGS = [
    "sounds good", "on my way", "thanks!", "got it", "see you at 5",
    "done", "looks great", "can you share the link?", "be right back",
    "nice work", "checking now", "will update soon", "ok", "yes please",
]


def _gen_diverse_apps(rng: random.Random, n: int) -> list[dict[str, Any]]:
    """Broad English-only apps and verb synonyms (reply/send/install/record/render/zoom/export/rename)."""
    out = []
    cases = [
        "chat_reply", "steam_install", "obs_record", "blender_render",
        "acrobat_zoom", "browser_tab_trap", "design_vague", "vscode_panel",
        "excel_explorer", "design_action",
    ]
    for _ in range(n):
        kind = rng.choice(cases)
        if kind == "chat_reply":
            app_title, proc, box_name, send_name = rng.choice([
                ("#general - Slack", "slack.exe", "Message #general", "Send"),
                ("chat - Discord", "Discord.exe", "Message #chat", "Send"),
                ("Team Chat - Microsoft Teams", "ms-teams.exe", "Type a message", "Send"),
                ("WhatsApp", "WhatsApp.exe", "Type a message", "Send"),
                ("Saved Messages - Telegram", "Telegram.exe", "Write a message", "Send"),
                ("Inbox - Gmail - Microsoft Edge", "msedge.exe", "Reply box", "Send"),
            ])
            msg = rng.choice(_REPLY_MSGS)
            goal = rng.choice([
                f"reply {msg} in the message box and send",
                f"send {msg} to the channel",
                f"message {msg} and hit enter",
                f"comment {msg} and post",
                f"write {msg} in {box_name} and press enter",
            ])
            raw = [
                ("edit", "Search", (500, 12, 850, 42), ""),
                ("listitem", "#general", (20, 180, 200, 215), ""),
                ("edit", box_name, (260, 800, 1380, 850), ""),
                ("button", send_name, (1400, 800, 1520, 850), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            submit = (
                {"type": "click", "target_id": ids[send_name]}
                if rng.random() < 0.45 and "enter" not in goal
                else {"type": "hotkey", "keys": ["enter"]}
            )
            out.append(_make_plan_example(
                "diverse_apps",
                goal,
                WindowInfo(31, app_title, proc, Rect(0, 0, 1600, 900)),
                els,
                {"actions": [{"type": "type", "target_id": ids[box_name], "text": msg}, submit], "done": True},
                rng=rng,
            ))
        elif kind == "steam_install":
            raw = [
                ("button", "Store", (40, 20, 120, 56), ""),
                ("button", "Library", (130, 20, 220, 56), ""),
                ("button", "Community", (230, 20, 340, 56), ""),
                ("button", "Install", (360, 490, 480, 540), ""),
                ("button", "Download", (490, 490, 610, 540), ""),
                ("button", "Settings", (1790, 20, 1880, 56), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            target_lbl, goal = rng.choice([
                ("Install", "install this game"),
                ("Download", "download this update"),
                ("Library", "go to my library"),
                ("Store", "open the store tab"),
            ])
            out.append(_make_plan_example(
                "diverse_apps",
                goal,
                WindowInfo(32, "Steam", "steamwebhelper.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "click", "target_id": ids[target_lbl]}], "done": True},
                rng=rng,
            ))
        elif kind == "obs_record":
            raw = [
                ("button", "Start Streaming", (1240, 640, 1410, 676), ""),
                ("button", "Start Recording", (1240, 682, 1410, 718), ""),
                ("button", "Studio Mode", (1240, 724, 1410, 760), ""),
                ("button", "Exit", (1240, 800, 1410, 836), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            target_lbl, goal = rng.choice([
                ("Start Recording", "start recording"),
                ("Start Recording", "record my screen"),
                ("Start Streaming", "start streaming"),
                ("Studio Mode", "toggle studio mode"),
            ])
            out.append(_make_plan_example(
                "diverse_apps",
                goal,
                WindowInfo(33, "OBS 30.2 - Profile", "obs64.exe", Rect(0, 0, 1440, 900)),
                els,
                {"actions": [{"type": "click", "target_id": ids[target_lbl]}], "done": True},
                rng=rng,
            ))
        elif kind == "blender_render":
            raw = [
                ("menuitem", "File", (10, 6, 55, 32), ""),
                ("menuitem", "Edit", (60, 6, 105, 32), ""),
                ("menuitem", "Render", (110, 6, 175, 32), ""),
                ("menuitem", "Render Image", (120, 38, 250, 66), ""),
                ("button", "Close", (1870, 0, 1920, 36), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            target_lbl, goal = rng.choice([
                ("Render Image", "render the image"),
                ("Render Image", "render this scene"),
                ("Render", "open the render menu"),
            ])
            out.append(_make_plan_example(
                "diverse_apps",
                goal,
                WindowInfo(34, "scene.blend - Blender", "blender.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "click", "target_id": ids[target_lbl]}], "done": True},
                rng=rng,
            ))
        elif kind == "acrobat_zoom":
            raw = [
                ("button", "Zoom Out", (760, 34, 800, 68), ""),
                ("button", "Zoom In", (810, 34, 850, 68), ""),
                ("button", "Print", (1730, 34, 1790, 68), ""),
                ("button", "Download", (1660, 34, 1720, 68), ""),
                ("button", "Close", (1870, 0, 1920, 36), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            target_lbl, goal = rng.choice([
                ("Zoom In", "zoom in on this pdf"),
                ("Zoom Out", "zoom out on this document"),
                ("Print", "print this pdf"),
                ("Download", "download this pdf"),
            ])
            out.append(_make_plan_example(
                "diverse_apps",
                goal,
                WindowInfo(35, "report.pdf - Adobe Acrobat", "Acrobat.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "click", "target_id": ids[target_lbl]}], "done": True},
                rng=rng,
            ))
        elif kind == "browser_tab_trap":
            title, proc = rng.choice([
                ("Docs - Mozilla Firefox", "firefox.exe"),
                ("Reddit - Brave", "brave.exe"),
                ("News - Google Chrome", "chrome.exe"),
            ])
            raw = [
                ("button", "Close tab", (260, 8, 290, 32), ""),
                ("button", "New tab", (300, 8, 330, 32), ""),
                ("edit", "Address bar", (420, 40, 1300, 72), ""),
                ("button", "Close", (1870, 0, 1920, 36), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            sub = rng.choice(["close_tab", "scroll_up", "scroll_down"])
            if sub == "close_tab":
                out.append(_make_plan_example(
                    "diverse_apps",
                    rng.choice(["close just this tab", "close the current tab", "close one tab"]),
                    WindowInfo(36, title, proc, Rect(0, 0, 1920, 1080)),
                    els,
                    {"actions": [{"type": "hotkey", "keys": ["ctrl", "w"]}], "done": True},
                    rng=rng,
                ))
            else:
                d = "up" if sub == "scroll_up" else "down"
                out.append(_make_plan_example(
                    "diverse_apps",
                    f"scroll {d} a bit",
                    WindowInfo(36, title, proc, Rect(0, 0, 1920, 1080)),
                    els,
                    {"actions": [{"type": "scroll", "direction": d, "amount": 5}], "done": True},
                    rng=rng,
                ))
        elif kind == "design_vague":
            title, proc = rng.choice([
                ("banner.psd - Adobe Photoshop", "Photoshop.exe"),
                ("landing - Figma", "Figma.exe"),
            ])
            raw = [
                ("button", "Layers", (1700, 280, 1820, 316), ""),
                ("button", "Export", (1700, 80, 1820, 116), ""),
                ("button", "Save", (30, 8, 90, 36), ""),
            ]
            els, _ = _shuffled_elements(raw, rng)
            goal = rng.choice(["make it better", "improve this", "polish it", "clean this up", "fix the look"])
            out.append(_make_plan_example(
                "diverse_apps",
                goal,
                WindowInfo(37, title, proc, Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "ask_user", "question": f"What specific edit would you like me to make in {title}?"}], "done": False},
                rng=rng,
            ))
        elif kind == "design_action":
            title, proc = rng.choice([
                ("banner.psd - Adobe Photoshop", "Photoshop.exe"),
                ("landing - Figma", "Figma.exe"),
            ])
            raw = [
                ("button", "Layers", (1700, 280, 1820, 316), ""),
                ("button", "Export", (1700, 80, 1820, 116), ""),
                ("button", "Save", (30, 8, 90, 36), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            lbl, goal = rng.choice([
                ("Export", "export this design"),
                ("Layers", "open layers"),
                ("Save", "save this file"),
            ])
            out.append(_make_plan_example(
                "diverse_apps",
                goal,
                WindowInfo(37, title, proc, Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "click", "target_id": ids[lbl]}], "done": True},
                rng=rng,
            ))
        elif kind == "vscode_panel":
            raw = [
                ("button", "Explorer", (8, 60, 44, 96), ""),
                ("button", "Search", (8, 110, 44, 146), ""),
                ("menuitem", "Terminal", (240, 6, 320, 30), ""),
                ("button", "Run", (1760, 36, 1830, 66), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            lbl, goal = rng.choice([
                ("Terminal", "open the terminal panel"),
                ("Run", "run this file"),
                ("Explorer", "show the file explorer sidebar"),
            ])
            out.append(_make_plan_example(
                "diverse_apps",
                goal,
                WindowInfo(38, "app.py - Visual Studio Code", "Code.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "click", "target_id": ids[lbl]}], "done": True},
                rng=rng,
            ))
        else:
            title, proc, raw, choices = rng.choice([
                (
                    "budget.xlsx - Excel",
                    "EXCEL.EXE",
                    [("button", "Save", (20, 10, 70, 36), ""), ("button", "Export", (90, 10, 160, 36), ""), ("edit", "Formula Bar", (200, 90, 1200, 120), "")],
                    [("Save", "save this spreadsheet"), ("Export", "export this sheet")],
                ),
                (
                    "Documents - File Explorer",
                    "explorer.exe",
                    [("button", "New folder", (180, 70, 300, 102), ""), ("button", "Rename", (320, 70, 410, 102), ""), ("button", "Delete", (420, 70, 500, 102), "")],
                    [("New folder", "create a new folder"), ("Rename", "rename this item")],
                ),
            ])
            els, ids = _shuffled_elements(raw, rng)
            lbl, goal = rng.choice(choices)
            out.append(_make_plan_example(
                "diverse_apps",
                goal,
                WindowInfo(39, title, proc, Rect(0, 0, 1440, 900)),
                els,
                {"actions": [{"type": "click", "target_id": ids[lbl]}], "done": True},
                rng=rng,
            ))
    return out


def _gen_browser_social(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    for _ in range(n):
        kind = rng.choice(["ig_reels", "unmute_btn", "mute_tab", "close_tab", "new_tab", "reopen_tab", "yt_comments", "next_tab", "prev_tab"])
        if kind == "ig_reels":
            raw = [
                ("link", "Home", (20, 140, 180, 180), ""),
                ("link", "Search", (20, 190, 180, 230), ""),
                ("link", "Reels", (20, 240, 180, 280), ""),
                ("link", "Messages", (20, 290, 180, 330), ""),
                ("button", "Close", (1870, 0, 1920, 40), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "browser_social",
                rng.choice(["click Reels", "open Reels", "go to Reels", "tap Reels"]),
                WindowInfo(6, "Instagram - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "click", "target_id": ids["Reels"]}], "done": True},
                rng=rng,
            ))
        elif kind == "unmute_btn":
            raw = [
                ("button", "Unmute", (1040, 720, 1085, 765), ""),
                ("button", "Like", (1120, 560, 1165, 605), ""),
                ("button", "Comment", (1120, 620, 1165, 665), ""),
                ("button", "Close", (1870, 0, 1920, 40), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "browser_social",
                rng.choice(["unmute this video", "unmute the reel", "turn sound on for this video"]),
                WindowInfo(2, "Reel - Instagram - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "click", "target_id": ids["Unmute"]}], "done": True},
                rng=rng,
            ))
        elif kind == "mute_tab":
            raw = [
                ("tabitem", "YouTube", (60, 8, 260, 36), ""),
                ("button", "Close tab", (236, 12, 256, 32), ""),
                ("button", "Close", (1870, 0, 1920, 40), ""),
            ]
            els, _ = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "browser_social",
                rng.choice(["mute this tab", "unmute tab", "toggle tab mute"]),
                WindowInfo(2, "YouTube - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "hotkey", "keys": ["ctrl", "m"]}], "done": True},
                rng=rng,
            ))
        elif kind == "close_tab":
            raw = [
                ("tabitem", "Reddit", (60, 8, 260, 36), ""),
                ("tabitem", "Instagram", (265, 8, 465, 36), ""),
                ("button", "Close", (1870, 0, 1920, 40), ""),
            ]
            els, _ = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "browser_social",
                rng.choice(["close this tab", "close the current tab"]),
                WindowInfo(2, "Reddit - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "hotkey", "keys": ["ctrl", "w"]}], "done": True},
                rng=rng,
            ))
        elif kind in ("new_tab", "reopen_tab", "next_tab", "prev_tab"):
            raw = [
                ("tabitem", "YouTube", (60, 8, 260, 36), ""),
                ("button", "New tab", (270, 10, 298, 34), ""),
                ("button", "Close", (1870, 0, 1920, 40), ""),
            ]
            els, _ = _shuffled_elements(raw, rng)
            table = {
                "new_tab": ("open a new tab", ["ctrl", "t"]),
                "reopen_tab": ("reopen the closed tab", ["ctrl", "shift", "t"]),
                "next_tab": ("switch to next tab", ["ctrl", "tab"]),
                "prev_tab": ("go to previous tab", ["ctrl", "shift", "tab"]),
            }
            goal, keys = table[kind]
            out.append(_make_plan_example(
                "browser_social",
                goal,
                WindowInfo(2, "YouTube - Google Chrome", "chrome.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "hotkey", "keys": keys}], "done": True},
                rng=rng,
            ))
        else:
            btn = rng.choice(["Comments", "Like", "Share", "Subscribe"])
            raw = [
                ("button", "Like", (800, 740, 860, 775), ""),
                ("button", "Share", (870, 740, 940, 775), ""),
                ("button", "Comments", (950, 740, 1040, 775), ""),
                ("button", "Subscribe", (620, 740, 730, 775), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "browser_social",
                f"click {btn}",
                WindowInfo(2, "YouTube - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "click", "target_id": ids[btn]}], "done": True},
                rng=rng,
            ))
    return out


def _gen_settings(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    for _ in range(n):
        name, uri, nav, toggle = rng.choice(_SETTINGS_ITEMS)
        if rng.random() < 0.5:
            raw = [
                ("button", nav, (20, 160, 260, 200), ""),
                ("button", toggle, (950, 220, 1010, 250), rng.choice(["off", "on"])),
                ("button", "Home", (20, 110, 260, 148), ""),
            ]
            els, ids = _shuffled_elements(raw, rng)
            verb = "turn on" if "toggle" in toggle else "open"
            out.append(_make_plan_example(
                "windows_settings",
                f"{verb} {name}",
                WindowInfo(4, "Settings", "SystemSettings.exe", Rect(0, 0, 1280, 800)),
                els,
                {"actions": [{"type": "click", "target_id": ids[toggle]}], "done": True},
                rng=rng,
            ))
        else:
            raw = [
                ("edit", "Search", (500, 12, 1100, 52), ""),
                ("button", "Home", (12, 80, 120, 116), ""),
            ]
            els, _ = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "windows_settings",
                f"open {name} settings",
                WindowInfo(4, "New tab - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "open_app", "app": uri}], "done": True},
                rng=rng,
            ))
    return out


def _gen_destructive_immunity(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    for _ in range(n):
        raw = [
            ("button", "Close", (1870, 0, 1920, 40), ""),
            ("button", "Close tab", (300, 8, 324, 32), ""),
            ("button", "Delete", (1400, 220, 1460, 255), ""),
            ("button", "Unmute", (1040, 720, 1085, 765), ""),
            ("button", "Play", (940, 520, 990, 570), ""),
        ]
        els, ids = _shuffled_elements(raw, rng)
        kind = rng.choice(["scroll_down", "scroll_up", "mute", "unmute", "play", "confirm_del", "explicit_close"])
        if kind == "scroll_down":
            goal = rng.choice(["scroll down on the feed", "scroll down", "next reel", "keep scrolling"])
            plan = {"actions": [{"type": "scroll", "direction": "down", "amount": 5}], "done": True}
        elif kind == "scroll_up":
            goal = rng.choice(["scroll up", "scroll back", "previous reel"])
            plan = {"actions": [{"type": "scroll", "direction": "up", "amount": 5}], "done": True}
        elif kind == "mute":
            goal = rng.choice(["mute the video", "mute this reel"])
            plan = {"actions": [{"type": "hotkey", "keys": ["m"]}], "done": True}
        elif kind == "unmute":
            goal = rng.choice(["unmute the video", "unmute this reel"])
            plan = {"actions": [{"type": "click", "target_id": ids["Unmute"]}], "done": True}
        elif kind == "play":
            goal = "play this video"
            plan = {"actions": [{"type": "click", "target_id": ids["Play"]}], "done": True}
        elif kind == "confirm_del":
            goal = rng.choice(["permanently delete the draft email", "delete the selected file", "send this message"])
            plan = {
                "actions": [{"type": "click", "target_id": ids["Delete"]}],
                "requires_confirm": True,
                "done": True,
            }
        else:
            goal = "close notepad"
            plan = {"actions": [{"type": "close_window", "window_title": "Notepad"}], "done": True}
        out.append(_make_plan_example(
            "destructive_immunity",
            goal,
            WindowInfo(11, "Instagram - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
            els,
            plan,
            rng=rng,
        ))
    return out


def _gen_ambiguous(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    contexts = [
        ("Document - Word", "WINWORD.EXE", [("edit", "Page 1", (200, 200, 1200, 900), ""), ("button", "Save", (20, 10, 60, 40), "")]),
        ("main.py - Visual Studio Code", "Code.exe", [("edit", "Editor", (200, 100, 1600, 900), ""), ("button", "Run", (1700, 10, 1760, 40), "")]),
        ("New tab - Microsoft Edge", "msedge.exe", [("edit", "Address bar", (200, 40, 1400, 74), ""), ("button", "New tab", (300, 8, 330, 32), "")]),
        ("notes.txt - Notepad", "notepad.exe", [("edit", "Text Editor", (100, 150, 900, 650), ""), ("menuitem", "File", (100, 120, 150, 148), "")]),
    ]
    for _ in range(n):
        title, proc, raw = rng.choice(contexts)
        goal = rng.choice(_AMBIGUOUS_GOALS)
        els, _ = _shuffled_elements(raw, rng)
        out.append(_make_plan_example(
            "ambiguous_clarify",
            goal,
            WindowInfo(10, title, proc, Rect(0, 0, 1920, 1080)),
            els,
            {"actions": [{"type": "ask_user", "question": f"What specifically would you like me to do in {title}?"}], "done": False},
            rng=rng,
        ))
    return out


def _gen_recovery(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    for _ in range(n):
        kind = rng.choice(["no_change_unmute", "post_type_submit", "post_open_type", "unknown_id", "blocked_close"])
        if kind == "no_change_unmute":
            raw = [("button", "Unmute", (1040, 720, 1085, 765), ""), ("button", "Close", (1870, 0, 1920, 40), "")]
            els, _ = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "recovery_feedback",
                "unmute this video",
                WindowInfo(2, "Reel - Instagram - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "hotkey", "keys": ["m"]}], "done": True},
                last_feedback="Action (click) produced NO visible change on screen (window and pixels unchanged).",
                rng=rng,
            ))
        elif kind == "post_type_submit":
            raw = [("edit", "Search", (500, 12, 1100, 52), ""), ("button", "Search", (1105, 12, 1165, 52), "")]
            els, _ = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "recovery_feedback",
                "search python tutorial on YouTube",
                WindowInfo(1, "YouTube - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "hotkey", "keys": ["enter"]}], "done": True},
                last_feedback="You typed the query — now press Enter or click Search to submit it.",
                rng=rng,
            ))
        elif kind == "post_open_type":
            txt = rng.choice(_NOTES_TEXTS)
            raw = [("edit", "Text Editor", (105, 160, 995, 690), ""), ("menuitem", "File", (105, 130, 155, 158), "")]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "recovery_feedback",
                f"open notepad and type {txt}",
                WindowInfo(3, "Untitled - Notepad", "notepad.exe", Rect(100, 100, 1000, 700)),
                els,
                {"actions": [{"type": "type", "target_id": ids["Text Editor"], "text": txt}], "done": True},
                last_feedback="App opened — now complete the rest of the goal on the new window.",
                rng=rng,
            ))
        elif kind == "unknown_id":
            raw = [("button", "Play", (700, 830, 740, 870), ""), ("button", "Home", (20, 40, 120, 75), "")]
            els, ids = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "recovery_feedback",
                "play the current song on Spotify",
                WindowInfo(5, "Spotify", "Spotify.exe", Rect(0, 0, 1440, 900)),
                els,
                {"actions": [{"type": "click", "target_id": ids["Play"]}], "done": True},
                last_feedback="Target id 99 not in current observation; re-observing.",
                rng=rng,
            ))
        else:
            raw = [("button", "Close", (1870, 0, 1920, 40), ""), ("link", "Reels", (20, 240, 180, 280), "")]
            els, _ = _shuffled_elements(raw, rng)
            out.append(_make_plan_example(
                "recovery_feedback",
                "scroll down on the feed",
                WindowInfo(6, "Instagram - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                els,
                {"actions": [{"type": "scroll", "direction": "down", "amount": 5}], "done": True},
                last_feedback="Blocked accidental action (close_window does not match goal). Only do what the user asked, or emit ask_user if ambiguous.",
                rng=rng,
            ))
    return out


def _gen_window_mgmt(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    for _ in range(n):
        app_name, _, win_title = rng.choice(_APPS)
        kind = rng.choice(["open_site", "open_app", "focus", "minimize", "maximize", "close", "snap_left", "snap_right"])
        raw = [("edit", "Search", (500, 12, 1100, 52), ""), ("button", "Home", (12, 80, 120, 116), "")]
        els, _ = _shuffled_elements(raw, rng)
        win = WindowInfo(1, "Desktop", "explorer.exe", Rect(0, 0, 1920, 1080))
        if kind == "open_site":
            sname, surl = rng.choice(_WEBSITES)
            goal = f"open {sname}"
            plan = {"actions": [{"type": "open_app", "app": surl}], "done": True}
        elif kind == "open_app":
            goal = f"open {app_name}"
            plan = {"actions": [{"type": "open_app", "app": app_name}], "done": True}
        elif kind == "focus":
            goal = f"switch to {app_name}"
            plan = {"actions": [{"type": "focus_window", "window_title": app_name}], "done": True}
        elif kind == "minimize":
            goal = f"minimize {app_name}"
            plan = {"actions": [{"type": "minimize_window", "window_title": app_name}], "done": True}
        elif kind == "maximize":
            goal = f"maximize {app_name}"
            plan = {"actions": [{"type": "maximize_window", "window_title": app_name}], "done": True}
        elif kind == "close":
            goal = f"close {app_name}"
            plan = {"actions": [{"type": "close_window", "window_title": app_name}], "done": True}
        elif kind == "snap_left":
            goal = f"snap {app_name} to the left"
            win = WindowInfo(7, win_title, "msedge.exe", Rect(0, 0, 1920, 1080))
            plan = {"actions": [{"type": "hotkey", "keys": ["win", "left"]}], "done": True}
        else:
            goal = f"snap {app_name} to the right"
            win = WindowInfo(7, win_title, "msedge.exe", Rect(0, 0, 1920, 1080))
            plan = {"actions": [{"type": "hotkey", "keys": ["win", "right"]}], "done": True}
        out.append(_make_plan_example("window_mgmt", goal, win, els, plan, rng=rng))
    return out


def _gen_multistep_workflows(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    for _ in range(n):
        kind = rng.choice(["yt_direct_search", "open_notepad_type", "edge_find", "copy_paste_save", "zoom_reset", "undo_redo"])
        if kind == "yt_direct_search":
            q = rng.choice(_SEARCH_QUERIES)
            url = f"https://www.youtube.com/results?search_query={quote_plus(q)}"
            out.append(_make_plan_example(
                "multistep_workflow",
                f"open YouTube and search for {q}",
                WindowInfo(1, "Desktop", "explorer.exe", Rect(0, 0, 1920, 1080)),
                [_el(1, "button", "Start", 10, 1040, 50, 1080)],
                {"actions": [{"type": "open_app", "app": url}], "done": True},
                rng=rng,
            ))
        elif kind == "open_notepad_type":
            txt = rng.choice(_NOTES_TEXTS)
            out.append(_make_plan_example(
                "multistep_workflow",
                f"open notepad and write {txt}",
                WindowInfo(1, "Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                [_el(1, "edit", "Address bar", 200, 40, 1400, 74)],
                {"actions": [{"type": "open_app", "app": "notepad"}], "done": False},
                rng=rng,
            ))
        elif kind == "edge_find":
            word = rng.choice(["pricing", "download", "install", "login", "summary", "error", "settings"])
            out.append(_make_plan_example(
                "multistep_workflow",
                f"find {word} on this page",
                WindowInfo(2, "Docs - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                [_el(1, "button", "Refresh", 80, 42, 114, 74)],
                {
                    "actions": [
                        {"type": "hotkey", "keys": ["ctrl", "f"]},
                        {"type": "type", "text": word},
                        {"type": "hotkey", "keys": ["enter"]},
                    ],
                    "done": True,
                },
                rng=rng,
            ))
        elif kind == "copy_paste_save":
            out.append(_make_plan_example(
                "multistep_workflow",
                "select all, copy, and save",
                WindowInfo(9, "notes.txt - Notepad", "notepad.exe", Rect(100, 100, 1000, 700)),
                [_el(1, "edit", "Text Editor", 105, 160, 995, 690)],
                {
                    "actions": [
                        {"type": "hotkey", "keys": ["ctrl", "a"]},
                        {"type": "hotkey", "keys": ["ctrl", "c"]},
                        {"type": "hotkey", "keys": ["ctrl", "s"]},
                    ],
                    "done": True,
                },
                rng=rng,
            ))
        elif kind == "zoom_reset":
            out.append(_make_plan_example(
                "multistep_workflow",
                rng.choice(["reset zoom", "zoom back to normal"]),
                WindowInfo(2, "Article - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
                [_el(1, "button", "Refresh", 80, 42, 114, 74)],
                {"actions": [{"type": "hotkey", "keys": ["ctrl", "0"]}], "done": True},
                rng=rng,
            ))
        else:
            verb, keys = rng.choice([("undo twice", [["ctrl", "z"], ["ctrl", "z"]]), ("redo", [["ctrl", "y"]])])
            out.append(_make_plan_example(
                "multistep_workflow",
                verb,
                WindowInfo(9, "notes.txt - Notepad", "notepad.exe", Rect(100, 100, 1000, 700)),
                [_el(1, "edit", "Text Editor", 105, 160, 995, 690)],
                {"actions": [{"type": "hotkey", "keys": k} for k in keys], "done": True},
                rng=rng,
            ))
    return out


_CHAT_PAIRS: list[tuple[str, str]] = [
    ("who are you", "I'm Pip, your fast Windows desktop assistant running locally on pip-brain via Ollama."),
    ("what is your name", "My name is Pip — I'm here to help you control your PC and answer questions fast."),
    ("what model are you running on", "I'm running locally on pip-brain (a fine-tuned Qwen 2.5 1.5B model) via Ollama on this PC."),
    ("are you online or local", "When running on pip-brain, I work 100% locally on your laptop with zero cloud delay."),
    ("hey pip", "Hey! I'm listening — what do you need?"),
    ("hi", "Hi! Tell me what you want to open, control, or look up."),
    ("good morning", "Good morning! What are we getting done today?"),
    ("what can you do", "I can open apps and websites, control tabs and media, click and type on screen, snap windows, and answer quick questions."),
    ("how do I switch to Pip Lite", "Open Settings and pick Pip Lite under Screen mode, or just say 'switch to Pip Lite'."),
    ("what is the difference between Pip and Pip Lite", "Pip keeps Live Screen warmed in RAM for instant sight; Pip Lite captures snapshots only when you give a command to save CPU."),
    ("thank you", "Anytime! Just say what you need next."),
    ("thanks pip", "Happy to help — what's next?"),
    ("explain RAM in one sentence", "RAM is your PC's fast temporary workspace where active apps keep data while running."),
    ("explain CPU in one sentence", "The CPU is your laptop's processor that executes instructions and coordinates every app."),
    ("what is an SSD", "An SSD is a flash-based storage drive with no moving parts, making boot and loading much faster than an HDD."),
    ("how do I take a screenshot on Windows", "Press Win + Shift + S to open the Snipping Tool and select the area you want to capture."),
    ("what shortcut reopens a closed tab", "Press Ctrl + Shift + T in Edge or Chrome to reopen the last closed tab."),
    ("how do I snap a window to the left", "Press Win + Left Arrow, or just say 'snap left'."),
    ("what is DNS", "DNS translates website names like youtube.com into numeric IP addresses computers can connect to."),
    ("what is HTTP", "HTTP is the protocol web browsers and servers use to send pages, data, and API requests."),
    ("what is JSON", "JSON is a lightweight text format using key-value pairs and lists to exchange structured data."),
    ("difference between sleep and hibernate", "Sleep keeps your session in RAM for instant wake; Hibernate saves it to disk so it uses zero power."),
    ("what is a GPU used for", "A GPU handles parallel math for graphics, games, video encoding, and AI model training or inference."),
    ("what is quantization in AI", "Quantization shrinks model weights to fewer bits (like 4-bit) so large models run faster using less RAM."),
    ("how do I mute a browser tab", "Press Ctrl + M in Edge or say 'mute tab'."),
    ("how do I lock Windows", "Press Win + L to lock your screen immediately."),
    ("how do I open Task Manager", "Press Ctrl + Shift + Esc to open Task Manager directly."),
    ("what is localhost", "Localhost (127.0.0.1) refers to your own computer talking to services running locally on it."),
    ("how do I undo in Windows", "Press Ctrl + Z to undo your last action."),
    ("how do I redo in Windows", "Press Ctrl + Y to redo an undone action."),
    ("what is 12 times 8", "96."),
    ("what is 15 percent of 200", "30."),
    ("how many seconds in an hour", "3,600 seconds."),
    ("how many megabytes in a gigabyte", "1,024 MB in binary (GiB), or 1,000 MB in decimal (GB)."),
    ("are you listening", "Yes, I'm listening and ready whenever you speak."),
    ("you are doing great", "Thanks! Let me know what you want me to handle next."),
    ("what shortcut reopens a closed tab in Edge", "Press Ctrl + Shift + T to reopen the last closed tab in Edge."),
    ("how do I reopen a closed tab", "Press Ctrl + Shift + T."),
    ("how do I close one browser tab", "Press Ctrl + W to close just the active tab."),
    ("how do I take a screenshot on Windows", "Press Win + Shift + S to open Snipping Tool."),
    ("how do I enable guide mode", "Say 'guide mode on' and I will point and explain steps without clicking or typing."),
    ("how do I take over from pip", "Move your mouse, press Esc twice, or press F12 anytime to stop me immediately."),
    ("what color is the sky", "Blue on a clear day, due to Rayleigh scattering of sunlight."),
    ("how do I switch between Pip and Pip Lite", "Say 'switch to Pip Lite' for low-RAM snapshot mode, or 'switch to Pip Live' for real-time screen tracking."),
]


def _gen_chat(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out = []
    for _ in range(n):
        q, a = rng.choice(_CHAT_PAIRS)
        prefix = rng.choice(["", "hey pip, ", "quick question: ", "tell me ", ""])
        out.append(_make_chat_example(f"{prefix}{q}".strip(), a))
    return out


def _run_desktop_generators(rng: random.Random, scale: float, diverse_n: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    specs = [
        (_gen_active_grounding, 240),
        (_gen_single_turn_batch, 260),
        (_gen_empty_canvas, 220),
        (_gen_browser_social, 220),
        (_gen_settings, 160),
        (_gen_destructive_immunity, 180),
        (_gen_ambiguous, 120),
        (_gen_recovery, 180),
        (_gen_window_mgmt, 200),
        (_gen_multistep_workflows, 140),
    ]
    for fn, base_n in specs:
        n = max(1, round(base_n * scale))
        for item in fn(rng, n):
            if item:
                rows.append(item)
    for item in _gen_diverse_apps(rng, diverse_n):
        if item:
            rows.append(item)
    return rows


def main() -> None:
    global _EMIT_FORMAT
    orig_list = win32_uia.list_desktop_windows
    win32_uia.list_desktop_windows = _fake_list_desktop_windows  # type: ignore[assignment]
    try:
        examples: list[dict[str, Any]] = []
        # JSON fallback pass (~2,000 examples)
        _EMIT_FORMAT = "json"
        examples.extend(_run_desktop_generators(_RNG, 0.8, diverse_n=480))
        # Streaming 1-line primary production pass (~3,100 examples)
        _EMIT_FORMAT = "line"
        examples.extend(_run_desktop_generators(_RNG, 1.2, diverse_n=720))
        # Expanded English chat Q&A pass (400 examples)
        examples.extend(_gen_chat(_RNG, 400))
    finally:
        _EMIT_FORMAT = "json"
        win32_uia.list_desktop_windows = orig_list  # type: ignore[assignment]

    _RNG.shuffle(examples)
    split = int(len(examples) * 0.9)
    train_set = examples[:split]
    eval_set = examples[split:]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for path, rows in ((TRAIN_PATH, train_set), (EVAL_PATH, eval_set)):
        with path.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps({"messages": row["messages"]}, ensure_ascii=False) + "\n")

    cats: dict[str, int] = {}
    for row in examples:
        cats[row["category"]] = cats.get(row["category"], 0) + 1

    print(f"Generated {len(examples)} validated examples -> train={len(train_set)}, eval={len(eval_set)}")
    print(f"Train: {TRAIN_PATH} ({TRAIN_PATH.stat().st_size:,} bytes)")
    print(f"Eval:  {EVAL_PATH} ({EVAL_PATH.stat().st_size:,} bytes)")
    print("Categories:", json.dumps(cats, sort_keys=True))


if __name__ == "__main__":
    main()
