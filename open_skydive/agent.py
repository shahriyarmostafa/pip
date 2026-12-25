"""Agent controller orchestrating observation, zero-spend planning, guardrails, and safety gates."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from typing import Any

from open_skydive.config import AppConfig
from open_skydive.driver.base import PlatformDriver
from open_skydive.guardrails import check_goal_action_mismatch, evaluate_batch
from open_skydive.models import Action, HudState
from open_skydive.planner import build_messages, parse_plan_response, should_escalate_to_vision
from open_skydive.privacy import AuditLogger, PrivacyShield
from open_skydive.router import BudgetExceededError, NoFreeModelError, OpenRouterClient
from open_skydive.voice.stt import OptionalVoiceSTT
from open_skydive.voice.tts import OfflineTTS


_EXPECTED_CHANGE_ACTIONS = frozenset(
    {"open_app", "focus_window", "minimize_window", "maximize_window", "close_window", "wait"}
)
_PIXEL_CHANGE_OK_ACTIONS = frozenset({"hover", "scroll", "type", "hotkey"})
_PASSIVE_ONLY_ACTIONS = frozenset({"hover", "wait", "focus_window"})
_NEEDS_TYPE_RE = re.compile(r"\b(?:type|write|search)\b", re.IGNORECASE)
_NEEDS_PLAY_RE = re.compile(r"\bplay\b", re.IGNORECASE)
_NEEDS_SUBMIT_RE = re.compile(r"\b(?:search|submit|look\s+up|google)\b", re.IGNORECASE)
_MULTI_PART_GOAL_RE = re.compile(r"\b(?:and|then|type|write|play|search|click|press|scroll)\b", re.IGNORECASE)
_NO_PIXEL_CHECK_ACTIONS = frozenset(
    {
        "hotkey", "scroll", "minimize_window", "maximize_window",
        "close_window", "focus_window", "open_app", "wait", "hover", "done", "ask_user",
    }
)


def _is_hex64(val: str) -> bool:
    if len(val) != 16:
        return False
    try:
        int(val, 16)
        return True
    except ValueError:
        return False


def _hashes_diverged(h1: str, h2: str, min_bits: int = 22) -> bool:
    """Return True when two hashes indicate a major screen change, ignoring minor motion/video."""
    if not h1 or not h2 or h1 == h2:
        return False
    if _is_hex64(h1) and _is_hex64(h2):
        return (int(h1, 16) ^ int(h2, 16)).bit_count() >= min_bits
    return True


def _is_overlay_win(win: Any) -> bool:
    try:
        from open_skydive.driver import win32_uia

        return bool(win32_uia.is_overlay_window(win))
    except Exception:
        return False


class AgentController:
    """Runs the OS-agnostic observe -> plan -> guardrail -> act loop on a background thread."""

    def __init__(
        self,
        config: AppConfig,
        driver: PlatformDriver,
        router: OpenRouterClient,
        shield: PrivacyShield,
        audit: AuditLogger,
        tts: OfflineTTS | None = None,
        stt: OptionalVoiceSTT | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.config = config
        self.driver = driver
        self.router = router
        self.shield = shield
        self.audit = audit
        self.tts = tts
        self.stt = stt
        self._on_event = on_event

        self._lock = threading.Lock()
        self._running = threading.Event()
        self._stop_event = threading.Event()
        self._abort_reason = ""
        self._confirm_event = threading.Event()
        self._confirm_approved = False
        self._elevated_event = threading.Event()
        self._elevated_resumed = False
        self._text_only = False
        self._history: list[dict[str, str]] = []
        self._worker: threading.Thread | None = None

    def _scrub(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.shield.redact_text(value)
        if isinstance(value, dict):
            return {
                (self.shield.redact_text(k) if isinstance(k, str) else k): self._scrub(v)
                for k, v in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self._scrub(item) for item in value]
        return value

    def _emit(self, event: dict[str, Any]) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(self._scrub(event))
        except Exception:
            pass

    def _set_state(self, state: HudState) -> None:
        self._emit({"type": "state", "state": state.value})

    def _speak(self, text: str) -> None:
        if self.tts is not None and text:
            self.tts.speak(self.shield.redact_text(text))

    def _on_kill_switch(self) -> None:
        with self._lock:
            if not self._abort_reason:
                self._abort_reason = "Kill switch triggered"
        self._stop_event.set()
        self._confirm_event.set()
        self._elevated_event.set()
        if self.tts is not None:
            self.tts.stop()

    def _check_abort(self) -> str | None:
        if self._stop_event.is_set():
            with self._lock:
                return self._abort_reason or "Stopped by user"
        if self.driver.is_corner_failsafe():
            with self._lock:
                self._abort_reason = "Corner failsafe triggered"
            self._stop_event.set()
            return "Corner failsafe triggered"
        return None

    def _record_turn(self, goal: str, summary: str) -> None:
        limit = max(0, int(self.config.session_turn_limit))
        if limit == 0:
            self._history.clear()
            return
        self._history.append({"role": "user", "content": self.shield.redact_text(goal)})
        self._history.append({"role": "assistant", "content": self.shield.redact_text(summary)})
        max_messages = limit * 2
        if len(self._history) > max_messages:
            del self._history[:-max_messages]

    def _budget_snapshot(self) -> tuple[int, int]:
        budget = getattr(self.router, "budget", None)
        count = int(getattr(budget, "count", 0)) if budget is not None else 0
        limit = int(getattr(budget, "daily_limit", self.config.daily_request_limit)) if budget is not None else self.config.daily_request_limit
        return count, limit

    def _vision_enabled(self) -> bool:
        return bool(self.config.vision_enabled) and not self._text_only

    def _wait_for_confirmation(
        self,
        reasons: list[str],
        actions: list[Action],
        thought: str,
        speak: str,
        model_id: str,
    ) -> bool:
        self._confirm_approved = False
        self._confirm_event.clear()
        self._set_state(HudState.CONFIRM)
        self._emit(
            {
                "type": "confirm",
                "reasons": list(reasons),
                "actions": [a.type for a in actions],
                "thought": thought,
                "speak": speak,
                "model": model_id,
            }
        )
        self.audit.record(
            {
                "event": "confirm_requested",
                "reasons": list(reasons),
                "actions": [a.type for a in actions],
                "model": model_id,
            }
        )
        while not self._confirm_event.is_set():
            if self._check_abort() is not None:
                return False
            self._confirm_event.wait(0.05)
        if self._stop_event.is_set():
            return False
        return self._confirm_approved

    def _wait_for_elevated(self, window_title: str, process_name: str) -> bool:
        self._elevated_resumed = False
        self._elevated_event.clear()
        self._set_state(HudState.CONFIRM)
        self._emit(
            {
                "type": "elevated",
                "window": window_title,
                "process": process_name,
                "message": f"Elevated window detected: {window_title}",
            }
        )
        self.audit.record(
            {
                "event": "elevated_paused",
                "window": window_title,
                "process": process_name,
            }
        )
        while not self._elevated_event.is_set():
            if self._check_abort() is not None:
                return False
            self._elevated_event.wait(0.05)
        if self._stop_event.is_set():
            return False
        return self._elevated_resumed

    def _emit_blocked(self, reason: str, window_title: str) -> None:
        agy = getattr(self.router, "_antigravity_client", None)
        if agy is not None and hasattr(agy, "clear_vision_image"):
            try:
                agy.clear_vision_image()
            except Exception:
                pass
        self.audit.record({"event": "window_blocked", "reason": reason, "window": window_title})
        self._set_state(HudState.BLOCKED)
        self._emit({"type": "blocked", "reason": reason, "window": window_title})
        self._speak("Paused because this window is protected.")

    def _emit_abort(self, reason: str) -> None:
        self.audit.record({"event": "task_aborted", "reason": reason})
        self._set_state(HudState.IDLE)
        self._emit({"type": "done", "message": reason, "aborted": True})

    def _wait_for_window_change(self, pre_hwnd: int, max_seconds: float = 0.45) -> bool:
        """Poll active hwnd in short ticks and return early as soon as a new window appears."""
        deadline = time.monotonic() + max(0.0, float(max_seconds))
        while time.monotonic() < deadline:
            if self._stop_event.is_set():
                return False
            try:
                cur = self.driver.active_window_info()
                if cur.hwnd != pre_hwnd and not _is_overlay_win(cur):
                    return True
            except Exception:
                pass
            time.sleep(0.04)
        return False

    def _maybe_restore_focus(self, target_hwnd: int) -> None:
        if target_hwnd <= 0:
            return
        try:
            current = self.driver.active_window_info()
            title_low = (current.title or "").lower()
            if "open skydive" in title_low or title_low.strip() in ("companion", "companion caption"):
                self.driver.focus_hwnd(target_hwnd)
        except Exception:
            pass

    def run_goal(self, goal: str, override_budget: bool = False) -> None:
        """Start goal execution on a daemon worker thread."""
        with self._lock:
            if self._running.is_set():
                already_running = True
            else:
                already_running = False
                self._running.set()
        if already_running:
            self._emit({"type": "error", "message": "A task is already running."})
            return
        try:
            self._worker = threading.Thread(
                target=self.run_goal_sync,
                args=(goal, override_budget),
                name="open-skydive-agent",
                daemon=True,
            )
            self._worker.start()
        except Exception:
            self._running.clear()
            raise

    def run_goal_sync(self, goal: str, override_budget: bool = False) -> None:
        """Execute a goal synchronously with task-scoped kill switch, guardrails, and budget caps."""
        clean_goal = (goal or "").strip()
        if not clean_goal:
            self._running.clear()
            self._emit({"type": "error", "message": "Goal cannot be empty."})
            return

        with self._lock:
            self._abort_reason = ""
            self._running.set()
        self._stop_event.clear()
        self._confirm_event.clear()
        self._elevated_event.clear()
        self._confirm_approved = False
        self._elevated_resumed = False

        armed = False
        try:
            self.driver.arm_kill_switch(self._on_kill_switch, hotkey=self.config.kill_switch_hotkey)
            armed = True
            self._set_state(HudState.THINKING)
            calls_used = 0
            vision_calls_used = 0
            last_call_used_vision = False
            no_effect_retries = 0
            stagnant_calls = 0
            last_batch_sig: tuple[tuple[str, int | None], ...] | None = None
            last_feedback = ""
            last_batch_no_change = False
            approved_elevated_hwnd: int | None = None
            executed_summary: list[str] = []

            while calls_used < self.config.max_calls_per_task:
                abort_reason = self._check_abort()
                if abort_reason is not None:
                    self._emit_abort(abort_reason)
                    return

                window = self.driver.active_window_info()
                w_low = (window.title or "").strip().lower()
                if (w_low in ("companion", "companion caption") or "open skydive" in w_low) and hasattr(self.driver, "focus_last_desktop_window"):
                    if self.driver.focus_last_desktop_window():
                        time.sleep(0.08)
                        window = self.driver.active_window_info()
                block_reason = self.shield.is_window_blocked(window)
                if block_reason is not None:
                    self._emit_blocked(block_reason, window.title)
                    return

                is_elevated = window.is_elevated or self.driver.is_elevated(window.hwnd)
                if is_elevated and window.hwnd != approved_elevated_hwnd:
                    target_hwnd = window.hwnd
                    resumed = self._wait_for_elevated(window.title, window.process_name)
                    if not resumed:
                        abort_reason = self._check_abort() or "Cancelled on elevated window"
                        self._emit_abort(abort_reason)
                        return
                    approved_elevated_hwnd = target_hwnd
                    self._maybe_restore_focus(target_hwnd)
                    # Re-check active window after user resumes in case focus shifted.
                    window = self.driver.active_window_info()
                    block_reason = self.shield.is_window_blocked(window)
                    if block_reason is not None:
                        self._emit_blocked(block_reason, window.title)
                        return

                self._set_state(HudState.THINKING)
                t_cap0 = time.perf_counter()
                obs = self.driver.observe(
                    include_screenshot=False,
                    max_nodes=self.config.uia_max_nodes,
                    max_width=self.config.vision_max_width,
                    jpeg_quality=self.config.vision_jpeg_quality,
                )
                capture_ms = (time.perf_counter() - t_cap0) * 1000.0
                post_obs_block = self.shield.is_window_blocked(obs.window)
                if post_obs_block is not None:
                    self._emit_blocked(post_obs_block, obs.window.title)
                    return

                use_vision = should_escalate_to_vision(
                    obs,
                    clean_goal,
                    min_uia_nodes=self.config.vision_min_uia_nodes,
                    last_batch_no_change=last_batch_no_change,
                    vision_enabled=self._vision_enabled(),
                )
                if use_vision and (
                    vision_calls_used >= 2
                    or (last_call_used_vision and not last_batch_no_change)
                ):
                    use_vision = False
                last_call_used_vision = use_vision
                if use_vision:
                    vision_calls_used += 1
                if use_vision:
                    if last_batch_no_change:
                        lc = getattr(self.driver, "_live_cache", None)
                        if lc is not None and hasattr(lc, "invalidate"):
                            try:
                                lc.invalidate()
                            except Exception:
                                pass
                    t_vis0 = time.perf_counter()
                    obs = self.driver.observe(
                        include_screenshot=True,
                        max_nodes=self.config.uia_max_nodes,
                        max_width=self.config.vision_max_width,
                        jpeg_quality=self.config.vision_jpeg_quality,
                    )
                    capture_ms += (time.perf_counter() - t_vis0) * 1000.0
                    post_vis_block = self.shield.is_window_blocked(obs.window)
                    if post_vis_block is not None:
                        self._emit_blocked(post_vis_block, obs.window.title)
                        return

                messages = build_messages(
                    clean_goal,
                    obs,
                    self._history,
                    self.shield,
                    use_vision=use_vision,
                    last_feedback=last_feedback,
                )

                calls_used += 1
                t_mod0 = time.perf_counter()
                try:
                    raw_reply, model_id = self.router.chat(
                        messages,
                        vision=use_vision,
                        override_budget=override_budget,
                    )
                except NoFreeModelError as exc:
                    if use_vision:
                        # Automatic fast fallback to text pool when vision models fail/timeout.
                        text_messages = build_messages(
                            clean_goal,
                            obs,
                            self._history,
                            self.shield,
                            use_vision=False,
                            last_feedback=last_feedback,
                        )
                        try:
                            raw_reply, model_id = self.router.chat(
                                text_messages,
                                vision=False,
                                override_budget=override_budget,
                            )
                        except BudgetExceededError as bexc:
                            count, limit = self._budget_snapshot()
                            self.audit.record({"event": "budget_exceeded", "count": count, "limit": limit})
                            self._set_state(HudState.BLOCKED)
                            self._emit(
                                {
                                    "type": "budget",
                                    "message": str(bexc),
                                    "count": count,
                                    "limit": limit,
                                }
                            )
                            self._speak("Daily free request limit reached.")
                            return
                        except NoFreeModelError as exc2:
                            self.audit.record({"event": "no_free_model", "error": str(exc2)})
                            self._set_state(HudState.ERROR)
                            self._emit({"type": "error", "message": str(exc2)})
                            return
                        except Exception as exc2:
                            msg = self.shield.redact_text(str(exc2))
                            self.audit.record({"event": "router_error", "error": msg})
                            self._set_state(HudState.ERROR)
                            self._emit({"type": "error", "message": msg})
                            return
                    else:
                        self.audit.record({"event": "no_free_model", "error": str(exc)})
                        self._set_state(HudState.ERROR)
                        self._emit({"type": "error", "message": str(exc)})
                        return
                except BudgetExceededError as exc:
                    count, limit = self._budget_snapshot()
                    self.audit.record({"event": "budget_exceeded", "count": count, "limit": limit})
                    self._set_state(HudState.BLOCKED)
                    self._emit(
                        {
                            "type": "budget",
                            "message": str(exc),
                            "count": count,
                            "limit": limit,
                        }
                    )
                    self._speak("Daily free request limit reached.")
                    return
                except Exception as exc:
                    msg = self.shield.redact_text(str(exc))
                    self.audit.record({"event": "router_error", "error": msg})
                    self._set_state(HudState.ERROR)
                    self._emit({"type": "error", "message": msg})
                    return

                model_ms = (time.perf_counter() - t_mod0) * 1000.0
                try:
                    batch_cap = (
                        max(self.config.max_actions_per_batch, 5)
                        if str(model_id).startswith("antigravity/")
                        else self.config.max_actions_per_batch
                    )
                    plan = parse_plan_response(raw_reply, max_actions=batch_cap)
                except ValueError as exc:
                    self.audit.record({"event": "invalid_plan_json", "model": model_id, "error": str(exc)})
                    last_feedback = f"Previous reply was invalid JSON ({exc}). Return ONLY one valid JSON object."
                    self._emit(
                        {
                            "type": "step",
                            "message": f"Retrying after invalid JSON: {exc}",
                            "model": model_id,
                            "call": calls_used,
                        }
                    )
                    continue

                if plan.speak:
                    self._speak(plan.speak)

                mismatch = check_goal_action_mismatch(clean_goal, plan.actions)
                if mismatch is not None:
                    self.audit.record({"event": "accidental_action_blocked", "reason": mismatch, "model": model_id})
                    last_feedback = (
                        f"Blocked accidental action ({mismatch}). "
                        "Only do what the user asked, or emit ask_user if ambiguous."
                    )
                    last_batch_no_change = False
                    self._emit(
                        {
                            "type": "step",
                            "message": f"Blocked accidental action: {mismatch}",
                            "model": model_id,
                            "call": calls_used,
                        }
                    )
                    continue

                decision = evaluate_batch(
                    plan.actions,
                    obs.elements,
                    model_requires_confirm=plan.requires_confirm,
                    confirm_gate_enabled=self.config.confirm_gate_enabled,
                )
                if decision.hard_block:
                    reason = "; ".join(decision.reasons) or "Action blocked by local guardrails"
                    self.audit.record({"event": "guardrail_block", "reasons": list(decision.reasons)})
                    self._set_state(HudState.BLOCKED)
                    self._emit({"type": "blocked", "reason": reason, "window": obs.window.title})
                    return

                if decision.requires_confirm:
                    target_hwnd = obs.window.hwnd
                    approved = self._wait_for_confirmation(
                        decision.reasons,
                        plan.actions,
                        plan.thought,
                        plan.speak,
                        model_id,
                    )
                    if not approved:
                        abort_reason = self._check_abort() or "Cancelled by user"
                        self._emit_abort(abort_reason)
                        return
                    self._maybe_restore_focus(target_hwnd)
                    # Re-check active window after confirmation in case focus shifted while waiting.
                    post_confirm_win = self.driver.active_window_info()
                    post_confirm_block = self.shield.is_window_blocked(post_confirm_win)
                    if post_confirm_block is not None:
                        self._emit_blocked(post_confirm_block, post_confirm_win.title)
                        return

                self._set_state(HudState.ACTING)
                pre_hwnd = obs.window.hwnd
                pre_title = obs.window.title
                has_ui_actions = any(a.type not in ("done", "ask_user") for a in plan.actions)
                single_done = len(plan.actions) == 1 and plan.done
                verify_effect = any(a.type not in _NO_PIXEL_CHECK_ACTIONS for a in plan.actions)
                baseline_hash = (
                    self.driver.region_hash(obs.window.rect)
                    if (has_ui_actions and (not single_done or verify_effect))
                    else ("" if single_done else obs.region_hash)
                )
                diverged = False
                ran_action = False
                batch_executed_types: list[str] = []
                execute_ms = 0.0
                count, limit = self._budget_snapshot()

                def _emit_turn_timing() -> None:
                    rec = {
                        "event": "turn_timing",
                        "call": calls_used,
                        "model": model_id,
                        "capture_ms": round(capture_ms, 1),
                        "model_ms": round(model_ms, 1),
                        "execute_ms": round(execute_ms, 1),
                        "actions": len(batch_executed_types),
                    }
                    self.audit.record(rec)
                    self._emit({"type": "timing", **rec})

                for idx, action in enumerate(plan.actions):
                    abort_reason = self._check_abort()
                    if abort_reason is not None:
                        self._emit_abort(abort_reason)
                        return

                    if action.type == "done":
                        msg = action.message or plan.speak or "Done"
                        _emit_turn_timing()
                        self._record_turn(clean_goal, msg)
                        self.audit.record({"event": "task_done", "message": msg, "model": model_id, "calls": calls_used})
                        self._set_state(HudState.DONE)
                        self._emit({"type": "done", "message": msg, "model": model_id, "count": count, "limit": limit})
                        return

                    if action.type == "ask_user":
                        question = action.question or plan.speak or "Please clarify how to proceed."
                        self._record_turn(clean_goal, f"Asked user: {question}")
                        self.audit.record({"event": "ask_user", "question": question, "model": model_id})
                        self._set_state(HudState.IDLE)
                        self._emit(
                            {
                                "type": "done",
                                "message": question,
                                "question": question,
                                "ask_user": True,
                                "model": model_id,
                                "count": count,
                                "limit": limit,
                            }
                        )
                        return

                    if action.type == "open_app" and "companion-island" in (action.app or "").lower():
                        question = "What would you like me to open?"
                        self._record_turn(clean_goal, f"Asked user: {question}")
                        self._set_state(HudState.IDLE)
                        self._emit(
                            {
                                "type": "done",
                                "message": question,
                                "question": question,
                                "ask_user": True,
                                "model": model_id,
                                "count": count,
                                "limit": limit,
                            }
                        )
                        return

                    if action.target_id is not None and not any(el.id == action.target_id for el in obs.elements):
                        if not obs.elements and (not self._vision_enabled() or vision_calls_used >= 2):
                            question = "I couldn't see any clickable controls on this window — where should I click?"
                            self._record_turn(clean_goal, f"Asked user: {question}")
                            self.audit.record({"event": "ask_user", "question": question, "model": model_id})
                            self._set_state(HudState.IDLE)
                            self._emit(
                                {
                                    "type": "done",
                                    "message": question,
                                    "question": question,
                                    "ask_user": True,
                                    "model": model_id,
                                    "count": count,
                                    "limit": limit,
                                }
                            )
                            return
                        diverged = True
                        last_feedback = f"Target id {action.target_id} not in current observation; re-observing."
                        self._emit({"type": "step", "message": last_feedback, "model": model_id})
                        break

                    t_ex0 = time.perf_counter()
                    self.driver.execute(action, obs.elements)
                    execute_ms += (time.perf_counter() - t_ex0) * 1000.0
                    ran_action = True
                    executed_summary.append(action.type)
                    batch_executed_types.append(action.type)
                    self.audit.record(
                        {
                            "event": "action_executed",
                            "action": action.type,
                            "target_id": action.target_id,
                            "model": model_id,
                            "call": calls_used,
                        }
                    )
                    self._emit(
                        {
                            "type": "step",
                            "action": action.type,
                            "thought": plan.thought,
                            "speak": plan.speak,
                            "model": model_id,
                            "call": calls_used,
                            "count": count,
                            "limit": limit,
                        }
                    )

                    remaining_ui = any(a.type not in ("done", "ask_user") for a in plan.actions[idx + 1 :])
                    if remaining_ui:
                        if action.type in _EXPECTED_CHANGE_ACTIONS:
                            if action.type == "open_app":
                                time.sleep(0.15)
                            pre_hwnd = self.driver.active_window_info().hwnd
                            baseline_hash = self.driver.region_hash(obs.window.rect)
                        else:
                            cur_win = self.driver.active_window_info()
                            hwnd_changed = cur_win.hwnd != pre_hwnd and not _is_overlay_win(cur_win)
                            if action.type in _PIXEL_CHANGE_OK_ACTIONS:
                                if hwnd_changed:
                                    diverged = True
                                    last_feedback = (
                                        f"Batch aborted after step {idx + 1} ({action.type}): "
                                        "foreground window changed."
                                    )
                                    self.audit.record(
                                        {
                                            "event": "batch_aborted_divergence",
                                            "step": idx + 1,
                                            "action": action.type,
                                            "hwnd_changed": True,
                                            "hash_changed": False,
                                        }
                                    )
                                    self._emit({"type": "step", "message": last_feedback, "model": model_id})
                                    break
                                baseline_hash = self.driver.region_hash(obs.window.rect)
                            else:
                                next_ui = next(
                                    (a for a in plan.actions[idx + 1 :] if a.type not in ("done", "ask_user")),
                                    None,
                                )
                                allow_dropdown_px = bool(
                                    action.type == "click"
                                    and next_ui is not None
                                    and next_ui.type in ("type", "hotkey")
                                    and next_ui.target_id is None
                                )
                                cur_hash = self.driver.region_hash(obs.window.rect)
                                hash_changed = _hashes_diverged(
                                    baseline_hash,
                                    cur_hash,
                                    min_bits=40 if allow_dropdown_px else 22,
                                )
                                if hwnd_changed or hash_changed:
                                    diverged = True
                                    last_feedback = (
                                        f"Batch aborted after step {idx + 1} ({action.type}): "
                                        "foreground window or screen content changed unexpectedly."
                                    )
                                    self.audit.record(
                                        {
                                            "event": "batch_aborted_divergence",
                                            "step": idx + 1,
                                            "action": action.type,
                                            "hwnd_changed": hwnd_changed,
                                            "hash_changed": hash_changed,
                                        }
                                    )
                                    self._emit({"type": "step", "message": last_feedback, "model": model_id})
                                    break

                if not plan.actions:
                    msg = plan.speak or plan.thought or "Done"
                    self._record_turn(clean_goal, msg)
                    self.audit.record({"event": "task_done", "message": msg, "model": model_id, "calls": calls_used})
                    self._set_state(HudState.DONE)
                    self._emit({"type": "done", "message": msg, "model": model_id, "count": count, "limit": limit})
                    return

                if plan.done and not diverged:
                    if calls_used < self.config.max_calls_per_task and batch_executed_types:
                        if all(t in _PASSIVE_ONLY_ACTIONS for t in batch_executed_types):
                            last_feedback = (
                                "Only passive actions (hover/wait/focus) ran — the goal is NOT complete yet. "
                                "Click, type, or press Enter to finish it."
                            )
                            last_batch_no_change = False
                            continue
                        if (
                            _NEEDS_TYPE_RE.search(clean_goal)
                            and "type" not in executed_summary
                            and set(batch_executed_types).issubset(
                                {"open_app", "click", "double_click", "focus_window", "wait", "hover"}
                            )
                        ):
                            if "open_app" in batch_executed_types:
                                self._wait_for_window_change(pre_hwnd, 0.45)
                            last_feedback = (
                                "Not done yet — you have not typed the text yet. "
                                "Type it and press Enter if needed."
                            )
                            last_batch_no_change = False
                            continue
                        if (
                            _NEEDS_PLAY_RE.search(clean_goal)
                            and not any(t in executed_summary for t in ("click", "double_click", "hotkey"))
                        ):
                            if "open_app" in batch_executed_types:
                                self._wait_for_window_change(pre_hwnd, 0.45)
                            last_feedback = (
                                "Not done yet — playback has not started. "
                                "Click the result or press Enter/play to start playback."
                            )
                            last_batch_no_change = False
                            continue
                        if batch_executed_types == ["open_app"] and _MULTI_PART_GOAL_RE.search(clean_goal):
                            self._wait_for_window_change(pre_hwnd, 0.45)
                            last_feedback = "App opened — now complete the rest of the goal on the new window."
                            last_batch_no_change = False
                            continue
                        if (
                            _NEEDS_SUBMIT_RE.search(clean_goal)
                            and "type" in executed_summary
                            and batch_executed_types[-1] == "type"
                        ):
                            last_feedback = "You typed the query — now press Enter or click Search to submit it."
                            last_batch_no_change = False
                            continue
                        if no_effect_retries < 2 and any(t not in _NO_PIXEL_CHECK_ACTIONS for t in batch_executed_types):
                            time.sleep(0.06)
                            after_win = self.driver.active_window_info()
                            after_hash = self.driver.region_hash(obs.window.rect)
                            win_changed = (after_win.hwnd != pre_hwnd) or (after_win.title != pre_title)
                            px_changed = bool(baseline_hash and after_hash and after_hash != baseline_hash)
                            if baseline_hash and after_hash and not win_changed and not px_changed:
                                no_effect_retries += 1
                                last_batch_no_change = True
                                last_feedback = (
                                    f"Action ({', '.join(batch_executed_types)}) produced NO visible change on screen "
                                    "(window and pixels unchanged). Focus the right control or choose a different "
                                    f"target_id/method to actually fulfill: {clean_goal}"
                                )
                                self._emit(
                                    {
                                        "type": "step",
                                        "message": "Retrying — previous action had no visible effect",
                                        "model": model_id,
                                    }
                                )
                                continue
                            no_effect_retries = 0
                    msg = plan.speak or "Done"
                    _emit_turn_timing()
                    self._record_turn(clean_goal, msg)
                    self.audit.record({"event": "task_done", "message": msg, "model": model_id, "calls": calls_used})
                    self._set_state(HudState.DONE)
                    self._emit({"type": "done", "message": msg, "model": model_id, "count": count, "limit": limit})
                    return

                _emit_turn_timing()
                if ran_action and not diverged:
                    after_hash = self.driver.region_hash(obs.window.rect)
                    last_batch_no_change = bool(baseline_hash and after_hash and after_hash == baseline_hash)
                    last_feedback = f"Executed {', '.join(executed_summary[-self.config.max_actions_per_batch:])}."
                elif not diverged:
                    last_batch_no_change = False
                    last_feedback = "No actions were executed."
                else:
                    last_batch_no_change = False

                sig = tuple((a.type, a.target_id) for a in plan.actions)
                if last_batch_no_change and sig == last_batch_sig:
                    stagnant_calls += 1
                else:
                    stagnant_calls = 0
                last_batch_sig = sig
                if stagnant_calls >= 4:
                    msg = "Stopped after repeated no-progress attempts."
                    self.audit.record({"event": "stagnation_stop", "calls": calls_used})
                    self._set_state(HudState.ERROR)
                    self._emit({"type": "error", "message": msg})
                    return

            msg = f"Reached max calls per task ({self.config.max_calls_per_task})."
            self.audit.record({"event": "max_calls_reached", "calls": calls_used})
            self._set_state(HudState.ERROR)
            self._emit({"type": "error", "message": msg})
        except Exception as exc:
            msg = self.shield.redact_text(str(exc))
            self.audit.record({"event": "driver_error", "error": msg})
            self._set_state(HudState.ERROR)
            self._emit({"type": "error", "message": msg})
        finally:
            try:
                if armed:
                    self.driver.disarm_kill_switch()
            except Exception:
                pass
            finally:
                self._running.clear()

    def approve_confirmation(self) -> None:
        """Approve a paused confirmation gate and resume batch execution."""
        self._confirm_approved = True
        self._confirm_event.set()

    def cancel_confirmation(self) -> None:
        """Reject a paused confirmation gate and stop the current task."""
        self._confirm_approved = False
        self._confirm_event.set()

    def resume_elevated(self) -> None:
        """Acknowledge an elevated foreground window and resume observation."""
        self._elevated_resumed = True
        self._elevated_event.set()

    def stop(self) -> None:
        """Request immediate stop of the active task and wake any paused gate."""
        with self._lock:
            if not self._abort_reason:
                self._abort_reason = "Stopped by user"
        self._stop_event.set()
        self._confirm_event.set()
        self._elevated_event.set()
        if self.tts is not None:
            self.tts.stop()

    def set_text_only(self, enabled: bool) -> None:
        """Toggle text-only UIA mode (disables screenshot escalation when True)."""
        self._text_only = bool(enabled)

    def set_muted(self, muted: bool) -> None:
        """Mute or unmute offline SAPI5 speech output."""
        if self.tts is not None:
            self.tts.set_enabled(not muted)

    def clear_session(self) -> None:
        """Clear the in-memory rolling session turn history."""
        self._history.clear()
