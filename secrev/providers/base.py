"""Provider protocol and shared types (SPEC §3.3, ADR-0004).

Messages use the OpenAI chat format (plain dicts) — it is the interchange format every
OpenAI-compatible endpoint speaks, and the trajectory stores it verbatim.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

Message = dict[str, Any]

# on_token(estimated_new_completion_tokens) -> False means "abort the stream now"
TokenMeter = Callable[[int], bool]


@dataclass(frozen=True)
class ToolSchema:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema for the args object


@dataclass(frozen=True)
class RawToolCall:
    id: str
    name: str
    arguments: str  # raw JSON string, unvalidated — parsed by the orchestrator


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated: bool = False  # True when the provider did not report usage


@dataclass(frozen=True)
class ChatRequest:
    messages: list[Message]
    tools: list[ToolSchema]
    max_tokens: int


@dataclass(frozen=True)
class ChatResponse:
    text: str | None
    tool_calls: list[RawToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    finish_reason: str = "stop"  # stop | tool_calls | length | aborted
    latency_ms: int = 0
    raw: dict[str, Any] = field(default_factory=dict)  # provider payload summary
    # actually-served model from response.model (ADR-0021 fallback may reroute)
    model: str | None = None
    # reasoning fields to echo back in assistant history, e.g.
    # {"reasoning_details": [...]} or {"reasoning": "..."} (OpenRouter, ADR-0018)
    reasoning: dict[str, Any] | None = None


class ProviderError(Exception):
    """Typed provider failure; retry decisions live in RetryPolicy, not the provider."""

    def __init__(
        self,
        message: str,
        status: int = 0,
        retry_after: float | None = None,
        retryable: bool = False,
        billable: bool | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.billable = billable  # False only for a documented, confirmed unbilled rejection.
        self.retry_after = retry_after
        self.retryable = retryable
        # Structured transport context (generation index, OpenRouter rate-limit
        # fields). Never contains credentials.
        self.metadata = metadata or {}


class Provider(Protocol):
    name: str

    def chat(self, req: ChatRequest, on_token: TokenMeter) -> ChatResponse: ...
