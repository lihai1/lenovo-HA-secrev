"""Unit tests for local-mode GPU/model feasibility planning."""

from __future__ import annotations

import pytest

from secrev.local_runtime import (
    GpuState,
    LocalRuntimeError,
    memory_requirement,
    plan_local_runtime,
    running_model_residency,
)


def gpu(free: int = 6000) -> GpuState:
    return GpuState(name="NVIDIA GeForce GTX 1080", memory_total_mib=8192, memory_free_mib=free, utilization_percent=0)


def test_memory_requirement_qwen3_4b_at_8k() -> None:
    req = memory_requirement("qwen3:4b", 8192)
    assert req.kv_bytes_per_token == 147_456
    assert req.kv_cache_mib == pytest.approx(1152.0)
    assert req.total_required_mib == pytest.approx(4301.6, abs=0.2)


def test_planner_prefers_fastest_fitting_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("secrev.local_runtime.query_nvidia_gpus", lambda: [gpu(7600)])
    monkeypatch.setattr("secrev.local_runtime.list_ollama_models", lambda base_url: ["qwen3:4b", "qwen3:8b"])
    plan = plan_local_runtime("http://localhost:11434/v1", 8192)
    assert plan.model == "qwen3:4b"
    assert plan.headroom_mib >= 512


def test_planner_prefers_nommap_custom_4b(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("secrev.local_runtime.query_nvidia_gpus", lambda: [gpu(7600)])
    monkeypatch.setattr(
        "secrev.local_runtime.list_ollama_models",
        lambda base_url: ["qwen3:4b-instruct-secrev", "qwen3:4b-instruct", "qwen3:4b", "qwen3:8b"],
    )
    plan = plan_local_runtime("http://localhost:11434/v1", 8192)
    assert plan.model == "qwen3:4b-instruct-secrev"
    assert plan.required_mib == pytest.approx(4301.6, abs=0.2)


def test_planner_uses_8b_when_4b_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("secrev.local_runtime.query_nvidia_gpus", lambda: [gpu(8192)])
    monkeypatch.setattr("secrev.local_runtime.list_ollama_models", lambda base_url: ["qwen3:8b"])
    plan = plan_local_runtime("http://localhost:11434/v1", 8192)
    assert plan.model == "qwen3:8b"


def test_planner_does_not_double_count_already_loaded_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("secrev.local_runtime.query_nvidia_gpus", lambda: [gpu(1100)])
    monkeypatch.setattr("secrev.local_runtime.list_ollama_models", lambda base_url: ["qwen3:4b-instruct-secrev"])

    def fake_api(base_url: str, path: str, timeout_seconds: float = 3.0) -> dict:
        if path == "/api/ps":
            return {
                "models": [{"model": "qwen3:4b-instruct-secrev", "size": 4_000_000_000, "size_vram": 4_000_000_000}]
            }
        if path == "/api/version":
            return {"version": "test"}
        raise AssertionError(path)

    monkeypatch.setattr("secrev.local_runtime._ollama_json", fake_api)
    plan = plan_local_runtime("http://localhost:11434/v1", 8192)
    assert plan.model == "qwen3:4b-instruct-secrev"


def test_planner_fails_loudly_when_nothing_fits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("secrev.local_runtime.query_nvidia_gpus", lambda: [gpu(1000)])
    monkeypatch.setattr("secrev.local_runtime.list_ollama_models", lambda base_url: ["qwen3:4b"])
    with pytest.raises(LocalRuntimeError, match="no installed local model fits"):
        plan_local_runtime("http://localhost:11434/v1", 8192)


def test_requested_model_must_be_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("secrev.local_runtime.query_nvidia_gpus", lambda: [gpu()])
    monkeypatch.setattr("secrev.local_runtime.list_ollama_models", lambda base_url: ["qwen3:4b"])
    with pytest.raises(LocalRuntimeError, match="not installed"):
        plan_local_runtime("http://localhost:11434/v1", 8192, requested_model="qwen3:8b")


def test_running_model_residency_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "secrev.local_runtime._ollama_json",
        lambda base_url, path, timeout_seconds=3.0: {
            "models": [{"model": "qwen3:4b", "size": 4_000_000_000, "size_vram": 3_000_000_000}]
        },
    )
    residency = running_model_residency("http://localhost:11434/v1", "qwen3:4b")
    assert residency["loaded"] is True
    assert residency["vram_ratio"] == pytest.approx(0.75)


def test_orchestrator_local_mode_autoselects_model(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from secrev.config import RunConfig
    from secrev.local_runtime import LocalRuntimePlan
    from secrev.orchestrator import Orchestrator

    plan = LocalRuntimePlan(
        model="qwen3:4b",
        context_tokens=8192,
        gpu_name="GPU",
        gpu_total_mib=8192,
        gpu_free_mib=6000,
        required_mib=4301.6,
        headroom_mib=1698.4,
        safety_reserve_mib=512,
        installed_models=["qwen3:4b"],
        candidate_statuses={"qwen3:4b": "selected"},
        ollama_version="test",
    )
    monkeypatch.setattr("secrev.orchestrator.plan_local_runtime", lambda *args, **kwargs: plan)
    workspace = tmp_path / "repo"
    workspace.mkdir()
    cfg = RunConfig(
        workspace=workspace,
        out=tmp_path / "report.md",
        budget=1.0,
        model="qwen3:8b",
        model_explicit=False,
        base_url="http://localhost:11434/v1",
        api_key=None,
        max_iterations=1,
        max_wall_seconds=10,
        max_tokens=128,
        price_in_per_mtok=0.0,
        price_out_per_mtok=0.0,
        context_tokens=8192,
        local_mode=True,
    )
    orch = Orchestrator(cfg)
    assert orch.cfg.model == "qwen3:4b"
    assert orch.local_plan == plan
