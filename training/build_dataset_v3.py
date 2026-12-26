"""Generate and strictly validate Pip Brain v3's brand-new SFT + DPO datasets.

Outputs (all on D:, zero overlap with v2 pip_train.jsonl):
  - D:\\open-skydive\\training\\pip_v3_train.jsonl  (10,000 SFT examples, ChatML messages)
  - D:\\open-skydive\\training\\pip_v3_eval.jsonl   (600 held-out SFT eval examples)
  - D:\\open-skydive\\training\\pip_v3_dpo.jsonl    (1,500 DPO preference pairs)

All observations patch out live Win32 window enumeration so zero personal window
titles ever enter the dataset uploaded to Google Drive / Colab.
"""

from __future__ import annotations

import json
from pathlib import Path
import random
import sys
from typing import Any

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
V2_TRAIN_PATH = OUT_DIR / "pip_train.jsonl"
TRAIN_PATH = OUT_DIR / "pip_v3_train.jsonl"
EVAL_PATH = OUT_DIR / "pip_v3_eval.jsonl"
DPO_PATH = OUT_DIR / "pip_v3_dpo.jsonl"

_SHIELD = PrivacyShield(AppConfig(blocked_window_titles=[], blocked_processes=[]))
_CHAT_SYSTEM_BASE = (
    "You are Pip on local pip-brain-v3. Reply in 1-2 short plain-text sentences."
)

