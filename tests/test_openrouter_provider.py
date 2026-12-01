"""OpenAICompatProvider OpenRouter behaviors: headers, extra_body, reasoning capture, free-pricing check."""

from __future__ import annotations

import json

import httpx
import pytest

from secrev.providers.base import ChatRequest, ProviderError, ToolSchema
from secrev.providers.openai_compat import (
    OpenAICompatProvider,
    clear_generation_counters,
    clear_models_catalog_cache,
)


@pytest.fixture(autouse=True)
def _fresh_models_cache() -> None:
    clear_models_catalog_cache()
    clear_generation_counters()


TOOLS = [ToolSchema(name="t", description="d", parameters={"type": "object", "properties": {}})]
BASE = "https://openrouter.ai/api/v1"


def sse(*chunks: dict) -> httpx.Response:
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


def model_entry(model: str, prompt: str, completion: str) -> dict:
    return {"id": model, "pricing": {"prompt": prompt, "completion": completion}}


def make_provider(handler, **kw) -> OpenAICompatProvider:
    return OpenAICompatProvider(
        BASE,
        kw.pop("model", "baidu/ernie-5.5-flash-preview:free"),
        "sk-or-test",
        transport=httpx.MockTransport(handler),
        **kw,
    )


def req() -> ChatRequest:
    return ChatRequest(messages=[{"role": "user", "content": "hi"}], tools=TOOLS, max_tokens=100)


def test_extra_headers_sent() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})

    p = make_provider(handler, extra_headers={"HTTP-Referer": "https://example.com", "X-Title": "secrev"})
    p.chat(req(), lambda n: True)
    assert seen["http-referer"] == "https://example.com"
    assert seen["x-title"] == "secrev"
    assert seen["authorization"] == "Bearer sk-or-test"


def test_extra_body_merged_into_request() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})

    p = make_provider(handler, extra_body={"temperature": 0.2, "top_p": 0.9, "reasoning": {"effort": "low"}})
    p.chat(req(), lambda n: True)
    assert captured["temperature"] == 0.2
    assert captured["top_p"] == 0.9
    assert captured["reasoning"] == {"effort": "low"}
    assert captured["stream"] is True
    assert captured["max_tokens"] == 100
    assert captured["tool_choice"] == "auto"


def test_reasoning_details_captured_from_stream() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return sse(
            {"choices": [{"delta": {"reasoning_details": [{"type": "text", "text": "think"}]}}]},
            {"choices": [{"delta": {"content": "answer"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        )

    resp = make_provider(handler).chat(req(), lambda n: True)
    assert resp.text == "answer"
    assert resp.reasoning == {"reasoning_details": [{"type": "text", "text": "think"}]}


def test_reasoning_string_captured_from_stream() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return sse(
            {"choices": [{"delta": {"reasoning": "par"}}]},
            {"choices": [{"delta": {"reasoning": "tial"}}]},
            {"choices": [{"delta": {"content": "a"}, "finish_reason": "stop"}]},
        )

    resp = make_provider(handler).chat(req(), lambda n: True)
    assert resp.reasoning == {"reasoning": "partial"}


def test_no_reasoning_fields_gives_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})

    assert make_provider(handler).chat(req(), lambda n: True).reasoning is None


def test_verify_model_free() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models")
        return httpx.Response(200, json={"data": [model_entry("baidu/ernie-5.5-flash-preview:free", "0", "0")]})

    assert make_provider(handler).verify_model_free() == ("free", "prompt and completion pricing are both $0")


def test_verify_model_paid() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [model_entry("baidu/ernie-5.5-flash-preview:free", "0.000001", "0")]})

    status, detail = make_provider(handler).verify_model_free()
    assert status == "paid"
    assert "prompt" in detail


def test_verify_model_missing_pricing_is_unknown() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "baidu/ernie-5.5-flash-preview:free"}]})

    assert make_provider(handler).verify_model_free()[0] == "unknown"


def test_verify_model_unknown_on_fetch_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    assert make_provider(handler).verify_model_free()[0] == "unknown"


def test_verify_model_unknown_when_absent() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [model_entry("other/model", "0", "0")]})

    status, detail = make_provider(handler).verify_model_free()
    assert status == "unknown"
    assert "not found" in detail


def test_rate_limit_error_is_retryable_with_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited", headers={"retry-after": "7"})

    with pytest.raises(ProviderError) as e:
        make_provider(handler).chat(req(), lambda n: True)
    assert e.value.status == 429
    assert e.value.retryable is True
    assert e.value.retry_after == 7.0


