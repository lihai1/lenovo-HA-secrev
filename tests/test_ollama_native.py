"""Ollama-native provider contract tests."""

from __future__ import annotations

import json

import httpx
import pytest

from secrev.providers.base import ChatRequest, ProviderError, ToolSchema
from secrev.providers.ollama_native import OllamaNativeProvider

TOOLS = [ToolSchema(name="read_file", description="read", parameters={"type": "object", "properties": {}})]
BASE = "http://ollama.test/v1"


def ndjson(*chunks: dict) -> httpx.Response:
    return httpx.Response(200, content="".join(json.dumps(c) + "\n" for c in chunks).encode())


def make_provider(handler) -> OllamaNativeProvider:
    return OllamaNativeProvider(BASE, "qwen3:4b-secrev", transport=httpx.MockTransport(handler))


def req(messages: list[dict] | None = None) -> ChatRequest:
    return ChatRequest(messages=messages or [{"role": "user", "content": "hi"}], tools=TOOLS, max_tokens=100)


def test_request_disables_cache_shift_and_truncation() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return ndjson({"message": {"role": "assistant", "content": "ok"}, "done": True, "done_reason": "stop"})

    make_provider(handler).chat(req(), lambda n: True)
    assert captured["cache_prompt"] is False
    assert "think" not in captured
    assert captured["shift"] is False
    assert captured["truncate"] is False
    assert captured["options"]["num_predict"] == 100
    assert captured["stream"] is True
    assert captured["keep_alive"] == "10m"


def test_native_stream_collects_text_thinking_tools_and_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        return ndjson(
            {"message": {"role": "assistant", "thinking": "thin"}, "done": False},
            {"message": {"role": "assistant", "thinking": "k", "content": "partial"}, "done": False},
            {
                "message": {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": "native1", "function": {"index": 0, "name": "read_file", "arguments": {"path": "a.py"}}}
                    ],
                },
                "done": False,
            },
            {
                "message": {"role": "assistant", "content": ""},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 123,
                "eval_count": 45,
            },
        )

    resp = make_provider(handler).chat(req(), lambda n: True)
    assert resp.text == "partial"
    assert resp.reasoning is None
    assert resp.tool_calls[0].id == "native1"
    assert resp.tool_calls[0].name == "read_file"
    assert json.loads(resp.tool_calls[0].arguments) == {"path": "a.py"}
    assert resp.usage.prompt_tokens == 123
    assert resp.usage.completion_tokens == 45
    assert resp.finish_reason == "tool_calls"


def test_openai_history_is_converted_to_native_shape() -> None:
    captured: dict = {}
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": None,
            "reasoning": "thought",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"app.py"}'}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "file contents"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return ndjson({"message": {"role": "assistant", "content": "ok"}, "done": True})

    make_provider(handler).chat(req(messages), lambda n: True)
    assistant = captured["messages"][2]
    tool = captured["messages"][3]
    assert assistant["thinking"] == "thought"
    assert assistant["tool_calls"][0]["function"]["arguments"] == {"path": "app.py"}
    assert assistant["tool_calls"][0]["id"] == "c1"
    assert tool["tool_call_id"] == "c1"
    assert tool["tool_name"] == "read_file"


def test_abort_stops_stream_and_marks_estimated_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return ndjson(
            {"message": {"role": "assistant", "content": "abcdef"}, "done": False},
            {"message": {"role": "assistant", "content": "more"}, "done": True},
        )

    resp = make_provider(handler).chat(req(), lambda n: False)
    assert resp.finish_reason == "aborted"
    assert resp.text is None
    assert resp.usage.estimated is True


def test_http_error_is_retryable_for_server_failures() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="broken")

    with pytest.raises(ProviderError) as exc:
        make_provider(handler).chat(req(), lambda n: True)
    assert exc.value.status == 500
    assert exc.value.retryable is True


@pytest.mark.parametrize(
    "body",
    [
        b'{"message":{"tool_calls":[{"function":{"name":"finish","arguments":{}}}]}}\n',
        b'{"error":"runner disconnected"}\n',
        b'not json\n{"done":true}\n',
    ],
)
def test_incomplete_or_invalid_stream_cannot_return_actions(body: bytes) -> None:
    provider = make_provider(lambda request: httpx.Response(200, content=body))
    try:
        with pytest.raises(ProviderError) as exc:
            provider.chat(req(), lambda count: True)
        assert exc.value.retryable is True
    finally:
        provider.close()


def test_tool_only_stream_invokes_abort_and_closes_transport() -> None:
    class ToolStream(httpx.SyncByteStream):
        consumed = 0
        closed = False

        def __iter__(self):
            for _ in range(10):
                self.consumed += 1
                yield b'{"message":{"tool_calls":[{"function":{"name":"finish","arguments":{}}}]}}\n'
            yield b'{"done":true}\n'

        def close(self):
            self.closed = True

    stream = ToolStream()
    provider = make_provider(lambda request: httpx.Response(200, stream=stream))
    try:
        response = provider.chat(req(), lambda count: False)
        assert response.finish_reason == "aborted"
        assert response.tool_calls == []
        assert stream.consumed == 1
        assert stream.closed
    finally:
        provider.close()
