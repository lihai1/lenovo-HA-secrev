"""OpenRouter live verification (ADR-0018): default model active + free-tier guard.

`make test` (fake mode): skipped — nothing network-dependent runs.
`make test-openrouter` / `make test-live` (live mode): requires OPENROUTER_API_KEY.
User decision: FAIL (not skip) when the key is missing, so misconfiguration is loud.
"""

from __future__ import annotations

import os

import httpx
import pytest

from secrev.config import DEFAULT_OPENROUTER_MODEL, OPENROUTER_BASE_URL
from secrev.providers.openai_compat import OpenAICompatProvider

pytestmark = pytest.mark.live


def test_default_model_is_ernie_free_slug() -> None:
    assert DEFAULT_OPENROUTER_MODEL == "baidu/ernie-5.5-flash-preview:free"


def test_openrouter_default_model_active_and_free(request: pytest.FixtureRequest) -> None:
    if request.config.getoption("--llm") != "openrouter":
        pytest.skip("openrouter-mode only: run with --llm=openrouter")
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        pytest.fail("OPENROUTER_API_KEY is not set — configure it before running OpenRouter live tests")

    provider = OpenAICompatProvider(OPENROUTER_BASE_URL, DEFAULT_OPENROUTER_MODEL, api_key)
    try:
        # 1. the default model is free on OpenRouter (user decision: free-only)
        status, detail = provider.verify_model_free()
        assert status == "free", f"{DEFAULT_OPENROUTER_MODEL} pricing check: {status} ({detail})"

        # 2. a minimal streaming chat against the default model
        from secrev.providers.base import ChatRequest, ProviderError, ToolSchema

        req = ChatRequest(
            messages=[{"role": "user", "content": "Reply with exactly: ok"}],
            tools=[ToolSchema(name="noop", description="do nothing", parameters={"type": "object", "properties": {}})],
            max_tokens=16,
        )
        try:
            resp = provider.chat(req, lambda n: True)
        except ProviderError as e:
            # quota-exhaustion errors carry wait-for-reset guidance in their message
            pytest.fail(f"OpenRouter live chat failed (HTTP {e.status or 'network'}): {e}")
        assert resp.finish_reason in {"stop", "length"}, f"unexpected finish: {resp.finish_reason}"
        assert resp.usage.prompt_tokens > 0
    except httpx.ConnectError as e:
        pytest.fail(f"cannot reach {OPENROUTER_BASE_URL}: {e}")
    finally:
        provider.close()
