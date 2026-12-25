"""Abstract platform driver contract shared across Phase 1 Windows and Phase 2 Android."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable

from open_skydive.models import Action, Observation, Rect, UIElement, WindowInfo


class PlatformDriver(ABC):
    """OS-agnostic interface for UI observation, input execution, and kill switch."""

    @abstractmethod
    def active_window_info(self) -> WindowInfo:
        """Return metadata for the current foreground window."""

    @abstractmethod
    def is_elevated(self, hwnd: int) -> bool:
        """Return True when the window's owning process runs elevated."""

    @abstractmethod
    def observe(
        self,
        include_screenshot: bool = False,
        max_nodes: int = 120,
        max_width: int = 1280,
        jpeg_quality: int = 70,
    ) -> Observation:
        """Capture UI elements and optionally an annotated screenshot."""

    @abstractmethod
    def region_hash(self, rect: Rect | None = None) -> str:
        """Return a fast perceptual hash for the given screen rect or active window."""

    @abstractmethod
    def execute(self, action: Action, elements: list[UIElement]) -> None:
        """Execute a single atomic UI action."""

    @abstractmethod
    def arm_kill_switch(self, callback: Callable[[], None], hotkey: str = "F12") -> None:
        """Register the task-scoped global kill-switch hotkey."""

    @abstractmethod
    def disarm_kill_switch(self) -> None:
        """Unregister the global kill-switch hotkey."""

    @abstractmethod
    def is_corner_failsafe(self) -> bool:
        """Return True when the pointer is parked in the primary top-left failsafe corner."""

    def focus_hwnd(self, hwnd: int) -> bool:
        """Optionally restore foreground focus to hwnd; default is a safe no-op."""
        return False

    def preview_action(self, action: Action, elements: list[UIElement]) -> None:
        """Optionally glide the pointer overlay to an action target before execution."""
        return
