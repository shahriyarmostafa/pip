"""Zero-spend OpenRouter :free model router and UTC daily budget tracker."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import time
from urllib.parse import urlparse
from typing import Any

import httpx

from open_skydive.antigravity_client import (
    AntigravityError,
    AntigravityOfflineError,
    AntigravityQuotaError,
    ConnectivityCache,
)
from open_skydive.config import AppConfig
from open_skydive.models import SUPPORTED_ACTION_TYPES
from open_skydive.privacy import AuditLogger

_OLLAMA_PLAN_ACTION_TYPES = [t for t in SUPPORTED_ACTION_TYPES if t != "hover"]

_OLLAMA_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "actions": {
            "type": "array",
            "minItems": 1,
            "maxItems": 2,
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": _OLLAMA_PLAN_ACTION_TYPES},
                    "target_id": {"type": "integer"},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "end_x": {"type": "integer"},
                    "end_y": {"type": "integer"},
                    "text": {"type": "string"},
                    "keys": {"type": "array", "items": {"type": "string"}},
                    "direction": {"type": "string"},
                    "amount": {"type": "integer"},
                    "app": {"type": "string"},
                    "window_title": {"type": "string"},
                    "seconds": {"type": "number"},
                    "question": {"type": "string"},
                    "message": {"type": "string"},
                },
                "required": ["type"],
                "additionalProperties": False,
            },
        },
        "done": {"type": "boolean"},
    },
    "required": ["actions", "done"],
    "additionalProperties": False,
}

_COOLDOWN_RATE_OR_POLICY_SECONDS = 60.0
_COOLDOWN_TRANSIENT_SECONDS = 30.0


class BudgetExceededError(RuntimeError):
    """Raised when the daily OpenRouter request budget is exhausted."""


class NoFreeModelError(RuntimeError):
    """Raised when no eligible zero-priced OpenRouter model is available."""


def _is_zero_decimal(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    raw = value.strip() if isinstance(value, str) else str(value)
    if not raw:
        return False
    try:
        parsed = Decimal(raw)
    except (InvalidOperation, ValueError):
        return False
    return parsed.is_finite() and parsed == Decimal(0)


def is_zero_priced(model: dict[str, Any]) -> bool:
    """Return True only when prompt, completion, and any present request/image prices parse strictly to zero."""
    if not isinstance(model, dict):
        return False
    pricing = model.get("pricing")
    if not isinstance(pricing, dict):
        return False
    if not (_is_zero_decimal(pricing.get("prompt")) and _is_zero_decimal(pricing.get("completion"))):
        return False
    for opt_key in ("request", "image"):
        if opt_key in pricing and pricing[opt_key] is not None and not _is_zero_decimal(pricing[opt_key]):
            return False
    return True


def _is_slow_reasoning_model(model_id: str) -> bool:
    low = model_id.lower()
    return any(tok in low for tok in ("reasoning", "thinking", "-r1", "/r1"))


def _order_pool(candidates: list[str], priority: list[str]) -> list[str]:
    candidate_set = set(candidates)
    ordered = [model_id for model_id in dict.fromkeys(priority) if model_id in candidate_set]
    seen = set(ordered)
    remaining = [model_id for model_id in candidates if model_id not in seen]
    remaining.sort(key=lambda model_id: (not model_id.endswith(":free"), _is_slow_reasoning_model(model_id)))
    return ordered + remaining


def partition_free_models(
    raw_models: list[dict[str, Any]],
    text_priority: list[str],
    vision_priority: list[str],
) -> tuple[list[str], list[str]]:
    """Filter strictly zero-priced models and partition into ordered text and vision pools."""
    text_candidates: list[str] = []
    vision_candidates: list[str] = []
    seen_text: set[str] = set()
    seen_vision: set[str] = set()

    for model in raw_models:
        if not is_zero_priced(model):
            continue
        model_id = model.get("id")
        if not isinstance(model_id, str) or not model_id.strip():
            continue

        arch = model.get("architecture")
        raw_modalities = arch.get("input_modalities") if isinstance(arch, dict) else None
        if isinstance(raw_modalities, list) and raw_modalities:
            modalities = {str(item).strip().lower() for item in raw_modalities}
        else:
            modalities = {"text"}

        if "text" in modalities and model_id not in seen_text:
            seen_text.add(model_id)
            text_candidates.append(model_id)
        if "image" in modalities and model_id not in seen_vision:
            seen_vision.add(model_id)
            vision_candidates.append(model_id)

    return (
        _order_pool(text_candidates, text_priority),
        _order_pool(vision_candidates, vision_priority),
    )


class BudgetTracker:
    """Tracks daily OpenRouter request attempts with automatic UTC midnight rollover."""

    def __init__(self, state_path: Path, daily_limit: int) -> None:
        self._state_path = Path(state_path)
        self._daily_limit = daily_limit

    @staticmethod
    def _today_utc() -> str:
        return datetime.now(timezone.utc).date().isoformat()

    def _load_today_count(self) -> tuple[str, int]:
        today = self._today_utc()
        if not self._state_path.is_file():
            return today, 0
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return today, 0
        if not isinstance(data, dict) or data.get("date") != today:
            return today, 0
        try:
            return today, max(0, int(data.get("count", 0)))
        except (TypeError, ValueError):
            return today, 0

    @property
    def count(self) -> int:
        """Return request attempts recorded for the current UTC date."""
        return self._load_today_count()[1]

    @property
    def remaining(self) -> int:
        """Return remaining requests available under daily_limit for today UTC."""
        return max(0, self._daily_limit - self.count)

    def consume(self, override: bool = False) -> int:
        """Increment and persist today's UTC count, or raise BudgetExceededError."""
        today, current = self._load_today_count()
        if not override and current >= self._daily_limit:
            raise BudgetExceededError(
                f"Daily OpenRouter request limit reached ({current}/{self._daily_limit})"
            )
        new_count = current + 1
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        self._state_path.write_text(
            json.dumps({"date": today, "count": new_count}),
            encoding="utf-8",
        )
        return new_count


