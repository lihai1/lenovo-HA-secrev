"""Orchestrator — THE loop (Req. 2, 3; SPEC §3.2).

Single owner of: iteration, tool dispatch, validation of every LLM output, budget
enforcement, iteration/wall-clock/malformed caps, trajectory persistence, and the
finalize pipeline every stop reason converges on.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

from .budget import BudgetTracker
from .config import RunConfig
from .ledger import GroundednessLedger
from .models import (
    AttackSurface,
    CoverageNotes,
    Records,
    Report,
    RunMetadata,
    new_run_id,
)
from .prompts import NO_TOOL_CALL_NUDGE, SYSTEM_PROMPT
from .providers.base import ChatRequest, ChatResponse, Provider, ProviderError, RawToolCall
from .providers.openai_compat import OpenAICompatProvider
from .retry import RetryPolicy
from .tools.fs_tools import build_fs_tools
from .tools.record_tools import build_record_tools
from .tools.registry import ToolContext, ToolRegistry
from .trajectory import TrajectoryRecorder
from .workspace import Workspace

_CHARS_PER_TOKEN = 3
_MAX_MALFORMED_STREAK = 3
CONTEXT_GUARD = 0.9
PREVIEW_CAP = 4000


@dataclass
class RunResult:
    outcome: str
    report: Report | None
    report_md: Path | None
    report_json: Path | None
    trajectory_json: Path | None


class Orchestrator:
    def __init__(self, cfg: RunConfig, provider: Provider | None = None) -> None:
        self.cfg = cfg
        self.workspace = Workspace(cfg.workspace)
        self.provider: Provider = provider or OpenAICompatProvider(cfg.base_url, cfg.model, cfg.api_key)
        self.budget = BudgetTracker(
            budget=cfg.budget,
            price_in_per_mtok=cfg.price_in_per_mtok,
            price_out_per_mtok=cfg.price_out_per_mtok,
            configured_max_tokens=cfg.max_tokens,
        )
        self.retry = RetryPolicy()
        self.ledger = GroundednessLedger()
        self.registry = ToolRegistry()
        for spec in [*build_fs_tools(), *build_record_tools()]:
            self.registry.register(spec)
        self.records = Records()
        self.run_id = new_run_id()
        self.messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
        self.iteration = 0
        self.malformed_streak = 0
        self.prompt_tokens_total = 0
        self.completion_tokens_total = 0
        self.cost_total = 0.0
        self.llm_calls = 0
        self.tool_calls = 0
        self.rejected_tool_calls = 0
        self.retries = 0
        self._last_request_seq: int | None = None
        self._new_since_last: list[dict] = []

    # -- main loop -----------------------------------------------------------

    def run(self) -> RunResult:
        started = time.monotonic()
        out_paths = _out_paths(self.cfg.out)
        rec = TrajectoryRecorder(
            out_paths["trajectory_jsonl"],
            header={
                "run_id": self.run_id,
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "workspace": str(self.cfg.workspace),
                "budget_usd": self.cfg.budget,
                "provider": self.provider.name,
                "model": self.cfg.model,
                "base_url": self.cfg.base_url,
                "max_iterations": self.cfg.max_iterations,
                "max_wall_seconds": self.cfg.max_wall_seconds,
                "max_tokens": self.cfg.max_tokens,
                "price_in_per_mtok": self.cfg.price_in_per_mtok,
                "price_out_per_mtok": self.cfg.price_out_per_mtok,
            },
        )
        self.rec = rec
        stop_reason, stop_detail = "internal_error", "loop exited unexpectedly"
        rec.emit("run_start", {"workspace": str(self.cfg.workspace), "budget_usd": self.cfg.budget})
        try:
            stop_reason, stop_detail = self._loop(rec, started)
        except Exception as e:  # noqa: BLE001 — degrade, never crash without outputs
            stop_reason, stop_detail = "internal_error", f"{type(e).__name__}: {e}"
        report = self._finalize(rec, stop_reason, stop_detail)
        summary = {
            "outcome": stop_reason,
            "iterations": self.iteration,
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "rejected_tool_calls": self.rejected_tool_calls,
            "retries": self.retries,
            "total_cost_usd": round(self.cost_total, 6),
            "prompt_tokens": self.prompt_tokens_total,
            "completion_tokens": self.completion_tokens_total,
            "wall_ms": int((time.monotonic() - started) * 1000),
        }
        traj_path = rec.finalize(summary, out_path=out_paths["trajectory_json"])
        return RunResult(stop_reason, report, out_paths["report_md"], out_paths["report_json"], traj_path)

    def _chat(self, req: ChatRequest, prompt_chars: int) -> ChatResponse:
        return self.provider.chat(req, self.budget.meter)

    def _loop(self, rec: TrajectoryRecorder, started: float) -> tuple[str, str]:
        while True:
            if self.iteration >= self.cfg.max_iterations:
                return "iteration_cap", f"hit --max-iterations {self.cfg.max_iterations}"
            self.iteration += 1
            if time.monotonic() - started > self.cfg.max_wall_seconds:
                return "timeout", f"exceeded --max-wall-seconds {self.cfg.max_wall_seconds}"
            prompt_chars = sum(len(str(m.get("content") or "")) for m in self.messages)
            est_prompt = math.ceil(prompt_chars / _CHARS_PER_TOKEN)
            if est_prompt > CONTEXT_GUARD * self.cfg.context_tokens:
                return (
                    "context_overflow",
                    f"prompt ~{est_prompt} tokens exceeds guard {int(CONTEXT_GUARD * self.cfg.context_tokens)}",
                )

            reservation = self.budget.reserve(prompt_chars)
            if reservation is None:
                rec.emit(
                    "budget_event",
                    {
                        "action": "refuse",
                        "spent_usd": round(self.budget.spent, 6),
                        "remaining_usd": round(self.budget.remaining, 6),
                    },
                    iteration=self.iteration,
                )
                return (
                    "budget_exhausted",
                    f"next call (worst case) would exceed budget ${self.cfg.budget}",
                )

            req = ChatRequest(
                messages=self.messages,
                tools=self.registry.schemas(),
                max_tokens=reservation.max_tokens,
            )
            self._last_request_seq = rec.emit(
                "llm_request",
                {
                    "new_messages": self._new_since_last,
                    "message_count": len(self.messages),
                    "prompt_sha256": hashlib.sha256(
                        json.dumps(self.messages, ensure_ascii=False, default=str).encode()
                    ).hexdigest()[:16],
                    "est_prompt_tokens": reservation.est_prompt_tokens,
                    "max_tokens": reservation.max_tokens,
                    "reserved_usd": round(reservation.worst_case_cost, 6),
                },
                iteration=self.iteration,
            )
            self._new_since_last = []

            def _on_retry(attempt: int, err: ProviderError, wait: float) -> None:
                self.retries += 1
                rec.emit(
                    "llm_retry",
                    {
                        "attempt": attempt,
                        "status": err.status,
                        "error": str(err)[:300],
                        "wait_s": round(wait, 2),
                    },
                    parent_seq=self._last_request_seq,
                    iteration=self.iteration,
                )

            try:
                resp = self.retry.call(
                    lambda req=req, pc=prompt_chars: self._chat(req, pc),
                    on_retry=_on_retry,
                    can_afford=lambda pc=prompt_chars: self.budget.reserve(pc) is not None,
                )
            except ProviderError as e:
                return "provider_failure", f"{e.status or 'network'}: {e}"

            charge = self.budget.charge(resp.usage, prompt_chars)
            self.cost_total += charge
            self.llm_calls += 1
            self.prompt_tokens_total += resp.usage.prompt_tokens
            self.completion_tokens_total += resp.usage.completion_tokens
            rec.emit(
                "llm_response",
                {
                    "text": resp.text,
                    "tool_calls": [{"id": c.id, "name": c.name, "arguments_raw": c.arguments} for c in resp.tool_calls],
                    "finish_reason": resp.finish_reason,
                    "usage": {
                        "prompt_tokens": resp.usage.prompt_tokens,
                        "completion_tokens": resp.usage.completion_tokens,
                        "estimated": resp.usage.estimated,
                    },
                    "latency_ms": resp.latency_ms,
                    "cost_usd": round(charge, 6),
                },
                parent_seq=self._last_request_seq,
                iteration=self.iteration,
            )
            if resp.finish_reason == "aborted":
                rec.emit(
                    "llm_abort",
                    {"reason": "budget threshold reached mid-stream"},
                    parent_seq=self._last_request_seq,
                )
                return "budget_exhausted", "stream aborted at budget threshold"

            self._new_since_last = self._append_response_and_collect(resp, rec)
            if self.records.finish is not None:
                return "completed", "finish tool accepted"
            if self.malformed_streak >= _MAX_MALFORMED_STREAK:
                return (
                    "malformed_output",
                    f"{self.malformed_streak} consecutive malformed responses",
                )

    def _append_response_and_collect(self, resp: ChatResponse, rec: TrajectoryRecorder) -> list[dict]:
        """Append assistant message + tool results to history; returns new messages for trajectory."""
        new: list[dict] = []
        if resp.text and not resp.tool_calls:
            self.messages.append({"role": "assistant", "content": resp.text})
            self.messages.append({"role": "user", "content": NO_TOOL_CALL_NUDGE})
            self.malformed_streak += 1
            self.rejected_tool_calls += 1
            new.extend(self.messages[-2:])
            return new
        if resp.tool_calls:
            assistant_msg: dict = {"role": "assistant", "content": resp.text or None}
            assistant_msg["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": c.arguments},
                }
                for c in resp.tool_calls
            ]
            self.messages.append(assistant_msg)
            new.append(assistant_msg)
            for call in resp.tool_calls:
                msg = self._dispatch_one(call, rec)
                self.messages.append(msg)
                new.append(msg)
        return new

    def _dispatch_one(self, call: RawToolCall, rec: TrajectoryRecorder) -> dict:
        self.tool_calls += 1
        call_seq = rec.emit(
            "tool_call",
            {"call_id": call.id, "name": call.name, "arguments_raw": call.arguments},
            parent_seq=self._last_request_seq,
            iteration=self.iteration,
        )
        ctx = ToolContext(
            workspace=self.workspace,
            ledger=self.ledger,
            records=self.records,
            seq=call_seq,
            iteration=self.iteration,
            status_line=self._status_line(),
        )
        out = self.registry.dispatch(call.name, call.arguments, ctx)
        if not out.ok:
            self.rejected_tool_calls += 1
            if call.name != "finish":
                self.malformed_streak += 1
        else:
            self.malformed_streak = 0
        content = out.model_text
        if out.ok and ctx.status_line:
            content += f"\n\n{ctx.status_line}"
        if len(content) > 8000:
            content = content[:8000] + "\n…[truncated]"
        rec.emit(
            "tool_result",
            {
                "call_id": call.id,
                "name": call.name,
                "ok": out.ok,
                "error_kind": out.error_kind,
                "record_id": out.record_id,
                "result_preview": content[:PREVIEW_CAP],
            },
            parent_seq=call_seq,
            iteration=self.iteration,
        )
        return {"role": "tool", "tool_call_id": call.id, "content": content}

    def _status_line(self) -> str:
        files, lines = self.ledger.stats()
        return (
            f"[status] iteration {self.iteration}/{self.cfg.max_iterations} | "
            f"budget ${self.budget.spent:.4f}/${self.cfg.budget:.2f} | "
            f"files read: {files} ({lines} lines) | observations: {len(self.records.observations)}/5"
        )

    # -- finalize: one pipeline for every stop reason -------------------------

    def _finalize(self, rec: TrajectoryRecorder, outcome: str, stop_detail: str) -> Report | None:
        rec.emit("stop", {"reason": outcome, "detail": stop_detail}, iteration=self.iteration)
        report = self._build_report(outcome, stop_detail)
        out_paths = _out_paths(self.cfg.out)
        try:
            out_paths["report_json"].write_text(report.model_dump_json(indent=1), encoding="utf-8")
            from .render import render_markdown

            out_paths["report_md"].write_text(render_markdown(report), encoding="utf-8")
        except Exception as e:  # noqa: BLE001 — even report writing must not lose the trajectory
            rec.emit("run_end", {"outcome": "internal_error", "error": f"report write failed: {e}"})
            return None
        rec.emit(
            "run_end",
            {
                "outcome": outcome,
                "iterations": self.iteration,
                "total_cost_usd": round(self.cost_total, 6),
                "prompt_tokens": self.prompt_tokens_total,
                "completion_tokens": self.completion_tokens_total,
                "outputs": {k: str(v) for k, v in out_paths.items()},
            },
        )
        return report

    def _build_report(self, outcome: str, stop_detail: str) -> Report:
        r = self.records
        profile_out = None
        if r.profile:
            rec_, seq = r.profile
            profile_out = _with_refs("ProfileOut", rec_, [seq], self.ledger)
        eps = [
            _with_refs("EntryPointOut", rec_, [seq], self.ledger, extra={"id": rid})
            for rid, rec_, seq in r.entry_points
        ]
        tbs = [
            _with_refs("TrustBoundaryOut", rec_, [seq], self.ledger, extra={"id": rid})
            for rid, rec_, seq in r.trust_boundaries
        ]
        secrets_out = _with_refs("SecretsOut", r.secrets[0], [r.secrets[1]], self.ledger) if r.secrets else None
        deps_out = (
            _with_refs("DependencyOut", r.dependencies[0], [r.dependencies[1]], self.ledger) if r.dependencies else None
        )
        obs = [
            _with_refs("ObservationOut", rec_, [seq], self.ledger, extra={"id": rid})
            for rid, rec_, seq in r.observations
        ]
        if r.finish:
            coverage = CoverageNotes(
                source="agent_finish",
                summary=r.finish.summary,
                checked=r.finish.checked,
                not_checked=r.finish.not_checked,
                statement=r.finish.statement,
                files_read=self._files_read_list(),
            )
        else:
            coverage = self._generated_coverage(outcome, stop_detail)
        return Report(
            project_profile=profile_out,
            attack_surface=AttackSurface(
                entry_points=eps,
                trust_boundaries=tbs,
                secrets_handling=secrets_out,
                dependency_posture=deps_out,
            ),
            observations=obs,
            coverage_notes=coverage,
            run_metadata=RunMetadata(
                run_id=self.run_id,
                provider=self.provider.name,
                model=self.cfg.model,
                iterations=self.iteration,
                prompt_tokens=self.prompt_tokens_total,
                completion_tokens=self.completion_tokens_total,
                cost_usd=round(self.cost_total, 6),
                budget_usd=self.cfg.budget,
                outcome=outcome,
                stop_detail=stop_detail,
            ),
        )

    def _files_read_list(self) -> list[dict]:
        return [{"file_path": p, "ranges": ranges} for p, ranges in self.ledger.files_read().items()]

    def _generated_coverage(self, outcome: str, stop_detail: str) -> CoverageNotes:
        files, lines = self.ledger.stats()
        checked = [f"listed workspace root and read {files} file(s) ({lines} lines total)"]
        return CoverageNotes(
            source="generated_on_stop",
            checked=checked,
            not_checked=["everything not listed in files_read"],
            statement=(
                f"The run stopped before finish ({outcome}: {stop_detail}). Coverage below reflects "
                f"what was actually read; findings recorded before the stop are included."
            ),
            files_read=self._files_read_list(),
        )


def _with_refs(cls_name: str, record, seqs: list[int], ledger: GroundednessLedger, extra: dict | None = None):
    import secrev.models as m

    from .ledger import Evidence

    cls = getattr(m, cls_name)
    data = record.model_dump()
    refs = list(seqs)
    evs = record.evidence if isinstance(record.evidence, list) else [record.evidence]
    for ev in evs:
        refs.extend(ledger.refs_for(Evidence(ev.file_path, ev.line_start, ev.line_end, ev.quote)))
    data["trajectory_refs"] = sorted(set(refs))
    if extra:
        data.update(extra)
    return cls(**data)


def _out_paths(out: Path) -> dict[str, Path]:
    stem = out.with_suffix("") if out.suffix else out
    return {
        "report_md": out if out.suffix == ".md" else stem.with_suffix(".md"),
        "report_json": stem.with_suffix(".json"),
        "trajectory_jsonl": stem.with_suffix(".trajectory.jsonl"),
        "trajectory_json": stem.with_suffix(".trajectory.json"),
    }
