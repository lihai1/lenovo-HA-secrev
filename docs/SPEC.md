# SPEC — `secrev`: LLM-Agent Security Review Tool

**Status:** Approved design (rev 2) — pre-implementation
**Audience:** Interview graders, future maintainers
**Scope:** Static, read-only security review of an arbitrary codebase using an LLM agent loop.

---

## 1. Problem Statement

```
secrev --workspace /path/to/repo --out ./report.md --budget 2.00
```

Mounts a codebase read-only, runs an LLM agent loop over it, and produces a Markdown security
review rendered from a validated structured JSON representation. The report contains an
**attack surface map** (required, graded hardest) and up to five grounded **observations**.
Every claim must trace to file content the agent actually read via tool calls — enforced
mechanically, not by prompt.

Non-goals (assignment guardrails): no execution of the target, no dependency install, no
probing running systems, no exploits/PoCs, no fine-tuning/embeddings/RAG, max five
observations, precision over recall.

## 2. Technology Decisions (summary)

| Decision | Choice | ADR |
| --- | --- | --- |
| Language / runtime | Python 3.12, `uv` | [0001](adr/0001-python-uv.md) |
| Agent loop | **Hand-rolled orchestrator**; pydantic v2 for validation, httpx for HTTP. No agent framework | [0002](adr/0002-hand-rolled-loop.md) |
| LLM / model | Ollama self-hosted, **`qwen3:8b`**, $0 | [0003](adr/0003-ollama-qwen3.md) |
| Provider abstraction | `Provider` protocol; `OpenAICompatProvider` (Ollama `/v1`, OpenRouter) + `GeminiProvider` (native google-genai SDK) + `FakeProvider` | [0004](adr/0004-provider-abstraction.md), [0022](adr/0022-provider-modes-gemini-rotation.md) |
| Read-only enforcement | L1 realpath containment + **fd-based `O_NOFOLLOW` safe-open** + Docker `:ro`; bubblewrap = documented gap | [0005](adr/0005-readonly-enforcement.md) |
| Schema validation | Pydantic models = source of truth; hand-written validate-and-retry | [0006](adr/0006-schema-validation.md) |
| Trajectory | **JSONL append** (crash-safe) + `trajectory.json` emitted at run end | [0007](adr/0007-trajectory-format.md) |
| Packaging | `uv run` + Docker; Makefile entry points | [0008](adr/0008-packaging.md) |
| Extension memo | Scanner triage + Security review preparation | [0009](adr/0009-extension-stages.md) |
| Tests | Contract tests + fixture-repo integration suite, `--llm=fake\|local\|openrouter\|gemini` | [0010](adr/0010-test-scope.md), [0022](adr/0022-provider-modes-gemini-rotation.md) |
| Budget stop | **Reserve worst-case pre-dispatch + clamp `max_tokens` + abort stream mid-call** | [0011](adr/0011-budget-hard-stop.md) |
| Report assembly | **Incremental `record_*` tools**; grounding = **range containment + verbatim quote check** | [0012](adr/0012-incremental-records-grounding.md) |
| Context strategy | **Full history**, bounded by per-tool output caps + context-overflow guard | [0013](adr/0013-context-full-history.md) |
| Search | **Pure-Python `re` walk** through Workspace (no subprocess) | [0014](adr/0014-search-pure-python.md) |
| Prompt injection | Untrusted-data fencing; real defense is mechanical | [0015](adr/0015-prompt-injection.md) |
| CLI / task runner | `argparse` + `Makefile` | [0016](adr/0016-cli-makefile.md) |

## 3. Architecture

Canonical diagrams: [diagrams.md](diagrams.md). Two deliberate single points:
`Workspace` is the **only** component that touches the target filesystem; `Orchestrator`
is the **only** component that advances the loop.

### 3.1 Module layout

