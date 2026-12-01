"""GeminiProvider — native google-genai SDK behind the Provider protocol (ADR-0022).

Translates the OpenAI-style interchange messages (base.py) to Gemini contents/parts:
system → system_instruction, assistant tool_calls → model functionCall parts, tool
results → functionResponse parts. Streaming via generate_content_stream; usage from
the final chunk's usage_metadata; served model from model_version. The SDK client is
injectable so contract tests run without network.
"""

from __future__ import annotations

import json
import time
from typing import Any

from .base import (
    ChatRequest,
    ChatResponse,
    ProviderError,
    RawToolCall,
    TokenMeter,
    Usage,
)

_FINISH_MAP = {"STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "stop", "RECITATION": "stop"}


class GeminiProvider:
    name = "gemini"

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        client: Any = None,
        temperature: float | None = None,
    ) -> None:
        self.model = model
        self._temperature = temperature
        if client is None:
            from google import genai  # imported lazily: only needed for real runs

            if not api_key:
                raise ProviderError("gemini: GEMINI_API_KEY is not set", status=0, retryable=False)
            client = genai.Client(api_key=api_key)
        self._client = client

    def close(self) -> None:  # protocol parity; the sync SDK client needs no teardown
        pass

    # -- message translation --------------------------------------------------

    @staticmethod
    def _contents_and_system(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
        system_parts: list[str] = []
        contents: list[dict[str, Any]] = []
        for msg in messages:
            role, content = msg.get("role"), msg.get("content")
            if role == "system":
                if content:
                    system_parts.append(str(content))
                continue
            if role == "assistant":
                parts: list[dict[str, Any]] = []
                if content:
                    parts.append({"text": content})
                for call in msg.get("tool_calls") or []:
                    fn = call.get("function") or call
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    parts.append({"functionCall": {"name": fn.get("name"), "args": args}})
                if parts:
                    contents.append({"role": "model", "parts": parts})
                continue
            if role == "tool":
                tool_call_id = msg.get("tool_call_id", "")
                try:
                    response = json.loads(content) if isinstance(content, str) else content
                except (json.JSONDecodeError, TypeError):
                    response = {"output": str(content)}
                fr = {"name": msg.get("name") or tool_call_id, "response": response}
                contents.append({"role": "user", "parts": [{"functionResponse": fr}]})
                continue
            if content:
                contents.append({"role": "user", "parts": [{"text": str(content)}]})
        return contents, "\n\n".join(system_parts) or None

    # -- streaming chat ---------------------------------------------------------

    def chat(self, req: ChatRequest, on_token: TokenMeter) -> ChatResponse:
        contents, system = self._contents_and_system(req.messages)
        config: dict[str, Any] = {"max_output_tokens": req.max_tokens}
        if system:
            config["system_instruction"] = system
        if self._temperature is not None:
            config["temperature"] = self._temperature
        if req.tools:
            config["tools"] = [
                {
                    "function_declarations": [
                        {"name": t.name, "description": t.description, "parameters": t.parameters} for t in req.tools
                    ]
                }
            ]
        start = time.monotonic()
        try:
            stream = self._client.models.generate_content_stream(model=self.model, contents=contents, config=config)
        except Exception as e:  # noqa: BLE001 — typed below, never a bare crash
            raise self._wrap(e, "gemini request failed") from e

        text_parts: list[str] = []
        thought_parts: list[str] = []
        tool_calls: list[RawToolCall] = []
        usage = Usage()
        served_model: str | None = None
        finish_reason = "stop"
        try:
            for chunk in stream:
                if getattr(chunk, "model_version", None):
                    served_model = chunk.model_version
                if getattr(chunk, "usage_metadata", None):
                    um = chunk.usage_metadata
                    usage = Usage(
                        prompt_tokens=getattr(um, "prompt_token_count", 0) or 0,
                        completion_tokens=getattr(um, "candidates_token_count", 0) or 0,
                        estimated=False,
                    )
                candidates = getattr(chunk, "candidates", None) or []
                for cand in candidates:
                    fr = getattr(cand, "finish_reason", None)
                    if fr is not None:
                        finish_reason = _FINISH_MAP.get(getattr(fr, "name", str(fr)), "stop")
                    content = getattr(cand, "content", None)
                    for part in getattr(content, "parts", None) or []:
                        if getattr(part, "thought", False):
                            if getattr(part, "text", None):
                                thought_parts.append(part.text)
                            continue
                        fc = getattr(part, "function_call", None)
                        if fc is not None and getattr(fc, "name", None):
                            tool_calls.append(
                                RawToolCall(
                                    id=f"call_{len(tool_calls)}",
                                    name=fc.name,
                                    arguments=json.dumps(dict(getattr(fc, "args", None) or {})),
                                )
                            )
                        elif getattr(part, "text", None):
                            text_parts.append(part.text)
                            if not on_token(max(1, usage.completion_tokens // 4 or 1)):
                                finish_reason = "aborted"
                                raise _AbortStream()
        except _AbortStream:
            pass
        except Exception as e:  # noqa: BLE001 — typed below, never a bare crash
            raise self._wrap(e, "gemini stream failed") from e

        reasoning = {"reasoning": "".join(thought_parts)} if thought_parts else None
        return ChatResponse(
            text="".join(text_parts) or None,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason="tool_calls" if tool_calls else finish_reason,
            latency_ms=int((time.monotonic() - start) * 1000),
            raw={"model": served_model or self.model},
            model=served_model,
            reasoning=reasoning,
        )

    @staticmethod
    def _wrap(e: Exception, prefix: str) -> ProviderError:
        code = getattr(e, "code", None)
        status = int(code) if isinstance(code, int) and code else 0
        retryable = status == 429 or status >= 500
        return ProviderError(f"{prefix}: {type(e).__name__}: {e}", status=status, retryable=retryable)


class _AbortStream(Exception):
    """Internal: on_token returned False — stop consuming, report finish_reason=aborted."""
