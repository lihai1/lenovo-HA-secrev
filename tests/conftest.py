"""Shared pytest config: --llm=fake|live selects the integration mode (ADR-0010)."""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--llm", choices=["fake", "live"], default="fake")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "live: requires a running Ollama endpoint")
