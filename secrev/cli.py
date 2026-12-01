"""CLI entrypoint (ADR-0016, SPEC §5). Exit codes: 0 completed, 3 degraded, 2 config error."""

from __future__ import annotations

import argparse
import logging

from pydantic import ValidationError

from . import __version__
from .config import build_config, load_dotenv_file

log = logging.getLogger("secrev.cli")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="secrev",
        description="Read-only LLM-agent security review of a codebase.",
    )
    p.add_argument("--workspace", required=True, help="path to the repository to review")
    p.add_argument(
        "--out",
        required=True,
        help="output directory; artifacts are written inside it as report.md, report.json, "
        "report.trajectory.jsonl, report.trajectory.json and report.checkpoint.jsonl",
    )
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
    p.add_argument(
        "--log-llm-payloads",
        action="store_true",
        help=(
            "log full model request/response payloads ($SECREV_LOG_LLM_PAYLOADS=1); "
            "may expose repository secrets — local diagnostics only"
        ),
    )
    p.add_argument(
        "--resume-from",
        default=None,
        help="source run's output directory; the code reads report.checkpoint.jsonl inside it "
        "and writes a new linked artifact set ($SECREV_RESUME_FROM)",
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
            log.error("config error: %s", e)
            return 2
        if e.code not in (0, None):
            log.error("%s", e)
            return 2
        raise
    from .local_runtime import LocalRuntimeError
    from .orchestrator import Orchestrator  # imported late: keeps --help cheap

    try:
        orchestrator = Orchestrator(cfg)
    except LocalRuntimeError as e:
        log.error("local runtime error: %s", e)
        return 2
    except SystemExit as e:
        log.error("%s", e)
        return 2
    try:
        result = orchestrator.run()
    except ValueError as e:
        # Checkpoint compatibility/lineage validation happens before inference and
        # before any resumed output artifact is created.
        log.error("config error: %s", e)
        return 2
    return 0 if result.outcome == "completed" else 3


if __name__ == "__main__":
    raise SystemExit(main())