# --- orchestrator integration (ADR-0018) --------------------------------------


def _mk_orch(tmp_path, **kw):
    from secrev.config import RunConfig
    from secrev.orchestrator import Orchestrator
    from secrev.providers.fake import FakeProvider

    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    cfg = RunConfig(
        workspace=repo,
        out=tmp_path / "out" / "report.md",
        budget=1.0,
        model=kw.pop("model", "fake-model"),
        base_url=BASE,
        api_key="k",
        max_iterations=5,
        max_wall_seconds=60,
        max_tokens=512,
        price_in_per_mtok=0.0,
        price_out_per_mtok=0.0,
        context_tokens=32768,
        **kw,
    )
    return Orchestrator(cfg, provider=FakeProvider([]))


def test_assistant_history_preserves_reasoning_details(tmp_path) -> None:
    from secrev.providers.base import ChatResponse, Usage

    orch = _mk_orch(tmp_path, provider="openrouter", allow_paid=True)
    resp = ChatResponse(
        text="hello",
        usage=Usage(1, 1),
        reasoning={"reasoning_details": [{"type": "text", "text": "thinking…"}]},
    )
    orch._append_response_and_collect(resp, rec=None)
    assistant = orch.messages[1]
    assert assistant["role"] == "assistant"
    assert assistant["content"] == "hello"
    assert assistant["reasoning_details"] == [{"type": "text", "text": "thinking…"}]


def test_history_untouched_without_reasoning(tmp_path) -> None:
    from secrev.providers.base import ChatResponse, Usage

    orch = _mk_orch(tmp_path)
    resp = ChatResponse(text="hello", usage=Usage(1, 1))
    orch._append_response_and_collect(resp, rec=None)
    assert "reasoning_details" not in orch.messages[1]
    assert "reasoning" not in orch.messages[1]


def test_free_model_gate_blocks_paid(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [model_entry("paid/model", "0.001", "0.002")]})

    orch = _mk_orch(tmp_path, model="paid/model")
    orch.provider = make_provider(handler, model="paid/model")
    with pytest.raises(SystemExit, match="not free"):
        orch._setup_openrouter(orch.cfg)


def test_free_model_gate_allows_free(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [model_entry("free/model", "0", "0")]})

    orch = _mk_orch(tmp_path, model="free/model")
    orch.provider = make_provider(handler, model="free/model")
    orch._setup_openrouter(orch.cfg)  # no SystemExit


def test_catalog_unavailable_fails_before_inference(tmp_path) -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(503, text="catalog unavailable")

    orch = _mk_orch(tmp_path)
    orch.provider = make_provider(handler)
    with pytest.raises(SystemExit, match="cannot verify OpenRouter pricing"):
        orch._setup_openrouter(orch.cfg)
    assert requests == ["/api/v1/models"]


@pytest.mark.parametrize("price", ["NaN", "Infinity", "-0.001"])
def test_invalid_catalog_price_is_not_budgetable(price) -> None:
    provider = make_provider(lambda request: httpx.Response(200))
    try:
        assert provider.model_pricing("m", [model_entry("m", price, "0")]) is None
    finally:
        provider.close()


def test_midstream_rate_limit_error_raises_retryable() -> None:
    chunks = [
        {"choices": [{"index": 0, "delta": {"content": "partial"}, "finish_reason": None}]},
        {"error": {"message": "Rate limit exceeded: free-models-per-min", "code": 429}},
    ]
    p = make_provider(lambda request: sse(*chunks))
    with pytest.raises(ProviderError) as exc:
        p.chat(req(), lambda n: True)
    assert exc.value.status == 429
    assert exc.value.retryable is True
    assert "Rate limit" in str(exc.value)


def test_midstream_permanent_error_not_retryable() -> None:
    chunks = [{"error": {"message": "Invalid request", "code": 400}}]
    p = make_provider(lambda request: sse(*chunks))
    with pytest.raises(ProviderError) as exc:
        p.chat(req(), lambda n: True)
    assert exc.value.status == 400
    assert exc.value.retryable is False


def _rate_limit_body(reset_ms: int | None) -> dict:
    err: dict = {"message": "Rate limit exceeded", "code": 429}
    if reset_ms is not None:
        err["metadata"] = {
            "headers": {
                "X-RateLimit-Reset": str(reset_ms),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Limit": "50",
            },
            "limit_source": "free-models-per-day",
        }
    return {"error": err}


