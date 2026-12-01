# Implementation specification — assignment compliance

The unchanged [assignment text](assignment.txt) is authoritative. ADRs record decisions;
this document describes implemented behavior. Accepted but unfinished work is labeled.

## 1. Scope and deliverables

A CLI performs static review of an arbitrary repository: required attack-surface inventory
(project/languages/frameworks/run method, entry points, trust boundaries, secrets/config,
dependency posture) plus zero to five observations. No execution, dependency installation,
probing, exploit payloads, embeddings, RAG, or training. Every observation includes path,
line range, quote, confidence and trajectory references. The JSON report is validated;
Markdown is a pure rendering. Zero findings is acceptable with coverage and limitations.

The CLI emits report JSON/Markdown, full JSONL/final JSON trajectories, and per-iteration
checkpoint JSONL. README, one-page extension memo, short reflection and a real-model sample
accompany it. The supplied brief
contains no pinned-repository identifier; fixture results do not claim to fulfill that
missing deliverable. The eight-hour cap was exceeded: see README's actual disclosure.

## 2. Architecture and ownership

`Workspace` owns target reads. `Orchestrator` alone advances the loop and persists the run.
`ToolRegistry` parses and schema-validates tool arguments, then calls one handler.
`GroundednessLedger` verifies delivered evidence. `BudgetTracker` reserves and charges
attempts. Providers implement `chat(ChatRequest, on_token) -> ChatResponse` and raise
`ProviderError`; retry policy remains outside providers. `render_markdown` consumes `Report`.

The loop's named steps are context preparation, budgeted provider dispatch/retry, response
accounting, and validated tool dispatch. Incremental records survive all ordinary stop
conditions; finalization never requires another model request. Adding a tool requires a
schema/handler registration. Injecting an existing Provider implementation does not rewrite
the loop. Adding a lifecycle stage's report type still requires adapting hardcoded report
assembly/rendering: the extension memo states that limitation.

## 3. Tool and evidence boundary

- `list_dir(path='.', depth=1..3)`: at most 300 entries, records paths as seen.
- `read_file(path, start_line=1, end_line=None)`: up to 200 lines/16 KiB at Workspace level;
  the tool additionally limits formatted source to 6,500 characters at whole-line boundaries.
  A first line too long to deliver is rejected, not registered as evidence.
- `search(pattern, glob=None, max_results<=50)`: bounded traversal and formatted whole-hit
  delivery, using the same source-character cap. Delivered hits are fenced as untrusted.
- `record_project_profile`, `record_entry_point`, `record_trust_boundary`,
  `record_secrets_handling`, `record_dependency_posture`, `record_observation`: validate
  schemas and all evidence before mutation. Observations cap at five.
- `update_state(finished, remaining, notes)`: bounded working memory, never report evidence.
- `finish(summary, checked, not_checked, statement, coverage_gaps={})`: requires at least
  one successful source read. Every mapping category must have a record or an explicit
  unknown/not-applicable reason in `coverage_gaps`. Missing coverage returns feedback.
  An empty/unread repository degrades honestly rather than claiming a completed review.

Pydantic uses `extra='forbid'`. Failed arguments return the validation error for the next
model turn. Strict validation runs first; stringified JSON objects/arrays can be parsed and
revalidated, with coercions logged. Raw malformed arguments remain exact in the trajectory,
but are wrapped in a valid object when replayed in OpenAI-compatible history because strict
fallback providers reject invalid argument strings. Three consecutive malformed calls stop
the run.

Evidence requires a nonblank quote within a single fully delivered line interval for the
same path. Quotes compare without whitespace. Truncation happens before the ledger is
updated, and the orchestrator does not subsequently truncate those results. Search evidence
is limited to delivered hit text. References identify the read/search tool call and accepting
record call; associated successful tool results contain the delivered text.

