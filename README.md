# secrev — LLM-agent security review of a codebase

Mounts a repository **read-only**, runs an LLM agent loop over it, and produces a security
review report: an attack surface map plus up to five observations, every claim mechanically
grounded in code the agent actually read. Built as an interview home assignment.

```
secrev --workspace /path/to/repo --out ./report.md --budget 2.00
```

## Quick start

```bash
make setup          # uv sync + pull qwen3:8b (native Ollama)
make ollama         # alternative: run Ollama in Docker with the right context length
make run WORKSPACE=tests/fixtures/repos/vuln-flask-app OUT=./samples/run BUDGET=2.00
```

Outputs: `report.md`, `report.json` (the source of truth), `report.trajectory.jsonl`
(append log) and `report.trajectory.json` (finalized). Exit codes: 0 completed,
3 degraded (partial report), 2 config error.

### Host assumptions

- Python 3.12+ with [uv](https://docs.astral.sh/uv/) **or** Docker (see below).
- An OpenAI-compatible LLM endpoint. Default: Ollama at `http://localhost:11434/v1` with
  `qwen3:8b` pulled. **Ollama must run with `OLLAMA_CONTEXT_LENGTH=32768`** — its default
  context is far smaller and the `/v1` endpoint cannot raise it per request. The
  `make ollama` target does this for you (Docker, CPU-only; add `--gpus=all` yourself if
  the NVIDIA container toolkit is installed).
- Any other provider: set `SECREV_BASE_URL`, `SECREV_API_KEY`, `SECREV_MODEL`
  (OpenRouter, OpenAI, Gemini's OpenAI-compatible endpoint, vLLM, LM Studio all work).
- API key goes in `SECREV_API_KEY` (env var only; never written to disk or trajectory).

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
- **Hardlinks** to outside files are flagged in tool output, not refused.
- **Windows**: no `dir_fd` → falls back to validation + realpath (no `O_NOFOLLOW`).
- **Token estimate** (`chars/3`) is a heuristic; reservation is conservative by design.
- **No parallel exploration, sub-agents, or response caching.**
- Live-mode tests were run against Ollama in Docker (CPU); GPU was not available in the
  build environment (no NVIDIA container toolkit), so latency is CPU-bound.
- The assignment's "pinned repository" was not included in the brief we received; sample
  runs use the bundled fixtures (`samples/`). `samples/scripted-*/` are deterministic
  pipeline demos produced by the scripted provider (`scripts/make_samples.py`) — the
  real-model sample run (Ollama `qwen3:4b`/`qwen3:8b`, both pulled and ready) is the
  remaining step and lands in `samples/ollama-*/`.

## With another week

1. Working-memory + elision context strategy (cut prompt tokens ~60–80%).
2. bubblewrap/Landlock for the bare `uv run` path.
3. `regex` package with true per-match timeouts for `search`.
4. Refuse (not just flag) hardlinked files, behind a policy flag.
5. Native Ollama provider for per-request `num_ctx`.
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

Hours spent: ~8. Provider/model: Ollama (Docker, CPU) — `qwen3:4b` (2.5 GB) and
`qwen3:8b` (5.2 GB) both pulled and ready; the real-model sample run is the one remaining
step (next session). Cost: $0.00. Samples in `samples/` include report.md, report.json,
both trajectory files and a cost line. See `docs/extension-memo.md` and
`docs/reflection.md`.
