"""Orchestrator — THE loop (Req. 2, 3; SPEC §3.2).

Single owner of: iteration, tool dispatch, validation of every LLM output, budget
enforcement, iteration/wall-clock/malformed caps, trajectory persistence, and the
finalize pipeline every stop reason converges on.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

from .budget import BudgetTracker
from .config import RunConfig, build_fallback_chain, parse_preferred_free_models
from .context_state import build_state_checkpoint
from .ledger import GroundednessLedger
from .local_runtime import plan_local_runtime
from .models import (
    AttackSurface,
    CoverageNotes,
    Records,
    Report,
    RunMetadata,
    StateSummary,
    new_run_id,
)
from .prompts import MISSING_STATE_NUDGE, NO_TOOL_CALL_NUDGE, SYSTEM_PROMPT
from .providers.base import ChatRequest, ChatResponse, Provider, ProviderError, RawToolCall
from .providers.ollama_native import OllamaNativeProvider
from .providers.openai_compat import OpenAICompatProvider
from .retry import RetryPolicy
from .tools.fs_tools import build_fs_tools
from .tools.record_tools import build_record_tools
from .tools.registry import ToolContext, ToolRegistry
from .tools.state_tools import build_state_tools
from .trajectory import TrajectoryRecorder
from .workspace import Workspace

_INITIAL_CHARS_PER_TOKEN = 3
_DELTA_CHARS_PER_TOKEN = 2  # measured qwen3 growth is about twice the old chars/3 rate
_MAX_MALFORMED_STREAK = 3
_MALFORMED_TOOL_ERROR_KINDS = {
    "unknown_tool",
    "bad_json",
    "schema_violation",
    "ungrounded",
    "unseen_manifest",
    "bad_pattern",
    "empty_range",
}
CONTEXT_COMPACTION_TRIGGER = 0.7
CONTEXT_COMPACTION_KEEP_RECENT = 6
_MAX_COMPACTIONS = 1
CONTEXT_GUARD = 0.9
PREVIEW_CAP = 4000


@dataclass
class RunResult:
    outcome: str
    report: Report | None
    report_md: Path | None
    report_json: Path | None
    trajectory_json: Path | None


def _recover_tool_call_from_text(text: str) -> RawToolCall | None:
    """Recover one finish tool call that qwen3-instruct sometimes emits as plain text.

    Only the terminal `finish` action is recovered. Exploration/record actions stay
    malformed so the model keeps using the real structured tool-calling channel.
    """
    marker = '{"name": "finish"'
    start = text.find(marker)
    if start < 0:
        return None
    decoder = json.JSONDecoder()
    try:
        obj, _end = decoder.raw_decode(text[start:])
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict) or obj.get("name") != "finish" or not isinstance(obj.get("arguments"), dict):
        return None
    try:
        args = json.dumps(obj["arguments"], ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    return RawToolCall(id=f"recovered-finish-{int(time.time() * 1000)}", name="finish", arguments=args)


class Orchestrator:
    def __init__(self, cfg: RunConfig, provider: Provider | None = None) -> None:
        self.local_plan = None
        if cfg.local_mode and provider is None:
            self.local_plan = plan_local_runtime(
                cfg.base_url,
                cfg.context_tokens,
                requested_model=cfg.model if cfg.model_explicit else None,
            )
            if not cfg.model_explicit:
                cfg.model = self.local_plan.model
        self.cfg = cfg
        self.workspace = Workspace(cfg.workspace)
        if provider is not None:
            self.provider = provider
        elif cfg.provider == "local":
            self.provider = OllamaNativeProvider(cfg.base_url, cfg.model, cfg.api_key)
        else:
            self.provider = OpenAICompatProvider(
                cfg.base_url,
                cfg.model,
                cfg.api_key,
                extra_headers=cfg.extra_headers,
                extra_body=cfg.extra_body,
            )
        self.served_models: list[str] = []
        if cfg.provider == "openrouter" and provider is None:
            self._setup_openrouter(cfg)
        self.budget = BudgetTracker(
            budget=cfg.budget,
            price_in_per_mtok=cfg.price_in_per_mtok,
            price_out_per_mtok=cfg.price_out_per_mtok,
            configured_max_tokens=cfg.max_tokens,
        )
        self.retry = RetryPolicy()
        self.ledger = GroundednessLedger()
        self.registry = ToolRegistry()
        for spec in [*build_fs_tools(), *build_record_tools(), *build_state_tools()]:
            self.registry.register(spec)
        self.records = Records()
        self.state_summary: StateSummary | None = None
        self.compactions = 0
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
        self._last_prompt_tokens: int | None = None
        self._last_prompt_chars: int | None = None
        self._last_failed_call: tuple[str, str] | None = None

    # -- main loop -----------------------------------------------------------

    def _setup_openrouter(self, cfg: RunConfig) -> None:
        """ADR-0018 free-only guard + ADR-0021 fallback chain + startup pricing.

        Explicit model (SECREV_MODEL/--model) runs alone — the user's deliberate
        choice gets no silent rerouting. The default path gets the free fallback
        chain: preferred list + discovered free models + the openrouter/free router.
        Real pricing is fetched once and wired into budget accounting."""
        assert isinstance(self.provider, OpenAICompatProvider)
        try:
            catalog = self.provider.fetch_models_catalog()
        except ProviderError as e:
            print(
                f"warning: OpenRouter /models fetch failed ({e}); continuing "
                "without fallback chain and with env pricing",
                file=sys.stderr,
            )
            self._verify_free_model()
            return
        pricing = self.provider.model_pricing(cfg.model, catalog)
        if pricing is not None:
            cfg.price_in_per_mtok = pricing[0] * 1_000_000
            cfg.price_out_per_mtok = pricing[1] * 1_000_000
            self.budget = BudgetTracker(
                budget=cfg.budget,
                price_in_per_mtok=cfg.price_in_per_mtok,
                price_out_per_mtok=cfg.price_out_per_mtok,
                configured_max_tokens=cfg.max_tokens,
            )
        if cfg.model_explicit:
            # ADR-0022: explicit model heads the chain — it is the user's consented
            # choice (exempt from the free-only guard); the fallback behind it stays
            # free-only. Chain build continues below.
            pass
        if os.environ.get("SECREV_FREE_FALLBACK", "1").strip().lower() in {"0", "false", "no", "off"}:
            return
        discovered = self.provider.discover_free_models()
        if discovered is None:
            print("warning: free-model discovery failed; chain is preferred list + catch-all", file=sys.stderr)
            discovered = []
        chain = build_fallback_chain(parse_preferred_free_models(), discovered)
        kept: list[str] = []
        dropped_unknown: list[str] = []
        dropped_paid: list[str] = []
        for model_id in chain:
            entry_pricing = self.provider.model_pricing(model_id, catalog)
            if entry_pricing is None:
                dropped_unknown.append(model_id)
            elif entry_pricing != (0.0, 0.0):
                dropped_paid.append(model_id)
            else:
                kept.append(model_id)
        if dropped_paid:
            raise SystemExit(
                f"config error: fallback chain contains a paid model ({', '.join(dropped_paid)}); "
                "fix OPENROUTER_PREFERRED_FREE_MODELS or set SECREV_ALLOW_PAID=1 to override"
            )
        if dropped_unknown:
            print(
                f"warning: dropping fallback entries missing from /models: {', '.join(dropped_unknown)}",
                file=sys.stderr,
            )
        if not kept:
            print(
                "warning: no free fallback models survived the pricing filter; running without fallback",
                file=sys.stderr,
            )
            return
        self.provider.fallback_models = [m for m in kept if m != cfg.model]
        print(f"info: free fallback chain ({len(kept)}): {', '.join(kept)}", file=sys.stderr)

    def _verify_free_model(self) -> None:
        """ADR-0018: OpenRouter free-tier models only, unless SECREV_ALLOW_PAID=1."""
        assert isinstance(self.provider, OpenAICompatProvider)
        status, detail = self.provider.verify_model_free()
        if status == "paid":
            raise SystemExit(
                f"config error: {self.cfg.model} is not free on OpenRouter ({detail}); "
                "pick a free model or set SECREV_ALLOW_PAID=1 to override"
            )
        if status == "unknown":
            print(f"warning: free-pricing check for {self.cfg.model}: {detail}; continuing", file=sys.stderr)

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
                "local_mode": self.cfg.local_mode,
                "local_runtime": self.local_plan.as_dict() if self.local_plan else None,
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
            if self._last_prompt_tokens:
                delta_chars = max(0, prompt_chars - self._last_prompt_chars)
                est_prompt = self._last_prompt_tokens + math.ceil(delta_chars / _DELTA_CHARS_PER_TOKEN)
            else:
                est_prompt = math.ceil(prompt_chars / _INITIAL_CHARS_PER_TOKEN)
            needs_compaction = est_prompt > CONTEXT_COMPACTION_TRIGGER * self.cfg.context_tokens
            if needs_compaction and self.compactions < _MAX_COMPACTIONS:
                if self.state_summary is None:
                    return (
                        "context_overflow",
                        "state summary missing or invalid at the 70% compaction trigger",
                    )
                self._compact_context(rec)
                prompt_chars = sum(len(str(m.get("content") or "")) for m in self.messages)
                if self._last_prompt_tokens:
                    delta_chars = max(0, prompt_chars - self._last_prompt_chars)
                    est_prompt = self._last_prompt_tokens + math.ceil(delta_chars / _DELTA_CHARS_PER_TOKEN)
                else:
                    est_prompt = math.ceil(prompt_chars / _INITIAL_CHARS_PER_TOKEN)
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
                        "error": str(err)[:500],
                        "retryable": err.retryable,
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
            self._last_prompt_tokens = resp.usage.prompt_tokens or None
            self._last_prompt_chars = prompt_chars
            if resp.model and (not self.served_models or self.served_models[-1] != resp.model):
                self.served_models.append(resp.model)
            rec.emit(
                "llm_response",
                {
                    "model": resp.model,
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
                    "reasoning": resp.reasoning,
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

    def _compact_context(self, rec: TrajectoryRecorder) -> None:
        """One-shot bounded compaction: system + mechanical checkpoint + recent turns."""
        assert self.state_summary is not None
        before_chars = sum(len(str(m.get("content") or "")) for m in self.messages)
        checkpoint = build_state_checkpoint(
            self.records,
            self.ledger,
            self.state_summary,
            self.iteration,
            self.cfg.max_iterations,
        )
        kept = self.messages[-CONTEXT_COMPACTION_KEEP_RECENT:]
        self.messages = [self.messages[0], {"role": "user", "content": checkpoint}, *kept]
        self.compactions += 1
        after_chars = sum(len(str(m.get("content") or "")) for m in self.messages)
        rec.emit(
            "context_compaction",
            {
                "trigger": "70% context guard",
                "before_messages": len(self.messages) - 2 - CONTEXT_COMPACTION_KEEP_RECENT,
                "after_messages": len(self.messages),
                "before_chars": before_chars,
                "after_chars": after_chars,
                "kept_recent": CONTEXT_COMPACTION_KEEP_RECENT,
                "summary_finished": len(self.state_summary.finished),
                "summary_remaining": len(self.state_summary.remaining),
            },
            iteration=self.iteration,
        )

    def _append_response_and_collect(self, resp: ChatResponse, rec: TrajectoryRecorder) -> list[dict]:
        """Append assistant message + tool results to history; returns new messages for trajectory."""
        new: list[dict] = []
        if resp.text and not resp.tool_calls:
            candidate = _recover_tool_call_from_text(resp.text)
            if candidate is not None:
                resp = replace(resp, tool_calls=[candidate], text="", finish_reason="tool_calls")
            msg: dict = {"role": "assistant", "content": resp.text}
            if resp.reasoning:
                msg.update(resp.reasoning)
            self.messages.append(msg)
            self.messages.append({"role": "user", "content": NO_TOOL_CALL_NUDGE})
            self.malformed_streak += 1
            self.rejected_tool_calls += 1
            new.extend(self.messages[-2:])
            return new
        if resp.tool_calls:
            assistant_msg: dict = {"role": "assistant", "content": resp.text or None}
            if resp.reasoning:
                assistant_msg.update(resp.reasoning)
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
            if self.records.finish is None and not any(c.name == "update_state" for c in resp.tool_calls):
                self.messages.append({"role": "user", "content": MISSING_STATE_NUDGE})
                new.append(self.messages[-1])
        return new

    def _dispatch_one(self, call: RawToolCall, rec: TrajectoryRecorder) -> dict:
        self.tool_calls += 1
        call_seq = rec.emit(
            "tool_call",
            {
                "call_id": call.id,
                "name": call.name,
                "arguments_raw": call.arguments,
                "arguments_chars": len(call.arguments),
            },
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
            state_summary=self.state_summary,
        )
        out = self.registry.dispatch(call.name, call.arguments, ctx)
        if call.name == "update_state" and out.ok and ctx.state_summary is not None:
            self.state_summary = ctx.state_summary
        call_key = (call.name, call.arguments)
        if not out.ok:
            if call_key == self._last_failed_call:
                out.model_text = "ERROR: identical failed call repeated. " + out.model_text
            self._last_failed_call = call_key
        else:
            self._last_failed_call = None
        if not out.ok:
            self.rejected_tool_calls += 1
            if call.name != "finish" and out.error_kind in _MALFORMED_TOOL_ERROR_KINDS:
                self.malformed_streak += 1
            elif out.error_kind not in _MALFORMED_TOOL_ERROR_KINDS:
                self.malformed_streak = 0
        else:
            self.malformed_streak = 0
        content = out.model_text
        if out.ok and ctx.status_line:
            content += f"\n\n{ctx.status_line}"
        result_chars = len(content)  # full size before truncation — observability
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
                "result_chars": result_chars,
                "coerced_args": out.meta.get("coerced_args"),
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
                served_models=self.served_models,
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