Citation validity is not semantic truth. The system prompt forbids payloads, unsupported
advisory claims and unjustified configuration/deployment conclusions. Human review is
still required. No claim is made that fabrication is mechanically impossible.

## 4. Read-only boundary

Reject absolute, NUL, drive/UNC and escaping traversal paths. Linux opens components from
root descriptors using `O_NOFOLLOW`; final opens are nonblocking and checked with `fstat`.
Reject nonregular files, oversized/binary files, and redact regular files with multiple
hardlinks. Only Workspace accesses target files for tools. No shell/write tool exists.
Report and derived output paths must resolve outside the reviewed workspace.

Docker's read-only bind is the kernel boundary. Native Python lacks a process sandbox;
Windows fallback lacks descriptor-walk guarantees. These are documented limitations.
Search's five-second traversal budget cannot preempt a single pathological Python regex.

## 5. Cost and failure contract

Before **every attempt**, reserve input cost plus the affordable maximum output cost.
Input covers messages, tool schemas/arguments, reasoning history and sampling settings:
serialized UTF-8 bytes plus 1,024 tokens and 128 per message/schema provide a deliberately
large token allowance. This is separate from the context heuristic. At least 256 output
tokens must be affordable; otherwise stop with partial output. Retry requests are rebuilt
with the updated clamp.

Providers enforce `max_tokens` (local native: `num_predict`). OpenAI-compatible transport
uses actual streaming; content, reasoning and tool arguments all invoke the budget meter.
An abort discards model actions. Unknown usage, aborted calls and failed attempts consume
their entire reservation; known successful usage uses reported tokens. Trajectory records
mark upper-bound costs. Local/free pricing is zero but uses the same machinery.

For OpenRouter, fetch catalog pricing before dispatch and fail closed on unknown,
nonfinite, negative or unsupported pricing. Explicit model choice permits its paid price;
default paid models require `SECREV_ALLOW_PAID=1`. Free fallback entries must have verified
zero prices. Provider billing guarantees depend on truthful catalog rates, text-token
accounting and provider enforcement of generation caps. No local disconnect can undo
charges already incurred remotely.

The shared RetryPolicy allows five attempts for 429/5xx/network failures with backoff and
jitter; distant daily-quota resets fail fast. Iterations default to 30. Wall-clock checks
occur between turns, not as a preemptive deadline; a blocked call/sleep may exceed the
configured limit. Malformed output, context overflow, budget exhaustion and provider
failure all produce partial reports with explicit outcomes where output storage works.

## 6. Trajectory and context

Each event has seq, parent_seq, timestamp, iteration, type and payload, flushed/fsynced as
JSONL. Final JSON includes validated header/events/summary. Each actual provider attempt
stores the complete initial/current messages, tool schemas, sampling settings, model and
fallback configuration, output cap and reservation. Response events capture model output,
usage/cost, latency and served model; failed attempts retain upper-bound accounting.
Tool events include raw arguments, exact delivered result, preview, errors and coercions.
CLI INFO logs precede model requests, tools, GPU planning, retry sleeps, context compaction
and artifact writes; completions include elapsed time. Ollama also logs receipt of response
headers and its first stream chunk. Default progress logs exclude model/source payloads and
credentials. Explicit `--log-llm-payloads` / `SECREV_LOG_LLM_PAYLOADS=1` diagnostic mode
(ADR-0025) additionally logs complete request/response payloads; it redacts the configured
API key but not repository source, so it may expose repository secrets. OpenRouter runs also
log process/provider generation POST numbers, structured 429 rate-limit metadata, and
authoritative `GET /api/v1/key` free-model daily quota at run start/end. Because `/key`
usage can lag behind generation POSTs, the end event also reports local-count-derived
estimated used/remaining values.
Compaction records the replacement messages. Authentication credentials are not request
payload fields. Repository secrets can appear in source excerpts; artifacts are sensitive.

