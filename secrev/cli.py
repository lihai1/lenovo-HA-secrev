"""CLI entrypoint (ADR-0016, SPEC §5). Exit codes: 0 completed, 3 degraded, 2 config error."""

from __future__ import annotations

import argparse
import logging
import sys

from pydantic import ValidationError

from . import __version__
from .config import build_config, load_dotenv_file


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="secrev",
        description="Read-only LLM-agent security review of a codebase.",
    )
    p.add_argument("--workspace", required=True, help="path to the repository to review")
    p.add_argument("--out", required=True, help="markdown output path (json + trajectory alongside)")
    p.add_argument("--budget", required=True, type=float, help="USD hard cap for this run")
    p.add_argument("--model", default=None, help="default $SECREV_MODEL or provider preset default")
    p.add_argument("--base-url", default=None, help="default $SECREV_BASE_URL or provider preset default")
    p.add_argument(
        "--provider",
        default=None,
        choices=["local", "openrouter", "gemini"],
        help="provider mode (default $SECREV_PROVIDER_MODE or local; openrouter reads "
        "$OPENROUTER_API_KEY, gemini reads $GEMINI_API_KEY)",
    )
    p.add_argument("--max-iterations", type=int, default=30)
    p.add_argument("--max-wall-seconds", type=int, default=900)
    p.add_argument("--max-tokens", type=int, default=2048, help="per-call completion cap")
    p.add_argument(
        "--auto-select-model",
        action="store_true",
        help=(
            "auto-select a feasible local Ollama model using GPU/VRAM checks "
            "($SECREV_AUTO_SELECT_MODEL=1); local provider only"
        ),
    )
    p.add_argument("--version", action="version", version=f"secrev {__version__}")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_dotenv_file()  # .env in cwd is fallback-only; real environment wins
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        cfg = build_config(args)
    except (SystemExit, ValidationError) as e:
        if isinstance(e, ValidationError):
            print(f"config error: {e}", file=sys.stderr)
            return 2
        if e.code not in (0, None):
            print(e, file=sys.stderr)
            return 2
        raise
    from .local_runtime import LocalRuntimeError
    from .orchestrator import Orchestrator  # imported late: keeps --help cheap

    try:
        orchestrator = Orchestrator(cfg)
    except LocalRuntimeError as e:
        print(f"local runtime error: {e}", file=sys.stderr)
        return 2
    except SystemExit as e:
        print(e, file=sys.stderr)
        return 2
    result = orchestrator.run()
    return 0 if result.outcome == "completed" else 3


if __name__ == "__main__":
    raise SystemExit(main())
