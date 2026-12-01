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
            from google.genai import types

            if not api_key:
                raise ProviderError("gemini: GEMINI_API_KEY is not set", status=0, retryable=False)
            client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
            )
        self._client = client

    def close(self) -> None:
        self._client.close()

    # -- message translation --------------------------------------------------

    @staticmethod
    def _contents_and_system(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str | None]:
        system_parts: list[str] = []
        contents: list[dict[str, Any]] = []
        call_names: dict[str, str] = {}
        for msg in messages:
            role, content = msg.get("role"), msg.get("content")
            if role == "system":
                if content:
                    system_parts.append(str(content))
                continue
            if role == "assistant":
                if not contents:
                    contents.append(GeminiProvider._opening_turn())
                for call in msg.get("tool_calls") or []:
                    call_names[call["id"]] = call["function"]["name"]
                # Replay native parts verbatim to preserve opaque thought signatures.
                if msg.get("gemini_parts"):
                    contents.append({"role": "model", "parts": msg["gemini_parts"]})
                    continue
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
                if not isinstance(response, dict):
                    response = {"output": response}
                fr = {"name": msg.get("name") or call_names.get(tool_call_id, tool_call_id), "response": response}
                if contents and contents[-1]["role"] == "user":
                    contents[-1]["parts"].append({"functionResponse": fr})
                else:
                    contents.append({"role": "user", "parts": [{"functionResponse": fr}]})
                continue
            if content:
                contents.append({"role": "user", "parts": [{"text": str(content)}]})
        # The orchestrator starts with only a system prompt; Gemini requires content.
        if not contents:
            contents = [GeminiProvider._opening_turn()]
        return contents, "\n\n".join(system_parts) or None

    @staticmethod
    def _opening_turn() -> dict[str, Any]:
        """Keep the synthetic first user turn identical on every history replay."""
        return {"role": "user", "parts": [{"text": "Begin the repository review using the tools."}]}

    # -- streaming chat ---------------------------------------------------------

    def _generation_config(self, req: ChatRequest) -> dict[str, Any]:
        """Declare tools without enabling SDK execution or bypassing the output cap."""
        config: dict[str, Any] = {
            "max_output_tokens": req.max_tokens,
            "automatic_function_calling": {"disable": True},
        }
        if self._temperature is not None:
            config["temperature"] = self._temperature
        if req.tools:
            config["tools"] = [
                {
                    "function_declarations": [
                        {"name": t.name, "description": t.description, "parameters_json_schema": t.parameters}
                        for t in req.tools
                    ]
                }
            ]
        return config

    def chat(self, req: ChatRequest, on_token: TokenMeter) -> ChatResponse:
        contents, system = self._contents_and_system(req.messages)
        config = self._generation_config(req)
        if system:
            config["system_instruction"] = system
        start = time.monotonic()
        try:
            stream = self._client.models.generate_content_stream(model=self.model, contents=contents, config=config)
        except Exception as e:  # noqa: BLE001 — typed below, never a bare crash
            raise self._wrap(e, "gemini request failed") from e

        text_parts: list[str] = []
        thought_parts: list[str] = []
        tool_calls: list[RawToolCall] = []
        usage = Usage(estimated=True)
        native_parts: list[dict[str, Any]] = []
        finished = False
        response_started = False
        served_model: str | None = None
        finish_reason = "stop"
        try:
            for chunk in stream:
                response_started = True
                if getattr(chunk, "model_version", None):
                    served_model = chunk.model_version
                if getattr(chunk, "usage_metadata", None):
                    um = chunk.usage_metadata
                    usage = Usage(
                        prompt_tokens=getattr(um, "prompt_token_count", 0) or 0,
                        completion_tokens=(getattr(um, "candidates_token_count", 0) or 0)
                        + (getattr(um, "thoughts_token_count", 0) or 0),
                        estimated=False,
                    )
                candidates = getattr(chunk, "candidates", None) or []
                for cand in candidates:
                    fr = getattr(cand, "finish_reason", None)
                    if fr is not None:
                        finished = True
                        finish_reason = _FINISH_MAP.get(getattr(fr, "name", str(fr)), "stop")
                    content = getattr(cand, "content", None)
                    for part in getattr(content, "parts", None) or []:
                        native_parts.append(part.model_dump(mode="json", exclude_none=True))
                        # Meter each delivered channel once, including hidden reasoning/tool JSON.
                        fc = getattr(part, "function_call", None)
                        emitted = getattr(part, "text", None) or ""
                        if fc is not None:
                            emitted += json.dumps(dict(getattr(fc, "args", None) or {}))
                        if emitted and not on_token(len(emitted.encode("utf-8"))):
                            finish_reason = "aborted"
                            raise _AbortStream()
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
        except _AbortStream:
            pass
        except Exception as e:  # noqa: BLE001 — typed below, never a bare crash
            raise self._wrap(e, "gemini stream failed", response_started=response_started) from e

        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()

        if finish_reason != "aborted" and not finished:
            raise ProviderError("gemini stream ended without a finish reason", retryable=True)
        reasoning = {"gemini_parts": native_parts}
        if thought_parts:
            reasoning["reasoning"] = "".join(thought_parts)
        return ChatResponse(
            text="".join(text_parts) or None,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason="tool_calls" if tool_calls and finish_reason != "aborted" else finish_reason,
            latency_ms=int((time.monotonic() - start) * 1000),
            raw={"model": served_model or self.model},
            model=served_model,
            reasoning=reasoning,
        )

    @staticmethod
    def _wrap(e: Exception, prefix: str, *, response_started: bool = False) -> ProviderError:
        from google.genai.errors import APIError

        code = getattr(e, "code", None)
        status = int(code) if isinstance(code, int) and code else 0
        retryable = status == 429 or status >= 500
        # Google documents HTTP 4xx/5xx as unbilled; do not generalize this
        # to transport failures or HTTP-200 streams that fail after yielding chunks.
        unbilled = isinstance(e, APIError) and 400 <= status < 600 and not response_started
        return ProviderError(
            f"{prefix}: {type(e).__name__}: {e}",
            status=status,
            retryable=retryable,
            billable=False if unbilled else None,
        )


class _AbortStream(Exception):
    """Internal: on_token returned False — stop consuming, report finish_reason=aborted."""
