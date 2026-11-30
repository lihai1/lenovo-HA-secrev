"""FakeProvider — scripted responses + fault injection + metered usage (ADR-0004, ADR-0010).

Deterministic and network-free; the contract tests rely on it. Tool-call arguments are
raw JSON strings exactly like a real provider emits, so the orchestrator's parsing and
validation path is identical in tests and production.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from .base import ChatRequest, ChatResponse, ProviderError, RawToolCall, TokenMeter, Usage


@dataclass
class Step:
    """One scripted provider step."""

    text: str | None = None
    tool_calls: list[RawToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    finish_reason: str = "stop"
    fault: ProviderError | None = None
    # when set, the response is emitted in `chunks` streaming slices (for abort tests)
    stream_chunks: list[str] | None = None

    def response(self, latency_ms: int = 5) -> ChatResponse:
        return ChatResponse(
            text=self.text,
            tool_calls=list(self.tool_calls),
            usage=self.usage,
            finish_reason=self.finish_reason,
            latency_ms=latency_ms,
            raw={"fake": True},
        )


def tool_call(name: str, args: dict[str, Any], id: str = "call_0") -> RawToolCall:
    return RawToolCall(id=id, name=name, arguments=json.dumps(args))


class FakeProvider:
    name = "fake"

    def __init__(self, steps: list[Step]) -> None:
        self.steps = list(steps)
        self.requests: list[ChatRequest] = []
        self.aborted = False

    def chat(self, req: ChatRequest, on_token: TokenMeter) -> ChatResponse:
        self.requests.append(req)
        if not self.steps:
            raise ProviderError("FakeProvider script exhausted", status=0, retryable=False)
        step = self.steps.pop(0)
        if step.fault is not None:
            raise step.fault
        if step.stream_chunks is not None:
            return self._stream(step, on_token)
        return step.response()

    def _stream(self, step: Step, on_token: TokenMeter) -> ChatResponse:
        start = time.monotonic()
        emitted = 0
        for _ in step.stream_chunks:
            if on_token(1) is False:
                self.aborted = True
                return ChatResponse(
                    text=None,
                    usage=Usage(
                        prompt_tokens=step.usage.prompt_tokens,
                        completion_tokens=emitted,
                        estimated=True,
                    ),
                    finish_reason="aborted",
                    latency_ms=int((time.monotonic() - start) * 1000),
                    raw={"fake": True, "aborted": True},
                )
            emitted += 1
        return ChatResponse(
            text="".join(step.stream_chunks),
            tool_calls=list(step.tool_calls),
            usage=step.usage,
            finish_reason=step.finish_reason,
            latency_ms=int((time.monotonic() - start) * 1000),
            raw={"fake": True},
        )