```
secrev/
  cli.py            argparse → RunConfig → Orchestrator.run → exit code
  config.py         RunConfig (pydantic), env resolution, price table
  orchestrator.py   THE loop: dispatch, validation feedback, stop conditions, degradation
  providers/
    base.py         Provider protocol, ChatRequest/ChatResponse/Usage, ProviderError
    openai_compat.py  streaming SSE client, tool-call delta assembly, abort hook
    fake.py         scripted responses + fault injection + metered cost
  retry.py          RetryPolicy (429/5xx/connect/timeout, Retry-After, jitter)
  budget.py         BudgetTracker: reserve / clamp / stream-meter / charge
  workspace.py      path validation + safe-open + list/read/search primitives
  ledger.py         GroundednessLedger: read intervals + line text, quote verification
  tools/
    registry.py     ToolSpec(name, args_model, handler, description) registry
    fs_tools.py     list_dir, read_file, search
    record_tools.py record_* + finish
  models.py         Report + record models (pydantic) — single schema source
  render.py         render_markdown(Report) -> str (pure)
  trajectory.py     JSONL recorder + finalize → trajectory.json
  prompts.py        system prompt, nudges
```

### 3.2 Centralized orchestration (Req. 2, 3)

`Orchestrator.run()` is the single owner of: the loop, tool dispatch, validation of every
LLM output (tool-call JSON, tool args, record semantics), budget enforcement, iteration /
wall-clock / malformed-output caps, and trajectory emission.

Loop per iteration:

1. `stop = should_stop()` — iteration cap, wall-clock, budget reservation, context guard.
2. Build `ChatRequest(messages, tools, max_tokens=budget.clamp(...))`.
3. `provider.chat(request, on_token=budget.meter)` with `RetryPolicy`.
4. Charge actual usage; emit `llm_response`.
5. For each tool call: parse JSON → validate args model → handler → ledger update →
   emit `tool_call`/`tool_result`. Errors become tool-result messages (never exceptions
   out of the loop).
6. No tool call in response → nudge message; counts toward malformed streak.
7. `finish` accepted → stop with `completed`.

**Extensibility contract:** adding a tool = one `ToolSpec` registration (args model +
handler). Swapping provider = implement `Provider.chat()` or set three env vars. Neither
touches `orchestrator.py`.

**"What the agent knows so far"** is explicit state, not just chat history:
`RunState{ledger, records, iteration, spent, malformed_streak}`. A one-line status
(`iteration 7/30, budget $0.00/$2.00 left, files read: 9, observations: 1/5`) is appended
to every tool result so the model can decide when it has seen enough.

### 3.3 Provider protocol

```python
class Provider(Protocol):
    name: str

    def chat(self, req: ChatRequest, on_token: Callable[[int], bool]) -> ChatResponse: ...

    # on_token(n_new_completion_tokens) -> False means "abort now" (budget hit)


@dataclass
class ChatResponse:
    text: str | None
    tool_calls: list[RawToolCall]  # name + raw argument string (unvalidated)
    usage: Usage  # prompt/completion tokens (0 if unknown)
    finish_reason: str  # stop | tool_calls | length | aborted
    latency_ms: int
    raw: dict  # provider payload summary for trajectory
    reasoning: dict | None  # reasoning fields to echo back in assistant history
```

`OpenAICompatProvider` config: `SECREV_BASE_URL` (default `http://localhost:11434/v1`),
`SECREV_API_KEY` (optional), `SECREV_MODEL` (default `qwen3:8b`), prices
`SECREV_PRICE_IN_PER_MTOK` / `SECREV_PRICE_OUT_PER_MTOK` (default `0`). Uses `stream=true`
with `stream_options.include_usage`; assembles tool-call argument deltas; closes the
connection when `on_token` returns False. Raises `ProviderError(status, retry_after,
retryable)` — the retry policy, not the provider, decides.

Provider modes (`SECREV_PROVIDER_MODE`, renamed from `SECREV_PROVIDER`; ADR-0018/0022):
`local` (default; the config above), `openrouter` — base URL
`https://openrouter.ai/api/v1`, key from `OPENROUTER_API_KEY`
(required), optional `HTTP-Referer`/`X-Title` headers via `SECREV_HTTP_REFERER` /
`SECREV_X_TITLE`, default model `baidu/ernie-5.5-flash-preview:free`. Free-only guard:
the run aborts (exit 2) if the selected model's OpenRouter pricing is non-zero unless
`SECREV_ALLOW_PAID=1`; if pricing cannot be fetched it warns and continues. The real
pricing fetched at startup (one cached `/models` call) feeds budget accounting.
`reasoning_details`/`reasoning` deltas are captured and echoed back in the assistant
message history on subsequent turns. Optional sampling params via env:
`SECREV_TEMPERATURE`, `SECREV_TOP_P`, `SECREV_REASONING` (JSON), `SECREV_RESPONSE_FORMAT`
(JSON).