_ALLOWED_OLLAMA_HOSTS = frozenset({"127.0.0.1", "localhost"})


def _validate_ollama_url(url: str) -> str:
    clean = (url or "http://127.0.0.1:11434").strip().rstrip("/")
    parsed = urlparse(clean)
    if parsed.scheme != "http" or (parsed.hostname or "").lower() not in _ALLOWED_OLLAMA_HOSTS:
        raise ValueError(f"Ollama URL must be local loopback (127.0.0.1/localhost): {url!r}")
    return clean


_COMPLEX_MULTI_RE = re.compile(
    r"\b(?:and\s+then|after\s+that|step\s+by\s+step|multiple)\b|;|(?:^|\s)\d+\.\s+",
    re.IGNORECASE,
)
_COMPLEX_REASONING_RE = re.compile(
    r"\b(?:explain|compare|analy[sz]e|debug|refactor|implement|summarize|design|architect|"
    r"difference\s+between|pros\s+and\s+cons|write\s+(?:a|an|the)?\s*(?:code|script|function|essay|email|plan|summary)|"
    r"why\s+does|how\s+does|help\s+me)\b",
    re.IGNORECASE,
)
_COMPLEX_VISUAL_RE = re.compile(
    r"\b(?:on\s+my\s+screen|see\s+(?:my|the)\s+screen|what\s+do\s+you\s+see|screenshot|icon|image|chart|describe|"
    r"(?:button|icon|text|background|theme|badge|pixel|screen|window)\s+(?:color|colour)s?|"
    r"(?:color|colour)\s+(?:of\s+(?:the|this|that)\s+(?:button|icon|text|background|theme|badge|screen|window)|on\s+(?:my|the)\s+screen))\b",
    re.IGNORECASE,
)


_FAILURE_FEEDBACK_RE = re.compile(
    r"\b(?:no\s+visible\s+change|blocked\s+accidental|invalid|not\s+in\s+current\s+observation|no\s+valid\s+command|retrying|failed)\b",
    re.IGNORECASE,
)


def _should_use_helium_in_smart(
    vision: bool,
    user_text: str,
    goal_text: str,
    ollama_model: str = "",
) -> bool:
    """Route Smart mode local-first for fine-tuned pip-brain; keep conservative escalation for stock Qwen."""
    if vision or _COMPLEX_VISUAL_RE.search(goal_text or ""):
        return True
    if "pip-brain" in (ollama_model or "").lower():
        if "Last feedback:" in (user_text or "") and _FAILURE_FEEDBACK_RE.search(user_text):
            return True
        return bool(_COMPLEX_REASONING_RE.search(goal_text or ""))
    has_feedback = "Last feedback:" in (user_text or "")
    return bool(has_feedback or is_complex_prompt(goal_text))


def is_complex_prompt(text: str) -> bool:
    """Return True when a prompt benefits from Antigravity Helium over fast local Qwen."""
    clean = (text or "").strip()
    if not clean:
        return False
    if len(clean.split()) >= 20 or len(clean) >= 135:
        return True
    return bool(
        _COMPLEX_MULTI_RE.search(clean)
        or _COMPLEX_REASONING_RE.search(clean)
        or _COMPLEX_VISUAL_RE.search(clean)
    )


