"""Pydantic models — single source of truth for every LLM boundary (ADR-0006).

Tool args, record payloads, and the final Report are all pydantic v2 models with
extra="forbid". docs/schemas/*.json are generated from these (make schemas).
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

_CONF = ConfigDict(extra="forbid")

Kind = Literal["network_listener", "api_route", "cli_args", "file_parser", "message_consumer", "other"]
Confidence = Literal["low", "medium", "high"]


class EvidenceModel(BaseModel):
    model_config = _CONF

    file_path: str = Field(min_length=1, max_length=512)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    quote: str = Field(min_length=3, max_length=300, description="Verbatim text from the cited lines")

    @model_validator(mode="after")
    def _end_ge_start(self) -> EvidenceModel:
        if self.line_end < self.line_start:
            raise ValueError("line_end must be >= line_start")
        return self


class EvidenceListMixin(BaseModel):
    evidence: list[EvidenceModel] = Field(min_length=1, max_length=10)


class ProjectProfileRecord(EvidenceListMixin):
    model_config = _CONF

    languages: list[str] = Field(min_length=1, max_length=20)
    frameworks: list[str] = Field(max_length=20, default=[])
    how_it_runs: str = Field(min_length=3, max_length=2000)


class EntryPointRecord(BaseModel):
    model_config = _CONF

    kind: Kind
    description: str = Field(min_length=3, max_length=2000)
    evidence: EvidenceModel


class TrustBoundaryRecord(BaseModel):
    model_config = _CONF

    description: str = Field(min_length=3, max_length=2000)
    evidence: EvidenceModel


class SecretsHandlingRecord(EvidenceListMixin):
    model_config = _CONF

    summary: str = Field(min_length=3, max_length=2000)


class DependencyPostureRecord(EvidenceListMixin):
    model_config = _CONF

    manifest_files: list[str] = Field(min_length=1, max_length=20)
    summary: str = Field(min_length=3, max_length=2000)


class ObservationRecord(BaseModel):
    model_config = _CONF

    title: str = Field(min_length=3, max_length=120)
    confidence: Confidence
    rationale: str = Field(min_length=3, max_length=4000)
    evidence: EvidenceModel


class FinishArgs(BaseModel):
    model_config = _CONF

    summary: str = Field(min_length=3, max_length=4000)
    checked: list[str] = Field(min_length=1, max_length=50)
    not_checked: list[str] = Field(max_length=50, default=[])
    statement: str = Field(min_length=3, max_length=4000)
    coverage_gaps: dict[
        Literal["project_profile", "entry_points", "trust_boundaries", "secrets_handling", "dependency_posture"],
        str,
    ] = Field(default_factory=dict, description="For each unrecorded category, explain unknown/not applicable and why")

    @model_validator(mode="after")
    def _meaningful_gaps(self) -> FinishArgs:
        if any(len(reason.strip()) < 3 or len(reason) > 1000 for reason in self.coverage_gaps.values()):
            raise ValueError("each coverage gap needs a reason of 3–1000 nonblank characters")
        return self


class StateSummary(BaseModel):
    """Per-iteration working-memory summary (ADR-0020). Not report evidence."""

    model_config = _CONF

    finished: list[str] = Field(default_factory=list, max_length=20)
    remaining: list[str] = Field(default_factory=list, max_length=20)
    notes: str = Field(default="", max_length=1200)


# --- tool args -----------------------------------------------------------------


class ListDirArgs(BaseModel):
    model_config = _CONF

    path: str = Field(default=".", max_length=512)
    depth: int = Field(default=1, ge=1, le=3)


class ReadFileArgs(BaseModel):
    model_config = _CONF

    path: str = Field(min_length=1, max_length=512)
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1)


class SearchArgs(BaseModel):
    model_config = _CONF

    pattern: str = Field(min_length=1, max_length=200)
    glob: str | None = Field(default=None, max_length=128)
    max_results: int = Field(default=30, ge=1, le=50)


# --- assembled report -------------------------------------------------------------


class WithRefs(BaseModel):
    """Report output variant of a record: carries the trajectory seq refs."""

    trajectory_refs: list[int] = Field(default=[])


class EntryPointOut(EntryPointRecord, WithRefs):
    model_config = _CONF
    id: str


class TrustBoundaryOut(TrustBoundaryRecord, WithRefs):
    model_config = _CONF
    id: str


class ObservationOut(ObservationRecord, WithRefs):
    model_config = _CONF
    id: str


class ProfileOut(ProjectProfileRecord, WithRefs):
    model_config = _CONF


class SecretsOut(SecretsHandlingRecord, WithRefs):
    model_config = _CONF


class DependencyOut(DependencyPostureRecord, WithRefs):
    model_config = _CONF


class AttackSurface(BaseModel):
    model_config = _CONF

    entry_points: list[EntryPointOut] = Field(default=[])
    trust_boundaries: list[TrustBoundaryOut] = Field(default=[])
    secrets_handling: SecretsOut | None = None
    dependency_posture: DependencyOut | None = None


class CoverageNotes(BaseModel):
    model_config = _CONF

    source: Literal["agent_finish", "generated_on_stop"]
    summary: str = ""
    checked: list[str] = Field(default=[])
    not_checked: list[str] = Field(default=[])
    statement: str = ""
    files_read: list[dict] = Field(default=[])
    coverage_gaps: dict[str, str] = Field(default_factory=dict)


class RunMetadata(BaseModel):
    model_config = _CONF

    run_id: str
    provider: str
    model: str
    iterations: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    budget_usd: float
    outcome: str
    stop_detail: str = ""
    # actually-served models in call order (ADR-0021 fallback may reroute); empty
    # when the provider does not report response.model
    served_models: list[str] = Field(default_factory=list)
    # ADR-0026 linked-attempt lineage; absent for a fresh run.
    resumed_from: dict[str, object] | None = None


class Report(BaseModel):
    model_config = _CONF

    schema_version: Literal["2.0"] = "2.0"
    project_profile: ProfileOut | None = None
    attack_surface: AttackSurface
    observations: list[ObservationOut] = Field(max_length=5, default=[])
    coverage_notes: CoverageNotes
    run_metadata: RunMetadata


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


class Records:
    """Accepted record payloads + the tool_call seq that accepted each (RunState)."""

    def __init__(self) -> None:
        self.profile: tuple[ProjectProfileRecord, int] | None = None
        self.entry_points: list[tuple[str, EntryPointRecord, int]] = []
        self.trust_boundaries: list[tuple[str, TrustBoundaryRecord, int]] = []
        self.secrets: tuple[SecretsHandlingRecord, int] | None = None
        self.dependencies: tuple[DependencyPostureRecord, int] | None = None
        self.observations: list[tuple[str, ObservationRecord, int]] = []
        self.finish: FinishArgs | None = None

    def add_profile(self, r: ProjectProfileRecord, seq: int) -> str:
        self.profile = (r, seq)
        return "profile"

    def add_entry_point(self, r: EntryPointRecord, seq: int) -> str:
        rid = f"ep-{len(self.entry_points) + 1}"
        self.entry_points.append((rid, r, seq))
        return rid

    def add_trust_boundary(self, r: TrustBoundaryRecord, seq: int) -> str:
        rid = f"tb-{len(self.trust_boundaries) + 1}"
        self.trust_boundaries.append((rid, r, seq))
        return rid

    def add_secrets(self, r: SecretsHandlingRecord, seq: int) -> str:
        self.secrets = (r, seq)
        return "secrets"

    def add_dependencies(self, r: DependencyPostureRecord, seq: int) -> str:
        self.dependencies = (r, seq)
        return "dependencies"

    def add_observation(self, r: ObservationRecord, seq: int) -> str | None:
        if len(self.observations) >= 5:
            return None
        rid = f"obs-{len(self.observations) + 1}"
        self.observations.append((rid, r, seq))
        return rid
