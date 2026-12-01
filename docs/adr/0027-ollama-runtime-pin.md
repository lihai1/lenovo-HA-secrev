# ADR-0027: Pin the local GPU runtime to Ollama 0.33.3 with cuda_v12

Status: Accepted (user decision, 2026-12-01).

## Context

The mutable `ollama/ollama:latest` tag moved to 0.40.19. On this WSL2 GTX 1080
setup, 0.40.19 timed out during CUDA/Vulkan GPU discovery and fell back to CPU-only
inference, making the strict GPU integration assertions impossible. The previously
validated 0.33.3 image does discover the GPU when the CUDA v12 backend is selected
explicitly.

## Decision

- `make ollama` / `make test-live` use `ollama/ollama:0.33.3` by default rather than
  `latest`.
- The managed container sets `OLLAMA_LLM_LIBRARY=cuda_v12` by default. The variable
  remains overridable for future hardware/image validation.
- The existing 15m load timeout, no-mmap custom model, 8k context, and strict GPU
  residency/utilization assertions are unchanged.

Rejected alternatives: continuing to track `latest` (unrepeatable and CPU-only in the
measured environment), upgrading without a passing GPU validation, and weakening the
GPU assertions to accept CPU inference.

## Consequences

The local runtime is repeatable on this machine, but it is pinned to an older Ollama
release. Future upgrades must be validated explicitly rather than pulled incidentally.
