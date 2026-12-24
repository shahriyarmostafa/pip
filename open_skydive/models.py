"""Shared domain models and enums for Open Skydive."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

SUPPORTED_ACTION_TYPES: tuple[str, ...] = (
    "click",
    "double_click",
    "right_click",
    "hover",
    "drag",
    "type",
    "hotkey",
    "scroll",
    "open_app",
    "focus_window",
    "minimize_window",
    "maximize_window",
    "close_window",
    "wait",
    "ask_user",
    "done",
)


class HudState(StrEnum):
    """Lifecycle states reflected in the HUD."""

    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    ACTING = "acting"
    CONFIRM = "confirm"
    DONE = "done"
    BLOCKED = "blocked"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class Rect:
    """Screen-space rectangle in physical pixels."""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def center(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)


@dataclass(frozen=True, slots=True)
class WindowInfo:
    """Foreground window metadata."""

    hwnd: int
    title: str
    process_name: str
    rect: Rect
    is_elevated: bool = False


@dataclass(frozen=True, slots=True)
class UIElement:
    """Interactive UI Automation node extracted from the foreground window."""

    id: int
    role: str
    name: str
    rect: Rect
    state: str = ""
    value: str = ""
    is_password: bool = False


@dataclass(slots=True)
class Observation:
    """Single-step UI and optional vision snapshot."""

    window: WindowInfo
    elements: list[UIElement]
    image_jpeg: bytes | None = None
    image_size: tuple[int, int] | None = None
    region_hash: str = ""
    used_vision: bool = False


@dataclass(slots=True)
class Action:
    """One atomic UI or control action emitted by the planner."""

    type: str
    target_id: int | None = None
    x: int | None = None
    y: int | None = None
    end_x: int | None = None
    end_y: int | None = None
    text: str | None = None
    keys: list[str] | None = None
    direction: str | None = None
    amount: int | None = None
    app: str | None = None
    window_title: str | None = None
    seconds: float | None = None
    question: str | None = None
    message: str | None = None


@dataclass(slots=True)
class PlanResponse:
    """Structured planner output for a single step."""

    thought: str
    speak: str
    requires_confirm: bool
    actions: list[Action]
    done: bool


@dataclass(slots=True)
class GuardrailDecision:
    """Local deterministic policy verdict on a proposed action batch."""

    requires_confirm: bool
    reasons: list[str]
    hard_block: bool = False