def test_429_far_future_reset_is_not_retryable() -> None:
    import time as _time

    far = int((_time.time() + 6 * 3600) * 1000)  # daily-style reset, hours away
    p = make_provider(lambda request: httpx.Response(429, json=_rate_limit_body(far)))
    with pytest.raises(ProviderError) as exc:
        p.chat(req(), lambda n: True)
    assert exc.value.status == 429
    assert exc.value.retryable is False
    assert "resets at" in str(exc.value)
    assert "wait for the reset" in str(exc.value)


def test_429_near_reset_stays_retryable() -> None:
    import time as _time

    near = int((_time.time() + 45) * 1000)  # per-minute window reset
    p = make_provider(lambda request: httpx.Response(429, json=_rate_limit_body(near)))
    with pytest.raises(ProviderError) as exc:
        p.chat(req(), lambda n: True)
    assert exc.value.retryable is True


def test_429_without_reset_metadata_stays_retryable() -> None:
    p = make_provider(lambda request: httpx.Response(429, json=_rate_limit_body(None)))
    with pytest.raises(ProviderError) as exc:
        p.chat(req(), lambda n: True)
    assert exc.value.retryable is True


def test_429_metadata_is_structured() -> None:
    import time as _time

    far = int((_time.time() + 6 * 3600) * 1000)
    p = make_provider(lambda request: httpx.Response(429, json=_rate_limit_body(far)))
    with pytest.raises(ProviderError) as exc:
        p.chat(req(), lambda n: True)
    details = exc.value.metadata["rate_limit"]
    assert details["limit"] == 50
    assert details["remaining"] == 0
    assert details["reset_ms"] == far
    assert details["limit_source"] == "free-models-per-day"
    assert details["reset_iso"].endswith("UTC")
    assert exc.value.metadata["generation_index"] == 1


# --- ADR-0025: generation counting and quota probe -----------------------------


def test_generation_counter_and_metadata_increment() -> None:
    p = make_provider(lambda request: sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}))
    first = p.chat(req(), lambda n: True)
    second = p.chat(req(), lambda n: True)
    assert first.raw["generation_index"] == 1
    assert first.raw["provider_generation_index"] == 1
    assert second.raw["generation_index"] == 2
    assert second.raw["provider_generation_index"] == 2
    assert p.generation_requests == 2


def test_metadata_calls_do_not_count_generation_posts(caplog) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [model_entry("a/b:free", "0", "0")]})
        if request.url.path.endswith("/key"):
            return httpx.Response(
                200,
                json={"data": {"free_model_daily_requests": {"used": 12, "limit": 50, "remaining": 38}}},
            )
        return sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})

    caplog.set_level("INFO", logger="secrev.providers.openai_compat")
    p = make_provider(handler)
    quota = p.fetch_free_model_daily_quota()
    assert (quota.used, quota.limit, quota.remaining) == (12, 50, 38)
    p.fetch_models_catalog()
    resp = p.chat(req(), lambda n: True)
    assert p.generation_requests == 1
    assert resp.raw["generation_index"] == 1
    assert [path for path in calls if path.endswith("/chat/completions")] == ["/api/v1/chat/completions"]
    assert "OpenRouter generation dispatch" in caplog.text
    assert "hi" not in caplog.text  # metadata logs do not include prompt payloads


def test_free_model_daily_quota_parses_key_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/key")
        return httpx.Response(
            200,
            json={"data": {"free_model_daily_requests": {"used": 12, "limit": 50, "remaining": 38}}},
        )

    quota = make_provider(handler).fetch_free_model_daily_quota()
    assert (quota.used, quota.limit, quota.remaining) == (12, 50, 38)


def test_free_model_daily_quota_failure_is_provider_error() -> None:
    p = make_provider(lambda request: httpx.Response(503, text="key endpoint unavailable"))
    with pytest.raises(ProviderError, match="could not fetch /key"):
        p.fetch_free_model_daily_quota()


# --- ADR-0021: fallback chain -------------------------------------------------


def test_fallback_body_includes_models_and_route() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})

    p = make_provider(handler, fallback_models=["b/ernie:free", "n/nem:free", "openrouter/free"])
    p.chat(req(), lambda n: True)
    # window: primary + one rotating free model + catch-all, capped at OpenRouter's 3
    assert captured["models"] == ["baidu/ernie-5.5-flash-preview:free", "b/ernie:free", "openrouter/free"]
    assert captured["route"] == "fallback"


