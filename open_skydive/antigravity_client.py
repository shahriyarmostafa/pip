"""Official Antigravity CLI (agy) client using stream-json with paid overages disabled.

Compliance notes:
- Invokes only the installed official `agy` binary with list argv (shell=False).
- Never extracts OAuth tokens, modifies global settings, or proxies private APIs.
- Forces `{"useG1Credits": false, "toolPermission": "strict", "disableSlashCommands": true}`
  per session so subscription quota exhaustion never triggers paid AI credit overages.
"""

from __future__ import annotations

import atexit
import base64
from collections import deque
from collections.abc import Callable
import json
from pathlib import Path
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import weakref

_QUOTA_KEYWORDS = (
    "quota",
    "rate limit",
    "limit reached",
    "exhausted",
    "resource_exhausted",
    "429",
    "overage",
    "credits",
    "5-hour",
    "weekly limit",
)
_OFFLINE_KEYWORDS = (
    "offline",
    "network",
    "connection refused",
    "connection reset",
    "no such host",
    "dial tcp",
    "dns",
    "unreachable",
    "name or service",
    "socket",
    "timed out",
    "timeout",
)
_PLAN_PREFIX = (
    "IMPORTANT: Do NOT call any tools, shell commands, or file operations. "
    "Reply ONLY with one compact raw JSON object matching the exact schema requested below.\n\n"
)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def check_internet_online(timeout: float = 0.5) -> bool:
    """Fast TCP reachability check without DNS or HTTP overhead."""
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 443)):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


class ConnectivityCache:
    """Thread-safe short-TTL cache of online/offline status with instant runtime overrides."""

    def __init__(
        self,
        ttl_s: float = 15.0,
        probe_fn: Callable[[], bool] = check_internet_online,
    ) -> None:
        self._ttl_s = max(1.0, float(ttl_s))
        self._probe_fn = probe_fn
        self._lock = threading.Lock()
        self._online: bool | None = None
        self._checked_at = 0.0
        self._refreshing = False

    def cached_online(self) -> bool:
        """O(1) non-blocking read; refreshes in the background when stale."""
        now = time.monotonic()
        need_refresh = False
        with self._lock:
            val = True if self._online is None else self._online
            if (self._online is None or (now - self._checked_at) >= self._ttl_s) and not self._refreshing:
                self._refreshing = True
                need_refresh = True
        if need_refresh:
            def _bg() -> None:
                try:
                    self.is_online(force=True)
                finally:
                    with self._lock:
                        self._refreshing = False

            threading.Thread(target=_bg, name="conn-refresh", daemon=True).start()
        return val

    def is_online(self, *, force: bool = False) -> bool:
        now = time.monotonic()
        with self._lock:
            if not force and self._online is not None and (now - self._checked_at) < self._ttl_s:
                return self._online
        try:
            result = bool(self._probe_fn())
        except Exception:
            result = False
        with self._lock:
            self._online = result
            self._checked_at = time.monotonic()
        return result

    def mark(self, online: bool) -> None:
        with self._lock:
            self._online = bool(online)
            self._checked_at = time.monotonic()


class AntigravityError(RuntimeError):
    """Generic official Antigravity CLI failure."""


class AntigravityQuotaError(AntigravityError):
    """Raised when subscription quota or rate limit is reached."""


class AntigravityOfflineError(AntigravityError):
    """Raised when Antigravity CLI cannot reach the network or times out."""


def classify_agy_error(text: str) -> type[AntigravityError]:
    """Classify CLI stderr/error text into quota, offline, or generic Antigravity errors."""
    low = (text or "").lower()
    if any(tok in low for tok in _QUOTA_KEYWORDS):
        return AntigravityQuotaError
    if any(tok in low for tok in _OFFLINE_KEYWORDS):
        return AntigravityOfflineError
    return AntigravityError


def _resolve_agy_bin(explicit: str | None) -> str:
    if explicit is not None:
        return explicit.strip()
    found = shutil.which("agy")
    if found:
        return found
    if sys.platform == "win32":
        candidate = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
        if candidate.is_file():
            return str(candidate)
    return ""


