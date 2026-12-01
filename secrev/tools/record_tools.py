"""Record tools: the report is built incrementally (ADR-0012).

Every evidence item is verified against the GroundednessLedger (containment + verbatim
quote) before the record is accepted; rejections are fed back with the fix.
"""

from __future__ import annotations

from pydantic import BaseModel

from ..ledger import Evidence
from ..models import (
    DependencyPostureRecord,
    EntryPointRecord,
    FinishArgs,
    ObservationRecord,
    ProjectProfileRecord,
    SecretsHandlingRecord,
    TrustBoundaryRecord,
)
from ..prompts import MAX_OBSERVATIONS
from .registry import ToolContext, ToolOutput, ToolSpec


def _evidence_list(record) -> list:
    ev = record.evidence
    return ev if isinstance(ev, list) else [ev]


def _verify_all(ctx: ToolContext, record) -> str | None:
    feedbacks = []
    for ev in _evidence_list(record):
        ok, fb = ctx.ledger.verify(Evidence(ev.file_path, ev.line_start, ev.line_end, ev.quote))
        if not ok:
            feedbacks.append(f"{ev.file_path} {ev.line_start}-{ev.line_end}: {fb}")
    return "; ".join(feedbacks) if feedbacks else None


def _accept(ctx: ToolContext, record: BaseModel, accept_fn) -> ToolOutput:
    fb = _verify_all(ctx, record)
    if fb:
        return ToolOutput(
            ok=False,
            error_kind="ungrounded",
            model_text=(
                f"ERROR: citation not grounded — {fb} Copy the exact contiguous text from the cited "
                "lines; do not add or remove quote characters. Tool-call JSON escaping is handled by "
                "the transport, so the decoded quote must contain no backslashes that are absent from "
                "the source. Do not repeat the identical failed call."
            ),
        )
    rid = accept_fn(ctx.records, record, ctx.seq)
    if rid is None:
        return ToolOutput(
            ok=False,
            error_kind="cap_reached",
            model_text=f"ERROR: observation cap of {MAX_OBSERVATIONS} reached — call finish instead of recording more.",
        )
    text = f"OK: recorded {rid}."
    return ToolOutput(ok=True, model_text=text, preview=text, record_id=rid)


def record_profile(args: ProjectProfileRecord, ctx: ToolContext) -> ToolOutput:
    return _accept(ctx, args, lambda recs, r, seq: recs.add_profile(r, seq))


def record_entry_point(args: EntryPointRecord, ctx: ToolContext) -> ToolOutput:
    return _accept(ctx, args, lambda recs, r, seq: recs.add_entry_point(r, seq))


def record_trust_boundary(args: TrustBoundaryRecord, ctx: ToolContext) -> ToolOutput:
    return _accept(ctx, args, lambda recs, r, seq: recs.add_trust_boundary(r, seq))


def record_secrets(args: SecretsHandlingRecord, ctx: ToolContext) -> ToolOutput:
    return _accept(ctx, args, lambda recs, r, seq: recs.add_secrets(r, seq))


def record_dependencies(args: DependencyPostureRecord, ctx: ToolContext) -> ToolOutput:
    unseen = [m for m in args.manifest_files if m not in ctx.ledger.seen_files()]
    if unseen:
        return ToolOutput(
            ok=False,
            error_kind="unseen_manifest",
            model_text=f"ERROR: manifest file(s) not seen yet: {unseen} — list_dir or read them first.",
        )
    return _accept(ctx, args, lambda recs, r, seq: recs.add_dependencies(r, seq))


def record_observation(args: ObservationRecord, ctx: ToolContext) -> ToolOutput:
    return _accept(ctx, args, lambda recs, r, seq: recs.add_observation(r, seq))


def _missing_coverage(args: FinishArgs, ctx: ToolContext) -> list[str]:
    """Each required category needs a grounded record or an explicit limitation."""
    records = ctx.records
    categories = {
        "project_profile": records.profile,
        "entry_points": records.entry_points,
        "trust_boundaries": records.trust_boundaries,
        "secrets_handling": records.secrets,
        "dependency_posture": records.dependencies,
    }
    return [name for name, value in categories.items() if not value and name not in args.coverage_gaps]


def finish(args: FinishArgs, ctx: ToolContext) -> ToolOutput:
    missing = _missing_coverage(args, ctx)
    if not ctx.ledger.files_read() or missing:
        return ToolOutput(
            ok=False,
            error_kind="incomplete_coverage",
            model_text=(
                "ERROR: review cannot complete without reading source files. Record each attack-surface category "
                "or explain it in finish.coverage_gaps as unknown/not applicable with a reason. "
                f"Missing categories: {missing}. Zero observations is acceptable."
            ),
        )
    ctx.records.finish = FinishArgs(**args.model_dump())
    text = "OK: finish accepted. Assembling the report."
    return ToolOutput(ok=True, model_text=text, preview=text, record_id="finish")


def build_record_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="record_project_profile",
            description="Record what the project is: languages, frameworks, how it runs. 1+ evidence items.",
            args_model=ProjectProfileRecord,
            handler=record_profile,
        ),
        ToolSpec(
            name="record_entry_point",
            description=(
                "Record one entry point, with evidence. Kind: network_listener, api_route, "
                "cli_args, file_parser, message_consumer, other."
            ),
            args_model=EntryPointRecord,
            handler=record_entry_point,
        ),
        ToolSpec(
            name="record_trust_boundary",
            description="Record one trust boundary (where untrusted input enters the code) with evidence.",
            args_model=TrustBoundaryRecord,
            handler=record_trust_boundary,
        ),
        ToolSpec(
            name="record_secrets_handling",
            description="Record how secrets/config are handled (env vars, hardcoded, vaults). 1+ evidence items.",
            args_model=SecretsHandlingRecord,
            handler=record_secrets,
        ),
        ToolSpec(
            name="record_dependency_posture",
            description="Record dependency posture: manifest_files seen, summary. 1+ evidence items.",
            args_model=DependencyPostureRecord,
            handler=record_dependencies,
        ),
        ToolSpec(
            name="record_observation",
            description="Record one security-relevant observation (max 5): title, confidence, rationale, evidence.",
            args_model=ObservationRecord,
            handler=record_observation,
        ),
        ToolSpec(
            name="finish",
            description="Finish the review: summary, checked[], not_checked[], statement. Ends the run.",
            args_model=FinishArgs,
            handler=finish,
        ),
    ]