def test_fallback_window_rotation_is_error_driven() -> None:
    """Option A (ADR-0021 amendment): the rotating fallback slot advances only after a
    retryable failure that did not consume a request rate-limit counter. Successful
    turns keep the same window; the catch-all router stays last; 3-entry cap holds."""
    seen: list[list] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["models"])
        return sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})

    p = make_provider(
        handler,
        fallback_models=["a:free", "b:free", "c:free", "openrouter/free"],
    )
    for _ in range(3):
        p.chat(req(), lambda n: True)
    assert [w[1] for w in seen] == ["a:free"] * 3  # no rotation across successes
    assert all(w[-1] == "openrouter/free" for w in seen)
    assert all(len(w) == 3 for w in seen)


def test_fallback_window_rotates_after_retryable_5xx() -> None:
    seen: list[list] = []
    fail = [True]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["models"])
        if fail[0]:
            fail[0] = False
            return httpx.Response(503, json={"error": {"message": "upstream overloaded", "code": 503}})
        return sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})

    p = make_provider(handler, fallback_models=["a:free", "b:free", "openrouter/free"])
    with pytest.raises(ProviderError):
        p.chat(req(), lambda n: True)
    p.chat(req(), lambda n: True)
    assert seen[0][1] == "a:free"
    assert seen[1][1] == "b:free"  # rotated after the non-quota 5xx failure


def test_fallback_window_does_not_rotate_after_rate_limited_429() -> None:
    seen: list[list] = []
    fail = [True]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["models"])
        if fail[0]:
            fail[0] = False
            return httpx.Response(
                429,
                json={
                    "error": {
                        "message": "Rate limit exceeded: free-models-per-day",
                        "code": 429,
                        "metadata": {
                            "headers": {
                                "X-RateLimit-Limit": "50",
                                "X-RateLimit-Remaining": "0",
                                "X-RateLimit-Reset": "1796169600000",
                            },
                            "limit_source": "openrouter_free_tier_daily",
                        },
                    }
                },
            )
        return sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})

    p = make_provider(handler, fallback_models=["a:free", "b:free", "openrouter/free"])
    with pytest.raises(ProviderError):
        p.chat(req(), lambda n: True)
    p.chat(req(), lambda n: True)
    assert seen[0][1] == seen[1][1] == "a:free"  # quota-consuming 429 keeps the window


def test_no_fallback_omits_models_and_route() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})

    make_provider(handler).chat(req(), lambda n: True)
    assert "models" not in captured
    assert "route" not in captured


def test_served_model_captured_from_stream() -> None:
    chunks = [
        {
            "model": "nvidia/nemotron-3.5-lightning:free",
            "choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}],
        },
        {
            "model": "nvidia/nemotron-3.5-lightning:free",
            "choices": [],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        },
    ]
    p = make_provider(lambda request: sse(*chunks))
    resp = p.chat(req(), lambda n: True)
    assert resp.model == "nvidia/nemotron-3.5-lightning:free"
    assert resp.usage.prompt_tokens == 3


def _catalog_entry(model_id: str, prompt: str, completion: str, modality: str | None = None) -> dict:
    entry = model_entry(model_id, prompt, completion)
    if modality:
        entry["architecture"] = {"modality": modality, "output_modalities": modality.split("->")[-1:]}
    return entry


def test_discover_free_models_filters_non_chat_and_paid() -> None:
    catalog = {
        "data": [
            _catalog_entry("a/chat:free", "0", "0", "text->text"),
            _catalog_entry("b/audio:free", "0", "0", "text->audio"),
            _catalog_entry("f/music:free", "0", "0", "text+image->text+audio"),
            _catalog_entry("c/paid", "0.001", "0.002", "text->text"),
            _catalog_entry("d/vlm:free", "0", "0", "text+image->text"),
            _catalog_entry("e/embed", "0", "0"),  # no modality info -> excluded
        ]
    }
    p = make_provider(lambda request: httpx.Response(200, json=catalog))
    assert p.discover_free_models() == ["a/chat:free", "d/vlm:free"]


def test_catalog_cache_hits_transport_once() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"data": [model_entry("a/b:free", "0", "0")]})

    p = make_provider(handler)
    p.fetch_models_catalog()
    p.fetch_models_catalog()
    assert len(calls) == 1


