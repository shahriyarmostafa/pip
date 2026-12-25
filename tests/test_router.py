from datetime import datetime, timezone
import json
from pathlib import Path

import httpx
import pytest

from open_skydive.config import load_config
from open_skydive.privacy import AuditLogger, PrivacyShield
from open_skydive.router import (
    BudgetExceededError,
    BudgetTracker,
    NoFreeModelError,
    OpenRouterClient,
    is_zero_priced,
    partition_free_models,
)


def test_is_zero_priced_strict_decimal():
    assert is_zero_priced({"id": "a:free", "pricing": {"prompt": "0", "completion": "0"}}) is True
    assert is_zero_priced({"id": "b:free", "pricing": {"prompt": "0.0", "completion": "0.00"}}) is True
    assert is_zero_priced({"id": "c:free", "pricing": {"prompt": "0.0000001", "completion": "0"}}) is False
    assert is_zero_priced({"id": "d:free", "pricing": {"prompt": "0"}}) is False
    assert is_zero_priced({"id": "e:free", "pricing": None}) is False
    assert is_zero_priced({"id": "f:free", "pricing": {"prompt": "invalid", "completion": "0"}}) is False
    assert is_zero_priced({"id": "g:free", "pricing": {"prompt": "NaN", "completion": "0"}}) is False
    assert is_zero_priced({"id": "h:free", "pricing": {"prompt": "Infinity", "completion": "0"}}) is False
    assert is_zero_priced({"id": "i:free", "pricing": {"prompt": False, "completion": 0}}) is False
    assert is_zero_priced({"id": "j:free"}) is False
    assert is_zero_priced({"id": "k:free", "pricing": {"prompt": "0", "completion": "0", "request": "0.001"}}) is False
    assert is_zero_priced({"id": "l:free", "pricing": {"prompt": "0", "completion": "0", "image": "0.002"}}) is False
    assert is_zero_priced({"id": "m:free", "pricing": {"prompt": "0", "completion": "0", "request": "0", "image": "0"}}) is True
    assert is_zero_priced({"id": "n:free", "pricing": {"prompt": "0", "completion": "0", "request": None, "image": None}}) is True


def test_partition_free_models_honors_priority_and_modality():
    raw = [
        {"id": "paid/gpt:free", "pricing": {"prompt": "0.01", "completion": "0"}, "architecture": {"input_modalities": ["text", "image"]}},
        {"id": "meta/t1:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        {"id": "meta/t2:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        {"id": "nv/v1:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text", "image"]}},
    ]
    text_pool, vision_pool = partition_free_models(raw, ["meta/t2:free"], [])
    assert text_pool[0] == "meta/t2:free"
    assert "paid/gpt:free" not in text_pool and "paid/gpt:free" not in vision_pool
    assert vision_pool == ["nv/v1:free"]


