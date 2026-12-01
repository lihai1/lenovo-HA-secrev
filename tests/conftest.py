"""Shared pytest config: --llm=fake|local|openrouter|gemini selects the integration mode (ADR-0010)."""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--llm", choices=["fake", "local", "openrouter", "gemini"], default="fake")
    parser.addoption(
        "--secrev-out-dir",
        action="store",
        default=None,
        help="root directory for integration-test artifacts (default: tests/output)",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "live: requires a real endpoint — Ollama (local) OpenRouter, or Gemini")
    from secrev.config import load_dotenv_file

    load_dotenv_file()  # same fallback-only .env behavior as the CLI
