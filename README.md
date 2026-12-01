# secrev — LLM-agent security review of a codebase

Mounts a repository **read-only**, runs an LLM agent loop over it, and produces a security
review report: an attack surface map plus up to five observations, every claim mechanically
grounded in code the agent actually read. Built as an interview home assignment.

```
secrev --workspace /path/to/repo --out ./report.md --budget 2.00
```

## Quick start

```bash
make setup          # uv sync + install Python dependencies
make ollama         # run Ollama in Docker; local GPU mode prefers qwen3:4b-instruct-secrev
make run WORKSPACE=tests/fixtures/repos/vuln-flask-app OUT=./samples/run BUDGET=2.00
```

Outputs: `report.md`, `report.json` (the source of truth), `report.trajectory.jsonl`
(append log) and `report.trajectory.json` (finalized). Exit codes: 0 completed,
3 degraded (partial report), 2 config error.

### Host assumptions

- Python 3.12+ with [uv](https://docs.astral.sh/uv/) **or** Docker (see below).
- An OpenAI-compatible LLM endpoint. Default: Ollama at `http://localhost:11434/v1` with
  `qwen3:8b` pulled. **Ollama's context length must be set explicitly** — its default is
  far smaller and the `/v1` endpoint cannot raise it per request. `make ollama` uses
  `OLLAMA_CONTEXT_LENGTH=32768` for the CPU/default path and runs Docker CPU-only; add
  `--gpus=all` yourself if the NVIDIA container toolkit is installed. For the 8 GB GPU
  integration path, use the lower values in the next section.
- Any other provider: set `SECREV_BASE_URL`, `SECREV_API_KEY`, `SECREV_MODEL`
  (OpenRouter, OpenAI, Gemini's OpenAI-compatible endpoint, vLLM, LM Studio all work).
- API key goes in `SECREV_API_KEY` (env var only; never written to disk or trajectory).

### OpenRouter (ADR-0018)

A `.env` file in the current directory is loaded automatically as **fallback only**
(real environment variables win, CLI args win over both). `.env` is gitignored —
never commit a real key.

```bash
export OPENROUTER_API_KEY=sk-or-...        # required; never hardcoded or logged
make run PROVIDER=openrouter WORKSPACE=tests/fixtures/repos/vuln-flask-app OUT=./samples/openrouter BUDGET=0.00
# or directly:
uv run secrev --provider openrouter --workspace … --out … --budget 0.00
```

- Preset sets `base_url=https://openrouter.ai/api/v1` and reads `OPENROUTER_API_KEY`.
- Default model: `baidu/ernie-5.5-flash-preview:free` (configurable via `--model` /
  `SECREV_MODEL`). **Free-only guard:** the run aborts (exit 2) if the selected model's
  OpenRouter pricing is non-zero; set `SECREV_ALLOW_PAID=1` to override. If pricing
  cannot be fetched, the run continues with a warning.
- Optional attribution headers: `SECREV_HTTP_REFERER`, `SECREV_X_TITLE`.
- Optional sampling params: `SECREV_TEMPERATURE`, `SECREV_TOP_P`, `SECREV_REASONING`
  (JSON, e.g. `'{"effort": "low"}'`), `SECREV_RESPONSE_FORMAT` (JSON).
- `reasoning_details` returned by the model are preserved in the assistant message
  history across turns and recorded in the trajectory.
- Retry/backoff for 429/5xx is handled by the existing `RetryPolicy` (honors `Retry-After`).
- **Free-model fallback chain (ADR-0021):** requests carry `models` + `route: "fallback"`
  so OpenRouter reroutes on rate limits or congestion (array capped at 3: primary, one
  rotating free model, the `openrouter/free` router). Chain: preferred list (override
  with `OPENROUTER_PREFERRED_FREE_MODELS`) + discovered free models from `/models`
  (cached 6h) + catch-all. An explicit `--model`/`SECREV_MODEL` **heads** the chain;
  `SECREV_FREE_FALLBACK=0` disables it. The actually-served model is recorded in the
  trajectory and the report's run metadata. Note: OpenRouter's free tier is 50
  requests/day **account-wide** — the chain cannot extend that.
- **Provider rotation (ADR-0022):** `SECREV_PROVIDER_ROTATION=gemini,local` — on a
  terminal provider failure (e.g. daily quota spent) the run switches to the next
  provider and continues: same messages, records, and budget. Gemini mode: native
  google-genai SDK, `GEMINI_API_KEY`, default `gemini-2.5-flash`; set
  `SECREV_PRICE_IN_PER_MTOK`/`SECREV_PRICE_OUT_PER_MTOK` for accurate budget accounting
  (warned if unset). Provider selection env: `SECREV_PROVIDER_MODE` (renamed from
  `SECREV_PROVIDER`).
- Verify: `make test-openrouter` (live; **fails** if `OPENROUTER_API_KEY` is unset —
  deliberate choice, so misconfiguration is loud). Note `make test-live` also runs this
  test and therefore requires the key.

### GPU memory fit (qwen3:4b on an 8 GB GPU)

Full calculation and options: [docs/gpu-vram-report.md](docs/gpu-vram-report.md).
On the measured GTX 1080 (8192 MiB total, 5414 MiB free at measurement time),
`qwen3:4b` does **not** fit the current 32k fp16-context configuration: about
7757.6 MiB is required. It fits comfortably at 8k context (about 4301.6 MiB,
~1112 MiB headroom); 16k fp16 is borderline impossible with the measured free memory,
while 16k with q8 KV cache fits in roughly the same memory as 8k fp16 but needs live
quality validation.

Recommended integration-test configuration for this GPU:

```bash
OLLAMA_CONTEXT_LENGTH=8192   # restart the Ollama server with this
SECREV_CONTEXT_TOKENS=8192   # orchestrator-side guard
```

The small fixtures fit that context even if read once end-to-end (`boring-lib` ~2515,
`node-express-api` ~2685, `vuln-flask-app` ~2882 estimated tokens including fixed prompt
and tool schemas). `adversarial-repo` is deliberately too large for whole-repo ingestion
(~35k estimated tokens even before assistant overhead), so it exercises selective reading
and the context guard. Reproduce or refresh the estimate with:

```bash
make preflight-cost WORKSPACE=tests/fixtures/repos/vuln-flask-app \
  PREFLIGHT_ARGS='--model qwen3:4b --gpu-free-mib 5414 --json'
```

### Docker (grader path)

```bash
docker build -t secrev .
docker run --rm \
  --add-host=host.docker.internal:host-gateway \
  --mount type=bind,src=$(pwd)/tests/fixtures/repos/vuln-flask-app,dst=/workspace,readonly \
  --mount type=bind,src=$(pwd)/samples,dst=/out \
  -e SECREV_BASE_URL=http://host.docker.internal:11434/v1 \
  secrev --workspace /workspace --out /out/docker-run.md --budget 2.00
```

The `readonly` bind mount is security layer 3 (ADR-0005): even a total bypass of the
in-process checks cannot write to the workspace.

## Architecture in one paragraph

A hand-rolled `Orchestrator` owns the loop: it dispatches tool calls (`list_dir`,
`read_file`, `search`, seven `record_*`/`finish` tools), validates every LLM output
against pydantic models, feeds validator errors back to the model, enforces the budget
and iteration caps, and appends every event to a JSONL trajectory. The report is built
**incrementally** through `record_*` tool calls, each accepted only if its evidence cites
lines the agent actually received and the quote appears verbatim in them
(`GroundednessLedger`) — fabrication is mechanically impossible, not prompt-discouraged.
The workspace is protected by three layers: string validation, an fd-based
`O_NOFOLLOW` component walk (regular files only, size caps, binary detection), and the
Docker `:ro` mount. Design docs: `docs/SPEC.md`, `docs/adr/` (16 ADRs),
`docs/diagrams.md`.

## Major choices and why

- **Hand-rolled loop, no agent framework** (ADR-0002): the loop, budget stop and stopping
  conditions are what is graded; a framework would own them. Also the only shape where a
  mid-stream budget abort is clean.
- **Ollama `qwen3:8b`, $0** (ADR-0003): free, reproducible, reliable tool calling. Any
  OpenAI-compatible provider is an env-var swap (ADR-0004) — graders can inject their own.
- **Incremental `record_*` tools** (ADR-0012): an 8B model emits small validated calls far
  more reliably than one monolithic final JSON; a run stopped at the budget cap still
  yields a complete, valid report from the records accepted so far.
- **Grounding = containment + verbatim quote** (ADR-0012): every evidence item must sit
  inside lines the agent received and quote them verbatim (whitespace-normalized).
- **Budget hard stop** (ADR-0011): worst-case reservation before every dispatch, `max_tokens`
  clamped to the remaining budget, and the stream aborted the moment the budget is reached.
- **Full history context** (ADR-0013): simplest and most faithful; bounded by per-tool
  output caps and a context-overflow guard. Known trade-off: prompt cost grows
  quadratically — irrelevant at $0, bounded by the budget otherwise.

## Fault tolerance

Built end-to-end: retry with exponential backoff + full jitter on 429/5xx/connect/timeout
(honoring `Retry-After`, 5 attempts); runaway-loop guard (`--max-iterations`, default 30)
and wall-clock cap; malformed tool-call arguments fed back with the validator text
(3 consecutive → clean degradation); schema-invalid output handled by the same
validate-and-retry mechanism (Req. 7 overlap, as the assignment allows). Every stop
reason converges on one finalize pipeline: partial report + honest coverage notes +
complete trajectory, never a stack trace.

## What is left unfinished (honest gaps)

- **bubblewrap/Landlock sandbox** for the bare `uv run` path: specified (ADR-0005), not
  built. Docker path has kernel enforcement; the bare path relies on the in-process checks.
- **Hardlinks** to outside files are visibly flagged and their contents are redacted from tool output; POSIX hardlink metadata alone cannot always prove whether the target is outside the workspace.
- **Windows**: no `dir_fd` → falls back to validation + realpath (no `O_NOFOLLOW`).
- **Token estimate** (`chars/3`) is a heuristic; reservation is conservative by design.
- **No parallel exploration, sub-agents, or response caching.**
- Live-mode local tests target Ollama in Docker on the GTX 1080 with
  `qwen3:4b-instruct-secrev` (8k context, `use_mmap=false`). They require majority VRAM
  residency, observed GPU utilization, final report files, and completion within 5 minutes
  per fixture. Ollama/llama.cpp prompt-cache state saving can still add unpredictable latency.
- The assignment's "pinned repository" was not included in the brief we received; sample
  runs use the bundled fixtures (`samples/`). `samples/scripted-*/` are deterministic
  pipeline demos produced by the scripted provider (`scripts/make_samples.py`) — the
  real-model sample run (Ollama `qwen3:4b`/`qwen3:8b`, both pulled and ready) is the
  remaining step and lands in `samples/ollama-*/`.

## With another week

1. Richer working-memory compaction beyond the current one-shot typed-state checkpoint.
2. bubblewrap/Landlock for the bare `uv run` path.
3. `regex` package with true per-match timeouts for `search`.
4. Refuse (not just flag) hardlinked files, behind a policy flag.
5. Verify the same GPU behavior on the latest Ollama image; current live evidence is from the locally available 0.33.3 runtime.
6. Verified paraphrase checks for `description`/`rationale` prose.

## Tests

```bash
make test        # deterministic: FakeProvider, fixture repos, contract tests (83 tests)
make test-live   # same integration suite against real Ollama; invariant assertions
make lint        # ruff
make schemas     # regenerate docs/schemas from the pydantic models
```

Contract tests pin each graded requirement: path-security adversarial suite, budget
reserve/clamp/abort, runaway cap, retry/backoff, validate-and-retry, grounding, schema
drift. Integration tests run the full pipeline over four fixture repos
(vulnerable Flask app, vulnerable Express API, a boring clean lib, an adversarial repo
with prompt injection + symlinks/FIFO/hardlink created at test time).

## Submission note

Hours spent: ~8. Provider/model: local Ollama in Docker on GTX 1080 —
`qwen3:4b-instruct-secrev` (8k context, no mmap) is the GPU path under active work: three of
four fixtures pass the strict live assertions, `vuln-flask-app` does not yet (see AGENTS.md §9).
Cost: $0.00. Samples in `samples/` include report.md, report.json,
both trajectory files and a cost line. See `docs/extension-memo.md` and
`docs/reflection.md`.
