"""Gemini integration configuration uses the same resolution as the CLI."""

import math
import os
from pathlib import Path

from secrev.cli import parse_args
from secrev.config import RunConfig, build_config


def gemini_test_config(workspace: Path, out_dir: Path, budget: float = 1.0) -> RunConfig:
    """Select Gemini explicitly; out_dir is the CLI output directory (stem injected)."""
    args = parse_args(
        [
            "--provider",
            "gemini",
            "--workspace",
            str(workspace),
            "--out",
            str(out_dir),
            "--budget",
            str(budget),
            "--max-iterations",
            "30",
            "--max-wall-seconds",
            "300",
            "--max-tokens",
            "2048",
        ]
    )
    cfg = build_config(args)
    # A live paid test must not silently turn an absent rate into a zero-dollar bill.
    if cfg.price_in_per_mtok <= 0 or cfg.price_out_per_mtok <= 0:
        raise SystemExit(
            "Gemini live tests require positive SECREV_PRICE_IN_PER_MTOK and "
            "SECREV_PRICE_OUT_PER_MTOK for the selected model; no request dispatched"
        )
    return cfg


def gemini_suite_budget() -> float:
    """Allow a smaller rerun ceiling without raising the agreed $1 total limit."""
    amount = float(os.environ.get("SECREV_TEST_BUDGET", "1.0"))
    if not math.isfinite(amount) or not 0 < amount <= 1:
        raise SystemExit("SECREV_TEST_BUDGET must be finite, positive and at most $1")
    return amount