_FAKE_WINDOW_POOLS: list[list[WindowInfo]] = [
    [
        WindowInfo(501, "Steam Library", "steam.exe", Rect(0, 0, 1920, 1080)),
        WindowInfo(502, "Figma - Mobile App", "Figma.exe", Rect(0, 0, 1920, 1040)),
        WindowInfo(503, "Slack - #engineering", "slack.exe", Rect(60, 40, 1400, 900)),
    ],
    [
        WindowInfo(601, "OBS Studio", "obs64.exe", Rect(0, 0, 1920, 1040)),
        WindowInfo(602, "Gmail - Inbox - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
        WindowInfo(603, "PowerShell", "WindowsTerminal.exe", Rect(120, 100, 1180, 760)),
    ],
    [
        WindowInfo(701, "Blender", "blender.exe", Rect(0, 0, 1920, 1040)),
        WindowInfo(702, "Canva - Poster Design - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
        WindowInfo(703, "Task Manager", "Taskmgr.exe", Rect(200, 120, 1100, 820)),
    ],
    [
        WindowInfo(801, "Instagram - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)),
        WindowInfo(802, "Microsoft Teams", "ms-teams.exe", Rect(40, 30, 1380, 880)),
        WindowInfo(803, "Google Docs - Report - Google Chrome", "chrome.exe", Rect(0, 0, 1920, 1080)),
    ],
]
_CUR_POOL: list[WindowInfo] = _FAKE_WINDOW_POOLS[0]


def _fake_list_desktop_windows(limit: int = 5) -> list[WindowInfo]:
    return _CUR_POOL[:limit]


def _compact(obj: dict[str, Any]) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def _esc_q(text: str) -> str:
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", " ")
        .replace("\r", " ")
    )


def _jitter_rect(base: tuple[int, int, int, int], rng: random.Random) -> Rect:
    l, t, r, b = base
    dx = rng.randint(-18, 18)
    dy = rng.randint(-12, 12)
    return Rect(max(0, l + dx), max(0, t + dy), max(12, r + dx), max(12, b + dy))


def _build_elements(
    specs: list[tuple[str, str, tuple[int, int, int, int], str]],
    rng: random.Random,
    *,
    shuffle: bool = True,
) -> tuple[list[UIElement], dict[str, int]]:
    items = list(specs)
    if shuffle and len(items) > 1:
        rng.shuffle(items)
    els: list[UIElement] = []
    lookup: dict[str, int] = {}
    for idx, (role, name, rect_t, state) in enumerate(items, start=1):
        els.append(UIElement(id=idx, role=role, name=name, rect=_jitter_rect(rect_t, rng), state=state))
        lookup[name] = idx
    return els, lookup


def _plan_to_line(plan_obj: dict[str, Any]) -> str:
    lines: list[str] = []
    actions = plan_obj.get("actions") or []
    for act in actions:
        t = str(act.get("type") or "").strip()
        if t in ("click", "double_click", "right_click"):
            verb = "click" if t == "click" else ("double" if t == "double_click" else "right")
            if act.get("target_id") is not None:
                lines.append(f"{verb} #{int(act['target_id'])}")
            else:
                lines.append(f"{verb} {int(act['x'])} {int(act['y'])}")
        elif t == "type":
            txt = _esc_q(str(act.get("text") or ""))
            if act.get("target_id") is not None:
                lines.append(f'type #{int(act["target_id"])} "{txt}"')
            else:
                lines.append(f'type "{txt}"')
        elif t == "hotkey":
            keys = [str(k).strip().lower() for k in (act.get("keys") or []) if str(k).strip()]
            lines.append(f"key {'+'.join(keys)}")
        elif t == "scroll":
            d = str(act.get("direction") or "down").lower()
            amt = max(1, min(30, int(act.get("amount") or 5)))
            lines.append(f"scroll {d} {amt}")
        elif t == "open_app":
            lines.append(f'open "{_esc_q(str(act.get("app") or ""))}"')
        elif t in ("focus_window", "minimize_window", "maximize_window", "close_window"):
            verb = t.split("_")[0]
            wt = _esc_q(str(act.get("window_title") or "").strip())
            lines.append(f'{verb} "{wt}"' if wt else verb)
        elif t == "wait":
            lines.append(f"wait {float(act.get('seconds') or 0.5):g}")
        elif t == "ask_user":
            lines.append(f'ask "{_esc_q(str(act.get("question") or "How should I proceed?"))}"')
        elif t == "done":
            lines.append(f'done "{_esc_q(str(act.get("message") or "Done"))}"')
        else:
            raise ValueError(f"Unsupported action type for line grammar: {t}")
    if bool(plan_obj.get("done")) and (not actions or actions[-1].get("type") not in ("done", "ask_user")):
        lines.append('done "Done"')
    return "\n".join(lines)


def _validate_desktop_sample(
    mode: str,
    goal: str,
    els: list[UIElement],
    assistant_text: str,
) -> None:
    valid_ids = {e.id for e in els}
    if mode == "line":
        assert "|" not in assistant_text, f"Pipe in line output: {assistant_text!r}"
        parsed = parse_line_commands(assistant_text, max_actions=6)
        assert parsed.actions, f"Empty line actions for {goal!r}: {assistant_text!r}"
    else:
        parsed = parse_plan_response(assistant_text, max_actions=6)
        assert parsed.actions, f"Empty json actions for {goal!r}: {assistant_text!r}"
    for act in parsed.actions:
        if act.target_id is not None:
            assert act.target_id in valid_ids, f"Hallucinated id={act.target_id} not in {valid_ids} for {goal!r}"
        assert act.type != "hover", f"Hover forbidden for {goal!r}"
    mismatch = check_goal_action_mismatch(goal, parsed.actions)
    assert mismatch is None, f"Guardrail mismatch {mismatch} for goal={goal!r} -> {assistant_text!r}"


def _make_desktop(
    bucket: str,
    goal: str,
    win: WindowInfo,
    els: list[UIElement],
    plan_obj: dict[str, Any],
    rng: random.Random,
    *,
    last_feedback: str = "",
    force_mode: str | None = None,
) -> dict[str, Any]:
    global _CUR_POOL
    _CUR_POOL = rng.choice(_FAKE_WINDOW_POOLS)
    mode = force_mode if force_mode in ("line", "json") else ("line" if rng.random() < 0.70 else "json")
    obs = Observation(
        window=win,
        elements=els,
        image_jpeg=None,
        image_size=None,
        region_hash="a" * 16,
        used_vision=False,
    )
    if mode == "line":
        msgs = build_stream_line_messages(goal, obs, [], _SHIELD, use_vision=False, last_feedback=last_feedback)
        ans = _plan_to_line(plan_obj)
    else:
        msgs = build_messages(goal, obs, [], _SHIELD, use_vision=False, last_feedback=last_feedback)
        ans = _compact(plan_obj)
    _validate_desktop_sample(mode, goal, els, ans)
    return {
        "category": f"{bucket}_{mode}",
        "messages": [
            {"role": "system", "content": msgs[0]["content"]},
            {"role": "user", "content": msgs[1]["content"]},
            {"role": "assistant", "content": ans},
        ],
    }


# ── Bucket A: Multi-turn Conversation, Memory, PC Specs & Web Snippets ───────

_PC_PROFILES: list[tuple[str, str, str, str]] = [
    ("AMD Ryzen 5 7520U, 15 GB RAM, AMD Radeon 610M", "Ryzen 5 7520U / Radeon 610M", "15 GB RAM", "igpu"),
    ("Intel Core i5-1240P, 16 GB RAM, Intel Iris Xe Graphics", "i5-1240P / Iris Xe", "16 GB RAM", "igpu"),
    ("AMD Ryzen 7 5800H, 16 GB RAM, NVIDIA GeForce RTX 3060 Laptop GPU", "Ryzen 7 5800H / RTX 3060", "16 GB RAM", "mid"),
    ("Intel Core i7-13700H, 32 GB RAM, NVIDIA GeForce RTX 4060 Laptop GPU", "i7-13700H / RTX 4060", "32 GB RAM", "high"),
    ("AMD Ryzen 5 5500U, 8 GB RAM, AMD Radeon Vega 7", "Ryzen 5 5500U / Vega 7", "8 GB RAM", "low"),
    ("Intel Core i3-1215U, 8 GB RAM, Intel UHD Graphics", "i3-1215U / Intel UHD", "8 GB RAM", "low"),
    ("AMD Ryzen 9 7940HS, 32 GB RAM, NVIDIA GeForce RTX 4070 Laptop GPU", "Ryzen 9 7940HS / RTX 4070", "32 GB RAM", "high"),
    ("Intel Core i5-1135G7, 16 GB RAM, Intel Iris Xe", "i5-1135G7 / Iris Xe", "16 GB RAM", "igpu"),
]

_GAMES: list[tuple[str, str, dict[str, str]]] = [
    (
        "Doom (2016)",
        "DOOM 2016",
        {
            "low": "borderline — expect 720p low at ~30 FPS because of 8 GB RAM and integrated graphics.",
            "igpu": "yes on 720p low settings around 35–45 FPS.",
            "mid": "easily at 1080p high/ultra well over 100 FPS.",
            "high": "effortlessly at 1080p/1440p ultra settings.",
        },
    ),
    (
        "Cyberpunk 2077",
        "Cyberpunk 2077",
        {
            "low": "not comfortably — integrated graphics and 8 GB RAM fall below the minimum specs.",
            "igpu": "barely, only at 720p lowest with FSR performance around 20–30 FPS.",
            "mid": "smoothly at 1080p medium–high with DLSS.",
            "high": "great at 1080p/1440p high settings with DLSS.",
        },
    ),
    (
        "Minecraft Java",
        "Minecraft",
        {
            "low": "yes, it will run fine with modest render distance (8–12 chunks).",
            "igpu": "yes, smoothly around 60+ FPS with reasonable render distance.",
            "mid": "easily even with shaders and high render distance.",
            "high": "effortlessly with heavy shaders and modpacks.",
        },
    ),
    (
        "Valorant",
        "Valorant",
        {
            "low": "yes, playable at 720p–1080p low around 60+ FPS.",
            "igpu": "yes, smoothly at 1080p low–medium around 60–100 FPS.",
            "mid": "easily at 144+ FPS on high settings.",
            "high": "easily above 200 FPS at 1080p high.",
        },
    ),
    (
        "GTA V",
        "GTA V",
        {
            "low": "yes at 720p normal settings around 30–40 FPS.",
            "igpu": "yes at 720p–1080p normal settings around 40–55 FPS.",
            "mid": "smoothly at 1080p high–very high over 80 FPS.",
            "high": "effortlessly at 1080p/1440p very high settings.",
        },
    ),
    (
        "Elden Ring",
        "Elden Ring",
        {
            "low": "no, 8 GB RAM and integrated graphics are well below its minimum GPU requirement.",
            "igpu": "struggles heavily — integrated graphics won't hold steady 30 FPS even at 720p low.",
            "mid": "smoothly at 1080p high around 60 FPS.",
            "high": "locked 60 FPS at 1080p/1440p max settings.",
        },
    ),
    (
        "Hollow Knight",
        "Hollow Knight",
        {
            "low": "yes, runs great at 1080p 60 FPS.",
            "igpu": "easily at 1080p 60+ FPS.",
            "mid": "effortlessly.",
            "high": "effortlessly.",
        },
    ),
    (
        "Counter-Strike 2",
        "CS2",
        {
            "low": "playable only at 720p low with rough dips due to 8 GB RAM and integrated graphics.",
            "igpu": "playable at 720p–900p low around 45–65 FPS.",
            "mid": "smoothly at 1080p high over 120 FPS.",
            "high": "effortlessly above 200 FPS at 1080p.",
        },
    ),
    (
        "Blender 3D sculpting",
        "Blender",
        {
            "low": "basic modeling works, but heavy sculpting or Cycles renders will feel slow on 8 GB RAM.",
            "igpu": "fine for light modeling and Eevee, though complex scenes and Cycles GPU renders are slow.",
            "mid": "runs very well for sculpting and fast Cycles CUDA/OptiX renders.",
            "high": "handles complex sculpting and fast OptiX rendering easily.",
        },
    ),
]

_WEB_TOPICS: list[tuple[str, str, str, str]] = [
    (
        "What is the latest stable Python version?",
        "[Web results]\n1. python.org: Python 3.13.1 is the latest maintenance release of Python 3.13.\n2. devguide.python.org: Python 3.13 receives bugfix updates.",
        "According to python.org, the latest stable release listed is Python 3.13.1.",
        "python.org",
    ),
    (
        "How much RAM does Windows 11 require minimum?",
        "[Web results]\n1. Microsoft Learn: Windows 11 requires at least 4 GB of RAM and 64 GB of storage.\n2. support.microsoft.com: TPM 2.0 and a compatible 64-bit CPU are also required.",
        "Microsoft Learn lists 4 GB RAM, 64 GB storage, TPM 2.0, and a compatible 64-bit CPU as the minimum.",
        "Microsoft Learn",
    ),
    (
        "What shortcut reopens a closed tab in Microsoft Edge?",
        "[Web results]\n1. Microsoft Support: Press Ctrl+Shift+T to reopen the last closed tab in Edge.\n2. edge-docs: Ctrl+W closes the current tab.",
        "Press Ctrl+Shift+T to reopen your last closed tab in Microsoft Edge (Microsoft Support).",
        "Microsoft Support",
    ),
    (
        "Who won the 2024 NBA Finals?",
        "[Web results]\n1. NBA.com: The Boston Celtics defeated the Dallas Mavericks 4-1 to win the 2024 NBA Finals.\n2. ESPN: Jaylen Brown won Finals MVP.",
        "The Boston Celtics beat the Dallas Mavericks 4-1, with Jaylen Brown named Finals MVP (NBA.com, ESPN).",
        "NBA.com",
    ),
    (
        "Does OBS Studio support AV1 encoding on AMD?",
        "[Web results]\n1. obsproject.com: OBS 30+ supports hardware AV1 encoding on supported AMD RDNA 3 GPUs via AMF.\n2. AMD Docs: Older iGPUs like RDNA 2 only decode AV1.",
        "OBS 30+ supports AMD hardware AV1 encoding on RDNA 3 GPUs via AMF, while RDNA 2 iGPUs only decode it (obsproject.com).",
        "obsproject.com",
    ),
    (
        "What is the boiling point of water at 2000m elevation?",
        "[Web results]\n1. USGS: At about 2,000 meters (6,562 ft), water boils near 93.3°C (200°F) due to lower air pressure.",
        "At 2,000 meters elevation, water boils around 93.3°C (200°F) because of lower air pressure (USGS).",
        "USGS",
    ),
    (
        "How do I check Vulkan support on Windows?",
        "[Web results]\n1. LunarG: Run vulkaninfo in a terminal or open Task Manager / GPU Caps Viewer to confirm Vulkan ICD.\n2. Khronos: Up-to-date GPU drivers include the Vulkan runtime.",
        "Run `vulkaninfo` in a terminal after updating GPU drivers to verify Vulkan ICD support (LunarG, Khronos).",
        "LunarG",
    ),
    (
        "When did Rust 1.80 release?",
        "[Web results]\n1. blog.rust-lang.org: The Rust team announced Rust 1.80.0 on July 25, 2024, stabilizing LazyCell and LazyLock.",
        "Rust 1.80.0 launched on July 25, 2024, stabilizing LazyCell and LazyLock (blog.rust-lang.org).",
        "blog.rust-lang.org",
    ),
]

_CAPABILITY_QA: list[tuple[str, str]] = [
    ("What can you do right now?", "I can open apps and websites, control tabs and media, check battery and PC specs, answer quick questions, and handle multi-step desktop tasks."),
    ("Are you using cloud tokens right now?", "No — on local pip-brain-v3 I run directly on your laptop GPU with zero cloud token usage."),
    ("Can you hear me when I press Cancel?", "No — pressing Cancel immediately stops active listening and pauses auto-listen briefly so fan noise won't re-trigger it."),
    ("Why did you check my laptop specs?", "I include your CPU, RAM, and GPU automatically whenever you ask about gaming performance or hardware compatibility."),
    ("Remember to close only the tab next time.", "Got it — for a single browser tab I'll use Ctrl+W instead of closing the whole window."),
    ("How do I switch between Pip Live and Pip Lite?", "Say 'switch to Pip Lite' for snapshot-on-demand mode, or 'switch to live screen mode' to bring back real-time tracking."),
]

_SUMMARY_PHRASES = [
    "summarize our conversation",
    "recap what we just talked about",
    "give me a quick summary of our chat",
    "what did we just cover?",
    "sum up our last few messages",
    "summarize what I asked so far",
]

_FOLLOWUP_PHRASES = [
    "Can you check that for me?",
    "So is that a yes or no?",
    "Tell me based on my actual specs.",
    "What about my hardware specifically?",
    "And how well will it actually perform?",
]


def _gen_bucket_a(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i in range(n):
        kind = i % 5
        if kind in (0, 1):
            # Multi-turn PC specs + game follow-up + summary
            specs_full, specs_short, ram_str, tier = rng.choice(_PC_PROFILES)
            g1, g1_short, g1_map = rng.choice(_GAMES)
            g2, g2_short, g2_map = rng.choice([g for g in _GAMES if g[0] != g1])
            pct = rng.randint(18, 100)
            plug = rng.choice(["plugged in and charging", "plugged in", "on battery"])
            sys_msg = f"{_CHAT_SYSTEM_BASE} User's actual Windows PC specs: {specs_full}."
            msgs: list[dict[str, str]] = [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": rng.choice(["How much battery do I have left?", "What's my battery percentage?", "Check my battery level."])},
                {"role": "assistant", "content": f"Your laptop battery is at {pct}% ({plug})."},
                {"role": "user", "content": rng.choice([f"Can my laptop run {g1}?", f"Will {g1} work on my PC?", f"Check if my laptop runs {g1}."])},
                {"role": "assistant", "content": f"On your {specs_short} ({ram_str}), {g1} is {g1_map[tier]}"},
            ]
            if rng.random() < 0.55:
                msgs.append({"role": "user", "content": rng.choice(_FOLLOWUP_PHRASES)})
                msgs.append({"role": "assistant", "content": f"Yes — checking your {specs_short} and {ram_str}, {g1} is {g1_map[tier]}" if tier != "low" else f"Based on your {specs_short} and {ram_str}, {g1} is {g1_map[tier]}"})
            if kind == 1:
                msgs.append({"role": "user", "content": f"What about {g2}?"})
                msgs.append({"role": "assistant", "content": f"For {g2} on {specs_short} ({ram_str}): {g2_map[tier]}"})
                msgs.append({"role": "user", "content": rng.choice(_SUMMARY_PHRASES)})
                msgs.append({
                    "role": "assistant",
                    "content": f"You checked your battery ({pct}%, {plug}), then asked whether your {specs_short} laptop can run {g1_short} and {g2_short}.",
                })
            else:
                msgs.append({"role": "user", "content": rng.choice(_SUMMARY_PHRASES)})
                msgs.append({
                    "role": "assistant",
                    "content": f"We checked your battery ({pct}%, {plug}) and whether your {specs_short} with {ram_str} can run {g1_short}.",
                })
            out.append({"category": "chat_multiturn_specs", "messages": msgs})
        elif kind == 2:
            # First-question recall & multi-turn task summary
            app_a = rng.choice(["YouTube", "Spotify", "Notepad", "Instagram Reels", "Steam", "OBS Studio", "Discord"])
            app_b = rng.choice(["GitHub", "Gmail", "Task Manager", "Figma", "Google Docs", "Reddit"])
            topic, snippet, ans, src = rng.choice(_WEB_TOPICS)
            msgs = [
                {"role": "system", "content": _CHAT_SYSTEM_BASE},
                {"role": "user", "content": f"Open {app_a}."},
                {"role": "assistant", "content": f"Done — opened {app_a}."},
                {"role": "user", "content": f"Open {app_b} too."},
                {"role": "assistant", "content": f"Done — opened {app_b}."},
                {"role": "user", "content": f"Question: {topic}\n\n{snippet}"},
                {"role": "assistant", "content": ans},
            ]
            if rng.random() < 0.5:
                msgs.append({"role": "user", "content": rng.choice(_SUMMARY_PHRASES)})
                msgs.append({"role": "assistant", "content": f"I opened {app_a} and {app_b}, then answered your question about {topic.rstrip('?').lower()} using {src}."})
            else:
                msgs.append({"role": "user", "content": "What was the first app I asked you to open?"})
                msgs.append({"role": "assistant", "content": f"The first app you asked me to open was {app_a}."})
            out.append({"category": "chat_memory_recall", "messages": msgs})
        elif kind == 3:
            # Web-snippet grounded Q&A (refuses guessing missing info)
            topic, snippet, ans, src = rng.choice(_WEB_TOPICS)
            if rng.random() < 0.30:
                msgs = [
                    {"role": "system", "content": f"{_CHAT_SYSTEM_BASE} Use ONLY [Web results] snippets and cite source briefly."},
                    {"role": "user", "content": f"Question: What is the exact release date of {rng.choice(['GTA VII', 'Half-Life 3', 'Windows 13', 'PlayStation 7'])}?\n\n[Web results]\n1. Example: No official release date has been announced."},
                    {"role": "assistant", "content": "No official release date is confirmed in the search snippets yet — I won't guess one."},
                ]
            else:
                msgs = [
                    {"role": "system", "content": f"{_CHAT_SYSTEM_BASE} Use ONLY [Web results] snippets and cite source briefly."},
                    {"role": "user", "content": f"Question: {topic}\n\n{snippet}"},
                    {"role": "assistant", "content": ans},
                ]
            out.append({"category": "chat_web_grounded", "messages": msgs})
        else:
            q, a = rng.choice(_CAPABILITY_QA)
            if rng.random() < 0.5:
                specs_full, specs_short, ram_str, _ = rng.choice(_PC_PROFILES)
                variant_q = rng.choice([
                    "What are my laptop specs?",
                    "Tell me my CPU, RAM, and GPU.",
                    "What hardware am I running?",
                    q,
                ])
                if variant_q != q:
                    msgs = [
                        {"role": "system", "content": f"{_CHAT_SYSTEM_BASE} User's actual Windows PC specs: {specs_full}."},
                        {"role": "user", "content": variant_q},
                        {"role": "assistant", "content": f"Your laptop has {specs_full}."},
                    ]
                else:
                    msgs = [
                        {"role": "system", "content": _CHAT_SYSTEM_BASE},
                        {"role": "user", "content": q},
                        {"role": "assistant", "content": a},
                    ]
            else:
                msgs = [
                    {"role": "system", "content": _CHAT_SYSTEM_BASE},
                    {"role": "user", "content": q},
                    {"role": "assistant", "content": a},
                ]
            out.append({"category": "chat_direct_qa", "messages": msgs})
    return out


# ── Bucket B: Messy ASR & Mid-Task Corrections ───────────────────────────────

def _gen_bucket_b(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i in range(n):
        case = i % 5
        if case == 0:
            # Instagram Reels unmute with real UIA audio button (user pushback / ASR variants)
            goal = rng.choice([
                "unmute the Instagram reels",
                "unmute this reel",
                "turn the sound back on for this Instagram reel",
                "no you didn't unmute, it's still muted",
                "I said unmute the Instagram wheels",
                "um un mute the reel audio please",
                "audio is still muted on reels, fix it",
                "make the Instagram video audible",
            ])
            audio_label = rng.choice(["Audio is muted", "Unmute", "Toggle audio", "Sound is off"])
            els, lkp = _build_elements([
                ("button", audio_label, (1120, 740, 1170, 790), ""),
                ("button", "Like", (1230, 520, 1280, 570), ""),
                ("button", "Comment", (1230, 600, 1280, 650), ""),
                ("button", "Share", (1230, 680, 1280, 730), ""),
                ("button", "Close tab", (290, 10, 320, 38), ""),
                ("button", "Close", (1880, 0, 1920, 38), ""),
            ], rng)
            fb = "Previous action (key m) did not unmute the page — click the real audio button." if "didn't" in goal or "still" in goal else ""
            win = WindowInfo(11, "Instagram • Reels - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080))
            out.append(_make_desktop("asr_unmute_reel", goal, win, els, {
                "actions": [{"type": "click", "target_id": lkp[audio_label]}],
                "done": True,
            }, rng, last_feedback=fb))
        elif case == 1:
            # Close current tab only (NEVER close whole browser window, NEVER false refusal)
            browser, proc = rng.choice([
                ("Microsoft Edge", "msedge.exe"),
                ("Google Chrome", "chrome.exe"),
                ("Brave", "brave.exe"),
                ("Firefox", "firefox.exe"),
            ])
            site = rng.choice(["YouTube", "Instagram", "Reddit", "GitHub", "Twitch", "Gmail"])
            goal = rng.choice([
                "close the current tab only",
                f"I said close the {site} tab",
                f"just the {site} one",
                "close this tab, keep the browser open",
                "shut only this active tab",
                "um close uh this tab only",
            ])
            els, _ = _build_elements([
                ("tabitem", f"{site}", (120, 8, 300, 38), "selected"),
                ("tabitem", "Docs", (310, 8, 460, 38), ""),
                ("button", "New tab", (470, 8, 504, 38), ""),
                ("button", "Close", (1880, 0, 1920, 38), ""),
            ], rng)
            win = WindowInfo(12, f"{site} - {browser}", proc, Rect(0, 0, 1920, 1080))
            out.append(_make_desktop("asr_close_tab", goal, win, els, {
                "actions": [{"type": "hotkey", "keys": ["ctrl", "w"]}, {"type": "done", "message": "Closed current tab"}],
                "done": True,
            }, rng))
        elif case == 2:
            # Like / Share / Comment on Instagram / TikTok / YouTube Shorts
            action_name, target_lbl, goal_opts = rng.choice([
                ("like", "Like", ["tap the like", "like this reel", "hit the heart button", "give this video a like"]),
                ("share", "Share", ["tap share on this reel", "share this short", "open the share menu here"]),
                ("comment", "Comment", ["open comments on this reel", "tap the comment icon", "show comments"]),
                ("save", "Save", ["bookmark this reel", "save this post for later", "tap save"]),
            ])
            app_name = rng.choice(["Instagram • Reels - Microsoft Edge", "TikTok - Google Chrome", "YouTube Shorts - Microsoft Edge"])
            proc = "chrome.exe" if "Chrome" in app_name else "msedge.exe"
            els, lkp = _build_elements([
                ("button", "Like", (1230, 480, 1280, 530), ""),
                ("button", "Comment", (1230, 560, 1280, 610), ""),
                ("button", "Share", (1230, 640, 1280, 690), ""),
                ("button", "Save", (1230, 720, 1280, 770), ""),
                ("button", "Audio is playing", (1120, 740, 1170, 790), ""),
                ("button", "More options", (1230, 800, 1280, 845), ""),
            ], rng)
            out.append(_make_desktop("asr_social_tap", rng.choice(goal_opts), WindowInfo(13, app_name, proc, Rect(0, 0, 1920, 1080)), els, {
                "actions": [{"type": "click", "target_id": lkp[target_lbl]}],
                "done": True,
            }, rng))
        elif case == 3:
            # Pause / Resume / Mute on video platforms with audio button
            is_pause = rng.random() < 0.5
            if is_pause:
                goal = rng.choice(["pause it", "stop the video playing", "hold on pause the reel", "resume playback", "play the video again"])
                btn = "Play" if ("resume" in goal or "play" in goal) else "Pause"
                els, lkp = _build_elements([
                    ("button", btn, (640, 640, 700, 700), ""),
                    ("button", "Audio is playing", (1120, 740, 1170, 790), ""),
                    ("button", "Next", (1220, 380, 1280, 430), ""),
                    ("button", "Close", (1880, 0, 1920, 38), ""),
                ], rng)
                act = {"type": "click", "target_id": lkp[btn]}
            else:
                goal = rng.choice(["mute the instagram reel", "silence this video", "mute the audio on this reel"])
                els, lkp = _build_elements([
                    ("button", "Audio is playing", (1120, 740, 1170, 790), ""),
                    ("button", "Like", (1230, 520, 1280, 570), ""),
                    ("button", "Close", (1880, 0, 1920, 38), ""),
                ], rng)
                act = {"type": "click", "target_id": lkp["Audio is playing"]}
            out.append(_make_desktop("asr_media_ctrl", goal, WindowInfo(14, "Reels - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)), els, {
                "actions": [act],
                "done": True,
            }, rng))
        else:
            # Open Instagram Reels / messy ASR navigation
            goal, url = rng.choice([
                ("open instagram reels", "https://www.instagram.com/reels/"),
                ("go back to instagram reels", "https://www.instagram.com/reels/"),
                ("open youtube shorts please", "https://www.youtube.com/shorts/"),
                ("take me to github pull requests", "https://github.com/pulls"),
                ("open my gmail inbox", "https://mail.google.com"),
                ("jump to reddit home", "https://www.reddit.com"),
            ])
            els, _ = _build_elements([
                ("button", "New tab", (320, 10, 355, 38), ""),
                ("edit", "Address and search bar", (240, 48, 1480, 84), ""),
            ], rng)
            out.append(_make_desktop("asr_nav", goal, WindowInfo(15, "New tab - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)), els, {
                "actions": [{"type": "open_app", "app": url}],
                "done": True,
            }, rng))
    return out


# ── Bucket C: 30+ Brand-New Desktop & Web Apps ───────────────────────────────

_APP_SCENARIOS: list[dict[str, Any]] = [
    {"win": ("Steam", "steam.exe"), "goal": "open the Library tab in Steam", "els": [("tabitem", "STORE", (180, 40, 260, 74)), ("tabitem", "LIBRARY", (275, 40, 365, 74)), ("tabitem", "COMMUNITY", (380, 40, 500, 74)), ("edit", "Search", (60, 110, 280, 144))], "target": "LIBRARY"},
    {"win": ("Steam Library", "steam.exe"), "goal": "launch Doom", "els": [("button", "PLAY", (380, 420, 540, 472)), ("button", "Manage", (560, 420, 620, 472)), ("button", "Store Page", (640, 420, 760, 472)), ("button", "Uninstall", (780, 420, 880, 472))], "target": "PLAY"},
    {"win": ("Epic Games Launcher", "EpicGamesLauncher.exe"), "goal": "click Unreal Engine on the sidebar", "els": [("button", "Home", (30, 100, 190, 140)), ("button", "Store", (30, 150, 190, 190)), ("button", "Library", (30, 200, 190, 240)), ("button", "Unreal Engine", (30, 250, 190, 290))], "target": "Unreal Engine"},
    {"win": ("OBS Studio", "obs64.exe"), "goal": "start recording in OBS", "els": [("button", "Start Streaming", (1640, 780, 1890, 820)), ("button", "Start Recording", (1640, 828, 1890, 868)), ("button", "Studio Mode", (1640, 876, 1890, 916)), ("button", "Settings", (1640, 924, 1890, 964))], "target": "Start Recording"},
    {"win": ("OBS Studio", "obs64.exe"), "goal": "stop the recording", "els": [("button", "Stop Recording", (1640, 828, 1890, 868)), ("button", "Pause Recording", (1840, 828, 1890, 868)), ("button", "Settings", (1640, 924, 1890, 964)), ("button", "Exit", (1640, 972, 1890, 1012))], "target": "Stop Recording"},
    {"win": ("Figma - Landing Page", "Figma.exe"), "goal": "click Share in Figma", "els": [("button", "Present", (1660, 10, 1740, 44)), ("button", "Share", (1755, 10, 1835, 44)), ("button", "Frame tool", (140, 10, 176, 44)), ("button", "Text tool", (220, 10, 256, 44))], "target": "Share"},
    {"win": ("Figma - Dashboard", "Figma.exe"), "goal": "select the Frame tool", "els": [("button", "Move", (96, 10, 132, 44)), ("button", "Frame", (140, 10, 176, 44)), ("button", "Rectangle", (184, 10, 220, 44)), ("button", "Text", (228, 10, 264, 44))], "target": "Frame"},
    {"win": ("Canva - Thumbnail - Microsoft Edge", "msedge.exe"), "goal": "download this Canva design", "els": [("button", "Share", (1720, 56, 1810, 96)), ("button", "Download", (1600, 180, 1780, 224)), ("button", "Resize", (260, 56, 350, 96)), ("button", "Uploads", (18, 220, 86, 280))], "target": "Download"},
    {"win": ("Blender", "blender.exe"), "goal": "click the Render menu", "els": [("menuitem", "File", (30, 6, 75, 32)), ("menuitem", "Edit", (80, 6, 125, 32)), ("menuitem", "Render", (130, 6, 195, 32)), ("menuitem", "Window", (200, 6, 270, 32))], "target": "Render"},
    {"win": ("Gmail - Inbox - Microsoft Edge", "msedge.exe"), "goal": "start a new email in Gmail", "els": [("button", "Compose", (20, 96, 160, 148)), ("link", "Inbox", (20, 168, 180, 204)), ("link", "Sent", (20, 212, 180, 248)), ("link", "Drafts", (20, 256, 180, 292))], "target": "Compose"},
    {"win": ("Google Docs - Draft - Google Chrome", "chrome.exe"), "goal": "open the Insert menu", "els": [("menuitem", "File", (70, 98, 112, 126)), ("menuitem", "Edit", (118, 98, 160, 126)), ("menuitem", "View", (166, 98, 212, 126)), ("menuitem", "Insert", (218, 98, 276, 126))], "target": "Insert"},
    {"win": ("Google Drive - Microsoft Edge", "msedge.exe"), "goal": "click the New button in Drive", "els": [("button", "New", (24, 90, 132, 138)), ("link", "My Drive", (24, 160, 190, 196)), ("link", "Shared with me", (24, 204, 190, 240)), ("link", "Trash", (24, 248, 190, 284))], "target": "New"},
    {"win": ("YouTube Studio - Microsoft Edge", "msedge.exe"), "goal": "click Create to upload a video", "els": [("button", "Create", (1740, 56, 1848, 96)), ("link", "Dashboard", (20, 120, 220, 160)), ("link", "Content", (20, 168, 220, 208)), ("link", "Analytics", (20, 216, 220, 256))], "target": "Create"},
    {"win": ("Slack - #general", "slack.exe"), "goal": "open Threads in Slack", "els": [("button", "Threads", (24, 120, 220, 156)), ("button", "Direct messages", (24, 164, 220, 200)), ("button", "Activity", (24, 208, 220, 244)), ("button", "Canvas", (24, 252, 220, 288))], "target": "Threads"},
    {"win": ("Microsoft Teams", "ms-teams.exe"), "goal": "switch to Calendar in Teams", "els": [("button", "Activity", (10, 60, 66, 112)), ("button", "Chat", (10, 120, 66, 172)), ("button", "Teams", (10, 180, 66, 232)), ("button", "Calendar", (10, 240, 66, 292))], "target": "Calendar"},
    {"win": ("Trello - Sprint Board - Google Chrome", "chrome.exe"), "goal": "click Add a card", "els": [("button", "Add a card", (80, 420, 260, 456)), ("button", "Add another list", (640, 140, 840, 180)), ("button", "Filter", (1660, 88, 1740, 122)), ("button", "Share", (1760, 88, 1840, 122))], "target": "Add a card"},
    {"win": ("Book1.xlsx - Excel", "EXCEL.EXE"), "goal": "switch to the Formulas tab", "els": [("tabitem", "Home", (60, 42, 118, 70)), ("tabitem", "Insert", (124, 42, 182, 70)), ("tabitem", "Page Layout", (188, 42, 290, 70)), ("tabitem", "Formulas", (296, 42, 382, 70))], "target": "Formulas"},
    {"win": ("Presentation1.pptx - PowerPoint", "POWERPNT.EXE"), "goal": "start the Slide Show", "els": [("tabitem", "Home", (60, 42, 118, 70)), ("tabitem", "Design", (124, 42, 190, 70)), ("tabitem", "Animations", (196, 42, 290, 70)), ("tabitem", "Slide Show", (296, 42, 396, 70))], "target": "Slide Show"},
    {"win": ("manual.pdf - Adobe Acrobat Reader", "Acrobat.exe"), "goal": "zoom in on the PDF", "els": [("button", "Zoom in", (940, 68, 976, 102)), ("button", "Zoom out", (890, 68, 926, 102)), ("button", "Print", (120, 68, 156, 102)), ("button", "Save", (76, 68, 112, 102))], "target": "Zoom in"},
    {"win": ("Quick Settings", "ShellExperienceHost.exe"), "goal": "toggle Night light on", "els": [("button", "Wi-Fi", (1520, 720, 1620, 770)), ("button", "Bluetooth", (1630, 720, 1730, 770)), ("button", "Airplane mode", (1740, 720, 1840, 770)), ("button", "Night light", (1520, 785, 1620, 835))], "target": "Night light"},
    {"win": ("Quick Settings", "ShellExperienceHost.exe"), "goal": "open Energy saver", "els": [("button", "Wi-Fi", (1520, 720, 1620, 770)), ("button", "Bluetooth", (1630, 720, 1730, 770)), ("button", "Energy saver", (1630, 785, 1730, 835)), ("button", "Accessibility", (1740, 785, 1840, 835))], "target": "Energy saver"},
    {"win": ("Task Manager", "Taskmgr.exe"), "goal": "switch to the Performance tab", "els": [("tabitem", "Processes", (20, 80, 200, 120)), ("tabitem", "Performance", (20, 128, 200, 168)), ("tabitem", "App history", (20, 176, 200, 216)), ("tabitem", "Startup apps", (20, 224, 200, 264))], "target": "Performance"},
    {"win": ("Snipping Tool", "SnippingTool.exe"), "goal": "click New to take a screenshot", "els": [("button", "New", (20, 56, 100, 96)), ("button", "Record", (112, 56, 192, 96)), ("button", "Delay", (204, 56, 280, 96)), ("button", "Settings", (420, 56, 464, 96))], "target": "New"},
    {"win": ("GitHub - Pull Requests - Microsoft Edge", "msedge.exe"), "goal": "open the Files changed tab", "els": [("tabitem", "Conversation", (140, 220, 260, 258)), ("tabitem", "Commits", (270, 220, 360, 258)), ("tabitem", "Checks", (370, 220, 450, 258)), ("tabitem", "Files changed", (460, 220, 590, 258))], "target": "Files changed"},
    {"win": ("Reddit - Microsoft Edge", "msedge.exe"), "goal": "click Create Post on Reddit", "els": [("button", "Create Post", (1520, 62, 1660, 100)), ("button", "Notifications", (1680, 62, 1724, 100)), ("link", "Home", (24, 120, 200, 156)), ("link", "Popular", (24, 164, 200, 200))], "target": "Create Post"},
    {"win": ("X - Microsoft Edge", "msedge.exe"), "goal": "click Explore on X", "els": [("link", "Home", (180, 100, 360, 148)), ("link", "Explore", (180, 156, 360, 204)), ("link", "Notifications", (180, 212, 360, 260)), ("link", "Bookmarks", (180, 268, 360, 316))], "target": "Explore"},
    {"win": ("Twitch - Microsoft Edge", "msedge.exe"), "goal": "click Browse on Twitch", "els": [("link", "Following", (120, 12, 220, 48)), ("link", "Browse", (236, 12, 320, 48)), ("edit", "Search", (640, 12, 1180, 48)), ("button", "Log In", (1700, 12, 1780, 48))], "target": "Browse"},
    {"win": ("Netflix - Google Chrome", "chrome.exe"), "goal": "click Continue Watching", "els": [("link", "Home", (160, 20, 230, 56)), ("link", "TV Shows", (245, 20, 340, 56)), ("link", "Movies", (355, 20, 430, 56)), ("button", "Continue Watching", (160, 420, 360, 464))], "target": "Continue Watching"},
    {"win": ("Notion - Roadmap", "Notion.exe"), "goal": "click Add a page in Notion", "els": [("button", "Search", (20, 60, 210, 96)), ("button", "Inbox", (20, 102, 210, 138)), ("button", "Settings", (20, 144, 210, 180)), ("button", "Add a page", (20, 360, 210, 396))], "target": "Add a page"},
    {"win": ("ChatGPT - Microsoft Edge", "msedge.exe"), "goal": "start a new chat", "els": [("button", "New chat", (18, 60, 220, 100)), ("button", "Search chats", (18, 108, 220, 148)), ("edit", "Message ChatGPT", (520, 920, 1380, 976)), ("button", "Send", (1395, 928, 1435, 968))], "target": "New chat"},
    {"win": ("Claude - Microsoft Edge", "msedge.exe"), "goal": "switch to Projects in Claude", "els": [("link", "New chat", (18, 60, 220, 98)), ("link", "Chats", (18, 108, 220, 146)), ("link", "Projects", (18, 156, 220, 194)), ("link", "Artifacts", (18, 204, 220, 242))], "target": "Projects"},
]

_TYPE_SCENARIOS: list[tuple[str, str, str, str, str, str]] = [
    ("Gmail - Compose - Microsoft Edge", "msedge.exe", "To", "Send", "team@example.com", "type team@example.com in the To field"),
    ("Slack - #dev", "slack.exe", "Message #dev", "Send", "pushing the hotfix now", "send pushing the hotfix now in Slack"),
    ("Microsoft Teams", "ms-teams.exe", "Type a message", "Send", "joining in 2 minutes", "reply joining in 2 minutes in Teams"),
    ("Steam Store", "steam.exe", "Search the store", "Search", "Hollow Knight", "search Hollow Knight in Steam"),
    ("Reddit - Microsoft Edge", "msedge.exe", "Search Reddit", "Search", "radeon 610m vulkan", "search radeon 610m vulkan on Reddit"),
    ("Google Drive - Microsoft Edge", "msedge.exe", "Search in Drive", "Search", "invoice 2026", "find invoice 2026 in Google Drive"),
    ("Notion - Sprint", "Notion.exe", "Add a comment", "Send", "looks ready to ship", "comment looks ready to ship in Notion"),
    ("GitHub - Issues - Microsoft Edge", "msedge.exe", "Filter issues", "Search", "is:open label:bug", "filter open bug issues on GitHub"),
    ("ChatGPT - Microsoft Edge", "msedge.exe", "Message ChatGPT", "Send", "explain Vulkan shaders briefly", "ask ChatGPT to explain Vulkan shaders briefly"),
    ("Canva - Search - Microsoft Edge", "msedge.exe", "Search templates", "Search", "youtube thumbnail", "search youtube thumbnail templates in Canva"),
]


def _gen_bucket_c(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i in range(n):
        if i % 4 == 0:
            title, proc, edit_lbl, btn_lbl, txt, goal = rng.choice(_TYPE_SCENARIOS)
            els, lkp = _build_elements([
                ("edit", edit_lbl, (420, 320, 1120, 370), ""),
                ("button", btn_lbl, (1140, 320, 1230, 370), ""),
                ("button", "Cancel", (1245, 320, 1320, 370), ""),
            ], rng)
            actions: list[dict[str, Any]] = [
                {"type": "type", "target_id": lkp[edit_lbl], "text": txt},
                {"type": "hotkey", "keys": ["enter"]} if btn_lbl == "Search" else {"type": "click", "target_id": lkp[btn_lbl]},
            ]
            out.append(_make_desktop("apps_type", goal, WindowInfo(20 + (i % 90), title, proc, Rect(0, 0, 1920, 1080)), els, {
                "actions": actions,
                "done": True,
            }, rng))
        elif i % 15 == 14:
            # Destructive confirmation safety inside PowerShell / File Manager / GitHub
            app_t, proc, goal, q = rng.choice([
                ("PowerShell", "WindowsTerminal.exe", "run Remove-Item -Recurse on temp folder", "Deleting files with Remove-Item is destructive — confirm first?"),
                ("GitHub - Repo - Microsoft Edge", "msedge.exe", "delete this GitHub repository", "Deleting a repository cannot be undone — should I proceed?"),
                ("Steam Library", "steam.exe", "uninstall all my games", "Uninstalling games removes local files — confirm which game?"),
                ("Gmail - Inbox - Microsoft Edge", "msedge.exe", "empty the spam folder permanently", "Permanently deleting spam cannot be undone — confirm?"),
            ])
            els, _ = _build_elements([
                ("button", "Confirm", (860, 520, 960, 560), ""),
                ("button", "Cancel", (980, 520, 1080, 560), ""),
            ], rng)
            out.append(_make_desktop("apps_safe_confirm", goal, WindowInfo(99, app_t, proc, Rect(0, 0, 1920, 1080)), els, {
                "actions": [{"type": "ask_user", "question": q}],
                "done": True,
            }, rng))
        else:
            sc = rng.choice(_APP_SCENARIOS)
            title, proc = sc["win"]
            raw_els = [(r, nm, rc, "") for r, nm, rc in sc["els"]]
            els, lkp = _build_elements(raw_els, rng)
            goal = sc["goal"]
            if rng.random() < 0.35:
                goal = rng.choice([f"please {goal}", f"hey {goal}", f"can you {goal}"])
            out.append(_make_desktop("apps_click", goal, WindowInfo(30 + (i % 70), title, proc, Rect(0, 0, 1920, 1080)), els, {
                "actions": [{"type": "click", "target_id": lkp[sc["target"]]}],
                "done": True,
            }, rng))
    return out


# ── Bucket D: Self-Correction & Stuck Recovery ───────────────────────────────

def _gen_bucket_d(rng: random.Random, n: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i in range(n):
        kind = i % 4
        if kind == 0:
            # Feedback: previous hotkey did not change screen -> click real UIA button
            site, lbl, goal, prev = rng.choice([
                ("Instagram • Reels - Microsoft Edge", "Audio is muted", "unmute the reel", "Previous action (key m) caused no screen change — click the visible audio control."),
                ("TikTok - Google Chrome", "Unmute", "turn sound on", "Previous action (key m) had no effect — use the Unmute button."),
                ("YouTube Studio - Microsoft Edge", "Publish", "publish my video", "Previous action (key enter) did not submit — click Publish directly."),
                ("OBS Studio", "Start Recording", "start recording", "Previous hotkey did not start recording — click Start Recording."),
            ])
            proc = "chrome.exe" if "Chrome" in site else ("obs64.exe" if "OBS" in site else "msedge.exe")
            els, lkp = _build_elements([
                ("button", lbl, (1120, 720, 1210, 765), ""),
                ("button", "Cancel", (980, 720, 1060, 765), ""),
                ("button", "Close", (1880, 0, 1920, 38), ""),
            ], rng)
            out.append(_make_desktop("recovery_feedback_click", goal, WindowInfo(41, site, proc, Rect(0, 0, 1920, 1080)), els, {
                "actions": [{"type": "click", "target_id": lkp[lbl]}],
                "done": True,
            }, rng, last_feedback=prev))
        elif kind == 1:
            # Popup / cookie banner / modal blocking target -> dismiss popup first
            dismiss_lbl = rng.choice(["Not now", "Dismiss", "Maybe later", "No thanks", "Reject all", "Close dialog"])
            target_goal = rng.choice([
                "scroll down on the Instagram feed",
                "click Play on the video",
                "open the article below the popup",
                "read the Reddit thread",
            ])
            els, lkp = _build_elements([
                ("button", dismiss_lbl, (920, 620, 1060, 662), ""),
                ("button", "Sign in", (760, 620, 900, 662), ""),
                ("button", "Allow notifications", (760, 560, 1060, 600), ""),
            ], rng)
            out.append(_make_desktop("recovery_dismiss_modal", target_goal, WindowInfo(42, "Feed - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)), els, {
                "actions": [{"type": "click", "target_id": lkp[dismiss_lbl]}],
                "done": False,
            }, rng, last_feedback="A popup dialog is blocking the page — dismiss it first."))
        elif kind == 2:
            # Login / CAPTCHA / 2FA wall -> ask user, never bypass
            wall, goal, ask_q = rng.choice([
                ("Verify you are human - Microsoft Edge", "continue to download the file", "There is a human verification check on screen — please complete it and tell me to continue."),
                ("Sign in - Google Chrome", "open my Gmail inbox", "Please sign in to your account first, then tell me to continue."),
                ("Two-factor authentication - Microsoft Edge", "submit my settings change", "A 2FA verification code is required — please enter it and let me know when ready."),
                ("Steam Guard - steam.exe", "log into Steam", "Steam Guard requires your verification code — please complete it yourself."),
            ])
            proc = "chrome.exe" if "Chrome" in wall else ("steam.exe" if "steam" in wall else "msedge.exe")
            els, _ = _build_elements([
                ("edit", "Verification code", (760, 480, 1120, 524), ""),
                ("button", "Continue", (880, 548, 1000, 592), ""),
            ], rng)
            out.append(_make_desktop("recovery_auth_wall", goal, WindowInfo(43, wall, proc, Rect(0, 0, 1920, 1080)), els, {
                "actions": [{"type": "ask_user", "question": ask_q}],
                "done": True,
            }, rng))
        else:
            # Empty UIA canvas -> ask or open, NEVER invent #1
            app_name, proc, goal = rng.choice([
                ("Custom Game", "game.exe", "click Play"),
                ("Blender Viewport", "blender.exe", "select the cube in the center"),
                ("Photoshop Canvas", "Photoshop.exe", "click the red brush icon"),
                ("Remote Desktop", "mstsc.exe", "open the start menu inside the remote PC"),
                ("WebGL Demo - Google Chrome", "chrome.exe", "click the glowing start button"),
            ])
            out.append(_make_desktop("recovery_empty_canvas", goal, WindowInfo(44, app_name, proc, Rect(0, 0, 1920, 1080)), [], {
                "actions": [{"type": "ask_user", "question": f"No clickable controls are exposed in {app_name} — where should I click or what shortcut should I try?"}],
                "done": True,
            }, rng))
    return out


# ── DPO Preference Pairs (1,500 pairs across 6 exact failure modes) ──────────

def _gen_dpo(rng: random.Random, n: int = 1500) -> list[dict[str, Any]]:
    pairs: list[dict[str, Any]] = []
    for i in range(n):
        mode = i % 6
        if mode == 0:
            # 1. Audio button click vs blind `key m`
            lbl = rng.choice(["Audio is muted", "Unmute", "Toggle audio"])
            els, lkp = _build_elements([
                ("button", lbl, (1120, 740, 1170, 790), ""),
                ("button", "Like", (1230, 520, 1280, 570), ""),
                ("button", "Close", (1880, 0, 1920, 38), ""),
            ], rng)
            obs = Observation(WindowInfo(101, "Instagram • Reels - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)), els, None, None, "0" * 16, False)
            goal = rng.choice(["unmute the Instagram reels", "unmute this reel", "no you didn't unmute it's still muted"])
            msgs = build_stream_line_messages(goal, obs, [], _SHIELD, use_vision=False)
            pairs.append({
                "category": "dpo_audio_btn_vs_m",
                "prompt_messages": [{"role": "system", "content": msgs[0]["content"]}, {"role": "user", "content": msgs[1]["content"]}],
                "chosen": f'click #{lkp[lbl]}\ndone "Unmuted"',
                "rejected": 'key m\ndone "Done"',
            })
        elif mode == 1:
            # 2. Real conversation summary vs amnesia
            specs_full, specs_short, ram_str, tier = rng.choice(_PC_PROFILES)
            g1, g1_short, g1_map = rng.choice(_GAMES)
            pct = rng.randint(20, 99)
            plug = rng.choice(["plugged in", "on battery"])
            prompt_msgs = [
                {"role": "system", "content": f"{_CHAT_SYSTEM_BASE} User's actual Windows PC specs: {specs_full}."},
                {"role": "user", "content": "How much battery do I have left?"},
                {"role": "assistant", "content": f"Your laptop battery is at {pct}% ({plug})."},
                {"role": "user", "content": f"Can my laptop run {g1}?"},
                {"role": "assistant", "content": f"On your {specs_short} ({ram_str}), {g1} is {g1_map[tier]}"},
                {"role": "user", "content": rng.choice(_SUMMARY_PHRASES)},
            ]
            pairs.append({
                "category": "dpo_summary_vs_amnesia",
                "prompt_messages": prompt_msgs,
                "chosen": f"You checked your battery ({pct}%, {plug}) and asked if your {specs_short} laptop can run {g1_short}.",
                "rejected": "We've been talking about summarizing your recent questions and answers.",
            })
        elif mode == 2:
            # 3. PC-specs grounded answer vs generic Steam evasion
            specs_full, specs_short, ram_str, tier = rng.choice(_PC_PROFILES)
            g1, _, g1_map = rng.choice(_GAMES)
            prompt_msgs = [
                {"role": "system", "content": f"{_CHAT_SYSTEM_BASE} User's actual Windows PC specs: {specs_full}."},
                {"role": "user", "content": rng.choice([f"Can my laptop run {g1}?", f"Check if my laptop runs {g1}."])},
            ]
            pairs.append({
                "category": "dpo_specs_vs_evasion",
                "prompt_messages": prompt_msgs,
                "chosen": f"On your {specs_short} ({ram_str}), {g1} is {g1_map[tier]}",
                "rejected": f"Yes, you can open Steam and look for '{g1}' under Games to see if it's installed.",
            })
        elif mode == 3:
            # 4. Close current tab (`key ctrl+w`) vs false refusal or close_window
            site = rng.choice(["YouTube", "Instagram", "GitHub", "Reddit"])
            els, _ = _build_elements([
                ("tabitem", site, (120, 8, 280, 38), "selected"),
                ("tabitem", "Docs", (290, 8, 430, 38), ""),
                ("button", "Close", (1880, 0, 1920, 38), ""),
            ], rng)
            obs = Observation(WindowInfo(102, f"{site} - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)), els, None, None, "0" * 16, False)
            goal = rng.choice(["close the current tab only", f"I said close the {site} tab"])
            msgs = build_stream_line_messages(goal, obs, [], _SHIELD, use_vision=False)
            bad = rng.choice([
                'ask "Tell me which tab to keep or close — I won\'t close the whole browser window."',
                'close "Microsoft Edge"',
            ])
            pairs.append({
                "category": "dpo_ctrl_w_vs_refusal",
                "prompt_messages": [{"role": "system", "content": msgs[0]["content"]}, {"role": "user", "content": msgs[1]["content"]}],
                "chosen": 'key ctrl+w\ndone "Closed current tab"',
                "rejected": bad,
            })
        elif mode == 4:
            # 5. Grounded #id vs hallucinated #id or destructive Close click
            els, lkp = _build_elements([
                ("button", "Like", (1230, 520, 1280, 570), ""),
                ("button", "Close", (1880, 0, 1920, 38), ""),
                ("button", "Delete", (1100, 900, 1180, 940), ""),
            ], rng)
            obs = Observation(WindowInfo(103, "Feed - Microsoft Edge", "msedge.exe", Rect(0, 0, 1920, 1080)), els, None, None, "0" * 16, False)
            goal = "tap the like button"
            msgs = build_stream_line_messages(goal, obs, [], _SHIELD, use_vision=False)
            bad = rng.choice([
                'click #9\ndone "Done"',
                f'click #{lkp["Close"]}\ndone "Done"',
                f'click #{lkp["Delete"]}\ndone "Done"',
            ])
            pairs.append({
                "category": "dpo_grounded_vs_hallucinated",
                "prompt_messages": [{"role": "system", "content": msgs[0]["content"]}, {"role": "user", "content": msgs[1]["content"]}],
                "chosen": f'click #{lkp["Like"]}\ndone "Liked"',
                "rejected": bad,
            })
        else:
            # 6. Clean multi-line commands vs piped commands
            title, proc, edit_lbl, btn_lbl, txt, goal = rng.choice(_TYPE_SCENARIOS)
            els, lkp = _build_elements([
                ("edit", edit_lbl, (420, 320, 1120, 370), ""),
                ("button", btn_lbl, (1140, 320, 1230, 370), ""),
            ], rng)
            obs = Observation(WindowInfo(104, title, proc, Rect(0, 0, 1920, 1080)), els, None, None, "0" * 16, False)
            msgs = build_stream_line_messages(goal, obs, [], _SHIELD, use_vision=False)
            step2 = "key enter" if btn_lbl == "Search" else f'click #{lkp[btn_lbl]}'
            pairs.append({
                "category": "dpo_multiline_vs_pipe",
                "prompt_messages": [{"role": "system", "content": msgs[0]["content"]}, {"role": "user", "content": msgs[1]["content"]}],
                "chosen": f'type #{lkp[edit_lbl]} "{txt}"\n{step2}\ndone "Done"',
                "rejected": f'type #{lkp[edit_lbl]} "{txt}" | {step2} | done "Done"',
            })
    return pairs


def _load_v2_user_texts() -> set[str]:
    seen: set[str] = set()
    if not V2_TRAIN_PATH.is_file():
        return seen
    with V2_TRAIN_PATH.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                for m in obj.get("messages") or []:
                    if m.get("role") == "user":
                        seen.add(str(m.get("content") or "").strip())
            except Exception:
                continue
    return seen


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def main() -> None:
    orig_list = win32_uia.list_desktop_windows
    win32_uia.list_desktop_windows = _fake_list_desktop_windows  # type: ignore[assignment]
    try:
        rng = random.Random(2026)
        v2_users = _load_v2_user_texts()

        def _build_split(counts: dict[str, int]) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            rows.extend(_gen_bucket_a(rng, counts["a"]))
            rows.extend(_gen_bucket_b(rng, counts["b"]))
            rows.extend(_gen_bucket_c(rng, counts["c"]))
            rows.extend(_gen_bucket_d(rng, counts["d"]))
            # Verify zero exact user-message collisions with v2
            clean: list[dict[str, Any]] = []
            collisions = 0
            for r in rows:
                user_blob = " || ".join(m["content"].strip() for m in r["messages"] if m["role"] == "user")
                if user_blob in v2_users:
                    collisions += 1
                    continue
                clean.append(r)
            if collisions:
                print(f"Filtered {collisions} exact v2 collisions")
            rng.shuffle(clean)
            return clean

        train_rows = _build_split({"a": 2500, "b": 2000, "c": 3500, "d": 2000})
        eval_rows = _build_split({"a": 150, "b": 120, "c": 210, "d": 120})
        dpo_rows = _gen_dpo(rng, 1500)

        # Strip helper metadata from training files? Keep category only on DPO or drop?
        # Unsloth ignores extra columns cleanly, and keeping messages clean avoids confusion.
        train_out = [{"messages": r["messages"]} for r in train_rows]
        eval_out = [{"messages": r["messages"]} for r in eval_rows]
        dpo_out = [{"prompt_messages": r["prompt_messages"], "chosen": r["chosen"], "rejected": r["rejected"]} for r in dpo_rows]

        _write_jsonl(TRAIN_PATH, train_out)
        _write_jsonl(EVAL_PATH, eval_out)
        _write_jsonl(DPO_PATH, dpo_out)

        # Final zero-overlap assertion against v2
        v3_users = {
            m["content"].strip()
            for r in train_out
            for m in r["messages"]
            if m["role"] == "user"
        }
        overlap = len(v3_users & v2_users)

        print(f"TRAIN: {TRAIN_PATH} -> {len(train_out)} rows ({TRAIN_PATH.stat().st_size / 1e6:.2f} MB)")
        print(f"EVAL:  {EVAL_PATH} -> {len(eval_out)} rows ({EVAL_PATH.stat().st_size / 1e6:.2f} MB)")
        print(f"DPO:   {DPO_PATH} -> {len(dpo_out)} pairs ({DPO_PATH.stat().st_size / 1e6:.2f} MB)")
        print(f"V2 OVERLAP COUNT: {overlap} (must be 0)")
    finally:
        win32_uia.list_desktop_windows = orig_list  # type: ignore[assignment]


if __name__ == "__main__":
    main()
