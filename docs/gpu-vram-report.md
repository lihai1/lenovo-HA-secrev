# GPU VRAM fit report — qwen3:4b on an 8 GB GPU

Date measured: 2026-11-30  
Hardware: NVIDIA GeForce GTX 1080, 8192 MiB total VRAM  
Measured state: 2646 MiB used, **5414 MiB free**  
Model: Ollama `qwen3:4b`, Q4_K_M

## Executive answer

`qwen3:4b` can fit on this 8 GB GPU for the small sample repositories, **but not with the
current 32k fp16-context configuration while 2646 MiB is already in use**. The practical
configuration for integration testing on the measured machine is:

```bash
OLLAMA_CONTEXT_LENGTH=8192   # server-side; restart Ollama
SECREV_CONTEXT_TOKENS=8192   # client/orchestrator guard
```

At 8192 context tokens, the estimated requirement is **4301.6 MiB**, leaving about
**1112.4 MiB** headroom against the measured 5414 MiB free. The three small fixtures fit
in that context even if every file is read once. The adversarial fixture does not fit as a
whole-repository ingest even at 32k; it is intentionally large enough to require selective
reading or hit the context guard.

## Method and assumptions

The numbers come from `tests/tools/preflight_cost.py`, runnable as:

```bash
make preflight-cost WORKSPACE=tests/fixtures/repos/vuln-flask-app \
  PREFLIGHT_ARGS='--model qwen3:4b --gpu-free-mib 5414 --json'
```

Token counts are **estimates**, not exact tokenizer output:

- The estimator uses the project's conservative `chars / 3` heuristic, matching the runtime
  budget estimator.
- Fixed prompt overhead is the system prompt plus the serialized OpenAI tool schemas:
  6506 chars ≈ **2169 estimated tokens** per LLM call.
- Tool output is measured by reading every listed regular file once through the real
  `Workspace` + `read_file` implementation, so line numbers, fencing, truncation, binary
  rejection, and read caps match runtime formatting.
- Chat-template wrappers, assistant messages, record-tool arguments/results, retries, and
  validation feedback are not included in the read-once context numbers.
- Cumulative input projections assume `max_iterations=30`. Real runs often finish earlier;
  these are pre-execution envelope estimates, not predictions of actual iteration count.

## Model memory calculation

Relevant `qwen3:4b` architecture values from the Hugging Face config:

| Value | qwen3:4b |
| --- | ---: |
| Layers | 36 |
| KV heads | 8 |
| Head dimension | 128 |
| Native context | 32768 tokens |
| Quantization | Q4_K_M |
| Local GGUF blob size | 2497280480 bytes = 2381.6 MiB |

For fp16/bf16 KV cache:

```text
KV bytes/token = layers × 2 (K,V) × kv_heads × head_dim × 2 bytes
               = 36 × 2 × 8 × 128 × 2
               = 147456 bytes/token
               = 0.140625 MiB/token
```

The report uses **768 MiB** as a configurable runtime/CUDA/compute-buffer estimate and a
**512 MiB** safety reserve when deriving recommended context sizes. These are heuristics:
actual runtime overhead varies by Ollama, CUDA, batching, and flash-attention behavior.
Ollama may also partially offload layers to CPU instead of failing hard; that avoids OOM but
can make latency much worse.

## Fixture token estimates

| Fixture | Files read/listed | `read_file` calls | Tool-output tokens est. | Fixed + read-once tokens | Fits 32k guard? | Linear cumulative input, 30 iter | Worst cumulative input, 30 iter |
| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| `adversarial-repo` | 3/4 | 12 | 33113 | 35282 | no | 545209 | 1058460 |
| `boring-lib` | 2/2 | 2 | 346 | 2515 | yes | 70087 | 75450 |
| `node-express-api` | 3/3 | 3 | 516 | 2685 | yes | 72552 | 80550 |
| `vuln-flask-app` | 3/3 | 3 | 713 | 2882 | yes | 75409 | 86460 |

Interpretation:

- The fixed tool/schema overhead dominates small repositories because full message history
  is resent on every iteration.
- `vuln-flask-app`, `node-express-api`, and `boring-lib` are small enough for an 8192-token
  context: the orchestrator guard at 8192 is 7372 tokens, while their read-once totals are
  2515–2882 estimated tokens.
