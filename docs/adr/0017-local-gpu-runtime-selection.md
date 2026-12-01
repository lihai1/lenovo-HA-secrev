# ADR-0017: Local GPU runtime selection and live integration evidence

**Status:** Accepted

## Options considered

- **Fixed 8192-token local context** (chosen) — start Ollama with
  `OLLAMA_CONTEXT_LENGTH=8192` and use the same client-side guard. qwen3:4b fits the
  measured 8 GB GTX 1080 with useful headroom. Simple and compatible with the existing
  OpenAI-compatible `/v1` provider.
- Dynamic per-request `num_ctx` through Ollama's native `/api/chat` — more flexible, but
  `/v1` does not reliably support `num_ctx`; requires a second provider and more testing.
- 32k context — desirable for larger repos, but qwen3:4b fp16 KV at 32k is estimated at
  ~7.8 GiB before a safety reserve and is not a robust fit on this 8 GB GPU.

## Decision

Local mode is enabled by `--auto-select-model` or `SECREV_AUTO_SELECT_MODEL=1`
(renamed from `--local`/`SECREV_LOCAL` when the OpenRouter provider preset landed,
to avoid a name collision with `--provider local`). In local mode the orchestrator
plans the runtime before the first inference call:

1. query host NVIDIA state with `nvidia-smi`;
2. query installed Ollama models with `/api/tags`;
3. consider `qwen3:4b` first, then `qwen3:8b` (“fastest that fits”);
4. require the estimated model + 8k KV cache + runtime overhead to fit free VRAM with a
   512 MiB safety reserve;
5. honor an explicitly supplied `--model`/`SECREV_MODEL`, but still validate it;
6. fail loudly if no feasible GPU runtime exists rather than silently accepting CPU offload.

`make ollama` owns the Docker runtime lifecycle. It uses `ollama/ollama:latest` when already
pulled locally (pulling only if missing), recreates an incompatible ephemeral `ollama`
container while preserving the model volume, requires `--gpus all`, and sets
`OLLAMA_CONTEXT_LENGTH=8192`. `make test-live` depends on this target.

Live integration evidence is deliberately strict: all four fixture repositories must finish
within 300 seconds each, write final report/trajectory files, and not stop with
`context_overflow`. GPU use is accepted only when Ollama `/api/ps` reports majority VRAM
residency (`size_vram/size >= 0.5`) and at least three host `nvidia-smi` utilization samples
during inference are at least 20%. Report quality is a separate concern; these tests prove
runtime feasibility, not security-review quality.

## Consequences

- Small fixtures fit 8k comfortably; the adversarial fixture is still intentionally unable
  to be ingested wholesale and must be read selectively.
- CPU-only or partially-offloaded runs fail integration tests. This is intentional: silent
  CPU fallback would invalidate the GPU-fit claim.
- Using the mutable `latest` image is less reproducible than a version pin. The user chose
  this trade-off; diagnostics should record the reported Ollama server version.
- If the strict tests fail for time/context reasons, diagnose first and only then consider
  batching or state carry-over as a separately approved design.