def _extract_last_user_text(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if str(msg.get("role") or "").strip().lower() != "user":
            continue
        content = msg.get("content")
        if isinstance(content, list):
            return "\n".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        return str(content or "")
    return ""


def _extract_goal_line(user_text: str) -> str:
    for line in (user_text or "").splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("goal:"):
            return stripped[5:].strip()
    return (user_text or "").strip()


def _strip_images_from_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip image_url parts so text-only local Ollama models never receive HTTP 400."""
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            texts: list[str] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    txt = str(part.get("text") or "")
                    if txt:
                        texts.append(txt)
                elif not isinstance(part, dict):
                    texts.append(str(part))
            cleaned.append({**msg, "content": "\n".join(texts)})
        else:
            cleaned.append(msg)
    return cleaned


_LOCAL_COORD_RE = re.compile(r" @\(\d+,\d+\)")


def _trim_elements_for_local(messages: list[dict[str, Any]], max_elements: int = 16) -> list[dict[str, Any]]:
    """Trim Elements (N): and drop redundant @(x,y) coords so local Ollama stays snappy on GPU/CPU."""
    trimmed: list[dict[str, Any]] = []
    for msg in messages:
        if str(msg.get("role") or "").strip().lower() != "user" or not isinstance(msg.get("content"), str):
            trimmed.append(msg)
            continue
        text = msg["content"]
        marker = "Elements ("
        idx = text.find(marker)
        if idx < 0:
            trimmed.append(msg)
            continue
        head_end = text.find("\n", idx)
        if head_end < 0:
            trimmed.append(msg)
            continue
        prefix = text[:idx]
        lines = text[head_end + 1 :].splitlines()
        el_lines = [ln for ln in lines if ln.startswith("[")]
        if not el_lines:
            trimmed.append(msg)
            continue
        kept = [_LOCAL_COORD_RE.sub("", ln) for ln in el_lines[:max_elements]]
        new_content = f"{prefix}Elements ({len(kept)}):\n" + "\n".join(kept)
        trimmed.append({**msg, "content": new_content})
    return trimmed


def _convert_messages_for_ollama(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for msg in messages:
        role = str(msg.get("role") or "user")
        content = msg.get("content")
        if isinstance(content, list):
            texts: list[str] = []
            images: list[str] = []
            for part in content:
                if not isinstance(part, dict):
                    texts.append(str(part))
                    continue
                ptype = part.get("type")
                if ptype == "text":
                    texts.append(str(part.get("text") or ""))
                elif ptype == "image_url":
                    raw_url = str((part.get("image_url") or {}).get("url") or "")
                    if "," in raw_url and raw_url.startswith("data:"):
                        images.append(raw_url.split(",", 1)[1])
                    elif raw_url:
                        images.append(raw_url)
            out: dict[str, Any] = {"role": role, "content": "\n".join(t for t in texts if t)}
            if images:
                out["images"] = images
            converted.append(out)
        else:
            converted.append({"role": role, "content": str(content or "")})
    return converted


class OpenRouterClient:
    """Zero-spend OpenRouter client restricted exclusively to OpenRouter's v1 API."""

    BASE_URL = "https://openrouter.ai/api/v1"

    def __init__(
        self,
        config: AppConfig,
        api_key: str,
        state_dir: Path,
        audit: AuditLogger | None = None,
        http_client: httpx.Client | None = None,
        antigravity_client: Any = None,
        connectivity: Any = None,
    ) -> None:
        self._config = config
        self._api_key = api_key.strip()
        self._state_dir = Path(state_dir)
        self._audit = audit
        self._antigravity_client = antigravity_client
        self._connectivity = connectivity if connectivity is not None else ConnectivityCache()
        self.last_route_mode: str = "local"
        self.last_route_reason: str = ""
        self._owns_client = http_client is None
        self._http_client = (
            http_client
            if http_client is not None
            else httpx.Client(timeout=httpx.Timeout(12.0, connect=5.0))
        )
        self._cache_path = self._state_dir / "models_cache.json"
        self._cooldowns: dict[str, float] = {}
        self.budget = BudgetTracker(self._state_dir / "budget.json", config.daily_request_limit)

    def close(self) -> None:
        """Close the HTTP client only when created internally by this instance."""
        if self._owns_client and not self._http_client.is_closed:
            self._http_client.close()

    def __enter__(self) -> OpenRouterClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _endpoint(self, path: str) -> str:
        url = f"{self.BASE_URL}{path}"
        if not url.startswith(f"{self.BASE_URL}/"):
            raise ValueError(f"Outbound URL violates OpenRouter-only policy: {url}")
        return url

    def _audit_call(
        self,
        model_id: str,
        vision: bool,
        status: int | str,
        request_bytes: int,
        response_bytes: int,
    ) -> None:
        if self._audit is None:
            return
        self._audit.record(
            {
                "event": "openrouter_chat",
                "model": model_id,
                "mode": "vision" if vision else "text",
                "status": status,
                "request_bytes": request_bytes,
                "response_bytes": response_bytes,
            }
        )

    def _read_cached_models(self) -> list[dict[str, Any]] | None:
        if not self._cache_path.is_file():
            return None
        try:
            cached = json.loads(self._cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(cached, dict):
            return None
        fetched_at = cached.get("fetched_at")
        raw_models = cached.get("data")
        if (
            isinstance(fetched_at, bool)
            or not isinstance(fetched_at, (int, float))
            or not isinstance(raw_models, list)
        ):
            return None
        now = time.time()
        fetched_ts = float(fetched_at)
        if fetched_ts > now or (now - fetched_ts) >= self._config.catalog_cache_ttl_seconds:
            return None
        return raw_models

    def refresh_catalog(self, force: bool = False) -> tuple[list[str], list[str]]:
        """Return ordered (text_free, vision_free) pools using the 6h disk cache unless forced."""
        raw_models = None if force else self._read_cached_models()
        if raw_models is None:
            resp = self._http_client.get(self._endpoint("/models"), headers=self._headers())
            resp.raise_for_status()
            payload = resp.json()
            raw_models = payload.get("data") if isinstance(payload, dict) else []
            if not isinstance(raw_models, list):
                raw_models = []
            if raw_models:
                self._cache_path.parent.mkdir(parents=True, exist_ok=True)
                self._cache_path.write_text(
                    json.dumps({"fetched_at": time.time(), "data": raw_models}),
                    encoding="utf-8",
                )
        return partition_free_models(
            raw_models,
            self._config.text_model_priority,
            self._config.vision_model_priority,
        )

    def _is_cooled_down(self, model_id: str, now: float) -> bool:
        expiry = self._cooldowns.get(model_id)
        if expiry is None:
            return False
        if now >= expiry:
            self._cooldowns.pop(model_id, None)
            return False
        return True

    def _set_cooldown(self, model_id: str, seconds: float) -> None:
        self._cooldowns[model_id] = time.monotonic() + seconds

    @staticmethod
    def _extract_content(payload: Any) -> str | None:
        if not isinstance(payload, dict):
            return None
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return None
        first = choices[0]
        if not isinstance(first, dict):
            return None
        message = first.get("message")
        if not isinstance(message, dict):
            return None
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            return None
        return content

    def _ollama_url(self, path: str) -> str:
        base = _validate_ollama_url(getattr(self._config, "ollama_base_url", "http://127.0.0.1:11434"))
        return f"{base}{path}"

    def list_ollama_models(self) -> list[str]:
        """Query local loopback Ollama /api/tags and return installed model names."""
        try:
            url = self._ollama_url("/api/tags")
        except ValueError:
            return []
        try:
            resp = self._http_client.get(url, timeout=httpx.Timeout(2.0, connect=1.0))
            resp.raise_for_status()
            payload = resp.json()
            models = payload.get("models") if isinstance(payload, dict) else []
            if not isinstance(models, list):
                return []
            return [
                str(m["name"]).strip()
                for m in models
                if isinstance(m, dict) and str(m.get("name") or "").strip()
            ]
        except Exception:
            return []

    def _audit_ollama_call(
        self,
        model_id: str,
        vision: bool,
        status: int | str,
        request_bytes: int,
        response_bytes: int,
    ) -> None:
        if self._audit is None:
            return
        self._audit.record(
            {
                "event": "ollama_chat",
                "model": model_id,
                "mode": "vision" if vision else "text",
                "status": status,
                "request_bytes": request_bytes,
                "response_bytes": response_bytes,
            }
        )

    def _chat_ollama(
        self,
        messages: list[dict[str, Any]],
        vision: bool,
        keep_alive: str = "15m",
    ) -> tuple[str, str]:
        url = self._ollama_url("/api/chat")
        model_name = str(getattr(self._config, "ollama_model", "gemma4:e2b") or "gemma4:e2b").strip()
        ollama_messages = _convert_messages_for_ollama(_trim_elements_for_local(messages, max_elements=16))
        body = json.dumps(
            {
                "model": model_name,
                "messages": ollama_messages,
                "stream": False,
                "think": False,
                "format": _OLLAMA_PLAN_SCHEMA,
                "keep_alive": keep_alive,
                "options": {
                    "num_ctx": 1024,
                    "num_predict": 96,
                    "num_thread": 4,
                    "temperature": 0.1,
                    "repeat_penalty": 1.15,
                },
            }
        ).encode("utf-8")
        req_bytes = len(body)
        try:
            resp = self._http_client.post(
                url,
                content=body,
                headers={"Content-Type": "application/json"},
                timeout=httpx.Timeout(60.0, connect=2.0),
            )
        except httpx.TimeoutException:
            self._audit_ollama_call(model_name, vision, "timeout", req_bytes, 0)
            raise NoFreeModelError(f"Local Ollama timed out ({model_name})")
        except httpx.HTTPError:
            self._audit_ollama_call(model_name, vision, "offline", req_bytes, 0)
            raise NoFreeModelError(f"Local Ollama unreachable at {url}")

        resp_bytes = len(resp.content)
        if resp.status_code >= 400:
            self._audit_ollama_call(model_name, vision, resp.status_code, req_bytes, resp_bytes)
            raise NoFreeModelError(f"Local Ollama error {resp.status_code} ({model_name})")

        try:
            payload = resp.json()
        except ValueError:
            self._audit_ollama_call(model_name, vision, "invalid_json", req_bytes, resp_bytes)
            raise NoFreeModelError(f"Local Ollama returned invalid JSON ({model_name})")

        msg = payload.get("message") if isinstance(payload, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str) or not content.strip():
            self._audit_ollama_call(model_name, vision, "empty_content", req_bytes, resp_bytes)
            raise NoFreeModelError(f"Local Ollama returned empty content ({model_name})")

        self._audit_ollama_call(model_name, vision, resp.status_code, req_bytes, resp_bytes)
        return content, f"ollama/{model_name}"

    def _chat_ollama_stream_lines(
        self,
        messages: list[dict[str, Any]],
        vision: bool,
        *,
        on_line: Any,
        keep_alive: str = "30m",
    ) -> tuple[str, str]:
        """Stream compact 1-line commands from local Ollama without JSON grammar overhead."""
        url = self._ollama_url("/api/chat")
        model_name = str(getattr(self._config, "ollama_model", "qwen2.5:1.5b") or "qwen2.5:1.5b").strip()
        ollama_messages = _convert_messages_for_ollama(_trim_elements_for_local(messages, max_elements=16))
        body = json.dumps(
            {
                "model": model_name,
                "messages": ollama_messages,
                "stream": True,
                "think": False,
                "keep_alive": keep_alive,
                "options": {
                    "num_ctx": 1024,
                    "num_predict": 80,
                    "num_thread": 4,
                    "temperature": 0.1,
                    "repeat_penalty": 1.1,
                },
            }
        ).encode("utf-8")
        req_bytes = len(body)
        parts: list[str] = []
        buf = ""
        try:
            with self._http_client.stream(
                "POST",
                url,
                content=body,
                headers={"Content-Type": "application/json"},
                timeout=httpx.Timeout(60.0, connect=2.0),
            ) as resp:
                if resp.status_code >= 400:
                    self._audit_ollama_call(model_name, vision, resp.status_code, req_bytes, 0)
                    raise NoFreeModelError(f"Local Ollama error {resp.status_code} ({model_name})")
                for raw_line in resp.iter_lines():
                    if not raw_line:
                        continue
                    chunk = json.loads(raw_line)
                    tok = ((chunk.get("message") or {}).get("content")) or ""
                    if tok:
                        s_tok = str(tok)
                        parts.append(s_tok)
                        buf += s_tok
                        while "\n" in buf:
                            line, buf = buf.split("\n", 1)
                            if line.strip():
                                on_line(line.strip())
                    if chunk.get("done"):
                        break
        except httpx.TimeoutException:
            self._audit_ollama_call(model_name, vision, "timeout", req_bytes, 0)
            raise NoFreeModelError(f"Local Ollama timed out ({model_name})")
        except httpx.HTTPError:
            self._audit_ollama_call(model_name, vision, "offline", req_bytes, 0)
            raise NoFreeModelError(f"Local Ollama unreachable at {url}")
        if buf.strip():
            on_line(buf.strip())
        content = "".join(parts)
        self._audit_ollama_call(model_name, vision, 200, req_bytes, len(content.encode("utf-8")))
        return content, f"ollama/{model_name}"

    def chat_stream_lines(
        self,
        messages: list[dict[str, Any]],
        *,
        vision: bool = False,
        override_budget: bool = False,
        on_line: Any,
    ) -> tuple[str, str]:
        """Stream 1-command-per-line actions using the active routing mode."""
        provider = str(getattr(self._config, "llm_provider", "openrouter") or "openrouter").strip().lower()
        if provider == "ollama":
            self.last_route_mode = "local"
            self.last_route_reason = ""
            return self._chat_ollama_stream_lines(messages, vision, on_line=on_line, keep_alive="30m")

        if provider == "antigravity":
            pref = str(getattr(self._config, "routing_mode", "auto") or "auto").strip().lower()
            if pref == "offline":
                self.last_route_mode = "offline"
                self.last_route_reason = "Offline mode"
                return self._chat_ollama_stream_lines(_strip_images_from_messages(messages), False, on_line=on_line, keep_alive="30m")
            if pref == "local":
                self.last_route_mode = "local"
                self.last_route_reason = "Local Qwen mode"
                return self._chat_ollama_stream_lines(_strip_images_from_messages(messages), False, on_line=on_line, keep_alive="30m")

            agy = self._antigravity_client
            conn = self._connectivity
            online = bool(conn.cached_online() if hasattr(conn, "cached_online") else conn.is_online())
            user_text = _extract_last_user_text(messages)
            goal_text = _extract_goal_line(user_text)
            ollama_model = str(getattr(self._config, "ollama_model", "") or "")
            if pref == "smart" and not _should_use_helium_in_smart(vision, user_text, goal_text, ollama_model):
                self.last_route_mode = "local"
                self.last_route_reason = "Smart · pip-brain" if "pip-brain" in ollama_model.lower() else "Smart · Local Qwen"
                return self._chat_ollama_stream_lines(_strip_images_from_messages(messages), False, on_line=on_line, keep_alive="30m")

            if online and agy is not None and agy.available() and hasattr(agy, "stream_desktop_lines"):
                model_id = str(getattr(agy, "model", "gemini-helium-low") or "gemini-helium-low")
                try:
                    content = agy.stream_desktop_lines(messages, on_line=on_line)
                    if isinstance(content, str) and content.strip():
                        self._connectivity.mark(True)
                        self.last_route_mode = "antigravity"
                        self.last_route_reason = "Online · Antigravity" if pref == "online" else ("Smart · Antigravity" if pref == "smart" else "")
                        self._audit_antigravity_call(model_id, vision, "SUCCESS", len(content.encode("utf-8")))
                        return content, f"antigravity/{model_id}"
                except AntigravityQuotaError:
                    if pref == "online":
                        raise NoFreeModelError("Antigravity quota reached — switch to Auto, Smart, or Offline.")
                    self.last_route_mode = "local"
                    self.last_route_reason = "Quota fallback — Local Qwen"
                except AntigravityOfflineError:
                    self._connectivity.mark(False)
                    if pref == "online":
                        raise NoFreeModelError("Antigravity unreachable (offline).")
                    self.last_route_mode = "offline"
                    self.last_route_reason = "Offline — Local Qwen"
                except AntigravityError:
                    if pref == "online":
                        raise NoFreeModelError("Antigravity error — try again or switch mode.")
                    self.last_route_mode = "local"
                    self.last_route_reason = "Fallback — Local Qwen"

            if pref == "online":
                raise NoFreeModelError("Online mode requires internet and Antigravity CLI.")
            self.last_route_mode = "offline" if not online else "local"
            self.last_route_reason = "Offline · Local Qwen" if not online else "Local Qwen fallback"
            return self._chat_ollama_stream_lines(_strip_images_from_messages(messages), False, on_line=on_line, keep_alive="90s")

        # Fallback for OpenRouter / other providers: emit lines once complete JSON arrives.
        raw, model_id = self.chat(messages, vision=vision, override_budget=override_budget)
        for ln in (raw or "").splitlines():
            if ln.strip():
                on_line(ln.strip())
        return raw, model_id

    def _audit_antigravity_call(
        self,
        model_id: str,
        vision: bool,
        status: str,
        response_bytes: int,
    ) -> None:
        if self._audit is None:
            return
        self._audit.record(
            {
                "event": "antigravity_chat",
                "model": model_id,
                "mode": "vision" if vision else "text",
                "status": status,
                "response_bytes": response_bytes,
            }
        )

    def _chat_antigravity(self, messages: list[dict[str, Any]], vision: bool) -> tuple[str, str]:
        pref = str(getattr(self._config, "routing_mode", "auto") or "auto").strip().lower()
        if pref == "offline":
            self.last_route_mode = "offline"
            self.last_route_reason = "Offline mode"
            return self._chat_ollama(_strip_images_from_messages(messages), False, keep_alive="5m")
        if pref == "local":
            self.last_route_mode = "local"
            self.last_route_reason = "Local Qwen mode"
            return self._chat_ollama(_strip_images_from_messages(messages), False, keep_alive="5m")

        agy = self._antigravity_client
        conn = self._connectivity
        online = bool(conn.cached_online() if hasattr(conn, "cached_online") else conn.is_online())

        if pref == "online":
            if not online:
                self.last_route_mode = "offline"
                self.last_route_reason = "Offline — Online mode requires internet"
                raise NoFreeModelError(
                    "You appear offline — Online mode requires internet. Switch to Auto, Smart, or Offline for local Qwen."
                )
            if agy is None or not agy.available():
                self.last_route_mode = "offline"
                self.last_route_reason = "Antigravity CLI unavailable"
                raise NoFreeModelError(
                    "Official Antigravity CLI is unavailable — switch to Auto, Smart, or Offline."
                )
            model_id = str(getattr(agy, "model", "gemini-helium-low") or "gemini-helium-low")
            try:
                content = agy.plan_desktop_json(messages)
                if isinstance(content, str) and content.strip():
                    self._connectivity.mark(True)
                    self.last_route_mode = "antigravity"
                    self.last_route_reason = "Online · Antigravity"
                    self._audit_antigravity_call(model_id, vision, "SUCCESS", len(content.encode("utf-8")))
                    return content, f"antigravity/{model_id}"
                self._audit_antigravity_call(model_id, vision, "empty_content", 0)
                raise NoFreeModelError("Antigravity returned empty response — try again or switch mode.")
            except AntigravityQuotaError as exc:
                self.last_route_mode = "antigravity"
                self.last_route_reason = "Antigravity quota reached"
                self._audit_antigravity_call(model_id, vision, "quota_exceeded", 0)
                raise NoFreeModelError(
                    "Antigravity quota reached — switch to Auto, Smart, or Offline to use local Qwen (paid overages stay off)."
                ) from exc
            except AntigravityOfflineError as exc:
                self._connectivity.mark(False)
                self.last_route_mode = "offline"
                self.last_route_reason = "Offline"
                self._audit_antigravity_call(model_id, vision, "offline", 0)
                raise NoFreeModelError(
                    "Antigravity unreachable (offline) — switch to Auto or Offline for local Qwen."
                ) from exc
            except AntigravityError as exc:
                self._audit_antigravity_call(model_id, vision, "error", 0)
                raise NoFreeModelError(f"Antigravity error: {exc}") from exc

        if pref == "smart":
            user_text = _extract_last_user_text(messages)
            goal_text = _extract_goal_line(user_text)
            ollama_model = str(getattr(self._config, "ollama_model", "") or "")
            use_helium = _should_use_helium_in_smart(vision, user_text, goal_text, ollama_model)
            if not use_helium:
                self.last_route_mode = "local"
                self.last_route_reason = "Smart · pip-brain" if "pip-brain" in ollama_model.lower() else "Smart · Local Qwen"
                return self._chat_ollama(_strip_images_from_messages(messages), False, keep_alive="30m")
            if not online:
                self.last_route_mode = "offline"
                self.last_route_reason = "Smart · Offline (Local Qwen)"
                return self._chat_ollama(_strip_images_from_messages(messages), False, keep_alive="2m")
            if agy is not None and agy.available():
                model_id = str(getattr(agy, "model", "gemini-helium-low") or "gemini-helium-low")
                try:
                    content = agy.plan_desktop_json(messages)
                    if isinstance(content, str) and content.strip():
                        self._connectivity.mark(True)
                        self.last_route_mode = "antigravity"
                        self.last_route_reason = "Smart · Antigravity"
                        self._audit_antigravity_call(model_id, vision, "SUCCESS", len(content.encode("utf-8")))
                        return content, f"antigravity/{model_id}"
                    self.last_route_mode = "local"
                    self.last_route_reason = "Smart fallback — Local Qwen"
                    self._audit_antigravity_call(model_id, vision, "empty_content", 0)
                except AntigravityQuotaError:
                    self.last_route_mode = "local"
                    self.last_route_reason = "Antigravity quota reached — using local Qwen"
                    self._audit_antigravity_call(model_id, vision, "quota_fallback", 0)
                except AntigravityOfflineError:
                    self._connectivity.mark(False)
                    self.last_route_mode = "offline"
                    self.last_route_reason = "Smart · Offline (Local Qwen)"
                    self._audit_antigravity_call(model_id, vision, "offline_fallback", 0)
                except AntigravityError:
                    self.last_route_mode = "local"
                    self.last_route_reason = "Smart fallback — Local Qwen"
                    self._audit_antigravity_call(model_id, vision, "error_fallback", 0)
                return self._chat_ollama(_strip_images_from_messages(messages), False, keep_alive="90s")
            self.last_route_mode = "local"
            self.last_route_reason = "Smart · Local Qwen"
            return self._chat_ollama(_strip_images_from_messages(messages), False, keep_alive="90s")

        # Default: Auto mode checks online/offline first, uses Antigravity when online and Local Qwen when offline.
        if not online:
            self.last_route_mode = "offline"
            self.last_route_reason = "Auto · Offline (Local Qwen)"
            return self._chat_ollama(_strip_images_from_messages(messages), False, keep_alive="2m")

        if agy is not None and agy.available():
            model_id = str(getattr(agy, "model", "gemini-helium-low") or "gemini-helium-low")
            try:
                content = agy.plan_desktop_json(messages)
                if isinstance(content, str) and content.strip():
                    self._connectivity.mark(True)
                    self.last_route_mode = "antigravity"
                    self.last_route_reason = ""
                    self._audit_antigravity_call(model_id, vision, "SUCCESS", len(content.encode("utf-8")))
                    return content, f"antigravity/{model_id}"
                self.last_route_mode = "local"
                self.last_route_reason = "Antigravity fallback — using local Qwen"
                self._audit_antigravity_call(model_id, vision, "empty_content", 0)
            except AntigravityQuotaError:
                self.last_route_mode = "local"
                self.last_route_reason = "Antigravity quota reached — using local Qwen"
                self._audit_antigravity_call(model_id, vision, "quota_fallback", 0)
            except AntigravityOfflineError:
                self._connectivity.mark(False)
                self.last_route_mode = "offline"
                self.last_route_reason = "Offline — using local Qwen"
                self._audit_antigravity_call(model_id, vision, "offline_fallback", 0)
            except AntigravityError:
                self.last_route_mode = "local"
                self.last_route_reason = "Antigravity fallback — using local Qwen"
                self._audit_antigravity_call(model_id, vision, "error_fallback", 0)
            return self._chat_ollama(_strip_images_from_messages(messages), False, keep_alive="90s")

        self.last_route_mode = "local"
        self.last_route_reason = "Antigravity CLI unavailable — using local Qwen"
        return self._chat_ollama(_strip_images_from_messages(messages), False, keep_alive="90s")

    def chat(
        self,
        messages: list[dict[str, Any]],
        vision: bool = False,
        override_budget: bool = False,
        max_attempts: int = 4,
    ) -> tuple[str, str]:
        """Send a chat completion via Antigravity CLI (lazy Qwen fallback), local Ollama, hybrid, or OpenRouter :free."""
        provider = str(getattr(self._config, "llm_provider", "openrouter") or "openrouter").strip().lower()
        if provider == "antigravity":
            return self._chat_antigravity(messages, vision)
        if provider == "ollama":
            self.last_route_mode = "local"
            self.last_route_reason = ""
            return self._chat_ollama(messages, vision)
        if provider == "hybrid":
            try:
                self.last_route_mode = "local"
                self.last_route_reason = ""
                return self._chat_ollama(messages, vision)
            except NoFreeModelError:
                pass

        text_pool, vision_pool = self.refresh_catalog()
        pool = vision_pool if vision else text_pool
        if not pool:
            raise NoFreeModelError(
                f"No zero-priced {'vision' if vision else 'text'} models available"
            )

        now = time.monotonic()
        eligible = [model_id for model_id in pool if not self._is_cooled_down(model_id, now)]
        if not eligible:
            raise NoFreeModelError("All zero-priced models are currently on cooldown")

        url = self._endpoint("/chat/completions")
        for model_id in eligible[:max_attempts]:
            self.budget.consume(override=override_budget)
            body = json.dumps({"model": model_id, "messages": messages, "max_tokens": 1024}).encode("utf-8")
            req_bytes = len(body)

            try:
                resp = self._http_client.post(url, content=body, headers=self._headers())
            except httpx.TimeoutException:
                self._set_cooldown(model_id, _COOLDOWN_TRANSIENT_SECONDS)
                self._audit_call(model_id, vision, "timeout", req_bytes, 0)
                continue
            except httpx.HTTPError:
                self._set_cooldown(model_id, _COOLDOWN_TRANSIENT_SECONDS)
                self._audit_call(model_id, vision, "http_error", req_bytes, 0)
                continue

            resp_bytes = len(resp.content)
            if resp.status_code in (400, 403, 404, 429):
                self._set_cooldown(model_id, _COOLDOWN_RATE_OR_POLICY_SECONDS)
                self._audit_call(model_id, vision, resp.status_code, req_bytes, resp_bytes)
                continue
            if resp.status_code >= 500:
                self._set_cooldown(model_id, _COOLDOWN_TRANSIENT_SECONDS)
                self._audit_call(model_id, vision, resp.status_code, req_bytes, resp_bytes)
                continue
            if resp.status_code >= 400:
                self._audit_call(model_id, vision, resp.status_code, req_bytes, resp_bytes)
                resp.raise_for_status()

            try:
                payload = resp.json()
            except ValueError:
                self._set_cooldown(model_id, _COOLDOWN_TRANSIENT_SECONDS)
                self._audit_call(model_id, vision, "invalid_json", req_bytes, resp_bytes)
                continue

            content = self._extract_content(payload)
            if content is None:
                self._set_cooldown(model_id, _COOLDOWN_TRANSIENT_SECONDS)
                self._audit_call(model_id, vision, "empty_content", req_bytes, resp_bytes)
                continue

            self._audit_call(model_id, vision, resp.status_code, req_bytes, resp_bytes)
            return content, model_id

        raise NoFreeModelError("All eligible zero-priced models failed")
