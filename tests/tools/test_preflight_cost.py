"""Integration tests for the test-only preflight cost estimator."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.tools.preflight_cost import (
    build_estimate,
    estimate_vram,
    fixed_prompt_estimate,
    main,
    parse_args,
    scan_workspace,
)

ROOT = Path(__file__).parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "repos"


def test_fixed_prompt_estimate_pins_system_and_schema_overhead() -> None:
    fixed = fixed_prompt_estimate()
    assert fixed["tool_count"] == 11
    assert fixed["system_prompt_chars"] == 2676
    assert fixed["tool_schema_chars"] == 8581
    assert fixed["fixed_tokens_est"] == 3753


def test_scan_vuln_flask_app_reads_all_files_through_real_tool_formatting() -> None:
    scan = scan_workspace(FIXTURES / "vuln-flask-app")
    assert scan["files_listed"] == 3
    assert scan["files_read"] == 3
    assert scan["read_calls"] == 3
    assert scan["rejected_files"] == []
    assert scan["content_bytes_listed"] == 1398
    assert scan["lines_read"] == 51
    assert scan["tool_output_chars"] == 2137
    assert scan["tool_output_tokens_est"] == 713
    assert {f["path"] for f in scan["per_file"]} == {"README.md", "app.py", "requirements.txt"}


def test_scan_adversarial_repo_accounts_for_large_file_and_binary_rejection() -> None:
    scan = scan_workspace(FIXTURES / "adversarial-repo")
    assert scan["files_listed"] == 4
    assert scan["files_read"] == 3
    assert scan["read_calls"] == 12
    assert scan["lines_read"] == 2018
    assert scan["tool_output_tokens_est"] == 33113
    assert scan["rejected_files"][0]["path"] == "blob.bin"
    assert scan["rejected_files"][0]["error_kind"] == "path_rejected"


def test_vram_qwen3_4b_32k_is_tight_on_empty_8gb_and_impossible_with_current_free_memory() -> None:
    empty_gpu = estimate_vram("qwen3:4b", context_tokens=32_768, gpu_vram_mib=8192)
    assert empty_gpu["kv_cache_mib"] == 4608.0
    assert empty_gpu["weights_mib"] == pytest.approx(2381.6, abs=0.2)
    assert empty_gpu["total_required_mib"] == pytest.approx(7757.6, abs=0.2)
    assert empty_gpu["status"] == "fits_tight"

    current_gpu = estimate_vram("qwen3:4b", context_tokens=32_768, gpu_vram_mib=8192, gpu_free_mib=5448)
    assert current_gpu["status"] == "does_not_fit"
    assert current_gpu["headroom_mib"] == pytest.approx(-2309.6, abs=0.2)
    assert current_gpu["recommended_context_tokens"] == 8192


def test_vram_qwen3_4b_8k_context_fits_current_free_memory() -> None:
    estimate = estimate_vram("qwen3:4b", context_tokens=8192, gpu_vram_mib=8192, gpu_free_mib=5448)
    assert estimate["kv_cache_mib"] == 1152.0
    assert estimate["status"] == "fits"
    assert estimate["headroom_mib"] == pytest.approx(1146.4, abs=0.2)


def test_build_estimate_combines_context_cost_and_recommendations() -> None:
    args = parse_args(
        [
            "--workspace",
            str(FIXTURES / "adversarial-repo"),
            "--gpu-free-mib",
            "5448",
            "--max-iterations",
            "10",
            "--price-in-per-mtok",
            "1.0",
            "--price-out-per-mtok",
            "2.0",
        ]
    )
    est = build_estimate(args)
    assert est["context"]["fits_orchestrator_guard"] is False
    assert est["vram"]["status"] == "does_not_fit"
    assert est["token_cost_projection"]["typical_total_cost_usd"] > 0
    assert any("OLLAMA_CONTEXT_LENGTH=8192" in r for r in est["recommendation"])
    assert any("context guard" in r for r in est["recommendation"])


def test_cli_json_output_is_machine_readable(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(
        [
            "--workspace",
            str(FIXTURES / "boring-lib"),
            "--gpu-free-mib",
            "5448",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["estimate_version"] == 1
    assert payload["workspace_scan"]["files_read"] == 2
    assert payload["vram"]["model"] == "qwen3:4b"
    assert payload["context"]["fits_orchestrator_guard"] is True
