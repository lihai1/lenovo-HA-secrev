"""TrajectoryRecorder — JSONL append (crash-safe) + finalized JSON document (ADR-0007).

Every event: {seq, parent_seq, ts, iteration, type, payload}. Flushed + fsynced per
event; a crash leaves a valid JSONL prefix. finalize() writes trajectory.json.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EVENT_TYPES = (
    "run_start",
    "llm_request",
    "llm_response",
    "llm_retry",
    "llm_abort",
    "tool_call",
    "tool_result",
    "budget_event",
    "context_compaction",
    "checkpoint",
    "resume",
    "openrouter_quota",
    "stop",
    "run_end",
)

_CONF = ConfigDict(extra="forbid")


class TrajectoryHeader(BaseModel):
    model_config = _CONF

    run_id: str
    started_at: str
    workspace: str
    budget_usd: float
    provider: str
    model: str
    base_url: str
    max_iterations: int
    max_wall_seconds: int
    max_tokens: int
    price_in_per_mtok: float
    price_out_per_mtok: float
    local_mode: bool = False
    local_runtime: dict[str, Any] | None = None
    secrev_version: str = "0.1.0"


class TrajectoryEvent(BaseModel):
    model_config = _CONF

    seq: int = Field(ge=1)
    parent_seq: int | None = None
    ts: str
    iteration: int | None = None
    type: Literal[
        "run_start",
        "llm_request",
        "llm_response",
        "llm_retry",
        "llm_abort",
        "tool_call",
        "tool_result",
        "budget_event",
        "context_compaction",
        "checkpoint",
        "resume",
        "openrouter_quota",
        "stop",
        "run_end",
    ]
    payload: dict[str, Any]


class TrajectorySummary(BaseModel):
    model_config = _CONF

    outcome: str
    iterations: int
    llm_calls: int
    tool_calls: int
    rejected_tool_calls: int
    retries: int
    total_cost_usd: float
    prompt_tokens: int
    completion_tokens: int
    wall_ms: int


class TrajectoryDoc(BaseModel):
    model_config = _CONF

    schema_version: Literal["2.0"] = "2.0"
    header: TrajectoryHeader
    events: list[TrajectoryEvent]
    summary: TrajectorySummary


REDACTED_KEYS = {"api_key", "authorization", "secret", "password", "token"}


def _redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _redact(v) for k, v in obj.items() if k.lower() not in REDACTED_KEYS}
    if isinstance(obj, list):
        return [_redact(v) for v in obj]
    return obj


@dataclass
class TrajectoryRecorder:
    path_jsonl: Path
    header: dict[str, Any]
    initial_events: list[dict[str, Any]] | None = None
    _seq: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.header = _redact(self.header)
        self.path_jsonl.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path_jsonl.open("w", encoding="utf-8")
        if self.initial_events:
            for event in self.initial_events:
                validated = TrajectoryEvent.model_validate(event).model_dump(mode="json")
                self.events.append(validated)
                self._fh.write(json.dumps(validated, ensure_ascii=False) + "\n")
                self._seq = max(self._seq, int(validated["seq"]))
            self._fh.flush()
            os.fsync(self._fh.fileno())

    def emit(
        self,
        type: str,
        payload: dict[str, Any],
        parent_seq: int | None = None,
        iteration: int | None = None,
    ) -> int:
        if type not in EVENT_TYPES:
            raise ValueError(f"unknown event type {type}")
        self._seq += 1
        event = {
            "seq": self._seq,
            "parent_seq": parent_seq,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}Z",
            "iteration": iteration,
            "type": type,
            "payload": _redact(payload),
        }
        self.events.append(event)
        self._fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._fh.flush()
        os.fsync(self._fh.fileno())
        return self._seq

    def finalize(self, summary: dict[str, Any], out_path: Path | None = None) -> Path:
        self._fh.close()
        doc = TrajectoryDoc(header=self.header, events=self.events, summary=summary)  # validates shape
        target = out_path or self.path_jsonl.with_suffix(".json")
        target = target.with_suffix(".json") if target.suffix != ".json" else target
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(doc.model_dump_json(indent=1), encoding="utf-8")
        os.replace(tmp, target)
        return target
