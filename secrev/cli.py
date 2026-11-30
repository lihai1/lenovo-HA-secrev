"""CLI entrypoint (ADR-0016, SPEC §5). Exit codes: 0 completed, 3 degraded, 2 config error."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .config import build_config


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="secrev",
        description="Read-only LLM-agent security review of a codebase.",
    )
    p.add_argument("--workspace", required=True, help="path to the repository to review")
    p.add_argument("--out", required=True, help="markdown output path (json + trajectory alongside)")
    p.add_argument("--budget", required=True, type=float, help="USD hard cap for this run")
    p.add_argument("--model", default=None, help="default $SECREV_MODEL or qwen3:8b")
    p.add_argument("--base-url", default=None, help="default $SECREV_BASE_URL or http://localhost:11434/v1")
    p.add_argument("--max-iterations", type=int, default=30)
    p.add_argument("--max-wall-seconds", type=int, default=900)
    p.add_argument("--max-tokens", type=int, default=2048, help="per-call completion cap")
    p.add_argument("--version", action="version", version=f"secrev {__version__}")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        cfg = build_config(args)
    except SystemExit as e:
        if e.code not in (0, None):
            print(e, file=sys.stderr)
            return 2
        raise
    from .orchestrator import Orchestrator  # imported late: keeps --help cheap

    result = Orchestrator(cfg).run()
    return 0 if result.outcome == "completed" else 3


if __name__ == "__main__":
    raise SystemExit(main())