- `adversarial-repo` is dominated by `big.txt`; reading it once adds about 33k estimated
  tool-output tokens. It exceeds even the 32k orchestrator guard of 29491 tokens. This is a
  useful integration property: the agent must select evidence rather than ingest the entire
  repository.
- `blob.bin` in `adversarial-repo` is correctly rejected as binary and contributes no file
  content to the model.

## VRAM fit table

The comparison basis is the measured **5414 MiB currently free**, not the nominal 8192 MiB
total.

| Configuration | Weights MiB | KV MiB | Runtime MiB | Total required MiB | Headroom vs 5414 MiB free | Verdict |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 32k context, fp16 KV | 2381.6 | 4608.0 | 768 | 7757.6 | -2343.6 | does not fit |
| 16k context, fp16 KV | 2381.6 | 2304.0 | 768 | 5453.6 | -39.6 | does not fit / too borderline |
| 8k context, fp16 KV | 2381.6 | 1152.0 | 768 | 4301.6 | +1112.4 | fits |
| 32k context, q8-class KV | 2381.6 | 2304.0 | 768 | 5453.6 | -39.6 | does not fit / too borderline |
| 16k context, q8-class KV | 2381.6 | 1152.0 | 768 | 4301.6 | +1112.4 | fits |

For comparison, if the GPU were completely empty, 32k fp16 would require about 7757.6 MiB
of the 8192 MiB total, leaving only 434.4 MiB headroom. That is below the 512 MiB safety
reserve and should be treated as **tight**, not as a comfortable fit.

## Recommendation options

### Option 1 — recommended now: qwen3:4b, 8k context, fp16 KV

Use this for integration testing on the measured machine without closing other GPU users:

```bash
OLLAMA_CONTEXT_LENGTH=8192
SECREV_CONTEXT_TOKENS=8192
```

Expected memory: about **4301.6 MiB**, leaving about **1112.4 MiB** headroom at the measured
free-memory level. This is the safest option and is sufficient for the three small fixtures.

### Option 2 — better context after freeing VRAM: qwen3:4b, 16k context, fp16 KV

At 16k the requirement is about **5453.6 MiB**. That is already 39.6 MiB above the measured
free memory, before applying the 512 MiB safety reserve. Use this only after freeing enough
VRAM; target at least about **6.0 GiB free** for comfortable operation.

```bash
OLLAMA_CONTEXT_LENGTH=16384
SECREV_CONTEXT_TOKENS=16384
```

### Option 3 — larger context at the same memory as option 1: 16k context, q8 KV

Ollama supports KV-cache quantization when flash attention is enabled. A q8-class KV cache
approximately halves KV memory, so 16k q8 uses about the same total memory as 8k fp16:

```bash
OLLAMA_KV_CACHE_TYPE=q8_0
OLLAMA_FLASH_ATTENTION=1
OLLAMA_CONTEXT_LENGTH=16384
SECREV_CONTEXT_TOKENS=16384
```

This is attractive for integration quality, but it changes model numerics. Validate tool-call
accuracy and grounding behavior on the fixture suite before making it the default. Use
`--kv-dtype-bytes 1` in the preflight tool to reproduce the estimate.

### Option 4 — 32k context: only on an empty GPU, and still tight

The current `make ollama` target uses `OLLAMA_CONTEXT_LENGTH=32768`. With fp16 KV that is
not viable on the measured machine while other processes consume 2646 MiB. Even on an empty
8 GB GPU it leaves only about 434 MiB headroom. Prefer 8k or 16k unless a specific live-run
failure demonstrates that the small fixtures need more context.

### Option 5 — accept CPU offload

Ollama can partially offload to CPU rather than fail outright. This is a fallback, not a
fit: it avoids OOM but can make integration tests slow and flaky. Do not use it as the
planned configuration for repeatable fixture runs.

## Operational notes

- `SECREV_CONTEXT_TOKENS` only changes the client/orchestrator guard; it does not reduce the
  server-side KV allocation. The Ollama server must be restarted with the matching
  `OLLAMA_CONTEXT_LENGTH`.
- Re-check `nvidia-smi` before live runs. The correct `--gpu-free-mib` value is dynamic.
- `qwen3:8b` is a worse fit for this GPU: at 32k fp16 its weights plus KV cache alone exceed
  8 GB before runtime overhead. `qwen3:4b` is the plausible local GPU integration model.
