"""FakeProvider contract tests: scripted responses, faults, streaming abort."""

from __future__ import annotations

import pytest

from secrev.providers.base import ChatRequest, ProviderError, ToolSchema, Usage
from secrev.providers.fake import FakeProvider, Step, tool_call

TOOLS = [ToolSchema(name="t", description="d", parameters={"type": "object", "properties": {}})]


def req() -> ChatRequest:
    return ChatRequest(messages=[{"role": "user", "content": "hi"}], tools=TOOLS, max_tokens=100)


def test_scripted_response_roundtrip() -> None:
    p = FakeProvider([Step(tool_calls=[tool_call("t", {"a": 1})], usage=Usage(10, 5))])
    resp = p.chat(req(), lambda n: True)
    assert resp.tool_calls[0].name == "t"
    assert resp.tool_calls[0].arguments == '{"a": 1}'
    assert resp.usage == Usage(10, 5)
    assert p.requests[0].max_tokens == 100


def test_script_exhausted_raises() -> None:
    p = FakeProvider([])
    with pytest.raises(ProviderError):
        p.chat(req(), lambda n: True)


def test_fault_raised_verbatim() -> None:
    fault = ProviderError("HTTP 429", status=429, retry_after=2.0, retryable=True)
    p = FakeProvider([Step(fault=fault), Step(text="ok")])
    with pytest.raises(ProviderError) as e:
        p.chat(req(), meter := (lambda n: True))
    assert e.value.retry_after == 2.0
    assert p.chat(req(), meter).text == "ok"


def test_stream_abort_signals_meter() -> None:
    p = FakeProvider([Step(stream_chunks=["a", "b", "c", "d", "e"])])
    seen: list[int] = []

    def meter(n: int) -> bool:
        seen.append(n)
        return len(seen) < 3

    resp = p.chat(req(), meter)
    assert resp.finish_reason == "aborted"
    assert p.aborted is True
    assert resp.usage.completion_tokens == 2
    assert resp.usage.estimated is True


def test_stream_full_response() -> None:
    p = FakeProvider([Step(stream_chunks=["hel", "lo"], usage=Usage(3, 2))])
    resp = p.chat(req(), lambda n: True)
    assert resp.text == "hello"
    assert resp.finish_reason == "stop"
