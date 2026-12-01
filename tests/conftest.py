"""Shared pytest config: --llm=fake|local|openrouter selects the integration mode (ADR-0010)."""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--llm", choices=["fake", "local", "openrouter"], default="fake")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "live: requires a real endpoint — Ollama (local) or OpenRouter")
    from secrev.config import load_dotenv_file

    load_dotenv_file()  # same fallback-only .env behavior as the CLI