def _strip_json_fences(raw: str) -> str:
    text = (raw or "").strip()
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def _decode_data_image_url(url: str) -> bytes | None:
    if not url.startswith("data:image/") or ";base64," not in url:
        return None
    _, b64 = url.split(";base64,", 1)
    try:
        return base64.b64decode(b64, validate=False)
    except Exception:
        return None


def _flatten_messages_for_prompt(
    messages: list[dict[str, Any]],
    vision_image_path: Path | None = None,
    *,
    compact: bool = False,
) -> tuple[str, bytes | None]:
    jpeg_bytes: bytes | None = None
    body_parts: list[str] = []
    for msg in messages:
        role = str(msg.get("role") or "user").strip().upper()
        if compact and role == "SYSTEM":
            continue
        content = msg.get("content")
        if isinstance(content, list):
            texts: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    txt = str(item.get("text") or "").strip()
                    if txt:
                        texts.append(txt)
                elif isinstance(item, dict) and item.get("type") == "image_url":
                    raw_url = str((item.get("image_url") or {}).get("url") or "")
                    decoded = _decode_data_image_url(raw_url)
                    if decoded:
                        jpeg_bytes = decoded
                elif not isinstance(item, dict):
                    txt = str(item).strip()
                    if txt:
                        texts.append(txt)
            body = "\n".join(texts)
        else:
            body = str(content or "").strip()
        if body:
            body_parts.append(f"[{role}]\n{body}")

    if vision_image_path is not None and jpeg_bytes:
        path_posix = vision_image_path.as_posix()
        prefix = (
            f"A fresh live annotated screenshot of the active window is saved at {path_posix} "
            "(numbered red boxes match Elements IDs). "
            f"Call read_file on {path_posix} ONLY if you need visual inspection beyond Elements, "
            "do NOT call any other tools, and reply ONLY with one compact raw JSON object matching the schema below.\n\n"
        )
    elif compact:
        prefix = "No tools. Reply ONLY one compact raw JSON action object:\n\n"
    else:
        prefix = _PLAN_PREFIX
    return "\n\n".join([prefix, *body_parts]), jpeg_bytes


