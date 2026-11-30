"""OpenAI-compatible provider: streaming SSE, tool-call delta assembly, budget abort.

Covers Ollama (/v1), OpenRouter, OpenAI, Gemini's OpenAI-compatible endpoint, vLLM,
LM Studio (ADR-0004). Retries are NOT handled here — ProviderError is raised and
RetryPolicy decides (SPEC §3.3).
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from .base import ChatRequest, ChatResponse, ProviderError, RawToolCall, TokenMeter, Usage

# conservative estimate used for mid-stream abort decisions (chars per token)
_CHARS_PER_TOKEN = 3


class OpenAICompatProvider:
    name = "openai-compatible"

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        connect_timeout: float = 10.0,
        read_timeout: float = 300.0,
    ) -> None:
        self.model = model
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(connect=connect_timeout, read=read_timeout, write=30.0, pool=10.0),
        )

    def close(self) -> None:
        self._client.close()

    def chat(self, req: ChatRequest, on_token: TokenMeter) -> ChatResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": req.messages,
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in req.tools
            ],
            "tool_choice": "auto",
            "max_tokens": req.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        start = time.monotonic()
        try:
            resp = self._client.post("/chat/completions", json=body)
        except httpx.ConnectError as e:
            raise ProviderError(f"connect failed: {e}", status=0, retryable=True) from e
        except httpx.TimeoutException as e:
            raise ProviderError(f"timeout: {e}", status=0, retryable=True) from e
        if resp.status_code >= 400:
            retry_after = resp.headers.get("retry-after")
            raise ProviderError(
                f"HTTP {resp.status_code}: {resp.text[:500]}",
                status=resp.status_code,
                retry_after=_parse_retry_after(retry_after),
                retryable=resp.status_code == 429 or resp.status_code >= 500,
            )
        return self._consume_stream(resp, on_token, start)

    def _consume_stream(self, resp: httpx.Response, on_token: TokenMeter, start: float) -> ChatResponse:
        text_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}
        usage = Usage()
        finish_reason = "stop"
        streamed_chars = 0
        try:
            with resp:
                for line in resp.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue  # tolerate keep-alive/comment lines; recorded via raw
                    usage = _merge_usage(usage, chunk.get("usage"))
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    if choices[0].get("finish_reason"):
                        finish_reason = choices[0]["finish_reason"]
                    content = delta.get("content")
                    if content:
                        text_parts.append(content)
                        streamed_chars += len(content)
                        if on_token(max(1, streamed_chars // _CHARS_PER_TOKEN)) is False:
                            return ChatResponse(
                                text=None,
                                usage=Usage(
                                    usage.prompt_tokens,
                                    streamed_chars // _CHARS_PER_TOKEN,
                                    estimated=True,
                                ),
                                finish_reason="aborted",
                                latency_ms=_ms(start),
                                raw={"aborted": True},
                            )
                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index", 0)
                        slot = tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
        except httpx.TimeoutException as e:
            raise ProviderError(f"stream timeout: {e}", status=0, retryable=True) from e
        except httpx.HTTPError as e:
            raise ProviderError(f"stream error: {e}", status=0, retryable=True) from e

        calls = [
            RawToolCall(id=slot["id"] or f"call_{i}", name=slot["name"], arguments=slot["arguments"])
            for i, slot in sorted(tool_calls.items())
        ]
        if usage.completion_tokens == 0 and (text_parts or calls):
            usage = Usage(usage.prompt_tokens, streamed_chars // _CHARS_PER_TOKEN, estimated=True)
        return ChatResponse(
            text="".join(text_parts) or None,
            tool_calls=calls,
            usage=usage,
            finish_reason="tool_calls" if calls else finish_reason,
            latency_ms=_ms(start),
            raw={"model": self.model, "streamed_chars": streamed_chars},
        )


def _merge_usage(acc: Usage, u: dict[str, Any] | None) -> Usage:
    if not u:
        return acc
    return Usage(
        prompt_tokens=u.get("prompt_tokens", acc.prompt_tokens),
        completion_tokens=u.get("completion_tokens", acc.completion_tokens),
        estimated=False,
    )


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None  # HTTP-date form: let RetryPolicy use its default backoff


def _ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)