def test_explicit_model_heads_the_chain(tmp_path, monkeypatch) -> None:
    import secrev.orchestrator as orch_mod
    from secrev.config import RunConfig

    catalog = {
        "data": [
            model_entry("baidu/ernie-5.5-flash-preview:free", "0", "0"),
            model_entry("nvidia/nemotron-3.5-lightning:free", "0", "0"),
            model_entry("openrouter/free", "0", "0"),
        ]
    }

    class PatchedProvider(OpenAICompatProvider):
        def __init__(self, base_url, model, api_key=None, **kw):
            handler = lambda r: httpx.Response(200, json=catalog)  # noqa: E731
            super().__init__(base_url, model, api_key, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(orch_mod, "OpenAICompatProvider", PatchedProvider)
    repo = tmp_path / "repo"
    repo.mkdir()
    cfg = RunConfig(
        workspace=repo,
        out=tmp_path / "out" / "report.md",
        budget=1.0,
        model="baidu/ernie-5.5-flash-preview:free",
        model_explicit=True,
        base_url=BASE,
        api_key="k",
        max_iterations=5,
        max_wall_seconds=60,
        max_tokens=512,
        price_in_per_mtok=0.0,
        price_out_per_mtok=0.0,
        context_tokens=32768,
        provider="openrouter",
    )
    orch = orch_mod.Orchestrator(cfg, provider=None)
    # explicit model heads the chain; free-only fallback behind it (ADR-0022)
    assert orch.provider.fallback_models == ["nvidia/nemotron-3.5-lightning:free", "openrouter/free"]


def test_default_model_gets_fallback_chain_and_pricing(tmp_path, monkeypatch) -> None:
    import secrev.orchestrator as orch_mod
    from secrev.config import RunConfig

    catalog = {
        "data": [
            model_entry("baidu/ernie-5.5-flash-preview:free", "0", "0"),
            model_entry("nvidia/nemotron-3.5-lightning:free", "0", "0"),
            model_entry("other/free:free", "0", "0"),
            model_entry("openrouter/free", "0", "0"),
        ]
    }

    class PatchedProvider(OpenAICompatProvider):
        def __init__(self, base_url, model, api_key=None, **kw):
            handler = lambda r: httpx.Response(200, json=catalog)  # noqa: E731
            super().__init__(base_url, model, api_key, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(orch_mod, "OpenAICompatProvider", PatchedProvider)
    monkeypatch.delenv("SECREV_FREE_FALLBACK", raising=False)
    monkeypatch.delenv("OPENROUTER_PREFERRED_FREE_MODELS", raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    cfg = RunConfig(
        workspace=repo,
        out=tmp_path / "out" / "report.md",
        budget=1.0,
        model="baidu/ernie-5.5-flash-preview:free",
        model_explicit=False,
        base_url=BASE,
        api_key="k",
        max_iterations=5,
        max_wall_seconds=60,
        max_tokens=512,
        price_in_per_mtok=0.0,
        price_out_per_mtok=0.0,
        context_tokens=32768,
        provider="openrouter",
    )
    orch = orch_mod.Orchestrator(cfg, provider=None)
    # chain: preferred (ernie first) + discovered + catch-all, minus the primary
    # preferred entries absent from the catalog are dropped with a warning;
    # discovered + catch-all survive
    # discovery excludes catalog entries without architecture info, so only the
    # preferred in-catalog model + catch-all survive
    assert orch.provider.fallback_models == ["nvidia/nemotron-3.5-lightning:free", "openrouter/free"]
    # startup pricing fetch wired into budget accounting ($0 for free models)
    assert orch.budget.price_in == 0.0 and orch.budget.price_out == 0.0


def test_chain_with_paid_model_is_config_error(tmp_path, monkeypatch) -> None:
    import secrev.orchestrator as orch_mod
    from secrev.config import RunConfig

    catalog = {
        "data": [
            model_entry("baidu/ernie-5.5-flash-preview:free", "0", "0"),
            model_entry("paid/x", "0.001", "0.002"),
            model_entry("openrouter/free", "0", "0"),
        ]
    }

    class PatchedProvider(OpenAICompatProvider):
        def __init__(self, base_url, model, api_key=None, **kw):
            handler = lambda r: httpx.Response(200, json=catalog)  # noqa: E731
            super().__init__(base_url, model, api_key, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(orch_mod, "OpenAICompatProvider", PatchedProvider)
    monkeypatch.setenv("OPENROUTER_PREFERRED_FREE_MODELS", "paid/x")
    repo = tmp_path / "repo"
    repo.mkdir()
    cfg = RunConfig(
        workspace=repo,
        out=tmp_path / "out" / "report.md",
        budget=1.0,
        model="baidu/ernie-5.5-flash-preview:free",
        model_explicit=False,
        base_url=BASE,
        api_key="k",
        max_iterations=5,
        max_wall_seconds=60,
        max_tokens=512,
        price_in_per_mtok=0.0,
        price_out_per_mtok=0.0,
        context_tokens=32768,
        provider="openrouter",
    )
    with pytest.raises(SystemExit, match="fallback chain contains a paid model"):
        orch_mod.Orchestrator(cfg, provider=None)
