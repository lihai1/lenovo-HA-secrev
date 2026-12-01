"""Pre-execution token/context/VRAM estimator for integration testing.

This is intentionally test tooling, not production runtime code. It uses the real
Workspace/filesystem tool implementations so its read-volume estimates drift less when
tool formatting or caps change.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from secrev.ledger import GroundednessLedger
from secrev.local_runtime import DEFAULT_RUNTIME_OVERHEAD_MIB, DEFAULT_SAFETY_RESERVE_MIB, MIB, MODEL_SPECS
from secrev.models import ListDirArgs, ReadFileArgs, Records
from secrev.orchestrator import CONTEXT_GUARD
from secrev.prompts import SYSTEM_PROMPT
from secrev.tools.fs_tools import build_fs_tools
from secrev.tools.fs_tools import list_dir as list_dir_tool
from secrev.tools.fs_tools import read_file as read_file_tool
from secrev.tools.record_tools import build_record_tools
from secrev.tools.registry import ToolContext, ToolRegistry
from secrev.tools.state_tools import build_state_tools
from secrev.workspace import MAX_READ_LINES, Workspace

DEFAULT_CHARS_PER_TOKEN = 3
DEFAULT_COMPLETION_TOKENS_PER_CALL = 256
MAX_READ_CALLS_PER_FILE = 10_000


def ceil_tokens(chars: int, chars_per_token: int) -> int:
    return math.ceil(chars / chars_per_token)


def fixed_prompt_estimate(chars_per_token: int = DEFAULT_CHARS_PER_TOKEN) -> dict[str, Any]:
    registry = ToolRegistry()
    for spec in [*build_fs_tools(), *build_record_tools(), *build_state_tools()]:
        registry.register(spec)
    tool_payload = [
        {
            "type": "function",
            "function": {"name": tool.name, "description": tool.description, "parameters": tool.parameters},
        }
        for tool in registry.schemas()
    ]
    tool_chars = len(json.dumps(tool_payload, ensure_ascii=False, separators=(",", ":")))
    total_chars = len(SYSTEM_PROMPT) + tool_chars
    return {
        "system_prompt_chars": len(SYSTEM_PROMPT),
        "tool_schema_chars": tool_chars,
        "tool_count": len(tool_payload),
        "fixed_chars": total_chars,
        "fixed_tokens_est": ceil_tokens(total_chars, chars_per_token),
    }


def scan_workspace(workspace: Path, chars_per_token: int = DEFAULT_CHARS_PER_TOKEN) -> dict[str, Any]:
    ws = Workspace(workspace)
    ctx = ToolContext(workspace=ws, ledger=GroundednessLedger(), records=Records())
    list_output = list_dir_tool(ListDirArgs(path=".", depth=3), ctx)
    entries = ws.list_dir(".", depth=3)
    files = sorted((e.rel_path, e.size or 0) for e in entries if e.kind == "file")
    skipped_by_kind: dict[str, int] = {}
    for entry in entries:
        if entry.kind != "file":
            skipped_by_kind[entry.kind] = skipped_by_kind.get(entry.kind, 0) + 1

    read_output_chars = 0
    read_calls = 0
    files_read = 0
    lines_read = 0
    empty_files: list[str] = []
    rejected_files: list[dict[str, str]] = []
    per_file: list[dict[str, Any]] = []

    for rel_path, size in files:
        start = 1
        file_read_calls = 0
        file_output_chars = 0
        file_lines = 0
        rejected: dict[str, str] | None = None
        empty = False
        while True:
            output = read_file_tool(
                ReadFileArgs(path=rel_path, start_line=start, end_line=start + MAX_READ_LINES - 1),
                ctx,
            )
            if not output.ok:
                if output.error_kind == "empty_range" and file_read_calls == 0:
                    empty = True
                else:
                    rejected = {
                        "path": rel_path,
                        "error_kind": output.error_kind or "error",
                        "message": output.model_text[:240],
                    }
                break
            file_read_calls += 1
            read_calls += 1
            file_output_chars += len(output.model_text)
            first, last = output.meta["lines_read"]
            file_lines += last - first + 1
            if "[truncated: next read_file" not in output.model_text:
                break
            if last < start or file_read_calls >= MAX_READ_CALLS_PER_FILE:
                rejected = {
                    "path": rel_path,
                    "error_kind": "scan_guard",
                    "message": "read scan did not make forward progress",
                }
                break
            start = last + 1

        read_output_chars += file_output_chars
        lines_read += file_lines
        if rejected:
            rejected_files.append(rejected)
        elif empty:
            empty_files.append(rel_path)
        else:
            files_read += 1
        per_file.append(
            {
                "path": rel_path,
                "bytes": size,
                "read_calls": file_read_calls,
                "lines_read": file_lines,
                "tool_output_chars": file_output_chars,
                "tool_output_tokens_est": ceil_tokens(file_output_chars, chars_per_token),
                "status": "rejected" if rejected else ("empty" if empty else "read"),
            }
        )

    tool_output_chars = len(list_output.model_text) + read_output_chars
    return {
        "root": str(workspace),
        "list_depth": 3,
        "entries_listed": len(entries),
        "files_listed": len(files),
        "files_read": files_read,
        "empty_files": empty_files,
        "rejected_files": rejected_files,
        "skipped_by_kind": skipped_by_kind,
        "content_bytes_listed": sum(size for _, size in files),
        "lines_read": lines_read,
        "read_calls": read_calls,
        "list_dir_output_chars": len(list_output.model_text),
        "read_output_chars": read_output_chars,
        "tool_output_chars": tool_output_chars,
        "tool_output_tokens_est": ceil_tokens(tool_output_chars, chars_per_token),
        "per_file": per_file,
        "note": "scan reads every listed regular file once through the real read_file tool; depth is capped at 3",
    }


def estimate_vram(
    model: str,
    context_tokens: int,
    gpu_vram_mib: int,
    gpu_free_mib: int | None = None,
    runtime_overhead_mib: int = DEFAULT_RUNTIME_OVERHEAD_MIB,
    safety_reserve_mib: int = DEFAULT_SAFETY_RESERVE_MIB,
    kv_dtype_bytes: int = 2,
) -> dict[str, Any]:
    if model not in MODEL_SPECS:
        known = ", ".join(sorted(MODEL_SPECS))
        raise ValueError(f"unknown model {model!r}; known models: {known}")
    spec = MODEL_SPECS[model]
    kv_bytes_per_token = spec.layers * 2 * spec.kv_heads * spec.head_dim * kv_dtype_bytes
    weights_mib = spec.weight_bytes / MIB
    kv_mib = kv_bytes_per_token * context_tokens / MIB
    total_required_mib = weights_mib + kv_mib + runtime_overhead_mib
    available_mib = gpu_free_mib if gpu_free_mib is not None else gpu_vram_mib
    headroom_mib = available_mib - total_required_mib
    fits = headroom_mib >= 0
    if not fits:
        status = "does_not_fit"
    elif headroom_mib < safety_reserve_mib:
        status = "fits_tight"
    else:
        status = "fits"

    usable_for_kv_mib = available_mib - weights_mib - runtime_overhead_mib - safety_reserve_mib
    max_context_by_vram = max(0, math.floor(usable_for_kv_mib * MIB / kv_bytes_per_token))
    max_context_by_vram = min(max_context_by_vram, spec.native_context_tokens)
    recommended_context = 0
    power = 1024
    while power * 2 <= max_context_by_vram:
        power *= 2
    if max_context_by_vram >= 1024:
        recommended_context = power

    return {
        "model": spec.name,
        "quantization": spec.quantization,
        "architecture": {
            "layers": spec.layers,
            "kv_heads": spec.kv_heads,
            "head_dim": spec.head_dim,
            "kv_dtype_bytes": kv_dtype_bytes,
            "kv_bytes_per_token": kv_bytes_per_token,
        },
        "context_tokens": context_tokens,
        "weights_mib": round(weights_mib, 1),
        "kv_cache_mib": round(kv_mib, 1),
        "runtime_overhead_mib": runtime_overhead_mib,
        "total_required_mib": round(total_required_mib, 1),
        "gpu_vram_mib": gpu_vram_mib,
        "available_mib_basis": "free" if gpu_free_mib is not None else "total",
        "available_mib": available_mib,
        "headroom_mib": round(headroom_mib, 1),
        "status": status,
        "safety_reserve_mib": safety_reserve_mib,
        "max_context_by_vram_tokens": max_context_by_vram,
        "recommended_context_tokens": recommended_context,
        "note": (
            "estimate only; Ollama may partially offload to CPU instead of hard-failing, with a large latency penalty"
        ),
    }


def build_estimate(args: argparse.Namespace) -> dict[str, Any]:
    fixed = fixed_prompt_estimate(args.chars_per_token)
    scan = scan_workspace(args.workspace, args.chars_per_token)
    fixed_tokens = fixed["fixed_tokens_est"]
    tool_tokens = scan["tool_output_tokens_est"]
    final_context_tokens = fixed_tokens + tool_tokens
    guard_tokens = int(CONTEXT_GUARD * args.context_tokens)
    iterations = args.max_iterations
    typical_cumulative = iterations * fixed_tokens + tool_tokens * max(0, iterations - 1) / 2
    worst_cumulative = iterations * (fixed_tokens + tool_tokens)
    completion_tokens = iterations * args.completion_tokens_per_call
    input_cost_typical = typical_cumulative * args.price_in_per_mtok / 1_000_000
    input_cost_worst = worst_cumulative * args.price_in_per_mtok / 1_000_000
    output_cost = completion_tokens * args.price_out_per_mtok / 1_000_000
    vram = estimate_vram(
        model=args.model,
        context_tokens=args.context_tokens,
        gpu_vram_mib=args.gpu_vram_mib,
        gpu_free_mib=args.gpu_free_mib,
        runtime_overhead_mib=args.runtime_overhead_mib,
        safety_reserve_mib=args.safety_reserve_mib,
        kv_dtype_bytes=args.kv_dtype_bytes,
    )
    return {
        "estimate_version": 1,
        "method": {
            "chars_per_token": args.chars_per_token,
            "tokenizer": "none; conservative chars/token heuristic, matching the runtime budget estimator",
            "fixed_prompt": "system prompt + serialized OpenAI tool schemas",
            "workspace": "every regular file visible at depth <=3 read once through the real read_file tool",
            "typical_cumulative": "tool output accumulates linearly over max_iterations",
            "worst_cumulative": "all tool output is present from the first iteration onward",
        },
        "fixed_prompt": fixed,
        "workspace_scan": scan,
        "context": {
            "configured_context_tokens": args.context_tokens,
            "orchestrator_guard_tokens": guard_tokens,
            "fixed_plus_read_once_tokens_est": final_context_tokens,
            "fits_configured_context": final_context_tokens <= args.context_tokens,
            "fits_orchestrator_guard": final_context_tokens <= guard_tokens,
            "guard_headroom_tokens": guard_tokens - final_context_tokens,
        },
        "token_cost_projection": {
            "max_iterations": iterations,
            "completion_tokens_per_call_assumption": args.completion_tokens_per_call,
            "typical_cumulative_input_tokens_est": math.ceil(typical_cumulative),
            "worst_cumulative_input_tokens_est": math.ceil(worst_cumulative),
            "completion_tokens_est": completion_tokens,
            "price_in_per_mtok": args.price_in_per_mtok,
            "price_out_per_mtok": args.price_out_per_mtok,
            "typical_input_cost_usd": round(input_cost_typical, 6),
            "worst_input_cost_usd": round(input_cost_worst, 6),
            "completion_cost_usd": round(output_cost, 6),
            "typical_total_cost_usd": round(input_cost_typical + output_cost, 6),
            "worst_total_cost_usd": round(input_cost_worst + output_cost, 6),
        },
        "vram": vram,
        "recommendation": recommendation_for(vram, final_context_tokens, guard_tokens),
    }


def recommendation_for(vram: dict[str, Any], final_context_tokens: int, guard_tokens: int) -> list[str]:
    recs: list[str] = []
    if vram["status"] == "does_not_fit":
        recs.append(
            f"restart Ollama with OLLAMA_CONTEXT_LENGTH={vram['recommended_context_tokens']} "
            f"and set SECREV_CONTEXT_TOKENS={vram['recommended_context_tokens']} (or free GPU memory); "
            "otherwise expect CPU offload and much higher latency"
        )
    elif vram["status"] == "fits_tight":
        recs.append(
            f"the configured context is inside VRAM but with less than the {vram['safety_reserve_mib']} MiB "
            f"safety reserve; prefer context {vram['recommended_context_tokens']} on this GPU"
        )
    else:
        recs.append("configured context fits the available VRAM estimate")
    if final_context_tokens > guard_tokens:
        recs.append(
            "reading every file once would trip the orchestrator context guard; expect context_overflow "
            "or selective reading rather than whole-repo ingestion"
        )
    else:
        recs.append("reading every visible file once stays below the orchestrator context guard")
    return recs


def format_human(est: dict[str, Any]) -> str:
    ws = est["workspace_scan"]
    ctx = est["context"]
    cost = est["token_cost_projection"]
    vr = est["vram"]
    lines = [
        "Preflight cost estimate",
        f"  workspace: {ws['root']}",
        f"  files read/listed: {ws['files_read']}/{ws['files_listed']} in {ws['read_calls']} read_file calls",
        f"  fixed prompt: {est['fixed_prompt']['fixed_tokens_est']} tokens est "
        f"({est['fixed_prompt']['fixed_chars']} chars incl. tool schemas)",
        f"  tool output if read once: {ws['tool_output_tokens_est']} tokens est ({ws['tool_output_chars']} chars)",
        f"  fixed + read-once context: {ctx['fixed_plus_read_once_tokens_est']} / "
        f"{ctx['orchestrator_guard_tokens']} guard tokens",
        f"  cumulative input tokens: typical ~{cost['typical_cumulative_input_tokens_est']}, "
        f"worst ~{cost['worst_cumulative_input_tokens_est']}",
        f"  projected cost: typical ${cost['typical_total_cost_usd']:.4f}, worst ${cost['worst_total_cost_usd']:.4f}",
        "  VRAM:",
        f"    weights {vr['weights_mib']:.1f} MiB + KV {vr['kv_cache_mib']:.1f} MiB + "
        f"runtime {vr['runtime_overhead_mib']} MiB = {vr['total_required_mib']:.1f} MiB",
        f"    available ({vr['available_mib_basis']}): {vr['available_mib']} MiB; "
        f"headroom {vr['headroom_mib']:.1f} MiB; status {vr['status']}",
        f"    recommended context with safety reserve: {vr['recommended_context_tokens']} tokens",
        "  recommendations:",
    ]
    lines.extend(f"    - {rec}" for rec in est["recommendation"])
    if ws["rejected_files"]:
        lines.append("  rejected/unreadable files:")
        lines.extend(f"    - {f['path']}: {f['error_kind']}" for f in ws["rejected_files"])
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Estimate pre-execution token, cost, context, and VRAM requirements.")
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--model", default="qwen3:4b", choices=sorted(MODEL_SPECS))
    p.add_argument("--context-tokens", type=int, default=32_768)
    p.add_argument("--gpu-vram-mib", type=int, default=8192)
    p.add_argument("--gpu-free-mib", type=int, default=None)
    p.add_argument("--runtime-overhead-mib", type=int, default=DEFAULT_RUNTIME_OVERHEAD_MIB)
    p.add_argument("--safety-reserve-mib", type=int, default=DEFAULT_SAFETY_RESERVE_MIB)
    p.add_argument("--kv-dtype-bytes", type=int, default=2, help="2 for fp16/bf16 KV cache, 1 for q8-class cache")
    p.add_argument("--chars-per-token", type=int, default=DEFAULT_CHARS_PER_TOKEN)
    p.add_argument("--max-iterations", type=int, default=30)
    p.add_argument("--completion-tokens-per-call", type=int, default=DEFAULT_COMPLETION_TOKENS_PER_CALL)
    p.add_argument("--price-in-per-mtok", type=float, default=0.0)
    p.add_argument("--price-out-per-mtok", type=float, default=0.0)
    p.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.workspace.is_dir():
        print(f"error: --workspace {args.workspace} is not a directory", file=sys.stderr)
        return 2
    est = build_estimate(args)
    if args.json:
        print(json.dumps(est, indent=2, sort_keys=True))
    else:
        print(format_human(est))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
