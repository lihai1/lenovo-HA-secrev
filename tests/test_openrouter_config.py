"""OpenRouter provider preset: config resolution (ADR-0018). No network."""

from __future__ import annotations

import argparse
import os

import pytest

from secrev.config import (
    DEFAULT_LOCAL_MODEL,
    DEFAULT_OPENROUTER_MODEL,
    OPENROUTER_BASE_URL,
    build_config,
    load_dotenv_file,
)


def ns(**over: object) -> argparse.Namespace:
    base: dict[str, object] = {
        "workspace": "tests/fixtures/repos/vuln-flask-app",
        "out": "out/run",
        "budget": 1.0,
        "model": None,
        "base_url": None,
        "provider": None,
        "max_iterations": 30,
        "max_wall_seconds": 900,
        "max_tokens": 2048,
        "auto_select_model": False,
    }
    base.update(over)
    return argparse.Namespace(**base)


def test_local_preset_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECREV_PROVIDER_MODE", raising=False)
    monkeypatch.delenv("SECREV_MODEL", raising=False)
    cfg = build_config(ns())
    assert cfg.provider == "local"
    assert cfg.model == DEFAULT_LOCAL_MODEL
    assert cfg.base_url == "http://localhost:11434/v1"
    assert cfg.api_key is None


def test_openrouter_preset_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.delenv("SECREV_MODEL", raising=False)
    monkeypatch.delenv("SECREV_BASE_URL", raising=False)
    cfg = build_config(ns(provider="openrouter"))
    assert cfg.provider == "openrouter"
    assert cfg.model == DEFAULT_OPENROUTER_MODEL
    assert cfg.base_url == OPENROUTER_BASE_URL
    assert cfg.api_key == "sk-or-test"


def test_openrouter_key_from_env_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="OPENROUTER_API_KEY"):
        build_config(ns(provider="openrouter"))


def test_openrouter_model_and_base_url_overridable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("SECREV_MODEL", "some/other-model:free")
    cfg = build_config(ns(provider="openrouter", model="meta-llama/x:free", base_url="https://proxy/v1"))
    assert cfg.model == "meta-llama/x:free"  # CLI wins over env
    assert cfg.base_url == "https://proxy/v1"


def test_openrouter_env_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECREV_PROVIDER_MODE", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert build_config(ns()).provider == "openrouter"


def test_unknown_provider_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit, match="unknown provider"):
        build_config(ns(provider="anthropic"))


def test_openrouter_optional_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("SECREV_HTTP_REFERER", "https://example.com/repo")
    monkeypatch.setenv("SECREV_X_TITLE", "secrev")
    cfg = build_config(ns(provider="openrouter"))
    assert cfg.extra_headers == {"HTTP-Referer": "https://example.com/repo", "X-Title": "secrev"}


def test_openrouter_headers_absent_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.delenv("SECREV_HTTP_REFERER", raising=False)
    monkeypatch.delenv("SECREV_X_TITLE", raising=False)
    assert build_config(ns(provider="openrouter")).extra_headers == {}


def test_extra_body_sampling_params(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("SECREV_TEMPERATURE", "0.2")
    monkeypatch.setenv("SECREV_TOP_P", "0.9")
    monkeypatch.setenv("SECREV_REASONING", '{"effort": "low"}')
    monkeypatch.setenv("SECREV_RESPONSE_FORMAT", '{"type": "json_object"}')
    cfg = build_config(ns(provider="openrouter"))
    assert cfg.extra_body == {
        "temperature": 0.2,
        "top_p": 0.9,
        "reasoning": {"effort": "low"},
        "response_format": {"type": "json_object"},
    }


def test_extra_body_invalid_json_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("SECREV_REASONING", "not-json")
    with pytest.raises(SystemExit, match="SECREV_REASONING"):
        build_config(ns(provider="openrouter"))


def test_allow_paid_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("SECREV_ALLOW_PAID", "1")
    assert build_config(ns(provider="openrouter")).allow_paid is True


def test_log_llm_payloads_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.delenv("SECREV_LOG_LLM_PAYLOADS", raising=False)
    assert build_config(ns(provider="openrouter")).log_llm_payloads is False


def test_log_llm_payloads_cli_or_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.delenv("SECREV_LOG_LLM_PAYLOADS", raising=False)
    assert build_config(ns(provider="openrouter", log_llm_payloads=True)).log_llm_payloads is True
    monkeypatch.setenv("SECREV_LOG_LLM_PAYLOADS", "1")
    assert build_config(ns(provider="openrouter")).log_llm_payloads is True


def test_auto_select_model_env_enables_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECREV_PROVIDER_MODE", raising=False)
    monkeypatch.setenv("SECREV_AUTO_SELECT_MODEL", "1")
    assert build_config(ns()).local_mode is True


def test_auto_select_model_rejected_with_openrouter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    with pytest.raises(SystemExit, match="auto-select-model"):
        build_config(ns(provider="openrouter", auto_select_model=True))


# --- .env fallback loader ------------------------------------------------------


def test_dotenv_loaded_when_var_unset(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.delenv("TEST_DOTENV_KEY", raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text("TEST_DOTENV_KEY=from-file\n# comment\n\nexport TEST_DOTENV_2='quoted'\n")
    monkeypatch.delenv("TEST_DOTENV_2", raising=False)
    load_dotenv_file(dotenv)
    assert os.environ["TEST_DOTENV_KEY"] == "from-file"
    assert os.environ["TEST_DOTENV_2"] == "quoted"


def test_dotenv_never_overrides_real_environment(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("TEST_DOTENV_KEY", "from-env")
    dotenv = tmp_path / ".env"
    dotenv.write_text("TEST_DOTENV_KEY=from-file\n")
    load_dotenv_file(dotenv)
    assert os.environ["TEST_DOTENV_KEY"] == "from-env"


def test_dotenv_missing_file_is_noop(tmp_path) -> None:
    load_dotenv_file(tmp_path / "does-not-exist")  # no error


def test_build_fallback_chain_dedupes_and_appends_catchall() -> None:
    from secrev.config import CATCH_ALL_FREE_MODEL, build_fallback_chain

    chain = build_fallback_chain(["a:free", "b:free"], ["b:free", "c:free"])
    assert chain == ["a:free", "b:free", "c:free", CATCH_ALL_FREE_MODEL]


def test_build_fallback_chain_empty_inputs_still_has_catchall() -> None:
    from secrev.config import CATCH_ALL_FREE_MODEL, build_fallback_chain

    assert build_fallback_chain([], []) == [CATCH_ALL_FREE_MODEL]


def test_parse_preferred_free_models_env_override(monkeypatch) -> None:
    from secrev.config import DEFAULT_PREFERRED_FREE_MODELS, parse_preferred_free_models

    monkeypatch.delenv("OPENROUTER_PREFERRED_FREE_MODELS", raising=False)
    assert parse_preferred_free_models() == list(DEFAULT_PREFERRED_FREE_MODELS)
    monkeypatch.setenv("OPENROUTER_PREFERRED_FREE_MODELS", " x:free , y:free,")
    assert parse_preferred_free_models() == ["x:free", "y:free"]
