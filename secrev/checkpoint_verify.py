"""Event-sourced verifier for JSONL checkpoint snapshots (ADR-0026).

Production resume loads the exact snapshot. Tests use this module to reconstruct the
core state independently from trajectory events and report mismatches.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from .checkpoint import CheckpointRecord, load_latest_checkpoint, records_snapshot
from .ledger import GroundednessLedger
from .models import Records, StateSummary
from .orchestrator import _history_safe_arguments
from .prompts import MISSING_STATE_NUDGE, NO_TOOL_CALL_NUDGE
from .tools.record_tools import build_record_tools
from .tools.registry import ToolContext, ToolRegistry
from .tools.state_tools import build_state_tools


def load_trajectory_events(path: Path) -> list[dict[str, Any]]:
    events = []
    with path.open(encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            if line.strip():
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError as e:
                    raise ValueError(f"invalid trajectory JSONL at {path}:{line_no}: {e}") from e
    return events


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    for spec in [*build_record_tools(), *build_state_tools()]:
        registry.register(spec)
    return registry


def _apply_ledger_metadata(ledger: GroundednessLedger, payload: dict[str, Any], seq: int) -> None:
    read = payload.get("ledger_read")
    if read:
        ledger.add_read(read["file_path"], int(read["start"]), [(int(n), str(text)) for n, text in read["lines"]], seq)
    for item in payload.get("ledger_reads") or []:
        ledger.add_read(item["file_path"], int(item["start"]), [(int(n), str(text)) for n, text in item["lines"]], seq)
    for path in payload.get("seen_files") or []:
        ledger.add_seen(str(path))


def reconstruct_reference(events: list[dict[str, Any]], target_iteration: int) -> dict[str, Any]:
    """Rebuild messages, incremental records and ledger through a completed iteration."""
    by_seq = {event["seq"]: event for event in events}
    ledger = GroundednessLedger()
    records = Records()
    state_summary: StateSummary | None = None
    registry = _registry()

    for event in events:
        iteration = event.get("iteration")
        if iteration is None or iteration > target_iteration or event["type"] != "tool_result":
            continue
        payload = event["payload"]
        call_seq = event.get("parent_seq")
        _apply_ledger_metadata(ledger, payload, int(call_seq or 0))
        name = payload.get("name")
        if not payload.get("ok") or name not in registry.names():
            continue
        call_event = by_seq.get(call_seq)
        if not call_event:
            raise ValueError(f"tool_result references missing tool_call seq {call_seq}")
        ctx = ToolContext(
            workspace=None,  # record/state tools never touch the filesystem
            ledger=ledger,
            records=records,
            seq=int(call_seq or 0),
            iteration=int(iteration),
            status_line="",
            state_summary=state_summary,
        )
        out = registry.dispatch(name, call_event["payload"]["arguments_raw"], ctx)
        if not out.ok:
            raise ValueError(f"accepted {name} call did not replay at seq {call_seq}: {out.model_text}")
        if name == "update_state":
            state_summary = ctx.state_summary

    responses = [
        event
        for event in events
        if event["type"] == "llm_response"
        and event.get("iteration") == target_iteration
        and event["payload"].get("outcome") != "failed"
    ]
    if not responses:
        raise ValueError(f"no successful llm_response found for checkpoint iteration {target_iteration}")
    response = responses[-1]
    request = by_seq.get(response.get("parent_seq"))
    if not request or request["type"] != "llm_request":
        raise ValueError(f"llm_response references missing llm_request seq {response.get('parent_seq')}")
    messages = copy.deepcopy(request["payload"]["messages"])
    payload = response["payload"]
    tool_calls = payload.get("tool_calls") or []
    if payload.get("text") and not tool_calls:
        messages.append({"role": "assistant", "content": payload["text"]})
        messages.append({"role": "user", "content": NO_TOOL_CALL_NUDGE})
    elif tool_calls:
        assistant: dict[str, Any] = {"role": "assistant", "content": payload.get("text") or None}
        if payload.get("reasoning"):
            assistant.update(payload["reasoning"])
        assistant["tool_calls"] = [
            {
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": _history_safe_arguments(call["arguments_raw"])},
            }
            for call in tool_calls
        ]
        messages.append(assistant)
        results_by_call_id = {
            event["payload"].get("call_id"): event["payload"]
            for event in events
            if event["type"] == "tool_result" and event.get("iteration") == target_iteration
        }
        finish_accepted = False
        for call in tool_calls:
            result = results_by_call_id.get(call["id"])
            if result is None:
                raise ValueError(f"missing tool_result for call {call['id']} at iteration {target_iteration}")
            if result.get("name") == "finish" and result.get("ok"):
                finish_accepted = True
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result["result"]})
        if not finish_accepted and not any(call["name"] == "update_state" for call in tool_calls):
            messages.append({"role": "user", "content": MISSING_STATE_NUDGE})

    scoped = [
        event for event in events if event.get("iteration") is not None and event["iteration"] <= target_iteration
    ]
    return {
        "messages": messages,
        "records": records_snapshot(records),
        "ledger": ledger.snapshot(),
        "state_summary": state_summary.model_dump(mode="json") if state_summary else None,
        "llm_calls": sum(1 for event in scoped if event["type"] == "llm_response"),
        "prompt_tokens_total": sum(
            int(event["payload"].get("usage", {}).get("prompt_tokens") or 0)
            for event in scoped
            if event["type"] == "llm_response" and event["payload"].get("outcome") != "failed"
        ),
        "completion_tokens_total": sum(
            int(event["payload"].get("usage", {}).get("completion_tokens") or 0)
            for event in scoped
            if event["type"] == "llm_response" and event["payload"].get("outcome") != "failed"
        ),
        "tool_calls": sum(1 for event in scoped if event["type"] == "tool_call"),
        "retries": sum(1 for event in scoped if event["type"] == "llm_retry"),
        "compactions": sum(1 for event in scoped if event["type"] == "context_compaction"),
    }


def verify_checkpoint(checkpoint_path: Path, trajectory_path: Path) -> list[str]:
    """Return human-readable mismatches; an empty list means the snapshot verifies."""
    checkpoint: CheckpointRecord = load_latest_checkpoint(checkpoint_path)
    events = load_trajectory_events(trajectory_path)
    reference = reconstruct_reference(events, checkpoint.iteration)
    state = checkpoint.state
    mismatches: list[str] = []
    if reference["messages"] != state.messages:
        mismatches.append("messages differ from event-sourced reconstruction")
    if reference["records"] != state.records:
        mismatches.append("incremental records differ from event-sourced reconstruction")
    if reference["ledger"] != state.ledger:
        mismatches.append("groundedness ledger differs from event-sourced reconstruction")
    if reference["state_summary"] != state.context.state_summary:
        mismatches.append("state summary differs from event-sourced reconstruction")
    for key in (
        "llm_calls",
        "prompt_tokens_total",
        "completion_tokens_total",
        "tool_calls",
        "retries",
        "compactions",
    ):
        if reference[key] != getattr(state.counters, key):
            mismatches.append(f"{key} differs: snapshot={getattr(state.counters, key)} reconstructed={reference[key]}")
    if abs(float(state.budget.get("spent", 0.0)) - state.counters.cost_total) > 1e-6:
        mismatches.append(
            "budget spent differs from cost_total: "
            f"spent={state.budget.get('spent')} cost_total={state.counters.cost_total}"
        )
    return mismatches