Durable resume checkpoints are distinct from conversational compaction. At each completed
iteration boundary — after response accounting and dispatch of that iteration's tool calls —
the orchestrator writes one exact validated JSON snapshot to `<stem>.checkpoint.jsonl` with
flush/fsync. The snapshot contains message history, incremental `Records`, the exact
groundedness ledger (including delivered lines), budget spent, counters, compaction/context
state, provider rotation/generation state, and a compatibility fingerprint. The trajectory
checkpoint event is emitted and fsynced before the checkpoint line, so every durable line can
be paired with lineage even if a crash occurs between the two artifact writes. Read/search
`tool_result` events carry structured delivered-line metadata and `list_dir` results carry
seen-file metadata; `secrev.checkpoint_verify` uses those events in tests to reconstruct
messages, records, ledger, state summary, and event-derived counters independently of the
snapshot. Hash corruption is rejected at load, while event reconstruction catches rehashed
semantic tampering in tests.

`--resume-from` / `SECREV_RESUME_FROM` loads the latest complete checkpoint from a prior
artifact set. Validation requires the same workspace path, provider, model, base URL, sampling settings, loop
limits, prices, budget, and system-prompt hash, and rejects already-finished checkpoints before any
inference or resumed output is created. Resume never appends after `run_end` and never
overwrites the failed artifact set. It creates a new run id/artifact set, copies the
state-relevant trajectory prefix through the selected checkpoint so prior evidence references
remain resolvable, emits a `resume` linkage event, stores `run_metadata.resumed_from`, and
continues at the next iteration. Failed post-checkpoint activity remains only in the original
immutable artifact set, but its recorded `llm_response` count is added back into the resumed
provider's local generation counter because those attempts may have consumed remote quota.
OpenRouter checkpoints also carry the original chain-start quota probe; end-of-run deltas use
that chain start while retaining the current attempt start/delta separately. A crash after
dispatch but before a response event is inherently unknowable and cannot be counted. The
checkout is assumed unchanged externally; the system cannot prove that cross-process condition.
A crash inside a multi-tool batch resumes from the prior completed iteration rather than the
partial batch.

One typed-state/mechanical checkpoint triggers at 70% estimated context, keeping recent
messages. Missing state or later overflow stops with `context_overflow`. The estimator is
heuristic and is not the paid-input reservation bound. Full request snapshots deliberately
trade space for straightforward auditability on bounded runs.

## 7. Providers and CLI

Implemented: native Ollama (`local`), OpenAI-compatible OpenRouter (`openrouter`), and
injected FakeProvider for offline tests. The default local model is `qwen3:8b`; the custom
GPU model is optional. OpenRouter's default is `baidu/ernie-5.5-flash-preview:free`, with
verified free fallback discovery and a maximum three-model request window. An explicit
model heads the chain. Served models are recorded.

Native Gemini (ADR-0022) is wired into the orchestrator and uses `GEMINI_API_KEY`,
`gemini-3.8-flash` by default, and configured per-million-token input/output prices.
Default-model accounting uses conservative $1.50/$7.50 rates (ADR-0024); environment
overrides remain supported. Missing keys fail; unknown-model unset/zero prices warn
in CLI runs and fail before inference in live tests. Thought
signatures are replayed, thinking tokens counted, and tool execution stays in the
orchestrator. Provider rotation remains unfinished and rejected at runtime.

Required flags: `--workspace`, `--out`, `--budget`. `--out` is a directory outside
`--workspace`; CLI configuration adds the fixed `report.md` stem internally. The five
artifacts are `report.md`, `report.json`, `report.trajectory.jsonl`,
`report.trajectory.json`, and `report.checkpoint.jsonl` inside that directory.
`--resume-from` likewise takes a directory containing `report.checkpoint.jsonl`.
The current CLI rejects directory names with suffixes for both options. Optional: `--provider`, `--model`,
`--base-url`, `--max-iterations`, `--max-wall-seconds`, `--max-tokens`, `--auto-select-model`,
`--log-llm-payloads`, and `--resume-from`. Provider selection env is `SECREV_PROVIDER_MODE`.
Local endpoint/model overrides use
`SECREV_BASE_URL`/`SECREV_MODEL`; OpenRouter credentials use `OPENROUTER_API_KEY`.
Local optional auth uses `SECREV_API_KEY`. `.env` is fallback-only. See README for commands.
Exit 0: completed; 3: degraded; 2: invalid configuration. Output filesystem failures
cannot guarantee complete artifacts.

