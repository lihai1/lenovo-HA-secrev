"""Run configuration: CLI args + environment resolution (ADR-0018 for OpenRouter)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_LOCAL_MODEL = "qwen3:8b"
DEFAULT_LOCAL_BASE_URL = "http://localhost:11434/v1"
# documentation only; the native SDK manages its own endpoint
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_MODEL = "baidu/ernie-5.5-flash-preview:free"
# Preferred free fallback chain (ADR-0021). Slugs verified live against /models on
# 2026-11-30; ernie stays first per ADR-0018. liquid/lfm-3-1.7b:free exists but is
# excluded: 1.7B-class tool-call risk (same reasoning as ADR-0003's DictaLM rejection).
DEFAULT_PREFERRED_FREE_MODELS = (
    "baidu/ernie-5.5-flash-preview:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
)
# OpenRouter's Free Models Router: always the final entry — the server picks any
# available free model matching the request's capabilities. Verified $0/$0.
CATCH_ALL_FREE_MODEL = "openrouter/free"
PROVIDERS = ("local", "openrouter", "gemini")
# Artifact stem injected by the code: --out takes a directory and all run artifacts
# are written inside it as <REPORT_BASENAME>.md/.json/.trajectory.*/.checkpoint.jsonl.
REPORT_BASENAME = "report"


class RunConfig(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    workspace: Path
    out: Path
    budget: float = Field(ge=0)
    model: str
    base_url: str
    api_key: str | None
    max_iterations: int = Field(gt=0)
    max_wall_seconds: int = Field(gt=0)
    max_tokens: int = Field(gt=0)
    price_in_per_mtok: float = Field(ge=0)
    price_out_per_mtok: float = Field(ge=0)
    context_tokens: int = Field(gt=0)
    local_mode: bool = False
    model_explicit: bool = False
    provider: str = "local"
    extra_headers: dict[str, str] = Field(default_factory=dict)
    extra_body: dict[str, Any] = Field(default_factory=dict)
    allow_paid: bool = False
    fallback_models: list[str] = Field(default_factory=list)
    rotation: list[str] = Field(default_factory=list)  # ADR-0022 provider failover order
    # ADR-0025: explicit diagnostic mode; full payloads may contain repository secrets.
    log_llm_payloads: bool = False
    # ADR-0026: source `<stem>.checkpoint.jsonl` for a linked resume attempt.
    resume_from: Path | None = None


def parse_preferred_free_models() -> list[str]:
    """OPENROUTER_PREFERRED_FREE_MODELS (comma-separated) or the verified default."""
    raw = os.environ.get("OPENROUTER_PREFERRED_FREE_MODELS")
    if not raw:
        return list(DEFAULT_PREFERRED_FREE_MODELS)
    return [m.strip() for m in raw.split(",") if m.strip()]


def build_fallback_chain(preferred: list[str], discovered: list[str]) -> list[str]:
    """Preferred first, then discovered free models, then the catch-all router.

    Pure and order-preserving; deduplicates. Every entry must be free — enforced
    by the startup guard, never by this function."""
    chain: list[str] = []
    for model in [*preferred, *discovered, CATCH_ALL_FREE_MODEL]:
        if model and model not in chain:
            chain.append(model)
    return chain


def load_dotenv_file(path: Path | None = None) -> None:
    """Minimal .env loader: fallback only — variables already in the environment win.

    Blank lines and #-comments are skipped; `export KEY=...` prefixes and single/double
    quotes around values are tolerated. Inline comments are NOT supported.
    """
    path = path or Path(".env")
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        if not sep or not key.strip():
            continue
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise SystemExit(f"config error: {name} must be a boolean, got {raw!r}")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as e:
        raise SystemExit(f"config error: {name} must be a number, got {raw!r}") from e


def _resolve_provider_preset(args: argparse.Namespace) -> tuple[str, str, str | None, dict[str, str], str]:
    """Returns (provider, base_url, api_key, extra_headers, default_model)."""
    provider = getattr(args, "provider", None) or os.environ.get("SECREV_PROVIDER_MODE", "local")
    if provider not in PROVIDERS:
        raise SystemExit(f"config error: unknown provider {provider!r} (choose from {', '.join(PROVIDERS)})")
    if provider == "openrouter":
        api_key = os.environ.get("OPENROUTER_API_KEY")
        if not api_key:
            raise SystemExit("config error: OPENROUTER_API_KEY is not set (required for provider=openrouter)")
        headers = {}
        if os.environ.get("SECREV_HTTP_REFERER"):
            headers["HTTP-Referer"] = os.environ["SECREV_HTTP_REFERER"]
        if os.environ.get("SECREV_X_TITLE"):
            headers["X-Title"] = os.environ["SECREV_X_TITLE"]
        return provider, OPENROUTER_BASE_URL, api_key, headers, DEFAULT_OPENROUTER_MODEL
    if provider == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise SystemExit("config error: GEMINI_API_KEY is not set (required for provider=gemini)")
        return provider, GEMINI_BASE_URL, api_key, {}, DEFAULT_GEMINI_MODEL
    return provider, DEFAULT_LOCAL_BASE_URL, os.environ.get("SECREV_API_KEY"), {}, DEFAULT_LOCAL_MODEL


def parse_provider_rotation() -> list[str]:
    """SECREV_PROVIDER_ROTATION: ordered provider modes to fail over to (ADR-0022)."""
    raw = os.environ.get("SECREV_PROVIDER_ROTATION", "")
    modes = [m.strip() for m in raw.split(",") if m.strip()]
    for mode in modes:
        if mode not in PROVIDERS:
            raise SystemExit(
                f"config error: unknown provider {mode!r} in SECREV_PROVIDER_ROTATION "
                f"(choose from {', '.join(PROVIDERS)})"
            )
    return modes


def _extra_body() -> dict[str, Any]:
    """Optional standard sampling params via env (ADR-0018): temperature, top_p, reasoning, response_format."""
    body: dict[str, Any] = {}
    if os.environ.get("SECREV_TEMPERATURE"):
        body["temperature"] = _env_float("SECREV_TEMPERATURE", 1.0)
    if os.environ.get("SECREV_TOP_P"):
        body["top_p"] = _env_float("SECREV_TOP_P", 1.0)
    for name, key in (("SECREV_REASONING", "reasoning"), ("SECREV_RESPONSE_FORMAT", "response_format")):
        raw = os.environ.get(name)
        if raw:
            try:
                body[key] = json.loads(raw)
            except json.JSONDecodeError as e:
                raise SystemExit(f"config error: {name} must be valid JSON: {e}") from e
    return body


def output_paths(out: Path) -> dict[str, Path]:
    """All artifacts share one stem, including names containing multiple dots."""
    stem = out.with_suffix("") if out.suffix else out
    return {
        "report_md": Path(f"{stem}.md"),
        "report_json": Path(f"{stem}.json"),
        "trajectory_jsonl": Path(f"{stem}.trajectory.jsonl"),
        "trajectory_json": Path(f"{stem}.trajectory.json"),
        "checkpoint_jsonl": Path(f"{stem}.checkpoint.jsonl"),
    }


def validate_output_location(workspace: Path, out: Path) -> None:
    """Trusted CLI output must still never overwrite the read-only target."""
    root = workspace.resolve()
    paths = list(output_paths(out).values())
    paths.append(Path(f"{output_paths(out)['trajectory_json']}.tmp"))
    if any(path.resolve().is_relative_to(root) for path in paths):
        raise SystemExit("config error: --out and all derived artifacts must be outside --workspace")


def build_config(args: argparse.Namespace) -> RunConfig:
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        raise SystemExit(f"config error: --workspace {workspace} is not a directory")
    out_dir = Path(args.out).expanduser()
    if out_dir.suffix:
        raise SystemExit(
            "config error: --out is an output directory; artifacts are written inside it as "
            f"{REPORT_BASENAME}.md, {REPORT_BASENAME}.json, {REPORT_BASENAME}.trajectory.jsonl, "
            f"{REPORT_BASENAME}.trajectory.json and {REPORT_BASENAME}.checkpoint.jsonl"
        )
    out = out_dir / f"{REPORT_BASENAME}.md"
    validate_output_location(workspace, out)
    local_mode = bool(getattr(args, "auto_select_model", False)) or _env_bool("SECREV_AUTO_SELECT_MODEL", False)
    provider, preset_base, api_key, extra_headers, preset_model = _resolve_provider_preset(args)
    if local_mode and provider != "local":
        raise SystemExit(f"config error: --auto-select-model only applies to provider=local, got provider={provider!r}")
    env_model = os.environ.get("SECREV_MODEL")
    model = args.model or env_model or preset_model
    # Conservative standard rates (including announced January 2027 increase).
    # https://ai.google.dev/gemini-api/docs/pricing#gemini-3.8-flash
    prices = (1.50, 7.50) if provider == "gemini" and model == DEFAULT_GEMINI_MODEL else (0.0, 0.0)
    resume_raw = getattr(args, "resume_from", None) or os.environ.get("SECREV_RESUME_FROM")
    return RunConfig(
        workspace=workspace,
        out=out,
        budget=args.budget,
        model=model,
        model_explicit=args.model is not None or env_model is not None,
        base_url=args.base_url or os.environ.get("SECREV_BASE_URL", preset_base),
        api_key=api_key,
        max_iterations=args.max_iterations,
        max_wall_seconds=args.max_wall_seconds,
        max_tokens=args.max_tokens,
        price_in_per_mtok=_env_float("SECREV_PRICE_IN_PER_MTOK", prices[0]),
        price_out_per_mtok=_env_float("SECREV_PRICE_OUT_PER_MTOK", prices[1]),
        context_tokens=int(_env_float("SECREV_CONTEXT_TOKENS", 8192 if local_mode else 32768)),
        local_mode=local_mode,
        provider=provider,
        extra_headers=extra_headers,
        extra_body=_extra_body(),
        allow_paid=_env_bool("SECREV_ALLOW_PAID", False),
        rotation=parse_provider_rotation(),
        log_llm_payloads=bool(getattr(args, "log_llm_payloads", False)) or _env_bool("SECREV_LOG_LLM_PAYLOADS", False),
        resume_from=_resolve_resume_from(resume_raw) if resume_raw else None,
    )


def _resolve_resume_from(resume_raw: str) -> Path:
    """--resume-from takes the source run's output directory; report.checkpoint.jsonl
    is injected by the code (same constant stem as --out)."""
    resume_dir = Path(resume_raw).expanduser()
    if resume_dir.suffix:
        raise SystemExit(
            "config error: --resume-from is the source run's output directory; the code "
            f"reads {REPORT_BASENAME}.checkpoint.jsonl inside it"
        )
    return (resume_dir / f"{REPORT_BASENAME}.checkpoint.jsonl").resolve()
