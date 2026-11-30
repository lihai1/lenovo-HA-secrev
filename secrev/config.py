"""Run configuration: CLI args + environment resolution."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, Field


class RunConfig(BaseModel):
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


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as e:
        raise SystemExit(f"config error: {name} must be a number, got {raw!r}") from e


def build_config(args: argparse.Namespace) -> RunConfig:  # noqa: F821
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        raise SystemExit(f"config error: --workspace {workspace} is not a directory")
    out = Path(args.out).expanduser()
    if out.parent and not out.parent.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
    return RunConfig(
        workspace=workspace,
        out=out,
        budget=args.budget,
        model=args.model or os.environ.get("SECREV_MODEL", "qwen3:8b"),
        base_url=args.base_url or os.environ.get("SECREV_BASE_URL", "http://localhost:11434/v1"),
        api_key=os.environ.get("SECREV_API_KEY"),
        max_iterations=args.max_iterations,
        max_wall_seconds=args.max_wall_seconds,
        max_tokens=args.max_tokens,
        price_in_per_mtok=_env_float("SECREV_PRICE_IN_PER_MTOK", 0.0),
        price_out_per_mtok=_env_float("SECREV_PRICE_OUT_PER_MTOK", 0.0),
        context_tokens=int(_env_float("SECREV_CONTEXT_TOKENS", 32768)),
    )