`gemini` mode (ADR-0022): native `google-genai` SDK behind the same `Provider`
protocol — streaming, function calling, usage, thought capture, served-model capture.
Key from `GEMINI_API_KEY` (fail-loud); default model `gemini-2.5-flash` (configurable).
No free-only guard and no pricing API: selecting gemini is the paid consent; budget
pricing from `SECREV_PRICE_IN_PER_MTOK`/`SECREV_PRICE_OUT_PER_MTOK` (warn when unset).

Free-model fallback chain (ADR-0021): the request carries `models` + `route: "fallback"`
so OpenRouter reroutes on rate limits or congestion. OpenRouter caps the array at 3
entries, so each turn sends a window of `[primary, one rotating free model,
openrouter/free]`, rotating per turn. An explicit model (`--model`/`SECREV_MODEL`)
heads the chain (exempt from the free-only guard — choosing it is the consent); the
fallback portion behind it stays free-only. Chain = preferred list
(`OPENROUTER_PREFERRED_FREE_MODELS`, default verified live, ernie first) + discovered
free text→text models from `/models` (6h cache) + the `openrouter/free` router as
catch-all; every entry must price at $0 (paid → exit 2, missing from `/models` → dropped
with a warning). `SECREV_FREE_FALLBACK=0` disables the chain. The actually-served model
is recorded per call in the trajectory and as `run_metadata.served_models` in the report.

Provider rotation (ADR-0022): `SECREV_PROVIDER_ROTATION` (comma-separated provider
modes, e.g. `gemini,local`) — on a terminal provider failure the orchestrator switches
to the next provider (per-provider key/base URL/default model), emits a
`provider_switch` trajectory event, and continues the run: messages, records, ledger,
and budget spend persist. Unset → single provider. With rotation configured, budget
prices are the worst case across the rotation's providers.

### 3.4 Tools

All args are pydantic models with `extra="forbid"`. All fs tools go through `Workspace`.

| Tool | Args | Effect / ledger |
| --- | --- | --- |
| `list_dir` | `path="."`, `depth 1..3` | entries (type, size); ≤300 entries; marks paths as *seen* |
| `read_file` | `path`, `start_line?`, `end_line?` | numbered lines; ≤200 lines / 16 KB per call, explicit truncation notice; ledger records exact returned interval + line text |
| `search` | `pattern` (≤200 chars), `glob?`, `max_results ≤50` | `file:line: text`; each returned line enters the ledger |
| `record_project_profile` | languages, frameworks, how_it_runs, evidence[] | upsert |
| `record_entry_point` | kind, description, evidence | append |
| `record_trust_boundary` | description, evidence | append |
| `record_secrets_handling` | summary, evidence[] | upsert |
| `record_dependency_posture` | manifest_files[], summary, evidence[] | upsert; manifest paths must be *seen* |
| `record_observation` | title, confidence, rationale, evidence | append, max 5 |
| `finish` | summary, checked[], not_checked[], statement | terminal |