## 8. Verification and requirement mapping

| Assignment requirement | Main implementation | Evidence |
| --- | --- | --- |
| 1. Read-only workspace | Workspace, output validation, Docker mount | security suite; output containment regressions |
| 2. Iterative agent | Orchestrator loop and typed state | four fixture integrations |
| 3. Central ownership/provider seam | Orchestrator, Provider, ToolRegistry | injected FakeProvider plus real provider sample |
| 4. Full trajectory | TrajectoryRecorder, per-attempt snapshots, iteration checkpoints | request/source-reference and checkpoint-verifier regressions |
| 5. Retry + iteration cap | RetryPolicy and loop guards | fault-injection contracts |
| 6. Dollar hard stop | BudgetTracker + streaming transport | reserve/clamp, stream-abort and retry-accounting tests |
| 7. Structured I/O + feedback | Pydantic/ToolRegistry/record tools | invalid args, evidence and finish correction tests |
| Required map + honest findings | record tools/coverage gaps | all-category integration evidence checks; manual sample review |

`pytest --llm=fake` is offline. `--llm=openrouter` uses real API quota;
`--llm=local` includes optional strict GPU assertions beyond assignment requirements.
The strict local Make targets select the no-mmap instruct model explicitly and share endpoint,
model and context settings with setup. `make test-live-existing OLLAMA_API_ROOT=...` checks
and warms an existing server without container/model mutation; `make test-live` manages
the default server. Warm-up precedes the 300-second per-fixture timer. Local tests persist
GPU samples/residency and elapsed time in `gpu-metrics.json`. Artifact checks compare
Markdown/JSON, final trajectory/JSONL, and each citation with its referenced delivered source.
They also require every completed integration run to have a checkpoint snapshot verified
against event-sourced reconstruction. Resume regressions simulate terminal provider failure,
restart with fresh orchestrator/provider objects, compare grounded report content with an
uninterrupted run, verify post-compaction restore, reject incompatible/corrupted/completed
checkpoints, and confirm source artifacts are unchanged. Native Ollama rejects truncated,
invalid-JSON and error streams through `ProviderError`;
tool-only output invokes the abort meter and aborted responses contain no actions.
`make test-gemini` runs the four fixture integrations with `--llm=gemini`, a $1 total ceiling split into $0.25 per-fixture budgets, 30 iterations and a 300-second wall-clock assertion. It uses
CLI configuration resolution, fails on missing credentials, and requires completed
outcomes plus the shared schema/grounding checks; no GPU assertions apply.
Live tests require positive finite configured token prices even on a free-tier
account, so missing pricing cannot silently disable the dollar limit. Free-tier
billing is expected to be $0; token-price accounting is a conservative bound.
Offline native-adapter contracts run in fake mode. Schemas in `docs/schemas`
are generated with `make schemas`, never hand-edited. Historical samples are identified
separately from the current sample and are not rewritten to conceal their limitations.

Gemini billing exception: confirmed SDK HTTP 4xx/5xx rejections before any streamed
chunk are marked unbilled and release reservations. Other provider errors, transport
failures and failures after chunks retain conservative accounting. This follows
[Google billing documentation](https://ai.google.dev/gemini-api/docs/billing#am-i-charged-for-failed-requests);
failed requests can still consume quota. Trajectories distinguish `billing_status`
and `cost_is_upper_bound`.
