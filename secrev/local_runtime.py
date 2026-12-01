"""Local Ollama runtime feasibility detection.

The orchestrator uses this module only when local mode is enabled. It keeps the
real runtime honest: a local run must have an NVIDIA GPU, a fitting installed
model, and enough free VRAM that Ollama is unlikely to fall back to CPU offload.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

import httpx

MIB = 1024 * 1024
logger = logging.getLogger(__name__)
DEFAULT_RUNTIME_OVERHEAD_MIB = 768
DEFAULT_SAFETY_RESERVE_MIB = 512
FASTEST_FIRST_CANDIDATES = (
    "qwen3:4b-instruct-secrev",
    "qwen3:4b-instruct",
    "qwen3:4b-secrev",
    "qwen3:4b",
    "qwen3:8b",
)


class LocalRuntimeError(RuntimeError):
    """Raised when local mode cannot honestly claim a feasible GPU runtime."""


@dataclass(frozen=True)
class ModelSpec:
    name: str
    layers: int
    kv_heads: int
    head_dim: int
    weight_bytes: int
    native_context_tokens: int
    quantization: str


# weight_bytes are the exact local Ollama GGUF blob sizes. Runtime memory is still an
# estimate: CUDA/llama.cpp adds non-weight buffers and may choose partial CPU offload.
_QWEN3_4B_SPEC = ModelSpec(
    name="qwen3:4b",
    layers=36,
    kv_heads=8,
    head_dim=128,
    weight_bytes=2_497_280_480,
    native_context_tokens=32_768,
    quantization="Q4_K_M",
)

MODEL_SPECS = {
    "qwen3:4b-instruct-secrev": replace(_QWEN3_4B_SPEC, name="qwen3:4b-instruct-secrev"),
    "qwen3:4b-instruct": replace(_QWEN3_4B_SPEC, name="qwen3:4b-instruct"),
    "qwen3:4b-secrev": replace(_QWEN3_4B_SPEC, name="qwen3:4b-secrev"),
    "qwen3:4b": _QWEN3_4B_SPEC,
    "qwen3:8b": ModelSpec(
        name="qwen3:8b",
        layers=36,
        kv_heads=8,
        head_dim=128,
        weight_bytes=5_225_374_496,
        native_context_tokens=32_768,
        quantization="Q4_K_M",
    ),
}


@dataclass(frozen=True)
class GpuState:
    name: str
    memory_total_mib: int
    memory_free_mib: int
    utilization_percent: int | None


@dataclass(frozen=True)
class ModelMemoryRequirement:
    model: str
    context_tokens: int
    weights_mib: float
    kv_cache_mib: float
    runtime_overhead_mib: int
    total_required_mib: float
    kv_bytes_per_token: int


@dataclass(frozen=True)
class LocalRuntimePlan:
    model: str
    context_tokens: int
    gpu_name: str
    gpu_total_mib: int
    gpu_free_mib: int
    required_mib: float
    headroom_mib: float
    safety_reserve_mib: int
    installed_models: list[str]
    candidate_statuses: dict[str, str]
    ollama_version: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _nvidia_smi_executable() -> str:
    if os.path.exists("/dev/dxg"):
        windows_smi = shutil.which("nvidia-smi.exe")
        if windows_smi:
            return windows_smi
        system32_smi = Path("/mnt/c/Windows/System32/nvidia-smi.exe")
        if system32_smi.exists():
            return str(system32_smi)
    return "nvidia-smi"


def _parse_int(value: str) -> int | None:
    value = value.strip()
    if not value or value.upper() == "N/A":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def query_nvidia_gpus(timeout_seconds: float = 3.0) -> list[GpuState]:
    """Return host NVIDIA GPU states, or raise LocalRuntimeError if unavailable."""
    cmd = [
        _nvidia_smi_executable(),
        "--query-gpu=name,memory.total,memory.free,utilization.gpu",
        "--format=csv,noheader,nounits",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_seconds, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        raise LocalRuntimeError("nvidia-smi is unavailable; local mode requires a visible NVIDIA GPU") from e
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise LocalRuntimeError(f"nvidia-smi failed: {detail}")
    gpus: list[GpuState] = []
    for line in proc.stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        total = _parse_int(parts[1])
        free = _parse_int(parts[2])
        if total is None or free is None:
            continue
        gpus.append(
            GpuState(
                name=parts[0],
                memory_total_mib=total,
                memory_free_mib=free,
                utilization_percent=_parse_int(parts[3]),
            )
        )
    if not gpus:
        raise LocalRuntimeError("nvidia-smi reported no usable NVIDIA GPU")
    return gpus


def query_gpu_utilization(timeout_seconds: float = 2.0) -> list[int | None]:
    """Return per-GPU utilization percentages; None means the driver reported N/A."""
    cmd = [_nvidia_smi_executable(), "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_seconds, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    return [_parse_int(line) for line in proc.stdout.splitlines() if line.strip()]


def ollama_api_root(base_url: str) -> str:
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")]
    return root


def _ollama_json(base_url: str, path: str, timeout_seconds: float = 3.0) -> dict[str, Any]:
    url = f"{ollama_api_root(base_url)}{path}"
    try:
        response = httpx.get(url, timeout=timeout_seconds)
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError) as e:
        raise LocalRuntimeError(f"Ollama API {url} is unavailable: {e}") from e
    if not isinstance(data, dict):
        raise LocalRuntimeError(f"Ollama API {url} returned an unexpected payload")
    return data


def list_ollama_models(base_url: str, timeout_seconds: float = 3.0) -> list[str]:
    data = _ollama_json(base_url, "/api/tags", timeout_seconds)
    models = data.get("models", [])
    names = []
    if isinstance(models, list):
        for item in models:
            if isinstance(item, dict):
                name = item.get("name") or item.get("model")
                if isinstance(name, str) and name:
                    names.append(name)
    return sorted(set(names))


def memory_requirement(
    model: str,
    context_tokens: int,
    runtime_overhead_mib: int = DEFAULT_RUNTIME_OVERHEAD_MIB,
    kv_dtype_bytes: int = 2,
) -> ModelMemoryRequirement:
    if model not in MODEL_SPECS:
        known = ", ".join(sorted(MODEL_SPECS))
        raise LocalRuntimeError(f"no VRAM model data for {model!r}; supported local models: {known}")
    spec = MODEL_SPECS[model]
    kv_bytes_per_token = spec.layers * 2 * spec.kv_heads * spec.head_dim * kv_dtype_bytes
    weights_mib = spec.weight_bytes / MIB
    kv_mib = kv_bytes_per_token * context_tokens / MIB
    return ModelMemoryRequirement(
        model=model,
        context_tokens=context_tokens,
        weights_mib=weights_mib,
        kv_cache_mib=kv_mib,
        runtime_overhead_mib=runtime_overhead_mib,
        total_required_mib=weights_mib + kv_mib + runtime_overhead_mib,
        kv_bytes_per_token=kv_bytes_per_token,
    )


def plan_local_runtime(
    base_url: str,
    context_tokens: int,
    requested_model: str | None = None,
    runtime_overhead_mib: int = DEFAULT_RUNTIME_OVERHEAD_MIB,
    safety_reserve_mib: int = DEFAULT_SAFETY_RESERVE_MIB,
) -> LocalRuntimePlan:
    """Select the fastest installed model that fits the first GPU with reserve."""
    logger.info("Checking NVIDIA GPU availability and free VRAM")
    gpu = query_nvidia_gpus()[0]
    logger.info(
        "GPU detected: name=%s free=%dMiB total=%dMiB; querying installed Ollama models",
        gpu.name,
        gpu.memory_free_mib,
        gpu.memory_total_mib,
    )
    installed = list_ollama_models(base_url)
    try:
        version_data = _ollama_json(base_url, "/api/version")
        ollama_version = str(version_data.get("version") or "unknown")
    except LocalRuntimeError:
        ollama_version = "unknown"
    if requested_model:
        if requested_model not in installed:
            available = ", ".join(installed) or "none"
            raise LocalRuntimeError(
                f"requested local model {requested_model!r} is not installed; installed: {available}"
            )
        candidates = [requested_model]
    else:
        candidates = [name for name in FASTEST_FIRST_CANDIDATES if name in installed]
    if not candidates:
        raise LocalRuntimeError(
            "no supported local model is installed; run `docker exec ollama ollama pull qwen3:4b` "
            f"(installed: {', '.join(installed) or 'none'})"
        )

    try:
        ps_data = _ollama_json(base_url, "/api/ps")
        ps_models = ps_data.get("models", [])
    except LocalRuntimeError:
        ps_models = []
    running = {}
    if isinstance(ps_models, list):
        for item in ps_models:
            if isinstance(item, dict):
                name = item.get("model") or item.get("name")
                if isinstance(name, str):
                    running[name] = item

    statuses: dict[str, str] = {}
    for model in candidates:
        requirement = memory_requirement(model, context_tokens, runtime_overhead_mib)
        reusable_vram_mib = 0.0
        running_item = running.get(model)
        if running_item is not None:
            reusable_vram_mib = int(running_item.get("size_vram") or 0) / MIB
        effective_free_mib = gpu.memory_free_mib + reusable_vram_mib
        headroom = effective_free_mib - requirement.total_required_mib
        if headroom >= safety_reserve_mib:
            statuses[model] = "selected"
            logger.info(
                "GPU runtime selected: model=%s context=%d required=%.0fMiB headroom=%.0fMiB Ollama=%s",
                model,
                context_tokens,
                requirement.total_required_mib,
                headroom,
                ollama_version,
            )
            return LocalRuntimePlan(
                model=model,
                context_tokens=context_tokens,
                gpu_name=gpu.name,
                gpu_total_mib=gpu.memory_total_mib,
                gpu_free_mib=gpu.memory_free_mib,
                required_mib=round(requirement.total_required_mib, 1),
                headroom_mib=round(headroom, 1),
                safety_reserve_mib=safety_reserve_mib,
                installed_models=installed,
                candidate_statuses=statuses,
                ollama_version=ollama_version,
            )
        statuses[model] = f"insufficient_vram_headroom_{headroom:.1f}_mib"

    details = "; ".join(f"{model}: {status}" for model, status in statuses.items())
    raise LocalRuntimeError(
        f"no installed local model fits {gpu.memory_free_mib} MiB free VRAM at context {context_tokens} "
        f"with {safety_reserve_mib} MiB safety reserve ({details})"
    )


def running_model_residency(base_url: str, model: str, timeout_seconds: float = 3.0) -> dict[str, Any]:
    """Return Ollama /api/ps memory residency for a model after inference."""
    data = _ollama_json(base_url, "/api/ps", timeout_seconds)
    models = data.get("models", [])
    if not isinstance(models, list):
        return {"loaded": False, "model": model, "error": "unexpected /api/ps payload"}
    for item in models:
        if not isinstance(item, dict):
            continue
        name = item.get("model") or item.get("name")
        if name != model:
            continue
        size = int(item.get("size") or 0)
        size_vram = int(item.get("size_vram") or 0)
        return {
            "loaded": True,
            "model": model,
            "size_bytes": size,
            "size_vram_bytes": size_vram,
            "size_vram_mib": round(size_vram / MIB, 1),
            "vram_ratio": (size_vram / size) if size else 0.0,
            "raw": {k: v for k, v in item.items() if k != "details"},
        }
    return {"loaded": False, "model": model, "size_bytes": 0, "size_vram_bytes": 0, "vram_ratio": 0.0}
