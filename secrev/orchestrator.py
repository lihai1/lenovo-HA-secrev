"""Orchestrator — THE loop (Req. 2, 3; SPEC §3.2).

Single owner of: iteration, tool dispatch, validation of every LLM output, budget
enforcement, iteration/wall-clock/malformed caps, trajectory persistence, and the
finalize pipeline every stop reason converges on.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import sys
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from pydantic import ValidationError

from .budget import BudgetExhausted, BudgetTracker, Reservation
from .checkpoint import (
    CheckpointRecord,
    CheckpointState,
    CheckpointWriter,
    config_fingerprint,
    lineage_events_for_checkpoint,
    load_latest_checkpoint,
    post_checkpoint_generation_posts,
    records_snapshot,
    restore_records,
    validate_compatibility,
)
from .config import RunConfig, build_fallback_chain, output_paths, parse_preferred_free_models, validate_output_location
from .context_state import build_state_checkpoint
from .ledger import GroundednessLedger
from .local_runtime import plan_local_runtime
from .models import (
    AttackSurface,
    CoverageNotes,
    FinishArgs,
    Records,
    Report,
    RunMetadata,
    StateSummary,
    new_run_id,
)
from .prompts import MISSING_STATE_NUDGE, NO_TOOL_CALL_NUDGE, SYSTEM_PROMPT
from .providers.base import ChatRequest, ChatResponse, Provider, ProviderError, RawToolCall
from .providers.gemini_native import GeminiProvider
from .providers.ollama_native import OllamaNativeProvider
from .providers.openai_compat import FreeModelDailyQuota, OpenAICompatProvider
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
logger = logging.getLogger(__name__)


def _recover_finish_from_text(text: str, iteration: int) -> RawToolCall | None:
    """Recover qwen's narrowly shaped plain-text finish JSON (local Ollama only).

    The provider output remains malformed in llm_response; this only creates the
    explicitly marked tool call when the entire text is one valid finish payload.
    """
    try:
        parsed = json.loads(text.strip())
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    args = parsed
    if "name" in parsed or "arguments" in parsed:
        if set(parsed) != {"name", "arguments"} or parsed.get("name") != "finish":
            return None
        if not isinstance(parsed.get("arguments"), dict):
            return None
        args = parsed["arguments"]
    try:
        FinishArgs.model_validate(args)
    except ValidationError:
        return None
    return RawToolCall(
        id=f"recovered_finish_{iteration}",
        name="finish",
        arguments=json.dumps(args, ensure_ascii=False, separators=(",", ":")),
    )


def _history_safe_arguments(raw: str) -> str:
    """Return tool arguments safe to echo back in OpenAI-compatible history.

    Some upstream providers accept malformed streamed arguments but strict fallback
    providers reject the next request when that exact invalid string is replayed.
    The raw bytes remain in the trajectory; history only needs enough context for
    the model to understand the following bad_json tool error.
    """
    if raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            return raw
    return json.dumps({"_malformed_arguments": raw[:1000]}, ensure_ascii=False)


@dataclass
class RunResult:
    outcome: str
    report: Report | None
    report_md: Path | None
    report_json: Path | None
    trajectory_json: Path | None


class Orchestrator:
    def __init__(self, cfg: RunConfig, provider: Provider | None = None) -> None:
        if provider is None and cfg.rotation:
            raise SystemExit("config error: provider rotation is unfinished (ADR-0022); select a single provider")
        validate_output_location(cfg.workspace, cfg.out)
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
        self._openrouter_quota_start: FreeModelDailyQuota | None = None
        # Original start of a resume chain; equal to attempt start for a fresh run.
        self._openrouter_chain_quota_start: FreeModelDailyQuota | None = None
        self._openrouter_quota_start_error: str | None = None
        self.workspace = Workspace(cfg.workspace)
        if provider is not None:
            self.provider = provider
        elif cfg.provider == "gemini":
            if not cfg.api_key:
                raise SystemExit("config error: GEMINI_API_KEY is not set (required for provider=gemini)")
            if not cfg.price_in_per_mtok or not cfg.price_out_per_mtok:
                print(
                    "warning: Gemini pricing is unset or zero; budget accounting may underestimate charges; "
                    "set SECREV_PRICE_IN_PER_MTOK and SECREV_PRICE_OUT_PER_MTOK",
                    file=sys.stderr,
                )
            self.provider = GeminiProvider(cfg.model, cfg.api_key, temperature=cfg.extra_body.get("temperature"))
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
        self.resume_source: dict[str, object] | None = None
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

        Explicit models head the chain; fallback entries remain verified free.
        Missing/unsupported pricing fails before any inference is dispatched."""
        assert isinstance(self.provider, OpenAICompatProvider)
        try:
            catalog = self.provider.fetch_models_catalog()
        except ProviderError as e:
            raise SystemExit(f"config error: cannot verify OpenRouter pricing: {e}") from e
        pricing = self.provider.model_pricing(cfg.model, catalog)
        if pricing is None:
            raise SystemExit(f"config error: missing/unsupported pricing for {cfg.model}; no request dispatched")
        if pricing != (0.0, 0.0) and not (cfg.model_explicit or cfg.allow_paid):
            raise SystemExit(
                "config error: default model is not free; choose a model explicitly or SECREV_ALLOW_PAID=1"
            )
        cfg.price_in_per_mtok = pricing[0] * 1_000_000
        cfg.price_out_per_mtok = pricing[1] * 1_000_000
        self._fetch_openrouter_quota_start()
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
                "fix OPENROUTER_PREFERRED_FREE_MODELS; fallback entries must remain free"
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

    def _fetch_openrouter_quota_start(self) -> None:
        """Authoritative free-model daily quota before inference (ADR-0025)."""
        assert isinstance(self.provider, OpenAICompatProvider)
        try:
            quota = self.provider.fetch_free_model_daily_quota()
        except ProviderError as e:
            self._openrouter_quota_start_error = str(e)
            logger.warning("OpenRouter free daily quota unavailable at run start: %s", e)
            return
        self._openrouter_quota_start = quota
        if self._openrouter_chain_quota_start is None:
            self._openrouter_chain_quota_start = quota
        logger.info(
            "OpenRouter free daily quota at run start: used=%d limit=%d remaining=%d",
            quota.used,
            quota.limit,
            quota.remaining,
        )

    def _openrouter_quota_payload(self, phase: str, quota: FreeModelDailyQuota | None, error: str | None) -> dict:
        payload: dict = {"phase": phase}
        if quota:
            payload.update({"used": quota.used, "limit": quota.limit, "remaining": quota.remaining})
        if error:
            payload["error"] = error
        return payload

    def _emit_openrouter_quota_start(self, rec: TrajectoryRecorder) -> None:
        if self._openrouter_quota_start or self._openrouter_quota_start_error:
            try:
                payload = self._openrouter_quota_payload(
                    "start", self._openrouter_quota_start, self._openrouter_quota_start_error
                )
                if (
                    self._openrouter_chain_quota_start
                    and self._openrouter_chain_quota_start != self._openrouter_quota_start
                ):
                    payload["chain_start"] = asdict(self._openrouter_chain_quota_start)
                rec.emit("openrouter_quota", payload)
            except Exception as e:  # noqa: BLE001 — observability must never break the run
                logger.warning("OpenRouter quota start event could not be recorded: %s", e)

    def _record_openrouter_quota_end(self, rec: TrajectoryRecorder) -> None:
        """Fetch and log the authoritative end-of-run quota plus local POST count."""
        if self.cfg.provider != "openrouter" or not isinstance(self.provider, OpenAICompatProvider):
            return
        end_quota: FreeModelDailyQuota | None = None
        end_error: str | None = None
        try:
            end_quota = self.provider.fetch_free_model_daily_quota()
        except ProviderError as e:
            end_error = str(e)
            logger.warning("OpenRouter free daily quota unavailable at run end: %s", e)
        payload = self._openrouter_quota_payload("end", end_quota, end_error)
        chain_start = self._openrouter_chain_quota_start or self._openrouter_quota_start
        if chain_start:
            payload["start"] = {
                "used": chain_start.used,
                "limit": chain_start.limit,
                "remaining": chain_start.remaining,
            }
        if self._openrouter_quota_start and self._openrouter_quota_start != chain_start:
            payload["attempt_start"] = asdict(self._openrouter_quota_start)
        if end_quota:
            payload["end"] = {"used": end_quota.used, "limit": end_quota.limit, "remaining": end_quota.remaining}
        if chain_start and end_quota:
            payload["run_delta"] = end_quota.used - chain_start.used
        if self._openrouter_quota_start and end_quota and self._openrouter_quota_start != chain_start:
            payload["attempt_delta"] = end_quota.used - self._openrouter_quota_start.used
        local_posts = getattr(self.provider, "generation_requests", None)
        if local_posts is not None:
            payload["local_generation_posts"] = local_posts
        if chain_start and local_posts is not None:
            estimated_used = chain_start.used + local_posts
            payload["estimated_used_from_local_posts"] = estimated_used
            payload["estimated_remaining_from_local_posts"] = max(0, chain_start.limit - estimated_used)
        try:
            rec.emit("openrouter_quota", payload)
        except Exception as e:  # noqa: BLE001 — observability must never break the run
            logger.warning("OpenRouter quota end event could not be recorded: %s", e)
        if end_quota:
            delta = f" run_delta={payload['run_delta']}" if "run_delta" in payload else ""
            local = f" local_generation_posts={local_posts}" if local_posts is not None else ""
            estimate = ""
            if "estimated_used_from_local_posts" in payload:
                estimate = (
                    f" estimated_used_from_local={payload['estimated_used_from_local_posts']}"
                    f" estimated_remaining={payload['estimated_remaining_from_local_posts']}"
                )
            logger.info(
                "OpenRouter free daily quota at run end: used=%d limit=%d remaining=%d%s%s%s",
                end_quota.used,
                end_quota.limit,
                end_quota.remaining,
                delta,
                local,
                estimate,
            )

    def _redact_sensitive(self, text: str) -> str:
        if self.cfg.api_key:
            return text.replace(self.cfg.api_key, "<redacted-api-key>")
        return text

    def _log_llm_payload(self, label: str, payload: dict) -> None:
        """ADR-0025 explicit diagnostic mode: full model input/output in logs."""
        if not self.cfg.log_llm_payloads:
            return
        logger.info("%s payload begin", label)
        logger.info(
            "%s",
            self._redact_sensitive(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)),
        )
        logger.info("%s payload end", label)

    def _checkpoint_state(self) -> CheckpointState:
        """Exact JSON state at a completed iteration boundary (ADR-0026)."""
        provider_state = {
            "served_models": list(self.served_models),
            "generation_requests": getattr(self.provider, "generation_requests", None),
            "fallback_rotation": getattr(self.provider, "_rotation", None),
            "fallback_models": list(getattr(self.provider, "fallback_models", []) or []),
            "openrouter_chain_quota_start": asdict(self._openrouter_chain_quota_start)
            if self._openrouter_chain_quota_start
            else None,
        }
        return CheckpointState(
            messages=copy.deepcopy(self.messages),
            records=records_snapshot(self.records),
            ledger=self.ledger.snapshot(),
            budget={"spent": self.budget.spent},
            counters={
                "iteration": self.iteration,
                "malformed_streak": self.malformed_streak,
                "prompt_tokens_total": self.prompt_tokens_total,
                "completion_tokens_total": self.completion_tokens_total,
                "cost_total": self.cost_total,
                "llm_calls": self.llm_calls,
                "tool_calls": self.tool_calls,
                "rejected_tool_calls": self.rejected_tool_calls,
                "retries": self.retries,
                "compactions": self.compactions,
            },
            context={
                "state_summary": self.state_summary.model_dump(mode="json") if self.state_summary else None,
                "last_prompt_tokens": self._last_prompt_tokens,
                "last_prompt_chars": self._last_prompt_chars,
                "last_failed_call": list(self._last_failed_call) if self._last_failed_call else None,
            },
            provider={key: value for key, value in provider_state.items() if value is not None},
            config=config_fingerprint(self.cfg),
        )

    def _write_checkpoint(self, rec: TrajectoryRecorder, writer: CheckpointWriter) -> None:
        # Emit+fsync the trajectory reference first so every durable checkpoint line can
        # be paired with lineage even if the process crashes between the two files.
        record = writer.build(self.run_id, self._checkpoint_state())
        rec.emit(
            "checkpoint",
            {
                "checkpoint_seq": record.checkpoint_seq,
                "iteration": record.iteration,
                "state_sha256": record.state_sha256,
                "path": str(writer.path),
            },
            iteration=self.iteration,
        )
        writer.write(record)

    def _restore_checkpoint(self, checkpoint: CheckpointRecord, post_checkpoint_generation_posts: int = 0) -> None:
        """Hydrate this fresh orchestrator from a validated checkpoint snapshot."""
        state = checkpoint.state
        validate_compatibility(state, self.cfg)
        self.resume_source = {
            "run_id": checkpoint.run_id,
            "checkpoint_seq": checkpoint.checkpoint_seq,
            "iteration": checkpoint.iteration,
            "state_sha256": checkpoint.state_sha256,
        }
        self.messages = copy.deepcopy(state.messages)
        self.records = restore_records(state.records)
        self.ledger = GroundednessLedger.from_snapshot(state.ledger)
        self.budget.spent = float(state.budget.get("spent", 0.0))
        counters = state.counters
        self.iteration = counters.iteration
        self.malformed_streak = counters.malformed_streak
        self.prompt_tokens_total = counters.prompt_tokens_total
        self.completion_tokens_total = counters.completion_tokens_total
        self.cost_total = counters.cost_total
        self.llm_calls = counters.llm_calls
        self.tool_calls = counters.tool_calls
        self.rejected_tool_calls = counters.rejected_tool_calls
        self.retries = counters.retries
        self.compactions = counters.compactions
        self.state_summary = (
            StateSummary.model_validate(state.context.state_summary) if state.context.state_summary else None
        )
        self._last_prompt_tokens = state.context.last_prompt_tokens
        self._last_prompt_chars = state.context.last_prompt_chars
        self._last_failed_call = (
            (state.context.last_failed_call[0], state.context.last_failed_call[1])
            if state.context.last_failed_call
            else None
        )
        self.served_models = [str(model) for model in state.provider.get("served_models", [])]
        if "generation_requests" in state.provider and hasattr(self.provider, "generation_requests"):
            self.provider.generation_requests = (
                int(state.provider["generation_requests"]) + post_checkpoint_generation_posts
            )
        if "fallback_rotation" in state.provider and hasattr(self.provider, "_rotation"):
            self.provider._rotation = int(state.provider["fallback_rotation"])
        if "fallback_models" in state.provider and hasattr(self.provider, "fallback_models"):
            self.provider.fallback_models = [str(model) for model in state.provider["fallback_models"]]
        if state.provider.get("openrouter_chain_quota_start"):
            self._openrouter_chain_quota_start = FreeModelDailyQuota(**state.provider["openrouter_chain_quota_start"])

    def run(self) -> RunResult:
        started = time.monotonic()
        logger.info(
            "Run starting: provider=%s configured_model=%s iterations=%d budget=$%.4f",
            self.provider.name,
            self.cfg.model,
            self.cfg.max_iterations,
            self.cfg.budget,
        )
        out_paths = output_paths(self.cfg.out)
        resume_checkpoint: CheckpointRecord | None = None
        if self.cfg.resume_from:
            existing = [str(path) for path in out_paths.values() if path.exists()]
            if existing:
                raise SystemExit(f"config error: resume outputs must be new; refusing to overwrite {existing}")
            resume_checkpoint = load_latest_checkpoint(Path(self.cfg.resume_from))
            post_checkpoint_posts = post_checkpoint_generation_posts(Path(self.cfg.resume_from), resume_checkpoint)
            self._restore_checkpoint(resume_checkpoint, post_checkpoint_posts)
            resume_lineage = lineage_events_for_checkpoint(Path(self.cfg.resume_from), resume_checkpoint)
        else:
            post_checkpoint_posts = 0
            resume_lineage = None
        checkpoint_writer = CheckpointWriter(out_paths["checkpoint_jsonl"])
        rec = TrajectoryRecorder(
            out_paths["trajectory_jsonl"],
            initial_events=resume_lineage,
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
        if resume_checkpoint:
            rec.emit(
                "resume",
                {
                    "source_run_id": resume_checkpoint.run_id,
                    "source_checkpoint_seq": resume_checkpoint.checkpoint_seq,
                    "source_iteration": resume_checkpoint.iteration,
                    "next_iteration": resume_checkpoint.iteration + 1,
                    "source_path": str(self.cfg.resume_from),
                    "state_sha256": resume_checkpoint.state_sha256,
                    "post_checkpoint_generation_posts": post_checkpoint_posts,
                },
            )
        self._emit_openrouter_quota_start(rec)
        try:
            stop_reason, stop_detail = self._loop(rec, started, checkpoint_writer)
        except Exception as e:  # noqa: BLE001 — degrade, never crash without outputs
            stop_reason, stop_detail = "internal_error", f"{type(e).__name__}: {e}"
        report = self._finalize(rec, stop_reason, stop_detail)
        if report is None:
            stop_reason = "internal_error"
        self._record_openrouter_quota_end(rec)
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
        logger.info(
            "Writing final trajectory: outcome=%s calls=%d retries=%d", stop_reason, self.llm_calls, self.retries
        )
        traj_path = rec.finalize(summary, out_path=out_paths["trajectory_json"])
        checkpoint_writer.close()
        logger.info(
            "Run finished: outcome=%s elapsed=%.1fs cost=$%.6f configured_model=%s served_models=%s",
            stop_reason,
            time.monotonic() - started,
            self.cost_total,
            self.cfg.model,
            self.served_models,
        )
        return RunResult(stop_reason, report, out_paths["report_md"], out_paths["report_json"], traj_path)

    def _chat(self, req: ChatRequest) -> ChatResponse:
        started = time.monotonic()
        self.llm_calls += 1
        try:
            return self.provider.chat(req, self.budget.meter)
        except Exception as error:
            metadata = getattr(error, "metadata", {}) or {}
            logger.warning(
                "Model request failed: run_id=%s iteration=%d elapsed=%.1fs type=%s status=%s "
                "retryable=%s retry_after=%s generation_index=%s metadata=%s error=%s",
                self.run_id,
                self.iteration,
                time.monotonic() - started,
                type(error).__name__,
                getattr(error, "status", None),
                getattr(error, "retryable", None),
                getattr(error, "retry_after", None),
                metadata.get("generation_index"),
                metadata,
                self._redact_sensitive(str(error)),
            )
            unbilled = isinstance(error, ProviderError) and error.billable is False
            charge = self.budget.release_unbilled() if unbilled else self.budget.charge_uncertain()
            self.cost_total += charge
            self.rec.emit(
                "llm_response",
                {
                    "outcome": "failed",
                    "cost_usd": charge,
                    "cost_is_upper_bound": not unbilled,
                    "billing_status": "unbilled" if unbilled else "unknown",
                    "latency_ms": int((time.monotonic() - started) * 1000),
                    "metadata": metadata or None,
                },
                parent_seq=self._last_request_seq,
                iteration=self.iteration,
            )
            raise

    def _loop(self, rec: TrajectoryRecorder, started: float, checkpoint_writer: CheckpointWriter) -> tuple[str, str]:
        """Own the run lifecycle; helpers prepare, dispatch and account for each turn."""
        while True:
            if self.iteration >= self.cfg.max_iterations:
                return "iteration_cap", f"hit --max-iterations {self.cfg.max_iterations}"
            if time.monotonic() - started > self.cfg.max_wall_seconds:
                return "timeout", f"exceeded --max-wall-seconds {self.cfg.max_wall_seconds}"
            self.iteration += 1

            # Compact before costing the request, so reservations match dispatched input.
            context_error = self._prepare_context(rec)
            if context_error:
                return "context_overflow", context_error
            prompt_chars = self._prompt_chars()
            try:
                response = self._call_with_retries(rec, prompt_chars)
            except BudgetExhausted as exc:
                return "budget_exhausted", str(exc)
            except ProviderError as exc:
                return "provider_failure", f"{exc.status or 'network'}: {exc}"

            # Account before accepting any model action, including a terminal finish.
            self._record_response(rec, response, prompt_chars)
            if response.finish_reason == "aborted":
                rec.emit(
                    "llm_abort", {"reason": "budget threshold reached mid-stream"}, parent_seq=self._last_request_seq
                )
                return "budget_exhausted", "stream aborted at budget threshold"
            self._new_since_last = self._append_response_and_collect(response, rec)
            self._write_checkpoint(rec, checkpoint_writer)
            if self.records.finish is not None:
                return "completed", "finish tool accepted"
            if self.malformed_streak >= _MAX_MALFORMED_STREAK:
                return "malformed_output", f"{self.malformed_streak} consecutive malformed responses"

    def _prompt_chars(self) -> int:
        return sum(len(str(message.get("content") or "")) for message in self.messages)

    def _estimated_context_tokens(self) -> int:
        chars = self._prompt_chars()
        if self._last_prompt_tokens:
            delta = max(0, chars - self._last_prompt_chars)
            return self._last_prompt_tokens + math.ceil(delta / _DELTA_CHARS_PER_TOKEN)
        return math.ceil(chars / _INITIAL_CHARS_PER_TOKEN)

    def _prepare_context(self, rec: TrajectoryRecorder) -> str | None:
        """Apply the accepted one-shot checkpoint policy; return an honest stop detail."""
        estimate = self._estimated_context_tokens()
        if estimate > CONTEXT_COMPACTION_TRIGGER * self.cfg.context_tokens and self.compactions < _MAX_COMPACTIONS:
            if self.state_summary is None:
                return "state summary missing or invalid at the 70% compaction trigger"
            self._compact_context(rec)
            estimate = self._estimated_context_tokens()
        if estimate > CONTEXT_GUARD * self.cfg.context_tokens:
            return f"prompt ~{estimate} tokens exceeds guard {int(CONTEXT_GUARD * self.cfg.context_tokens)}"
        return None

    def _request_snapshot(self) -> dict:
        """Self-contained model input, excluding authentication/transport credentials."""
        return {
            "messages": self.messages,
            "tools": [asdict(tool) for tool in self.registry.schemas()],
            "extra_body": self.cfg.extra_body,
            "model": self.cfg.model,
            "provider": self.provider.name,
            "fallback_models": getattr(self.provider, "fallback_models", []),
        }

    @staticmethod
    def _input_token_bound(snapshot: dict) -> int:
        """Budget conservatively by UTF-8 bytes plus message/schema framing allowance.

        Unlike the context heuristic, this covers tool schemas, arguments, reasoning
        history and sampling settings. Provider output caps remain the primary rail.
        """
        size = len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8"))
        return size + 1024 + 128 * (len(snapshot["messages"]) + len(snapshot["tools"]))

    def _reserve_request(self, rec: TrajectoryRecorder, prompt_chars: int, token_bound: int) -> Reservation:
        reservation = self.budget.reserve(prompt_chars, input_token_bound=token_bound)
        if reservation is None:
            rec.emit(
                "budget_event",
                {
                    "action": "refuse",
                    "spent_usd": self.budget.spent,
                    "remaining_usd": self.budget.remaining,
                },
                iteration=self.iteration,
            )
            raise BudgetExhausted(f"next call would exceed budget ${self.cfg.budget}")
        return reservation

    def _call_with_retries(self, rec: TrajectoryRecorder, prompt_chars: int) -> ChatResponse:
        """Every attempt gets its own reservation, actual clamp and trajectory input."""
        snapshot = self._request_snapshot()
        token_bound = self._input_token_bound(snapshot)
        attempt = 0

        def dispatch_attempt() -> ChatResponse:
            nonlocal attempt
            reservation = self._reserve_request(rec, prompt_chars, token_bound)
            attempt += 1
            request = ChatRequest(self.messages, self.registry.schemas(), reservation.max_tokens)
            self._last_request_seq = rec.emit(
                "llm_request",
                {
                    **snapshot,
                    "attempt": attempt,
                    "message_count": len(self.messages),
                    "prompt_sha256": hashlib.sha256(json.dumps(self.messages, ensure_ascii=False).encode()).hexdigest()[
                        :16
                    ],
                    "max_tokens": reservation.max_tokens,
                    "reserved_usd": reservation.worst_case_cost,
                    "est_prompt_tokens": reservation.est_prompt_tokens,
                },
                iteration=self.iteration,
            )
            self._log_llm_payload(
                "LLM request",
                {
                    "run_id": self.run_id,
                    "iteration": self.iteration,
                    "attempt": attempt,
                    "trajectory_seq": self._last_request_seq,
                    "max_tokens": reservation.max_tokens,
                    "reserved_usd": reservation.worst_case_cost,
                    "est_prompt_tokens": reservation.est_prompt_tokens,
                    "input_token_bound": token_bound,
                    "prompt_sha256": hashlib.sha256(json.dumps(self.messages, ensure_ascii=False).encode()).hexdigest()[
                        :16
                    ],
                    **snapshot,
                },
            )
            logger.info(
                "Model request starting: run_id=%s iteration=%d/%d attempt=%d/%d trajectory_seq=%s "
                "provider=%s configured_model=%s fallback_window=%s messages=%d prompt_sha256=%s "
                "est_prompt_tokens=%d input_token_bound=%d max_tokens=%d reserved_usd=$%.6f "
                "remaining_budget=$%.6f",
                self.run_id,
                self.iteration,
                self.cfg.max_iterations,
                attempt,
                self.retry.max_attempts,
                self._last_request_seq,
                self.provider.name,
                self.cfg.model,
                getattr(self.provider, "fallback_models", []),
                len(self.messages),
                hashlib.sha256(json.dumps(self.messages, ensure_ascii=False).encode()).hexdigest()[:16],
                reservation.est_prompt_tokens,
                token_bound,
                request.max_tokens,
                reservation.worst_case_cost,
                self.budget.remaining,
            )
            return self._chat(request)

        return self.retry.call(
            dispatch_attempt,
            on_retry=self._record_retry,
            can_afford=lambda: self._reserve_request(rec, prompt_chars, token_bound) is not None,
        )

    def _record_retry(self, attempt: int, error: ProviderError, wait: float) -> None:
        metadata = error.metadata or {}
        logger.warning(
            "Retry waiting: run_id=%s iteration=%d next_attempt=%d/%d status=%d wait=%.1fs "
            "retryable=%s retry_after=%s generation_index=%s metadata=%s error=%s",
            self.run_id,
            self.iteration,
            attempt + 1,
            self.retry.max_attempts,
            error.status,
            wait,
            error.retryable,
            error.retry_after,
            metadata.get("generation_index"),
            metadata,
            self._redact_sensitive(str(error)),
        )
        self.retries += 1
        self.rec.emit(
            "llm_retry",
            {
                "attempt": attempt,
                "status": error.status,
                "error": self._redact_sensitive(str(error))[:500],
                "retryable": error.retryable,
                "wait_s": round(wait, 2),
                "metadata": metadata or None,
            },
            parent_seq=self._last_request_seq,
            iteration=self.iteration,
        )

    def _record_response(self, rec: TrajectoryRecorder, resp: ChatResponse, prompt_chars: int) -> None:
        """Charge known usage (or the reservation) and persist output before dispatch."""
        charge = (
            self.budget.charge_uncertain()
            if resp.finish_reason == "aborted"
            else self.budget.charge(resp.usage, prompt_chars)
        )
        self.cost_total += charge
        self.prompt_tokens_total += resp.usage.prompt_tokens
        self.completion_tokens_total += resp.usage.completion_tokens
        self._last_prompt_tokens = resp.usage.prompt_tokens or None
        self._last_prompt_chars = prompt_chars
        if resp.model and (not self.served_models or self.served_models[-1] != resp.model):
            self.served_models.append(resp.model)
        raw_metadata = resp.raw or {}
        logger.info(
            "Model request finished: run_id=%s iteration=%d trajectory_seq=%s generation_index=%s "
            "provider_generation_index=%s configured_model=%s served_model=%s finish=%s tool_calls=%d "
            "tool_names=%s prompt_tokens=%d completion_tokens=%d usage_estimated=%s elapsed=%.1fs "
            "cost_usd=$%.6f cumulative_llm_calls=%d",
            self.run_id,
            self.iteration,
            self._last_request_seq,
            raw_metadata.get("generation_index"),
            raw_metadata.get("provider_generation_index"),
            self.cfg.model,
            resp.model,
            resp.finish_reason,
            len(resp.tool_calls),
            [call.name for call in resp.tool_calls],
            resp.usage.prompt_tokens,
            resp.usage.completion_tokens,
            resp.usage.estimated,
            resp.latency_ms / 1000,
            charge,
            self.llm_calls,
        )
        response_payload = {
            "run_id": self.run_id,
            "iteration": self.iteration,
            "trajectory_seq": self._last_request_seq,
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
        }
        self._log_llm_payload("LLM response", response_payload)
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
                "cost_is_upper_bound": resp.usage.estimated or resp.finish_reason == "aborted",
                "reasoning": resp.reasoning,
                "metadata": {
                    k: raw_metadata[k] for k in ("generation_index", "provider_generation_index") if k in raw_metadata
                }
                or None,
            },
            parent_seq=self._last_request_seq,
            iteration=self.iteration,
        )

    def _compact_context(self, rec: TrajectoryRecorder) -> None:
        """One-shot bounded compaction: system + mechanical checkpoint + recent turns."""
        logger.info("Compacting context: iteration=%d messages=%d", self.iteration, len(self.messages))
        assert self.state_summary is not None
        before_chars = sum(len(str(m.get("content") or "")) for m in self.messages)
        checkpoint = build_state_checkpoint(
            self.records,
            self.ledger,
            self.state_summary,
            self.iteration,
            self.cfg.max_iterations,
        )
        before_messages = len(self.messages)
        kept = self.messages[-CONTEXT_COMPACTION_KEEP_RECENT:]
        self.messages = [self.messages[0], {"role": "user", "content": checkpoint}, *kept]
        self.compactions += 1
        after_chars = sum(len(str(m.get("content") or "")) for m in self.messages)
        rec.emit(
            "context_compaction",
            {
                "trigger": "70% context guard",
                "before_messages": before_messages,
                "after_messages": len(self.messages),
                "before_chars": before_chars,
                "after_chars": after_chars,
                "kept_recent": CONTEXT_COMPACTION_KEEP_RECENT,
                "messages": self.messages,
                "summary_finished": len(self.state_summary.finished),
                "summary_remaining": len(self.state_summary.remaining),
            },
            iteration=self.iteration,
        )

    def _append_response_and_collect(self, resp: ChatResponse, rec: TrajectoryRecorder) -> list[dict]:
        """Append assistant message + tool results to history; returns new messages for trajectory."""
        new: list[dict] = []
        recovered_call = None
        if self.provider.name == "ollama-native" and resp.text and not resp.tool_calls and self.records.finish is None:
            recovered_call = _recover_finish_from_text(resp.text, self.iteration)
            if recovered_call is not None:
                resp = replace(resp, tool_calls=[recovered_call], finish_reason="tool_calls")
        if resp.text and not resp.tool_calls:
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
                    "function": {"name": c.name, "arguments": _history_safe_arguments(c.arguments)},
                }
                for c in resp.tool_calls
            ]
            self.messages.append(assistant_msg)
            new.append(assistant_msg)
            for call in resp.tool_calls:
                msg = self._dispatch_one(
                    call,
                    rec,
                    recovered_from_text=recovered_call is not None and call.id == recovered_call.id,
                )
                self.messages.append(msg)
                new.append(msg)
            if self.records.finish is None and not any(c.name == "update_state" for c in resp.tool_calls):
                self.messages.append({"role": "user", "content": MISSING_STATE_NUDGE})
                new.append(self.messages[-1])
        return new

    def _dispatch_one(self, call: RawToolCall, rec: TrajectoryRecorder, recovered_from_text: bool = False) -> dict:
        started = time.monotonic()
        logger.info("Tool starting: iteration=%d tool=%s", self.iteration, call.name)
        self.tool_calls += 1
        call_payload = {
            "call_id": call.id,
            "name": call.name,
            "arguments_raw": call.arguments,
            "arguments_chars": len(call.arguments),
        }
        if recovered_from_text:
            call_payload["recovered_from_text"] = "plain_text_json"
        call_seq = rec.emit(
            "tool_call",
            call_payload,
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
        logger.info(
            "Tool finished: iteration=%d tool=%s ok=%s error_kind=%s elapsed=%.3fs",
            self.iteration,
            call.name,
            out.ok,
            out.error_kind,
            time.monotonic() - started,
        )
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
        rec.emit(
            "tool_result",
            {
                "call_id": call.id,
                "name": call.name,
                "ok": out.ok,
                "error_kind": out.error_kind,
                "record_id": out.record_id,
                "result_preview": content[:PREVIEW_CAP],
                "result": content,
                "result_chars": result_chars,
                "coerced_args": out.meta.get("coerced_args"),
                "ledger_read": out.meta.get("ledger_read"),
                "ledger_reads": out.meta.get("ledger_reads"),
                "seen_files": out.meta.get("seen_files"),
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
        logger.info(
            "Writing report JSON and Markdown: outcome=%s observations=%d", outcome, len(self.records.observations)
        )
        rec.emit("stop", {"reason": outcome, "detail": stop_detail}, iteration=self.iteration)
        out_paths = output_paths(self.cfg.out)
        try:
            report = self._build_report(outcome, stop_detail)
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
                coverage_gaps=r.finish.coverage_gaps,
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
                resumed_from=self.resume_source,
            ),
        )

    def _files_read_list(self) -> list[dict]:
        return [{"file_path": p, "ranges": ranges} for p, ranges in self.ledger.files_read().items()]

    def _generated_coverage(self, outcome: str, stop_detail: str) -> CoverageNotes:
        files, lines = self.ledger.stats()
        checked = [f"read {files} file(s) ({lines} lines total)"]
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
