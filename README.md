# secrev — static security review with an LLM agent

`secrev` reads a repository through constrained tools and produces a validated JSON
security report, a Markdown rendering, and a trajectory. The report maps the attack
surface and contains zero to five observations. No target code is executed and no target
dependencies are installed.

The original [assignment](docs/assignment.txt) is the requirements authority. See
[implementation spec](docs/SPEC.md), [extension memo](docs/extension-memo.md), and
[reflection](docs/reflection.md).

**Reading paths:** [Quick start](docs/quick-start.md) ·
[Architecture overview](docs/architecture-overview.md) ·
[All architecture diagrams](docs/diagrams.md) · [Sample report](samples/assignment-flask.md)

The full operational guidance and design rationale are kept below. The shorter companion
pages provide an introduction without replacing the detailed documentation.

## Contents

- [Run locally](#run-locally)
- [Architecture at a glance](#architecture-at-a-glance)
- [Command-line and agent tool usage](#command-line-and-agent-tool-usage)
- [Checkpoints and resume](#checkpoints-and-resume)
- [Example end-to-end runs: `vuln-flask-app`](#example-end-to-end-runs-vuln-flask-app)
- [Design and trade-offs](#design-and-trade-offs)
- [Makefile tasks](#makefile-tasks)
- [Assignment requirement mapping](#assignment-requirement-mapping)
- [Samples and unfinished work](#samples-and-unfinished-work)
- [Submission disclosure](#submission-disclosure)
- [Repository guide](#repository-guide)

## Run locally

Host: Python 3.12+ and [uv](https://docs.astral.sh/uv/). For the free hosted path, put
`OPENROUTER_API_KEY` in the environment or a gitignored `.env` in the launch directory.
Existing environment variables override `.env`; CLI flags override both.

```bash
uv run secrev --provider openrouter \
  --workspace /path/to/repo --out /path/outside/repo --budget 0.00
```

`uv run` installs the tool's dependencies, never the reviewed repository's dependencies.
OpenRouter must confirm the model's pricing before inference. A missing catalog/model or
unsupported pricing fails closed. The default model is
`baidu/ernie-5.5-flash-preview:free`; availability and quotas can change. Free fallback
models are discovered and checked against the pricing catalog; the actual served models
are recorded. Free fallback does not bypass account-wide quotas.

`--out` is an output directory; the code writes `report.md`, `report.json`,
`report.trajectory.jsonl`, `report.trajectory.json` and `report.checkpoint.jsonl`
inside it (constant artifact stem).
JSON is the report's source of truth. Exit codes: **0** completed, **3** degraded with
partial output, **2** configuration error. Keep output outside the workspace; paths
and existing output symlinks resolving into it are rejected.

### Local Ollama

For a running Ollama instance with `qwen3:8b` installed:

```bash
uv run secrev --provider local --workspace /path/to/repo \
  --out /path/outside/repo --budget 0
```

Default endpoint: `http://localhost:11434/v1`; local mode uses native `/api/chat`.
Override with `SECREV_BASE_URL` and `SECREV_MODEL` (or CLI flags). `make setup` installs
Python dependencies and invokes the Docker Ollama setup script. It may download a model.
Match `SECREV_CONTEXT_TOKENS` to the server's configured context. GPU tuning is optional,
not an assignment requirement; the historical GTX 1080 work is in
[the GPU report](docs/gpu-vram-report.md). The four-fixture strict GPU suite is not claimed
as fully passing.

For an existing GPU Ollama server with `qwen3:4b-instruct-secrev` installed:

```bash
make test-live-existing OLLAMA_API_ROOT=http://localhost:11435
```

This target checks readiness and warms the model before timing the four fixtures;
it does not create or replace containers/models. Setup and tests use the same endpoint,
`OLLAMA_MODEL` (default `qwen3:4b-instruct-secrev`) and `OLLAMA_CONTEXT_LENGTH`
(default 8192; match the installed model/server configuration). `make test-live` still
manages the default Docker server on port 11434. Both require completed reviews within
300 seconds each, majority VRAM residency and at least three utilization samples of
20% or more. Each local fixture saves `gpu-metrics.json` alongside its report and
trajectory and prints the artifact directory. Override `PYTEST_ARGS` to select one fixture.

CLI runs emit timestamped INFO progress on stderr before model requests, GPU planning,
tool execution, retry waits, compaction and final output writes. Ollama logs response
headers and its first streamed chunk to distinguish a request wait from generation.
Progress logs omit prompts, source excerpts and credentials by default; full evidence remains in
the trajectory. Explicit `--log-llm-payloads` / `SECREV_LOG_LLM_PAYLOADS=1` diagnostic mode
adds complete request/response payloads and may expose repository secrets (ADR-0025).
Pytest's Make targets display the same INFO messages live.

### Docker: kernel-enforced read-only mount

Requires Docker and a reachable Ollama server on the host:

```bash
docker build -t secrev .
docker run --rm \
  --add-host=host.docker.internal:host-gateway \
  --mount type=bind,src=/absolute/repo,dst=/workspace,readonly \
  --mount type=bind,src=/absolute/output,dst=/out \
  -e SECREV_BASE_URL=http://host.docker.internal:11434/v1 \
  secrev --workspace /workspace --out /out --budget 0
```

The output directory must exist. The read-only bind is the kernel boundary; the bare
Python path relies on validated filesystem access. Tools have no shell or write operation.

## Architecture at a glance


The model proposes tool calls. The orchestrator controls execution; schemas, filesystem
checks, evidence checks and budget reservations determine which actions are accepted.

```mermaid
flowchart LR
    CLI[CLI configuration] --> O[Orchestrator]
    O --> B[Budget and retry policy]
    O <--> P[Provider / untrusted model]
    O --> T[Schema-validating tool registry]
    T --> W[Workspace: constrained reads]
    T --> E[Evidence ledger and incremental records]
    O --> A[Trajectory and checkpoints]
    E --> R[Validated JSON report]
    R --> M[Markdown rendering]
```

See [architecture diagrams](docs/diagrams.md) for execution order and trust boundaries,
and the [detailed reference](docs/diagrams.md) for interfaces and edge cases.

### Execution flow


```mermaid
flowchart TD
    START[Check iteration and wall-clock guards] --> CTX[Prepare context; compact at most once]
    CTX --> RES[Reserve complete input and capped output cost]
    RES -->|Refused| END[Finalize accepted records and trajectory]
    RES -->|Approved| CALL[Log request and call provider]
    CALL -->|Failure| CHARGE[Record failure and account for reservation]
    CHARGE --> RETRY{Retry policy permits another attempt?}
    RETRY -->|Yes, after backoff| RES
    RETRY -->|No| END
    CALL -->|Response| ACCOUNT[Account and log response before actions]
    ACCOUNT --> ABORT{Stream aborted?}
    ABORT -->|Yes| END
    ABORT -->|No| TOOLS[Validate and dispatch tools; append results or feedback]
    TOOLS --> SAVE[Persist completed-iteration checkpoint]
    SAVE --> STOP{Accepted finish or malformed limit?}
    STOP -->|Yes| END
    STOP -->|No| START
    START -->|Limit reached| END
    CTX -->|Context overflow| END
```

Every provider attempt needs a reservation. Unknown failures retain conservative charges;
confirmed unbilled Gemini rejections release them. Provider caps/prices remain external
assumptions. Wall-clock checks occur between turns, so they cannot interrupt a blocked call.

An accepted `finish` needs a source read and a record or explicit gap for every mapping
category. Zero observations is valid. Local Ollama has narrow, trajectory-visible recovery
for an entire valid finish JSON response emitted as plain text; remote providers do not.

For class/interface, validation, grounding, retry, context, resume and deployment
diagrams, see the [complete visual reference](docs/diagrams.md).

## Command-line and agent tool usage

`secrev` requires `--workspace`, `--out`, and `--budget`. `--out` may be any path
outside the workspace; all five `report.*` artifacts are written inside that directory.
The current CLI rejects directory names with a suffix (for example `run.v1`). `.env` in the launch directory is fallback-only:
real environment variables and CLI flags take precedence.

Common options and environment variables:

- `--provider {local,openrouter,gemini}` or `SECREV_PROVIDER_MODE` selects the provider
  (default `local`). OpenRouter uses `OPENROUTER_API_KEY`; Gemini uses `GEMINI_API_KEY`;
  local Ollama can use `SECREV_API_KEY` if the server requires one.
- `--model` / `SECREV_MODEL` and `--base-url` / `SECREV_BASE_URL` override provider
  defaults. `SECREV_CONTEXT_TOKENS` should match the local server's configured context.
- `--max-iterations`, `--max-wall-seconds`, and `--max-tokens` bound the loop and each
  model call. `--auto-select-model` / `SECREV_AUTO_SELECT_MODEL=1` is local-only.
- `SECREV_PRICE_IN_PER_MTOK` and `SECREV_PRICE_OUT_PER_MTOK` set accounting prices.
  `SECREV_ALLOW_PAID=1` permits paid OpenRouter defaults; explicit `--model` already
  consents to that model's catalog price.
- `OPENROUTER_PREFERRED_FREE_MODELS`, `SECREV_HTTP_REFERER`, `SECREV_X_TITLE`,
  `SECREV_TEMPERATURE`, `SECREV_TOP_P`, `SECREV_REASONING`, and `SECREV_RESPONSE_FORMAT`
  tune OpenRouter/provider request behavior.
- `--log-llm-payloads` / `SECREV_LOG_LLM_PAYLOADS=1` enables full request/response
  diagnostic logging (ADR-0025). It redacts the configured API key but **not**
  repository source or model output; it can expose repository secrets, so use it
  locally and do not paste such logs into CI or public channels.
- `--resume-from` / `SECREV_RESUME_FROM` takes the source run's output directory; the
  code reads `report.checkpoint.jsonl` inside it and writes a new linked artifact set.
  The checkpoint's companion `report.trajectory.jsonl`
  must exist beside it because the prior trajectory prefix is copied for lineage.
- `SECREV_PROVIDER_ROTATION` is parsed but rejected at runtime while provider rotation
  remains unfinished; leave it unset for normal runs.

The model sees 11 tools, all dispatched through the same schema-validating registry:

| Tool | Purpose |
| --- | --- |
| `list_dir` | List bounded directory entries (`path`, `depth`) and mark paths as seen. |
| `read_file` | Read numbered source lines (`path`, `start_line`, `end_line`). |
| `search` | Run a Python regex over the workspace (`pattern`, `glob`, `max_results`). |
| `update_state` | Update bounded working memory (`finished`, `remaining`, `notes`). |
| `record_project_profile` | Record languages, frameworks, and how the project runs. |
| `record_entry_point` | Record one network/API/CLI/file/message/other entry point. |
| `record_trust_boundary` | Record where untrusted input enters the code. |
| `record_secrets_handling` | Record secrets/config handling. |
| `record_dependency_posture` | Record manifest files and dependency posture. |
| `record_observation` | Record up to five grounded security observations. |
| `finish` | Submit summary, checked/not-checked areas, statement, and coverage gaps. |

Record tools take structured payloads plus `evidence` items containing `file_path`,
`line_start`, `line_end`, and a verbatim `quote`. Evidence must come from lines fully
delivered by `read_file` or `search`; rejected citations return validator feedback to
the model. `finish` requires at least one successful source read and either a record or
an explicit `coverage_gaps` reason for every attack-surface category.

## Checkpoints and resume

Every completed iteration appends one exact JSON snapshot to `<stem>.checkpoint.jsonl`
and records a matching `checkpoint` event in the trajectory. The snapshot contains the
message history, accepted incremental records, groundedness ledger, budget spent,
counters, compaction state, provider rotation/generation state, and a compatibility
fingerprint. It is validated JSON, not a Python pickle or process-memory object. The
checkpoint artifact can contain repository source excerpts and must be treated as
sensitive, like the report and trajectory.

If a run fails after successful iterations, resume it into a **new** artifact stem:

```bash
uv run secrev --provider openrouter \
  --workspace tests/fixtures/repos/vuln-flask-app \
  --out ./out/vuln-flask-openrouter-resumed \
  --budget 0.00 \
  --resume-from ./out/vuln-flask-openrouter
```

Resume is fail-closed: workspace, provider, model, base URL, sampling settings, loop
limits, prices, budget, and system-prompt hash must match; a completed checkpoint cannot
be resumed; incompatible or corrupted checkpoints exit as configuration errors before inference. The original
failed artifacts are never overwritten. The new trajectory copies the state-relevant
source trajectory prefix through the selected checkpoint so old evidence references
resolve inside the linked attempt; the post-checkpoint failure remains immutable in the
original artifact set. `run_metadata.resumed_from` and the trajectory `resume` event
link the new run to its source run/checkpoint.

Resume assumes the reviewed checkout did not change externally. It does not prove
workspace immutability across separate processes. A hard crash inside a multi-tool batch
resumes from the previous completed iteration, not the partial batch.

## Example end-to-end runs: `vuln-flask-app`

The checked-in fixture `tests/fixtures/repos/vuln-flask-app` is the smallest useful
e2e target. Keep `--out` outside that directory; the CLI writes the Markdown report
plus JSON, both trajectory files, and checkpoint JSONL inside the requested directory.

Canonical assignment-shaped command:

```bash
uv run secrev \
  --workspace tests/fixtures/repos/vuln-flask-app \
  --out ./out/vuln-flask \
  --budget 2.00
```

The default provider is `local`; use `--provider` or `SECREV_PROVIDER_MODE` for hosted
providers. The examples below use safe free/local budgets; raise `--budget` only when
you intentionally select a paid model or pricing override.

### vuln-flask-app with local Ollama

Requires Ollama on `localhost:11434` (or `SECREV_BASE_URL`) with the selected model
installed. The default model is `qwen3:8b`; for the no-mmap GPU fixture model, set
`SECREV_MODEL=qwen3:4b-instruct-secrev` or pass `--model`, and match
`SECREV_CONTEXT_TOKENS` to the server.

```bash
uv run secrev --provider local \
  --workspace tests/fixtures/repos/vuln-flask-app \
  --out ./out/vuln-flask-local \
  --budget 0
```

`make run` equivalent (`OUT` is the output directory):

```bash
make run WORKSPACE=tests/fixtures/repos/vuln-flask-app \
  OUT=./out/vuln-flask-local PROVIDER=local BUDGET=0
```

For strict four-fixture GPU validation rather than a single report run, use
`make test-live-existing OLLAMA_API_ROOT=...` as described under Makefile tasks.

### OpenRouter free tier

Requires `OPENROUTER_API_KEY` in the environment or fallback `.env`.

```bash
uv run secrev --provider openrouter \
  --workspace tests/fixtures/repos/vuln-flask-app \
  --out ./out/vuln-flask-openrouter \
  --budget 0.00
```

The default path uses the verified free fallback chain. An explicit `--model` heads
that chain and may be paid, so pair it with an appropriate positive budget.

```bash
make run WORKSPACE=tests/fixtures/repos/vuln-flask-app \
  OUT=./out/vuln-flask-openrouter PROVIDER=openrouter BUDGET=0
```

OpenRouter runs report free-tier quota explicitly: `GET /api/v1/key` is probed at run
start and end for `free_model_daily_requests.used/limit/remaining` (UTC-day reset), the
authoritative delta is logged, and every `/chat/completions` POST has a local generation
number. Per OpenRouter's published limits, `:free` models cost $0 per token but are capped
at 20 requests per minute and 50 requests per day (1,000/day once the account has at
least $10 of all-time credits purchased; failed attempts count toward the daily cap), so
free runs are bounded by request count, not cost. `/models` and `/key` metadata calls are
not counted as generation requests.
OpenRouter's `/key` usage can lag behind generation POSTs, so the end event also includes
`estimated_used_from_local_posts` and `estimated_remaining_from_local_posts` derived from
the run-start quota plus local POST count. In a resumed chain, the end delta uses the
original chain-start quota and includes completed-checkpoint posts plus failed
post-checkpoint response events; `attempt_start`/`attempt_delta` remain visible separately.
A process crash after dispatch but before a response event is inherently unknowable and
cannot be counted. A failed quota probe warns but does not stop the run.

For maximum interaction context, pass `--log-llm-payloads` or set
`SECREV_LOG_LLM_PAYLOADS=1`. This logs complete request snapshots and model responses,
redacts the configured API key, and may expose repository secrets. Treat such logs as
sensitive artifacts.

### Gemini

Requires `GEMINI_API_KEY` in the environment or fallback `.env`.

```bash
uv run secrev --provider gemini \
  --workspace tests/fixtures/repos/vuln-flask-app \
  --out ./out/vuln-flask-gemini \
  --budget 0.25
```

Default model is `gemini-3.8-flash`; configured prices are conservative accounting
bounds, not a promise of billing. Live Gemini fixture validation is still incomplete.

```bash
make run WORKSPACE=tests/fixtures/repos/vuln-flask-app \
  OUT=./out/vuln-flask-gemini PROVIDER=gemini BUDGET=0.25
```

### Docker read-only mount

Build the image once, then use an output directory (not a report filename):

```bash
make docker-build
make docker-run WORKSPACE=tests/fixtures/repos/vuln-flask-app \
  OUT=./out/vuln-flask-docker BUDGET=0
```

The target creates the output directory and writes `report.*` inside it. It uses local
Ollama on the host. Equivalent direct Docker commands:

```bash
mkdir -p out/vuln-flask-docker
docker build -t secrev .
docker run --rm \
  --add-host=host.docker.internal:host-gateway \
  --mount type=bind,src="$PWD/tests/fixtures/repos/vuln-flask-app",dst=/workspace,readonly \
  --mount type=bind,src="$PWD/out/vuln-flask-docker",dst=/out \
  -e SECREV_BASE_URL=http://host.docker.internal:11434/v1 \
  secrev --workspace /workspace --out /out --budget 0
```

Requires Docker plus a reachable Ollama server on the host. The workspace bind mount
is read-only; the output directory is mounted separately.

### Current provider status

| Path | Current state |
| --- | --- |
| `local` / Ollama | Implemented and covered by offline contracts; the recorded narrowed Flask run passed; a full current four-fixture GPU pass is not established (see AGENTS.md §17). |
| `openrouter` | Implemented with free fallback; the recommended `vuln-flask-app` sample completed at `$0.00`, subject to account-wide free quota. |
| `gemini` | Native SDK path implemented and offline-tested; live fixture validation remains incomplete because of upstream availability/quota/errors. |
| `docker` | Read-only bind-mount path documented; it uses the local provider against host Ollama. |
| provider rotation | Accepted but unfinished; `SECREV_PROVIDER_ROTATION` is rejected at runtime until implemented. |

Submission status: the pinned repository identifier is still missing, so fixture
samples are a disclosed substitute. Recorded task estimates total about 14h40 before
the compliance audit and repairs; the original eight-hour cap was exceeded.

## Design and trade-offs

- A hand-written orchestrator owns iteration, tool dispatch, validation, retry, cost,
  and persistence. `Provider.chat(request, on_token)` is the injectable provider seam;
  `FakeProvider` makes contracts deterministic. No agent framework, RAG, or embeddings.
- Every tool argument passes a Pydantic schema with unknown fields forbidden. Invalid
  calls return validator feedback; stringified nested JSON gets a strict-first rescue,
  recorded in the trajectory. Observations use the same schema/feedback boundary.
- Incremental `record_*` calls preserve useful partial reports without another model call
  at shutdown. `finish` requires source reads and either records or explicit limitations
  for all five mapping categories. Zero observations remains valid.
- The ledger accepts only nonblank quotes within source lines delivered by read/search
  tools. Delivery limits are applied before ledger registration. This proves citation
  provenance, **not the truth of the surrounding interpretation**; reports need review.
- Paths reject absolute/traversal input; Linux file access walks descriptors with
  `O_NOFOLLOW`, rejects nonregular files, and redacts hardlinked content. Symlinks are
  not followed on the Linux path, including links within the repository.
- Full request snapshots, schemas, outputs, retry attempts, usage/cost, compaction
  checkpoints, and durable per-iteration resume snapshots are persisted. This duplicates
  history but makes a short run independently auditable and resumable. Credentials are
  not included; source text can contain repository secrets, so treat reports,
  trajectories, checkpoints, and payload logs as sensitive artifacts.
- One typed-state checkpoint at 70% context usage bounds history; missing state or a
  subsequent overflow produces an honest degraded report. It is not an unlimited-memory
  strategy.

### Fault tolerance and dollar budget

429/5xx/network failures use the shared five-attempt retry policy with jitter/backoff.
Quota-reset guidance stops futile retries. Every attempt is separately reserved and logged;
retry requests use the newly affordable output limit. Iterations are hard-capped (default
30). Wall-clock checks occur between turns; a blocked call/retry sleep can exceed the
configured duration. Provider read timeouts are a separate bound.

Paid input reservations include serialized messages, schemas, arguments, reasoning history,
and request settings. They use a generous UTF-8 byte bound plus framing allowance rather
than `chars/3`. Output is capped in the request and all generated channels are metered during
actual HTTP streaming. Failed, aborted, or unmetered attempts retain their full reservation
because the provider may bill them. Confirmed Gemini HTTP 4xx/5xx rejections before any streamed chunk release their reservation; unknown failures retain it. Recorded cost can therefore be an upper bound rather
than an invoice. Free/local calls follow the same mechanism at zero price.

An explicit OpenRouter `--model` consents to that model's catalog price; fallback stays
free-only. `SECREV_ALLOW_PAID=1` also permits a paid default. Budget guarantees assume
accurate provider pricing and enforcement of the requested generation cap; remote billing
cannot be controlled by disconnecting alone. Unknown or unsupported catalog prices are
rejected. A grader's injected paid provider must supply correct prices and honor the cap.

## Makefile tasks

`make help` lists every target. Pytest targets share `PYTEST_ARGS`, which defaults to
`-o addopts= -vv --capture=no --log-cli-level=INFO` for immediate names, failures, and
live logs. Override it when a narrower run is needed, for example
`make test PYTEST_ARGS="-q"` or `make test-live-existing PYTEST_ARGS="-q -k vuln"`.
Integration-test full-flow artifacts (report, JSON, trajectory, checkpoints) are written
under `tests/output/<fixture-repo-name>/` instead of pytest's rotating tmp sessions;
pass `--secrev-out-dir <dir>` to relocate them, and `make clean-tests` to remove them.

### Tests and verification

| Target | What it runs |
| --- | --- |
| `make test` | Offline pytest with `--llm=fake`: contract tests plus the four scripted fixture integrations. |
| `make test-openrouter` | Live OpenRouter `vuln-flask-app` integration test only, with full payload diagnostics; requires `OPENROUTER_API_KEY` and consumes free-tier quota. The four-fixture suite and smoke test are intentionally excluded for now. |
| `make test-live` | Strict local GPU integration suite on the managed Docker Ollama endpoint (`localhost:11434`). |
| `make test-live-existing` | Strict local suite against an existing endpoint; set `OLLAMA_API_ROOT`, and optionally `OLLAMA_MODEL` / `OLLAMA_CONTEXT_LENGTH`. Does not create or replace containers/models. |
| `make test-gemini` | Four live fixtures through native Gemini; requires `GEMINI_API_KEY`. `BUDGET` is the suite ceiling (default `$1.00`). |
| `make lint` | `ruff check` plus `ruff format --check` across the repository. |
| `make schemas` | Regenerate `docs/schemas/*.json` from the pydantic report/trajectory/checkpoint models; drift is checked by tests. |

The strict local targets require completed reviews within 300 seconds per fixture,
majority VRAM residency, and at least three GPU-utilization samples at 20% or more.
Warm-up happens before fixture timing, and each fixture saves `gpu-metrics.json`.

### Setup, run, and packaging

| Target | What it does |
| --- | --- |
| `make sync` | Install Python dependencies with `uv sync`. |
| `make setup` | `sync` plus managed Docker Ollama setup on port `11434`. |
| `make ollama` | Ensure the managed Ollama container, image, no-mmap model, context length, and warm-up are ready. |
| `make ollama-existing` | Check and warm an existing Ollama endpoint without changing containers or models. |
| `make run` | Run the CLI with `WORKSPACE=`, `OUT=`, `BUDGET=`, and `PROVIDER=`. |
| `make preflight-cost` | Estimate workspace/context cost before a live run; pass extra flags through `PREFLIGHT_ARGS`. |
| `make docker-build` | Build the `secrev` Docker image. |
| `make docker-run` | Create `OUT`, mount it at `/out`, and run with a read-only workspace mount; artifacts appear as `OUT/report.*`. Requires the built image and host Ollama. |
| `make clean` | Remove local Python/pytest/ruff caches and `dist`. |
| `make clean-tests` | Remove integration-test full-flow artifacts: `tests/output/` runs, pytest tmp run outputs (prepared workspace copies), legacy `samples/run.*` files (the current `samples/run/report.*` directory is not covered), scratch `out/`, and pytest/ruff caches. Keeps `.venv` and committed samples. |

Assignment regressions cover delivery/grounding, completion coverage, full input capture,
actual stream abort, retry accounting, and output containment. Integration checks cover
attack-surface citations as well as observations. Integration runs also verify durable
checkpoints by reconstructing messages, records, ledger, state, and counters from
trajectory events. Resume tests use fresh orchestrator/provider objects after simulated
provider failure, including post-compaction resume, and check that original artifacts
remain unchanged. A passing scripted test is not evidence of model reasoning quality.
See `tests/test_assignment_contracts.py` and `tests/test_checkpoint_resume.py`.

## Assignment requirement mapping


```bash
make test PYTEST_ARGS="-q"
make lint
```

The default tests use `FakeProvider` and make no inference requests. Live tests consume
provider quota or require a local GPU; they are separate [Make targets](#tests-and-verification).
Scripted tests validate contracts, not model reasoning quality.

| Hard requirement | Implementation and evidence |
| --- | --- |
| Read-only workspace | `Workspace` path/descriptor checks, output containment, Docker read-only bind; adversarial filesystem tests |
| Iterative agent | Central orchestrator, tool feedback and bounded working state; fixture integrations |
| Central orchestration | Injected `Provider` protocol and registered tools; provider and tool contracts |
| Observability | Per-attempt inputs/outputs, tool results, retry/accounting events and source references; trajectory tests |
| Fault tolerance | Five-attempt retry policy, iteration cap, malformed-call feedback and partial finalization; failure-injection tests |
| Dollar hard stop | Reservation before dispatch, output clamp, streaming meter and conservative failed-call charges; budget tests |
| Structured I/O | Pydantic argument/report validation and corrective feedback; registry, record and completion tests |

The [specification](docs/SPEC.md#8-verification-and-requirement-mapping) expands this mapping.
Other LLM-generated state (`update_state` and `finish`) follows the same schema/feedback
pattern. A new boundary should register its schema and return validation errors through
the orchestrator rather than trusting model text. See the [extension memo](docs/extension-memo.md)
for scanner triage and human-review preparation, including human approval points.

## Samples and unfinished work

- `samples/assignment-flask.*` is the reviewed real OpenRouter run with a $0 budget. See
  [sample review notes](samples/REVIEW.md) for its measured outcome and limitations.
- `samples/openrouter-vuln-flask.*` is historical, **not a recommended submission sample**:
  it contains a payload and unsupported conclusions. Its original trajectory is retained.
- `samples/scripted-*` are labeled deterministic pipeline demonstrations, not live runs.
- The supplied brief references a pinned repository but supplies no identifier. Fixture
  samples are a disclosed substitute; the pinned-repository deliverable remains unresolved.
- Gemini uses the native SDK (ADR-0022). `make test-gemini` runs all four integration
  fixtures with strict completed/grounding assertions and no local GPU requirements.
  Set `GEMINI_API_KEY` in the environment or fallback `.env`; missing credentials fail.
  Default model: `gemini-3.8-flash`; override with `SECREV_MODEL`. Set
  `SECREV_PRICE_IN_PER_MTOK` and `SECREV_PRICE_OUT_PER_MTOK` to your model rates:
  the default model uses conservative $1.50/$7.50 per-million-token accounting
  rates (ADR-0024), while overrides for other models require explicit positive rates.
  Live tests reject zero prices before inference. The suite splits a $1 total
  ceiling into $0.25 per fixture (`make test-gemini BUDGET=0.75` lowers the suite
  ceiling to $0.75), each with a
  30-iteration limit and 300-second wall-clock assertion. On a free-tier account,
  expected billed cost is $0; accounting at standard token rates conservatively
  bounds usage and does not enable billing. Offline adapter tests run under `make test`.
  The user approved Gemini 3.8 Flash after the previous 2.5 default returned 404.
  Live validation is still incomplete: Google repeatedly returned 503 high-demand
  errors. Confirmed Gemini HTTP 4xx/5xx rejections release budget reservations;
  transport failures and interrupted streams retain conservative reservations.
- Cross-provider rotation remains unfinished and explicitly rejected. Unset
  `SECREV_PROVIDER_ROTATION` for single-provider tests.
- Gemini custom-model CLI pricing can warn and remain zero; live tests reject it, but
  CLI accounting does not universally fail closed. Configure correct prices for paid use.
- Default sample cleanup still targets legacy files rather than `samples/run/report.*`.
- No bare-process OS sandbox; Windows fallback lacks the Linux descriptor guarantees.
- Semantic claim validation is manual. Quote validation cannot establish exploitability,
  prove absence across unread files, or verify dependency advisories.
- Python regex matching lacks a preemptive per-match timeout. Search's elapsed-time checks
  cannot interrupt a single pathological regex match.
- Persisting output can still fail if the output filesystem is unwritable/full. The tool
  reports degradation where possible; it cannot guarantee artifacts on a failed disk.

With another week: improve deadline enforcement and regex cancellation, harden the native
sandbox, add semantic evaluation on unfamiliar repositories, and extract report assembly
behind a stage interface before implementing additional lifecycle stages.

## Submission disclosure

The recorded task estimates total approximately **14 hours 40 minutes before the compliance
audit and subsequent repairs**. The original eight-hour cap was exceeded; the old `~8 hours`
claim was incorrect. This is a sum of recorded estimates, not a verified total stopwatch
measurement. Disclose the additional follow-up time honestly when submitting.

The hosted fixture sample uses OpenRouter free models, cost $0.00. Provider/model details,
coverage limits, and outcomes are in each artifact. The missing pinned repository and the
limits above remain explicit submission gaps.

## Repository guide


| Location | Contents |
| --- | --- |
| `secrev/` | CLI, orchestrator, providers, tools and safety/accounting boundaries |
| `tests/` | Contract tests, fixture integrations and preflight estimator |
| `samples/` | Reports, provenance, costs and historical attempts |
| `docs/SPEC.md`, `docs/adr/` | Implementation contract and decision history |
| `docs/diagrams.md` | Complete architecture diagrams, interfaces and detailed flowcharts |
| `docs/quick-start.md`, `docs/architecture-overview.md` | Short companion reading paths |
| `docs/PLAN.md`, `AGENTS.md` | Historical plan, validation notes and working agreement |

For changes, run offline tests and lint; regenerate schemas with `make schemas` when models
change. Keep evidence and limitations explicit. No license file is currently included;
public visibility alone would not grant an open-source license. Choose licensing before
presenting the repository as open source; the assignment itself asks for a private repo or archive.