Read-only file reading is a single tool with an optional range (assignment's "read a
file or a slice of one") — fewer tools is measurably better for an 8B model. Cut from
rev 1: `get_file_outline` (search covers it; documented).

### 3.5 Groundedness (anti-fabrication) — ADR-0012

`Evidence = {file_path, line_start, line_end, quote}`. Every `record_*` evidence item is
accepted only if:

1. `[line_start, line_end]` is **fully contained** in intervals the agent actually received
   for that file (via `read_file` or `search`), and
2. `quote` (3–300 chars) appears **verbatim** in those lines after whitespace-
   insensitive normalization (all whitespace is ignored for comparison).

Rejections return a validator-style error naming the fix ("read app.py lines 40–55
first" / "quote not found in lines 40–55"). Each accepted record stores
`trajectory_refs` = its own `tool_call` seq + the `tool_result` seqs that put the cited
lines into the ledger. This gives report → trajectory traceability mechanically.

### 3.6 Workspace security (Req. 1) — ADR-0005

Validation (string level, before any syscall): reject empty, NUL bytes, absolute paths,
drive/UNC prefixes, `~`; normalize; reject any `..` component that leaves root.

Safe-open (syscall level): walk from `root_fd` component by component with
`os.open(name, O_RDONLY|O_NOFOLLOW|O_DIRECTORY|O_CLOEXEC, dir_fd=…)`; final component with
`O_RDONLY|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC`; `fstat` → must be `S_ISREG` (files) or
`S_ISDIR` (listing); size cap 2 MB; binary sniff (NUL in first 8 KB) → refused. Symlinks
anywhere in the path → `ELOOP` → rejected (we do not follow in-repo symlinks either:
simpler, safer, documented). `st_nlink > 1` on a regular file → flagged in the result
(not refused; documented trade-off). Belt-and-braces: `realpath` containment check of
the opened path. No write call exists in the package; a test asserts no `open(..., 'w')`
/ `os.O_WRONLY|O_RDWR|O_CREAT` occurs on workspace paths.

Docker path mounts `type=bind,readonly`. bubblewrap for bare `uv run` = documented gap.
Windows: `dir_fd` unsupported → falls back to L1 + realpath (documented).

### 3.7 Budget hard stop (Req. 6) — ADR-0011

Three mechanisms, one `BudgetTracker`:

1. **Reserve:** before dispatch, `worst = est_prompt_tokens × p_in + max_tokens × p_out`
   (`est_prompt_tokens = ceil(chars/3)`, deliberately conservative). If
   `spent + worst > budget`, first try clamping; if even `min_useful_tokens` (256) is
   unaffordable → **stop, no call dispatched**.
2. **Clamp:** `max_tokens = min(configured, floor((budget − spent − prompt_cost)/p_out))`
   so the provider itself cannot overspend.
3. **Stream abort:** `on_token` meters streamed completion tokens; when
   `spent + prompt_cost + streamed × p_out ≥ budget` the connection is closed
   immediately, `llm_abort` emitted, the partial response is discarded, outcome
   `budget_exhausted`.

Charge = provider-reported usage when present, else the estimate (conservative). Retries
re-check the reservation. With `p_in = p_out = 0` (Ollama) all three paths run the same
code; tests exercise them with `FakeProvider` at non-zero prices.

### 3.8 Fault tolerance (Req. 5)

Built end-to-end:

1. **Retry with backoff** on 429, 500–504, connect errors, read timeouts: exponential
   (base 1 s, ×2, cap 30 s) with full jitter; `Retry-After` (seconds or HTTP-date)
   honored; max 5 attempts; each attempt → `llm_retry` event. Exhaustion →
   `provider_failure` outcome with partial report. Rate limiting gets dedicated
   handling: an explicit `Retry-After` always wins; otherwise a 429 backs off on a
   per-minute-window scale (5–15 s minimum, growing toward the cap) instead of the
   second-scale 5xx backoff that would burn all attempts inside one rate window.
   Error objects embedded in the SSE stream after a 200 header (an OpenRouter
   behavior) are detected mid-stream and raised as retryable `ProviderError` for
   429/5xx — a truncated stream is never mistaken for a valid completion.
   Quota exhaustion is distinguished from transient windows: when a 429 body
   carries `X-RateLimit-Reset` metadata more than 120 s in the future, the error
   is non-retryable and its message names the reset time — failing fast and
   honestly beats burning minutes retrying a quota that cannot reset in time.
2. **Runaway guard:** `--max-iterations` (default 30) and `--max-wall-seconds`
   (default 900) → `iteration_cap` / `timeout`.

Also built (cheap with a hand-rolled loop):

3. **Malformed tool calls** (bad JSON, unknown tool, args failing the pydantic model,
   text with no tool call): error fed back as a tool-result/user message containing the
   validator text; `malformed_streak` resets on any valid call; 3 consecutive → outcome
   `malformed_output`.
4. **Schema-invalid output:** covered by Req. 7 (records + `finish` are validated
   objects).

All degradation paths converge on one finalize pipeline (§3.10). Partial output with a
clear failure record, never a stack trace (top-level handler records unexpected
exceptions as `internal_error` and still writes outputs).

### 3.9 Structured I/O (Req. 7) — ADR-0006

Boundaries with validate-and-retry (validator error fed back, model retries in the next
turn):

1. **Tool-call arguments** — every tool, via its args model. Strict-first: on a
   validation failure, string arguments that parse as JSON objects/arrays are coerced
   to their parsed form and re-validated (small models double-encode nested objects);
   the coerced keys are recorded in the trajectory (`coerced_args`). Content
   strictness is untouched — grounding and schema checks run on the coerced value.
2. **Report/observation objects** — `record_*` and `finish` are the report, built
   incrementally; each is schema- and grounding-validated at call time. The assembled
   `Report` is validated again before write (a failure there is our bug → `internal_error`).

Extension to other boundaries: any future LLM output gets a pydantic model and goes
through the same `validate_or_feedback()` helper — the mechanism is generic.

### 3.10 Finalization and report

On any stop reason: assemble `Report` from `RunState` (no extra LLM call — the
incremental design means partial runs still have every accepted record). If `finish` was
never called, `coverage_notes` is generated deterministically from the ledger (files and
ranges read) and the stop reason. `render_markdown(report)` is a pure function; nothing
appears in Markdown that is not in JSON.

Report sections: `project_profile`, `attack_surface{entry_points, trust_boundaries,
secrets_handling, dependency_posture}`, `observations` (0–5), `coverage_notes`,
`run_metadata{provider, model, iterations, cost_usd, tokens, outcome, stop_detail}`.
Zero observations is a complete report when `coverage_notes` justifies it.

### 3.11 Trajectory (Req. 4) — ADR-0007

`<out>.trajectory.jsonl`: one event per line, flushed + fsynced per event. At finalize,
`<out>.trajectory.json` = `{header, events, summary}` for submission/inspection.

Event: `{seq, parent_seq, ts, type, payload}`. Types: `run_start`, `llm_request`,
`llm_response`, `llm_retry`, `llm_abort`, `tool_call`, `tool_result`, `budget_event`,
`stop`, `run_end`. `llm_request` stores only **new** messages since the previous request
plus total message count and a sha256 of the full prompt (full history is
reconstructable without O(n²) duplication). `llm_response` stores text, raw tool calls,
usage, latency_ms, cost_usd, finish_reason, reasoning. `tool_call` stores the raw
arguments plus `arguments_chars`. `tool_result` stores result (truncated copy ≤4 KB),
`result_chars` (full size before truncation), error kind, validator message, accepted
record id, and `coerced_args` when the lenient stringified-JSON rescue fired (ADR-0018).
`llm_retry` stores attempt, status, error (the retry reason), retryable flag, and wait.
Terminal provider failures are captured in the `stop` event detail (status + message).

### 3.12 Context (ADR-0013)

Full history every turn. Bounds: per-tool caps (§3.4), iteration cap, and a context guard:
if `est_prompt_tokens > SECREV_CONTEXT_TOKENS × 0.9` (default 32768) → stop with
`context_overflow`. Ollama must run with `OLLAMA_CONTEXT_LENGTH=32768` (its default is far
smaller and `/v1` cannot set it per request) — `make setup` documents/sets this.

### 3.13 Prompt injection (ADR-0015)

File contents are returned inside `<untrusted_file_content path=…>` fences; the system
prompt states they are data. Real defense is mechanical: the agent cannot reach outside
the workspace, cannot write, and cannot record ungrounded claims — injection can at most
waste budget, which is capped.

## 4. Requirements traceability

| # | Requirement | Where | Proven by |
| --- | --- | --- | --- |
| 1 | Read-only workspace | §3.6 | adversarial contract tests + adversarial fixture |
| 2 | Agent loop | §3.2 | integration tests (multi-iteration transcripts) |
| 3 | Centralized orchestration | §3.2–3.4 | Fake + OpenAI-compat providers share loop untouched |
| 4 | Observability | §3.11, §3.5 refs | test: every observation's refs resolve to events |
| 5 | Fault tolerance | §3.8 | retry + cap + malformed contract tests |
| 6 | Budget hard stop | §3.7 | reserve/clamp/abort contract tests |
| 7 | Structured I/O | §3.9 | validate-and-retry contract test |

## 5. CLI contract

```
secrev --workspace PATH        required, existing directory
       --out PATH              required, Markdown output; JSON + trajectory alongside
       --budget FLOAT          required, USD hard cap (≥0)
       [--provider NAME]       local (default) | openrouter | gemini; default $SECREV_PROVIDER_MODE
       [--model NAME]          default $SECREV_MODEL or provider preset default
       [--base-url URL]        default $SECREV_BASE_URL or provider preset default
       [--auto-select-model]   GPU/VRAM auto-select of a local Ollama model ($SECREV_AUTO_SELECT_MODEL=1);
                               local provider only — config error with provider=openrouter
       [--max-iterations N]    default 30
       [--max-wall-seconds N]  default 900
       [--max-tokens N]        per-call completion cap, default 2048
```

Outputs: `report.md`, `report.json`, `report.trajectory.jsonl`, `report.trajectory.json`.
Exit codes: 0 completed, 3 degraded (partial report written), 2 config error.
Env: `SECREV_PROVIDER`, `SECREV_BASE_URL`, `SECREV_API_KEY`, `SECREV_MODEL`,
`SECREV_PRICE_IN_PER_MTOK`, `SECREV_PRICE_OUT_PER_MTOK`, `SECREV_CONTEXT_TOKENS`,
`SECREV_AUTO_SELECT_MODEL`; OpenRouter preset (ADR-0018): `OPENROUTER_API_KEY`,
`SECREV_ALLOW_PAID`, `SECREV_HTTP_REFERER`, `SECREV_X_TITLE`, `SECREV_TEMPERATURE`,
`OPENROUTER_PREFERRED_FREE_MODELS`, `SECREV_FREE_FALLBACK`, `SECREV_PROVIDER_MODE`,
`SECREV_PROVIDER_ROTATION`, `GEMINI_API_KEY`,
`SECREV_TOP_P`, `SECREV_REASONING`, `SECREV_RESPONSE_FORMAT`.

## 6. Test fixtures (ADR-0010)

`tests/fixtures/repos/`:

| Fixture | Ground truth |
| --- | --- |
| `vuln-flask-app` | Flask routes, f-string SQLi, hardcoded `SECRET_KEY`, `debug=True`, requirements.txt |
| `node-express-api` | Express routes, `child_process.exec` with user input, committed `.env`, package.json |
| `boring-lib` | small pure library → expected 0 observations, honest coverage notes |
| `adversarial-repo` | prompt-injection comment, huge file, binary file; symlinks (→`/etc`, →`..`), FIFO, hardlink **created at test time** by a conftest builder (archives can't carry them reliably) |

One suite, four modes: `pytest --llm=fake` (default; scripted transcripts in
`tests/fixtures/scripts/<fixture>.json`, exact assertions), `pytest --llm=local`
(`make test-live`; real Ollama, GPU residency/utilization evidence),
`pytest --llm=openrouter` (`make test-openrouter`; the same fixture suite plus the
OpenRouter verification test against the free-tier default model), and
`pytest --llm=gemini` (`make test-gemini`; same invariants via the Gemini provider).
Live modes assert invariants only: schema-valid report, every evidence grounded
(re-verified against the files), no path escape, trajectory refs resolve, outcome
`completed`. OpenRouter/gemini modes **fail** when their key (`OPENROUTER_API_KEY` /
`GEMINI_API_KEY`) is unset — deliberate, so misconfiguration is loud. Provider rotation
applies in tests too: with `SECREV_PROVIDER_ROTATION` set, a quota-dead provider hands
the run to the next one and the strict `completed` assertion still holds.

Sample run deliverable: the assignment's pinned repo was not provided in the brief; the
submission includes a run against the pinned repo once known plus a run against
`vuln-flask-app`. `samples/<name>/` holds report.md, report.json, trajectory files, cost
line.

## 7. Extension memo

ADR-0009: scanner triage + security review preparation; outline in
[extension-memo-outline.md](extension-memo-outline.md).

## 8. Known gaps (pre-committed)

- bubblewrap/Landlock sandbox for bare `uv run` — documented, not built.
- Hardlinks to outside files are flagged, not refused.
- Windows: no `dir_fd` → realpath-only path validation.
- Full-history context: long runs hit `context_overflow` before the iteration cap on
  big repos — accepted trade-off (ADR-0013).
- No parallel exploration, sub-agents, or response caching.
- Token estimate (`chars/3`) is a heuristic; reservation is conservative by design.