class AntigravityClient:
    """Persistent `agy --input-format stream-json --output-format stream-json` worker."""

    def __init__(
        self,
        model: str = "gemini-helium-low",
        agy_bin: str | None = None,
        turn_timeout: float = 28.0,
        max_turns_per_session: int = 24,
        idle_ttl_s: float = 600.0,
        quota_cooldown_s: float = 600.0,
        offline_cooldown_s: float = 60.0,
        vision_image_path: Path | str | None = None,
    ) -> None:
        self.model = (model or "gemini-helium-low").strip()
        self._agy_bin = _resolve_agy_bin(agy_bin)
        self._turn_timeout = max(1.0, float(turn_timeout))
        self._max_turns = max(1, int(max_turns_per_session))
        self._idle_ttl_s = max(10.0, float(idle_ttl_s))
        self._quota_cooldown_s = max(1.0, float(quota_cooldown_s))
        self._offline_cooldown_s = max(1.0, float(offline_cooldown_s))
        self._vision_image_path: Path | None = Path(vision_image_path) if vision_image_path else None

        if self._vision_image_path is None:
            settings_obj: dict[str, Any] = {
                "useG1Credits": False,
                "toolPermission": "strict",
                "disableSlashCommands": True,
            }
        else:
            settings_obj = {
                "useG1Credits": False,
                "disableSlashCommands": True,
                "permissions": {
                    "allow": [f"read_file({self._vision_image_path.as_posix()})"],
                    "deny": ["run_command", "write_file", "edit_file", "multi_edit"],
                },
            }
        self._settings_json = json.dumps(settings_obj, separators=(",", ":"))
        self._call_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._stdout_q: queue.Queue[str | None] = queue.Queue()
        self._stderr_tail: deque[str] = deque(maxlen=20)
        self._turns = 0
        self._last_used = 0.0
        self._quota_until = 0.0
        self._offline_until = 0.0

        self_ref = weakref.ref(self)

        def _cleanup() -> None:
            inst = self_ref()
            if inst is not None:
                inst.close()

        atexit.register(_cleanup)

    @property
    def session_turns(self) -> int:
        """Completed turns on the currently warm persistent `agy` session."""
        return self._turns

    def _build_argv(self) -> list[str]:
        return [
            self._agy_bin,
            "--no-server",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--model",
            self.model,
            "--disable-slash-commands",
            "--settings",
            self._settings_json,
        ]

    def available(self) -> bool:
        """Return True when an official `agy` binary path is resolved."""
        return bool(self._agy_bin)

    def cooldown_status(self) -> tuple[str | None, float]:
        """Return active cooldown kind ('quota'|'offline'|None) and remaining seconds."""
        now = time.monotonic()
        with self._state_lock:
            if self._quota_until > now:
                return ("quota", self._quota_until - now)
            if self._offline_until > now:
                return ("offline", self._offline_until - now)
        return (None, 0.0)

    def clear_cooldown(self) -> None:
        """Reset quota/offline cooldown timers (e.g. when user manually selects Auto)."""
        with self._state_lock:
            self._quota_until = 0.0
            self._offline_until = 0.0

    def _set_cooldown(self, err_cls: type[AntigravityError]) -> None:
        now = time.monotonic()
        with self._state_lock:
            if err_cls is AntigravityQuotaError:
                self._quota_until = max(self._quota_until, now + self._quota_cooldown_s)
            elif err_cls is AntigravityOfflineError:
                self._offline_until = max(self._offline_until, now + self._offline_cooldown_s)

    def _raise_if_cooled_down(self) -> None:
        kind, rem = self.cooldown_status()
        if kind == "quota":
            raise AntigravityQuotaError(f"Antigravity quota cooldown active ({rem:.0f}s left)")
        if kind == "offline":
            raise AntigravityOfflineError(f"Antigravity offline cooldown active ({rem:.0f}s left)")

    def _terminate_worker_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._turns = 0
        self._last_used = 0.0
        if proc is None:
            return
        try:
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass
        try:
            if proc.poll() is None:
                proc.wait(timeout=0.4)
        except (subprocess.TimeoutExpired, OSError):
            try:
                proc.terminate()
                proc.wait(timeout=0.6)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    proc.kill()
                except OSError:
                    pass

    def _drain_stdout_q(self, target_q: queue.Queue[str | None]) -> None:
        while True:
            try:
                target_q.get_nowait()
            except queue.Empty:
                break

    def _ensure_worker_locked(self) -> tuple[subprocess.Popen[str], bool]:
        now = time.monotonic()
        proc = self._proc
        expired = proc is not None and (
            proc.poll() is not None
            or self._turns >= self._max_turns
            or (self._last_used > 0.0 and (now - self._last_used) >= self._idle_ttl_s)
        )
        if expired:
            self._terminate_worker_locked()
            proc = None
        if proc is not None:
            return proc, True

        out_q: queue.Queue[str | None] = queue.Queue()
        err_tail: deque[str] = deque(maxlen=20)
        self._stdout_q = out_q
        self._stderr_tail = err_tail
        try:
            proc = subprocess.Popen(
                self._build_argv(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=tempfile.gettempdir(),
                shell=False,
                creationflags=_CREATE_NO_WINDOW,
            )
        except OSError as exc:
            err_cls = classify_agy_error(str(exc))
            self._set_cooldown(err_cls)
            raise err_cls(f"Failed to start official agy CLI: {exc}") from exc

        def _pump_stdout(stream: Any, q: queue.Queue[str | None]) -> None:
            try:
                for line in stream:
                    q.put(line)
            except Exception:
                pass
            finally:
                q.put(None)

        def _pump_stderr(stream: Any, tail: deque[str]) -> None:
            try:
                for line in stream:
                    cleaned = line.strip()
                    if cleaned:
                        tail.append(cleaned)
            except Exception:
                pass

        if proc.stdout is not None:
            threading.Thread(target=_pump_stdout, args=(proc.stdout, out_q), name="agy-stdout", daemon=True).start()
        else:
            out_q.put(None)
        if proc.stderr is not None:
            threading.Thread(target=_pump_stderr, args=(proc.stderr, err_tail), name="agy-stderr", daemon=True).start()

        self._proc = proc
        self._turns = 0
        self._last_used = now
        return proc, False

    def _stderr_summary(self) -> str:
        return " | ".join(self._stderr_tail)

    def send_prompt(
        self,
        prompt: str,
        *,
        on_token: Callable[[str], None] | None = None,
        timeout: float | None = None,
    ) -> str:
        """Send one turn over the persistent `agy` stream-json session and return text."""
        self._raise_if_cooled_down()
        if not self.available():
            raise AntigravityError("Official agy CLI binary not found.")

        turn_timeout = self._turn_timeout if timeout is None else max(0.2, float(timeout))
        with self._call_lock:
            self._raise_if_cooled_down()
            proc, reused = self._ensure_worker_locked()
            out_q = self._stdout_q
            if reused:
                self._drain_stdout_q(out_q)

            payload = json.dumps({"event": "user", "message": {"content": prompt}}, separators=(",", ":")) + "\n"
            try:
                if proc.stdin is None:
                    raise OSError("agy stdin unavailable")
                proc.stdin.write(payload)
                proc.stdin.flush()
            except OSError as exc:
                err_txt = f"{exc} {self._stderr_summary()}".strip()
                self._terminate_worker_locked()
                err_cls = classify_agy_error(err_txt)
                self._set_cooldown(err_cls)
                raise err_cls(err_txt or "Failed writing to agy CLI") from exc

            deadline = time.monotonic() + turn_timeout
            streamed: list[str] = []
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._terminate_worker_locked()
                    self._set_cooldown(AntigravityOfflineError)
                    raise AntigravityOfflineError(f"Antigravity turn timed out after {turn_timeout:.1f}s")
                try:
                    raw_line = out_q.get(timeout=min(remaining, 1.0))
                except queue.Empty:
                    continue

                if raw_line is None:
                    err_txt = self._stderr_summary() or "agy CLI exited unexpectedly"
                    self._terminate_worker_locked()
                    err_cls = classify_agy_error(err_txt)
                    self._set_cooldown(err_cls)
                    raise err_cls(err_txt)

                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue

                etype = ev.get("event")
                if etype == "step_update":
                    su = ev.get("step_update")
                    if isinstance(su, dict) and su.get("step_type") == "agent_response":
                        delta = su.get("text_delta")
                        if isinstance(delta, str) and delta:
                            streamed.append(delta)
                            if on_token is not None:
                                try:
                                    on_token(delta)
                                except Exception:
                                    pass
                elif etype == "result":
                    res = ev.get("result") if isinstance(ev.get("result"), dict) else {}
                    status = str(res.get("status") or "").upper()
                    self._turns += 1
                    self._last_used = time.monotonic()
                    if status == "SUCCESS":
                        resp_text = res.get("response")
                        final = resp_text if isinstance(resp_text, str) and resp_text.strip() else "".join(streamed)
                        if self._turns >= self._max_turns:
                            self._terminate_worker_locked()
                            threading.Thread(
                                target=self.prewarm,
                                name="agy-recycle-prewarm",
                                daemon=True,
                            ).start()
                        return final.strip()

                    err_detail = str(res.get("error") or res.get("message") or "").strip()
                    err_txt = " | ".join(part for part in (err_detail, self._stderr_summary()) if part) or f"agy status={status or 'ERROR'}"
                    self._terminate_worker_locked()
                    err_cls = classify_agy_error(err_txt)
                    self._set_cooldown(err_cls)
                    raise err_cls(err_txt)

    def clear_vision_image(self) -> None:
        """Delete the scoped live screenshot file if present."""
        path = self._vision_image_path
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def _write_vision_image(self, image_jpeg: bytes) -> Path:
        if self._vision_image_path is None:
            raise AntigravityError("Vision image path is not configured.")
        target = self._vision_image_path
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(image_jpeg)
        tmp.replace(target)
        return target

    def prewarm(self, timeout: float = 12.0) -> bool:
        """Pre-spawn persistent `agy` until `init` arrives without sending any prompt (0 tokens)."""
        if not self.available() or self.cooldown_status()[0] is not None:
            return False
        deadline = time.monotonic() + max(0.5, float(timeout))
        with self._call_lock:
            if self.cooldown_status()[0] is not None:
                return False
            try:
                _proc, reused = self._ensure_worker_locked()
            except AntigravityError:
                return False
            if reused:
                return True
            out_q = self._stdout_q
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._terminate_worker_locked()
                    return False
                try:
                    raw_line = out_q.get(timeout=min(remaining, 0.5))
                except queue.Empty:
                    continue
                if raw_line is None:
                    self._terminate_worker_locked()
                    return False
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict) and ev.get("event") == "init":
                    self._last_used = time.monotonic()
                    return True

    def plan_desktop_json(self, messages: list[dict[str, Any]], timeout: float | None = None) -> str:
        """Ask Antigravity for a single raw Open Skydive action JSON (optional read-only screenshot)."""
        prompt, jpeg_bytes = _flatten_messages_for_prompt(
            messages,
            self._vision_image_path,
            compact=(self._turns > 0),
        )
        if jpeg_bytes and self._vision_image_path is not None:
            self._write_vision_image(jpeg_bytes)
        reply = self.send_prompt(prompt, timeout=timeout)
        return _strip_json_fences(reply)

    def stream_desktop_lines(
        self,
        messages: list[dict[str, Any]],
        *,
        on_line: Callable[[str], None],
        timeout: float | None = None,
    ) -> str:
        """Stream 1-command-per-line output and invoke on_line as soon as each newline arrives."""
        prompt, jpeg_bytes = _flatten_messages_for_prompt(
            messages,
            self._vision_image_path,
            compact=(self._turns > 0),
        )
        if jpeg_bytes and self._vision_image_path is not None:
            self._write_vision_image(jpeg_bytes)
        if jpeg_bytes and self._vision_image_path is not None:
            prompt = prompt.replace(
                "one compact raw JSON object matching the schema below.",
                "1 command per line (no JSON, no markdown).",
            )
        elif self._turns > 0:
            prompt = prompt.replace(
                "No tools. Reply ONLY one compact raw JSON action object:",
                "No tools. Reply ONLY 1 command per line:",
            )
        else:
            prompt = prompt.replace(
                "Reply ONLY with one compact raw JSON object matching the exact schema requested below.",
                "Reply ONLY with 1 command per line (no markdown, no explanation, no JSON).",
            )
        buf = ""

        def _on_tok(tok: str) -> None:
            nonlocal buf
            buf += tok
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                if line.strip():
                    on_line(line.strip())

        reply = self.send_prompt(prompt, on_token=_on_tok, timeout=timeout)
        if buf.strip():
            on_line(buf.strip())
            buf = ""
        return reply

    def answer_with_image(
        self,
        prompt: str,
        image_jpeg: bytes,
        *,
        on_token: Callable[[str], None] | None = None,
        timeout: float | None = None,
    ) -> str:
        """Inspect one fresh screenshot via scoped read-only `read_file` and answer in plain text."""
        path = self._write_vision_image(image_jpeg)
        path_posix = path.as_posix()
        full_prompt = (
            f"Call read_file on {path_posix} to inspect the user's current screen. "
            f"Do NOT call any other tools. Answer briefly in plain text.\n\n{prompt}"
        )
        return self.send_prompt(full_prompt, on_token=on_token, timeout=timeout)

    def close(self) -> None:
        """Close the persistent `agy` worker cleanly and remove any scoped screenshot."""
        self._terminate_worker_locked()
        self.clear_vision_image()