def test_partition_free_models_prefers_free_suffix_on_ties():
    raw = [
        {"id": "vendor/plain-zero", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        {"id": "vendor/tagged:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
    ]
    text_pool, _ = partition_free_models(raw, [], [])
    assert text_pool == ["vendor/tagged:free", "vendor/plain-zero"]


def test_budget_tracker_cap_and_utc_rollover(tmp_path: Path):
    p = tmp_path / "budget.json"
    b = BudgetTracker(p, daily_limit=2)
    assert b.count == 0
    assert b.remaining == 2
    assert b.consume() == 1
    assert b.remaining == 1
    assert b.consume() == 2
    assert b.remaining == 0
    with pytest.raises(BudgetExceededError):
        b.consume()
    assert b.consume(override=True) == 3
    assert b.remaining == 0

    p.write_text(json.dumps({"date": "1999-01-01", "count": 50}), encoding="utf-8")
    rolled = BudgetTracker(p, daily_limit=2)
    assert rolled.count == 0
    assert rolled.remaining == 2


def test_router_rotates_on_429_and_enforces_openrouter_only(tmp_path: Path):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url).startswith("https://openrouter.ai/api/v1/")
        calls.append((req.method, req.url.path, json.loads(req.content)["model"] if req.content else None))
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": "m/one:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
                {"id": "m/two:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
            ]})
        if json.loads(req.content)["model"] == "m/one:free":
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"done": true, "actions": []}'}}]})

    cfg = load_config(tmp_path)
    client = OpenRouterClient(cfg, "sk-or-test", tmp_path / "state", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert client.BASE_URL == "https://openrouter.ai/api/v1"
    content, model_id = client.chat([{"role": "user", "content": "hi"}], vision=False)
    assert model_id == "m/two:free"
    assert '"done": true' in content
    assert client.budget.count == 2
    # Second call skips cooled-down m/one:free
    _, model_id2 = client.chat([{"role": "user", "content": "hi"}], vision=False)
    assert model_id2 == "m/two:free"
    assert calls[-1][2] == "m/two:free"


def test_router_raises_when_no_free_vision_model(tmp_path: Path):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [
            {"id": "m/text:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        ]})

    client = OpenRouterClient(load_config(tmp_path), "sk-or-test", tmp_path / "state", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(NoFreeModelError):
        client.chat([{"role": "user", "content": "see"}], vision=True)


@pytest.mark.parametrize("failure_kind", ["500", "403", "404", "timeout", "empty"])
def test_router_cools_down_and_rotates_on_errors_and_empty_content(tmp_path: Path, failure_kind: str):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": "m/bad:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
                {"id": "m/good:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
            ]})
        model = json.loads(req.content)["model"]
        if model == "m/bad:free":
            if failure_kind == "timeout":
                raise httpx.ReadTimeout("timed out", request=req)
            if failure_kind == "empty":
                return httpx.Response(200, json={"choices": [{"message": {"content": "   "}}]})
            return httpx.Response(int(failure_kind), json={"error": {"message": failure_kind}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = OpenRouterClient(load_config(tmp_path), "sk-or-test", tmp_path / "state", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    content, model_id = client.chat([{"role": "user", "content": "hi"}])
    assert content == "ok"
    assert model_id == "m/good:free"


def test_router_caches_catalog_for_ttl_and_supports_force_refresh(tmp_path: Path):
    model_fetches = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal model_fetches
        if req.url.path.endswith("/models"):
            model_fetches += 1
            return httpx.Response(200, json={"data": [
                {"id": "m/one:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
            ]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    state_dir = tmp_path / "state"
    cfg = load_config(tmp_path)
    transport = httpx.MockTransport(handler)
    client1 = OpenRouterClient(cfg, "sk-or-test", state_dir, http_client=httpx.Client(transport=transport))
    client1.refresh_catalog()
    assert model_fetches == 1
    assert (state_dir / "models_cache.json").is_file()

    # Second client uses disk cache without hitting /models
    client2 = OpenRouterClient(cfg, "sk-or-test", state_dir, http_client=httpx.Client(transport=transport))
    client2.refresh_catalog()
    assert model_fetches == 1

    client2.refresh_catalog(force=True)
    assert model_fetches == 2


def test_router_enforces_budget_and_never_logs_api_key_or_auth_header(tmp_path: Path):
    secret = "sk-or-very-secret-key-123456"
    seen_auth: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_auth.append(req.headers.get("authorization", ""))
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": "m/one:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
            ]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    (tmp_path / "config.json").write_text('{"daily_request_limit": 1}', encoding="utf-8")
    cfg = load_config(tmp_path)
    shield = PrivacyShield(cfg, api_key=secret)
    log_path = tmp_path / "logs" / "audit.jsonl"
    audit = AuditLogger(log_path, shield)

    client = OpenRouterClient(
        cfg,
        secret,
        tmp_path / "state",
        audit=audit,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    content, model_id = client.chat([{"role": "user", "content": "hi"}])
    assert content == "ok"
    assert model_id == "m/one:free"
    assert seen_auth == [f"Bearer {secret}", f"Bearer {secret}"]

    with pytest.raises(BudgetExceededError):
        client.chat([{"role": "user", "content": "second"}])

    # Override bypasses daily limit
    content2, _ = client.chat([{"role": "user", "content": "override"}], override_budget=True)
    assert content2 == "ok"

    log_text = log_path.read_text(encoding="utf-8")
    assert secret not in log_text
    assert "Authorization" not in log_text
    assert "Bearer" not in log_text
    events = audit.recent(10)
    assert any(e.get("model") == "m/one:free" and e.get("status") == 200 for e in events)


def test_router_reuses_passed_http_client_without_closing_and_closes_owned_client(tmp_path: Path):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    shared = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = load_config(tmp_path)

    client = OpenRouterClient(cfg, "sk-or-test", tmp_path / "state", http_client=shared)
    client.refresh_catalog()
    client.close()
    assert shared.is_closed is False
    shared.close()

    owned = OpenRouterClient(cfg, "sk-or-test", tmp_path / "state2")
    assert owned._http_client.is_closed is False
    owned.close()
    assert owned._http_client.is_closed is True


def test_router_does_not_cache_empty_catalog_and_rejects_future_or_bool_fetched_at(tmp_path: Path):
    import time

    fetches = 0
    return_empty = True

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal fetches
        fetches += 1
        if return_empty:
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"data": [
            {"id": "m/one:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        ]})

    state_dir = tmp_path / "state"
    cfg = load_config(tmp_path)
    transport = httpx.MockTransport(handler)
    client = OpenRouterClient(cfg, "sk-or-test", state_dir, http_client=httpx.Client(transport=transport))
    cache_path = state_dir / "models_cache.json"

    text_pool, vision_pool = client.refresh_catalog()
    assert text_pool == [] and vision_pool == []
    assert not cache_path.exists()
    assert fetches == 1

    # Future fetched_at forces refresh
    return_empty = False
    state_dir.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps({"fetched_at": time.time() + 3600, "data": [{"id": "stale:free", "pricing": {"prompt": "0", "completion": "0"}}]}),
        encoding="utf-8",
    )
    text_pool, _ = client.refresh_catalog()
    assert text_pool == ["m/one:free"]
    assert fetches == 2

    # Bool fetched_at forces refresh
    cache_path.write_text(
        json.dumps({"fetched_at": True, "data": [{"id": "stale:free", "pricing": {"prompt": "0", "completion": "0"}}]}),
        encoding="utf-8",
    )
    text_pool, _ = client.refresh_catalog()
    assert text_pool == ["m/one:free"]
    assert fetches == 3


def test_router_caps_rotation_attempts_per_chat_call(tmp_path: Path):
    models = [
        {"id": f"m/{i}:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}}
        for i in range(6)
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": models})
        return httpx.Response(429, json={"error": {"message": "rate limited"}})

    cfg = load_config(tmp_path)
    client = OpenRouterClient(
        cfg,
        "sk-or-test",
        tmp_path / "state",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(NoFreeModelError):
        client.chat([{"role": "user", "content": "hi"}], vision=False)
    assert client.budget.count == 4


def test_partition_free_models_deprioritizes_slow_reasoning_models():
    raw = [
        {"id": "vendor/big-reasoning:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        {"id": "vendor/deep-thinking:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        {"id": "vendor/fast-chat:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
        {"id": "vendor/other-r1:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
    ]
    text_pool, _ = partition_free_models(raw, [], [])
    assert text_pool[0] == "vendor/fast-chat:free"
    assert set(text_pool[1:]) == {
        "vendor/big-reasoning:free",
        "vendor/deep-thinking:free",
        "vendor/other-r1:free",
    }


def test_router_ollama_local_and_hybrid_fallback(tmp_path: Path):
    calls: list[tuple[str, dict]] = []
    ollama_online = True

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8")) if req.content else {}
        calls.append((str(req.url), body))
        if req.url.host == "127.0.0.1":
            if not ollama_online:
                raise httpx.ConnectError("offline")
            return httpx.Response(200, json={"message": {"content": '{"actions":[{"type":"done","message":"local"}],"done":true}'}})
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [
                {"id": "bad/one:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
                {"id": "good/two:free", "pricing": {"prompt": "0", "completion": "0"}, "architecture": {"input_modalities": ["text"]}},
            ]})
        if body.get("model") == "bad/one:free":
            return httpx.Response(400, json={"error": {"message": "bad request"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"actions":[{"type":"done","message":"cloud"}],"done":true}'}}]})

    cfg = load_config(tmp_path)
    cfg.llm_provider = "ollama"
    cfg.ollama_model = "gemma4:e2b"
    cfg.ollama_base_url = "http://127.0.0.1:11434"
    client = OpenRouterClient(
        cfg,
        "sk-or-test",
        tmp_path / "state",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    content, model_id = client.chat([{"role": "user", "content": "hi"}], vision=False)
    assert "local" in content
    assert model_id == "ollama/gemma4:e2b"
    assert client.budget.count == 0
    assert calls[0][1]["think"] is False
    assert isinstance(calls[0][1]["format"], dict)
    assert calls[0][1]["format"]["type"] == "object"
    assert "actions" in calls[0][1]["format"]["required"]
    assert calls[0][1]["format"]["properties"]["actions"]["maxItems"] == 2
    assert "thought" not in calls[0][1]["format"]["properties"]
    assert "hover" not in calls[0][1]["format"]["properties"]["actions"]["items"]["properties"]["type"]["enum"]
    assert calls[0][1]["options"]["temperature"] == 0.1
    assert calls[0][1]["options"]["repeat_penalty"] == 1.15

    # Non-loopback Ollama URL is rejected
    cfg.ollama_base_url = "https://evil.example.com"
    with pytest.raises(ValueError, match="loopback"):
        client.chat([{"role": "user", "content": "hi"}], vision=False)

    # Hybrid falls back to OpenRouter and rotates past 400 Bad Request
    cfg.ollama_base_url = "http://127.0.0.1:11434"
    cfg.llm_provider = "hybrid"
    ollama_online = False
    content2, model_id2 = client.chat([{"role": "user", "content": "hi"}], vision=False)
    assert "cloud" in content2
    assert model_id2 == "good/two:free"
    assert client.budget.count == 2
