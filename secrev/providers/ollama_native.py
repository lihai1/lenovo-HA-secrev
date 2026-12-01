"""Ollama-native chat provider for local GPU runs.

Uses /api/chat rather than the OpenAI-compatible shim for native tool calls.
Cache/shift flags are requested but may be ignored by the Ollama runtime.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

from .base import ChatRequest, ChatResponse, Message, ProviderError, RawToolCall, TokenMeter, Usage

_CHARS_PER_TOKEN = 3
logger = logging.getLogger(__name__)


class OllamaNativeProvider:
    name = "ollama-native"

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        connect_timeout: float = 10.0,
        read_timeout: float = 300.0,
        keep_alive: str = "10m",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.model = model
        self.keep_alive = keep_alive
        root = base_url.rstrip("/")
        if root.endswith("/v1"):
            root = root[: -len("/v1")]
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.Client(
            base_url=root,
            headers=headers,
            timeout=httpx.Timeout(connect=connect_timeout, read=read_timeout, write=30.0, pool=10.0),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def chat(self, req: ChatRequest, on_token: TokenMeter) -> ChatResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": _convert_messages(req.messages),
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
            "options": {"num_predict": req.max_tokens},
            "stream": True,
            "keep_alive": self.keep_alive,
            "shift": False,
            "cache_prompt": False,
            "truncate": False,
        }
        start = time.monotonic()
        logger.info(
            "Ollama request opening: model=%s; waiting for model load/prompt evaluation and response", self.model
        )
        try:
            with self._client.stream("POST", "/api/chat", json=body) as resp:
                logger.info(
                    "Ollama response headers received: status=%d elapsed=%.1fs; reading stream",
                    resp.status_code,
                    time.monotonic() - start,
                )
                if resp.status_code >= 400:
                    resp.read()
                    retry_after = resp.headers.get("retry-after")
                    raise ProviderError(
                        f"HTTP {resp.status_code}: {resp.text[:500]}",
                        status=resp.status_code,
                        retry_after=_parse_retry_after(retry_after),
                        retryable=resp.status_code == 429 or resp.status_code >= 500,
                    )
                return self._consume_stream(resp, on_token, start)
        except httpx.ConnectError as e:
            raise ProviderError(f"connect failed: {e}", status=0, retryable=True) from e
        except httpx.TimeoutException as e:
            raise ProviderError(f"timeout: {e}", status=0, retryable=True) from e
        except httpx.HTTPError as e:
            raise ProviderError(f"stream error: {e}", status=0, retryable=True) from e

    def _consume_stream(self, resp: httpx.Response, on_token: TokenMeter, start: float) -> ChatResponse:
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}
        usage = Usage()
        finish_reason = "stop"
        streamed_chars = 0
        completed = False
        first_chunk = True
        for line in resp.iter_lines():
            if not line:
                continue
            if first_chunk:
                logger.info("Ollama first stream chunk received: elapsed=%.1fs", time.monotonic() - start)
                first_chunk = False
            try:
                chunk = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ProviderError("invalid JSON in Ollama stream", retryable=True) from exc
            if not isinstance(chunk, dict):
                raise ProviderError("invalid Ollama stream object", retryable=True)
            if chunk.get("error"):
                raise ProviderError(f"Ollama stream error: {str(chunk['error'])[:500]}", retryable=True)
            message = chunk.get("message") or {}
            content = message.get("content")
            thinking = message.get("thinking")
            chunk_chars = 0
            if isinstance(content, str) and content:
                text_parts.append(content)
                chunk_chars += len(content)
            if isinstance(thinking, str) and thinking:
                thinking_parts.append(thinking)
                chunk_chars += len(thinking)
            if message.get("tool_calls"):
                chunk_chars += len(json.dumps(message["tool_calls"], ensure_ascii=False))
            streamed_chars += chunk_chars
            if chunk_chars and on_token(max(1, streamed_chars // _CHARS_PER_TOKEN)) is False:
                return ChatResponse(
                    text=None,
                    usage=Usage(usage.prompt_tokens, streamed_chars // _CHARS_PER_TOKEN, estimated=True),
                    finish_reason="aborted",
                    latency_ms=_ms(start),
                    raw={"aborted": True},
                )
            for position, tc in enumerate(message.get("tool_calls") or []):
                fn = tc.get("function") or {}
                index = int(fn.get("index") or position)
                slot = tool_calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                if fn.get("name"):
                    slot["name"] = fn["name"]
                arguments = fn.get("arguments")
                if isinstance(arguments, dict):
                    slot["arguments"] = json.dumps(arguments, separators=(",", ":"))
                elif isinstance(arguments, str):
                    slot["arguments"] += arguments
            if chunk.get("done"):
                completed = True
                finish_reason = chunk.get("done_reason") or finish_reason
                usage = Usage(
                    prompt_tokens=int(chunk.get("prompt_eval_count") or 0),
                    completion_tokens=int(chunk.get("eval_count") or 0),
                    estimated=False,
                )
                break

        if not completed:
            raise ProviderError("Ollama stream ended before done", retryable=True)
        calls = [
            RawToolCall(id=slot["id"] or f"call_{i}", name=slot["name"], arguments=slot["arguments"])
            for i, slot in sorted(tool_calls.items())
            if slot["name"]
        ]
        if usage.completion_tokens == 0 and (text_parts or thinking_parts or calls):
            usage = Usage(usage.prompt_tokens, streamed_chars // _CHARS_PER_TOKEN, estimated=True)
        return ChatResponse(
            text="".join(text_parts) or None,
            tool_calls=calls,
            usage=usage,
            finish_reason="tool_calls" if calls else finish_reason,
            latency_ms=_ms(start),
            raw={"model": self.model, "streamed_chars": streamed_chars},
            reasoning=None,
        )


def _convert_messages(messages: list[Message]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    tool_names: dict[str, str] = {}
    for msg in messages:
        role = msg.get("role")
        out: dict[str, Any] = {"role": role, "content": msg.get("content") or ""}
        reasoning = msg.get("reasoning")
        if isinstance(reasoning, str) and reasoning:
            out["thinking"] = reasoning
        if role == "assistant" and msg.get("tool_calls"):
            native_calls = []
            for position, call in enumerate(msg.get("tool_calls") or []):
                fn = call.get("function") or {}
                arguments = fn.get("arguments")
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments) if arguments else {}
                    except json.JSONDecodeError:
                        arguments = {}
                elif not isinstance(arguments, dict):
                    arguments = {}
                call_id = call.get("id") or f"call_{position}"
                name = fn.get("name") or ""
                tool_names[call_id] = name
                native_calls.append(
                    {
                        "id": call_id,
                        "function": {"index": position, "name": name, "arguments": arguments},
                    }
                )
            out["tool_calls"] = native_calls
        if role == "tool":
            call_id = msg.get("tool_call_id")
            if call_id:
                out["tool_call_id"] = call_id
                if call_id in tool_names:
                    out["tool_name"] = tool_names[call_id]
        converted.append(out)
    return converted


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


def _ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)
