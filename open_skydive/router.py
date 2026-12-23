"""Zero-spend OpenRouter :free model router and UTC daily budget tracker."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import time
from typing import Any

import httpx

from open_skydive.config import AppConfig
from open_skydive.privacy import AuditLogger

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
    ) -> None:
        self._config = config
        self._api_key = api_key.strip()
        self._state_dir = Path(state_dir)
        self._audit = audit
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

    def chat(
        self,
        messages: list[dict[str, Any]],
        vision: bool = False,
        override_budget: bool = False,
        max_attempts: int = 4,
    ) -> tuple[str, str]:
        """Send a chat completion request to an eligible :free model with cooldown rotation."""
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
            body = json.dumps({"model": model_id, "messages": messages, "max_tokens": 512}).encode("utf-8")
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
            if resp.status_code in (403, 404, 429):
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
