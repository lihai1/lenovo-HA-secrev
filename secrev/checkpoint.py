"""JSONL run checkpoints and resume snapshots (ADR-0026).

The checkpoint file is not the audit log — the trajectory is. It stores exact,
validated JSON state at completed iteration boundaries so a fresh process can resume
without Python-object pickling or a database service.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .models import (
    DependencyPostureRecord,
    EntryPointRecord,
    FinishArgs,
    ObservationRecord,
    ProjectProfileRecord,
    Records,
    SecretsHandlingRecord,
    TrustBoundaryRecord,
)
from .prompts import SYSTEM_PROMPT

CHECKPOINT_SCHEMA_VERSION = "1.0"
_CONF = ConfigDict(extra="forbid")


class CheckpointCounters(BaseModel):
    model_config = _CONF

    iteration: int = Field(ge=0)
    malformed_streak: int = Field(ge=0)
    prompt_tokens_total: int = Field(ge=0)
    completion_tokens_total: int = Field(ge=0)
    cost_total: float = Field(ge=0)
    llm_calls: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    rejected_tool_calls: int = Field(ge=0)
    retries: int = Field(ge=0)
    compactions: int = Field(ge=0)


class CheckpointContext(BaseModel):
    model_config = _CONF

    state_summary: dict[str, Any] | None = None
    last_prompt_tokens: int | None = None
    last_prompt_chars: int | None = None
    last_failed_call: list[str] | None = None


class CheckpointState(BaseModel):
    model_config = _CONF

    messages: list[dict[str, Any]]
    records: dict[str, Any]
    ledger: dict[str, Any]
    budget: dict[str, Any]
    counters: CheckpointCounters
    context: CheckpointContext
    provider: dict[str, Any]
    config: dict[str, Any]


class CheckpointRecord(BaseModel):
    model_config = _CONF

    schema_version: str
    type: str
    run_id: str
    checkpoint_seq: int = Field(ge=1)
    iteration: int = Field(ge=0)
    ts: str
    state_sha256: str
    state: CheckpointState


def records_snapshot(records: Records) -> dict[str, Any]:
    """Serialize incremental report state using the existing pydantic record models."""
    return {
        "profile": {"record": records.profile[0].model_dump(mode="json"), "seq": records.profile[1]}
        if records.profile
        else None,
        "entry_points": [
            {"rid": rid, "record": record.model_dump(mode="json"), "seq": seq}
            for rid, record, seq in records.entry_points
        ],
        "trust_boundaries": [
            {"rid": rid, "record": record.model_dump(mode="json"), "seq": seq}
            for rid, record, seq in records.trust_boundaries
        ],
        "secrets": {"record": records.secrets[0].model_dump(mode="json"), "seq": records.secrets[1]}
        if records.secrets
        else None,
        "dependencies": {"record": records.dependencies[0].model_dump(mode="json"), "seq": records.dependencies[1]}
        if records.dependencies
        else None,
        "observations": [
            {"rid": rid, "record": record.model_dump(mode="json"), "seq": seq}
            for rid, record, seq in records.observations
        ],
        "finish": records.finish.model_dump(mode="json") if records.finish else None,
    }


def restore_records(data: dict[str, Any]) -> Records:
    """Restore `records_snapshot()` and preserve deterministic record ids."""
    records = Records()
    if data.get("profile"):
        records.profile = (ProjectProfileRecord.model_validate(data["profile"]["record"]), int(data["profile"]["seq"]))
    for item in data.get("entry_points") or []:
        rid = records.add_entry_point(EntryPointRecord.model_validate(item["record"]), int(item["seq"]))
        if rid != item.get("rid"):
            raise ValueError(f"entry point id mismatch in checkpoint: {rid} != {item.get('rid')}")
    for item in data.get("trust_boundaries") or []:
        rid = records.add_trust_boundary(TrustBoundaryRecord.model_validate(item["record"]), int(item["seq"]))
        if rid != item.get("rid"):
            raise ValueError(f"trust boundary id mismatch in checkpoint: {rid} != {item.get('rid')}")
    if data.get("secrets"):
        records.secrets = (SecretsHandlingRecord.model_validate(data["secrets"]["record"]), int(data["secrets"]["seq"]))
    if data.get("dependencies"):
        records.dependencies = (
            DependencyPostureRecord.model_validate(data["dependencies"]["record"]),
            int(data["dependencies"]["seq"]),
        )
    for item in data.get("observations") or []:
        rid = records.add_observation(ObservationRecord.model_validate(item["record"]), int(item["seq"]))
        if rid != item.get("rid"):
            raise ValueError(f"observation id mismatch in checkpoint: {rid} != {item.get('rid')}")
    if data.get("finish"):
        records.finish = FinishArgs.model_validate(data["finish"])
    return records


def config_fingerprint(cfg: Any) -> dict[str, Any]:
    """Compatibility-critical run configuration persisted in every checkpoint."""
    return {
        "workspace": str(cfg.workspace),
        "provider": cfg.provider,
        "model": cfg.model,
        "base_url": cfg.base_url,
        "extra_body": cfg.extra_body,
        "budget": cfg.budget,
        "max_iterations": cfg.max_iterations,
        "max_wall_seconds": cfg.max_wall_seconds,
        "max_tokens": cfg.max_tokens,
        "price_in_per_mtok": cfg.price_in_per_mtok,
        "price_out_per_mtok": cfg.price_out_per_mtok,
        "context_tokens": cfg.context_tokens,
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
    }


def companion_trajectory_path(checkpoint_path: Path) -> Path:
    """Return the conventional trajectory JSONL beside a checkpoint artifact."""
    name = checkpoint_path.name
    if not name.endswith(".checkpoint.jsonl"):
        raise ValueError(f"checkpoint path must end in .checkpoint.jsonl: {checkpoint_path}")
    return checkpoint_path.with_name(name[: -len(".checkpoint.jsonl")] + ".trajectory.jsonl")


def read_jsonl_objects(path: Path) -> list[dict[str, Any]]:
    objects = []
    with path.open(encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            if line.strip():
                try:
                    objects.append(json.loads(line))
                except json.JSONDecodeError as e:
                    raise ValueError(f"invalid JSONL at {path}:{line_no}: {e}") from e
    return objects


def lineage_events_for_checkpoint(checkpoint_path: Path, checkpoint: CheckpointRecord) -> list[dict[str, Any]]:
    """Copy the state-relevant trajectory prefix through the selected checkpoint.

    Failed post-checkpoint attempts are deliberately not copied into the linked attempt;
    they remain immutable evidence in the original artifact set.
    """
    trajectory_path = companion_trajectory_path(checkpoint_path)
    if not trajectory_path.exists():
        raise ValueError(f"cannot resume without companion trajectory: {trajectory_path}")
    events = read_jsonl_objects(trajectory_path)
    checkpoints = [
        event
        for event in events
        if event.get("type") == "checkpoint"
        and event.get("payload", {}).get("checkpoint_seq") == checkpoint.checkpoint_seq
    ]
    if not checkpoints:
        raise ValueError(
            f"trajectory {trajectory_path} does not contain checkpoint seq {checkpoint.checkpoint_seq}; "
            "the checkpoint and trajectory artifacts do not belong together"
        )
    cutoff = int(checkpoints[-1]["seq"])
    return [event for event in events if int(event.get("seq", 0)) <= cutoff]


def post_checkpoint_generation_posts(checkpoint_path: Path, checkpoint: CheckpointRecord) -> int:
    """Count provider response events after the selected checkpoint in the source run.

    Those attempts are not part of the resumable state, but they were real generation
    POSTs and may have consumed remote quota. A crash after dispatch but before the
    response event is inherently unknowable and cannot be counted.
    """
    trajectory_path = companion_trajectory_path(checkpoint_path)
    events = read_jsonl_objects(trajectory_path)
    checkpoints = [
        event
        for event in events
        if event.get("type") == "checkpoint"
        and event.get("payload", {}).get("checkpoint_seq") == checkpoint.checkpoint_seq
    ]
    if not checkpoints:
        return 0
    cutoff = int(checkpoints[-1]["seq"])
    return sum(1 for event in events if int(event.get("seq", 0)) > cutoff and event.get("type") == "llm_response")


def validate_compatibility(state: CheckpointState, cfg: Any) -> None:
    """Fail before inference when a checkpoint does not describe this exact run shape."""
    expected = config_fingerprint(cfg)
    mismatched = {
        key: {"checkpoint": state.config.get(key), "current": value}
        for key, value in expected.items()
        if state.config.get(key) != value
    }
    if mismatched:
        raise ValueError(f"checkpoint is incompatible with this run: {sorted(mismatched)}")
    if state.records.get("finish"):
        raise ValueError("checkpoint already contains an accepted finish; nothing to resume")


def _canonical_state(state: CheckpointState) -> str:
    return json.dumps(state.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class CheckpointWriter:
    """Append-only JSONL checkpoint writer with flush+fsync per snapshot."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("w", encoding="utf-8")
        self._seq = 0

    def build(self, run_id: str, state: CheckpointState) -> CheckpointRecord:
        """Construct the next record without mutating the durable checkpoint file."""
        canonical = _canonical_state(state)
        return CheckpointRecord(
            schema_version=CHECKPOINT_SCHEMA_VERSION,
            type="checkpoint",
            run_id=run_id,
            checkpoint_seq=self._seq + 1,
            iteration=state.counters.iteration,
            ts=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}Z",
            state_sha256=hashlib.sha256(canonical.encode()).hexdigest(),
            state=state,
        )

    def write(self, record: CheckpointRecord) -> CheckpointRecord:
        """Append a prepared record; callers emit the trajectory event before this.

        That ordering keeps a crash window safe: every durable checkpoint line has its
        matching trajectory checkpoint event already fsynced in the trajectory prefix.
        """
        if record.checkpoint_seq != self._seq + 1:
            raise ValueError(f"checkpoint sequence mismatch: expected {self._seq + 1}, got {record.checkpoint_seq}")
        self._fh.write(json.dumps(record.model_dump(mode="json"), ensure_ascii=False, sort_keys=True) + "\n")
        self._fh.flush()
        os.fsync(self._fh.fileno())
        self._seq += 1
        return record

    def append(self, run_id: str, state: CheckpointState) -> CheckpointRecord:
        return self.write(self.build(run_id, state))

    def close(self) -> None:
        self._fh.close()


def load_latest_checkpoint(path: Path) -> CheckpointRecord:
    """Load the last complete checkpoint line; an incomplete final line fails loudly."""
    if not path.is_file():
        raise ValueError(f"checkpoint file does not exist: {path}")
    records: list[CheckpointRecord] = []
    with path.open(encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
                record = CheckpointRecord.model_validate(raw)
            except Exception as e:
                raise ValueError(f"invalid checkpoint JSONL at {path}:{line_no}: {e}") from e
            canonical = _canonical_state(record.state)
            if hashlib.sha256(canonical.encode()).hexdigest() != record.state_sha256:
                raise ValueError(f"checkpoint state hash mismatch at {path}:{line_no}")
            records.append(record)
    if not records:
        raise ValueError(f"checkpoint file has no checkpoints: {path}")
    latest = records[-1]
    if latest.schema_version != CHECKPOINT_SCHEMA_VERSION or latest.type != "checkpoint":
        raise ValueError(f"unsupported checkpoint schema/type: {latest.schema_version}/{latest.type}")
    return latest
