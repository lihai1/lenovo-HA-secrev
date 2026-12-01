# Quick start and project summary

Static security review through a bounded LLM agent loop. `secrev` reads a repository,
maps its attack surface, and records up to five observations with source citations.
It produces validated JSON, a Markdown rendering, and a full execution trajectory.
It does not execute the reviewed code or install its dependencies.

**Assignment submission:** the [original brief](assignment.txt) is authoritative.
The eight-hour cap was exceeded, and the supplied brief contains no pinned-repository
identifier. The included fixture sample is a disclosed substitute, not completion of
that missing deliverable. See [submission disclosure](#submission-disclosure).

[Quick start](#quick-start) · [Sample report](../samples/assignment-flask.md) ·
[Architecture](architecture-overview.md) · [Usage reference](usage.md) ·
[Specification](SPEC.md) · [Extension memo](extension-memo.md) ·
[Reflection](reflection.md)

For complete commands and rationale, see the [full README](../README.md).

## Quick start

From this checkout, with Python 3.12+ and [uv](https://docs.astral.sh/uv/), put
`OPENROUTER_API_KEY` in your environment or a gitignored `.env` in the launch directory:

```bash
uv run secrev --provider openrouter \
  --workspace tests/fixtures/repos/vuln-flask-app \
  --out ./out/flask-review --budget 0.00
```

Replace `--workspace` with the repository you want to review. `uv run` installs only
this tool's dependencies. Environment variables override `.env`; CLI flags override both.
The default OpenRouter chain verifies free-model pricing before inference. Availability
and account quota can still stop a run. An explicit `--model` can select a paid model;
use a deliberate positive budget for that case.

`--out` is a directory outside the reviewed workspace, not a Markdown filename.
The current CLI also rejects directory names with a suffix such as `review.v1`.
It writes:

| Artifact | Purpose |
| --- | --- |
| `report.md` | Human-readable security review |
| `report.json` | Validated source of truth for the report |
| `report.trajectory.jsonl` | Append-only events with requests, responses, tools and accounting |
| `report.trajectory.json` | Final validated trajectory |
| `report.checkpoint.jsonl` | Completed-iteration snapshots for linked resume attempts |

Exit codes: **0** completed, **3** degraded with partial results, **2** configuration
error. Persistence requires writable output storage. Source excerpts can contain secrets;
review artifacts before sharing them.

For an existing Ollama server with `qwen3:8b` installed:

```bash
uv run secrev --provider local --workspace /path/to/repo \
  --out /path/outside/repo --budget 0
```

Local mode defaults to `http://localhost:11434/v1` and calls native `/api/chat`.
See the [usage reference](usage.md) for Docker's read-only mount, GPU setup,
Gemini, all CLI/environment options, the 11 tools, resume, quota diagnostics and Make targets.
After `make docker-build`, use `make docker-run WORKSPACE=/path/to/repo OUT=./out/review BUDGET=0`.
The target creates `OUT` and writes the `report.*` artifacts inside it.

## Architecture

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

See [architecture diagrams](diagrams.md) for execution order and trust boundaries,
and the [detailed reference](architecture-reference.md) for interfaces and edge cases.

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
because the provider may bill them. Confirmed Gemini HTTP rejections before streaming
release reservations; uncertain failures retain them. Recorded cost can therefore be an upper bound rather
than an invoice. Free/local calls follow the same mechanism at zero price.

An explicit OpenRouter `--model` consents to that model's catalog price; fallback stays
free-only. `SECREV_ALLOW_PAID=1` also permits a paid default. Budget guarantees assume
accurate provider pricing and enforcement of the requested generation cap; remote billing
cannot be controlled by disconnecting alone. Unknown or unsupported catalog prices are
rejected. A grader's injected paid provider must supply correct prices and honor the cap.

## Verification and assignment requirements

```bash
make test PYTEST_ARGS="-q"
make lint
```

The default tests use `FakeProvider` and make no inference requests. Live tests consume
provider quota or require a local GPU; they are separate [Make targets](../README.md#tests-and-verification).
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

The [specification](SPEC.md#8-verification-and-requirement-mapping) expands this mapping.
Other LLM-generated state (`update_state` and `finish`) follows the same schema/feedback
pattern. A new boundary should register its schema and return validation errors through
the orchestrator rather than trusting model text. See the [extension memo](extension-memo.md)
for scanner triage and human-review preparation, including human approval points.

## Sample and current status

The reviewed [sample report](../samples/assignment-flask.md), [JSON](../samples/assignment-flask.json),
[full trajectory](../samples/assignment-flask.trajectory.jsonl) and [cost line](../samples/assignment-flask.COST.txt)
come from the live OpenRouter fixture run: **completed, 4 model calls, 19.5 seconds, $0.00**.
[Review notes](../samples/REVIEW.md) explain evidence, served models and coverage limits.
Older samples remain available with their limitations; scripted samples are pipeline demos.

| Path | Status |
| --- | --- |
| Ollama / `local` | Implemented; a narrowed strict Flask GPU pass is recorded in `AGENTS.md` §17. A full current four-fixture pass is not established. |
| OpenRouter | Implemented, with verified free fallback and the reviewed sample above. |
| Gemini | Native SDK implementation and offline contracts; live fixture validation remains incomplete. |
| Provider rotation | Accepted design, unfinished; configuration is rejected at runtime. |

## Unfinished work and another week

- The assignment-pinned repository sample remains unavailable; fixture coverage is limited.
- Quote provenance does not prove claim semantics, exploitability, absence or advisory status.
- Native Python has no OS process sandbox; Windows fallback lacks Linux descriptor guarantees.
- Wall-clock checks run between iterations; a blocked request or retry can overrun the limit.
- Python regex matching has no preemptive per-match timeout.
- Output persistence can fail on unwritable/full storage; resume assumes an unchanged checkout.
- Gemini custom-model CLI pricing can warn and remain zero; live tests reject this, but the
  CLI does not universally fail closed. Set correct explicit prices before a paid run.
- Legacy sample cleanup still needs alignment with directory-based output.

With another week: improve deadlines and regex cancellation, harden the native sandbox,
evaluate claim semantics on unfamiliar repositories, and extract report assembly behind
a stage interface before adding lifecycle stages. Detailed provider, operational and
historical context is preserved in the [usage reference](usage.md) and
[architecture reference](architecture-reference.md).

## Submission disclosure

Recorded task estimates total approximately **14 hours 40 minutes before the compliance
audit and subsequent repairs**. This is not a verified stopwatch total. The eight-hour cap
was exceeded; final total hours and personal reflection need the author's confirmation.
The current sample's measured token cost is **$0.00**; that does not establish total
account spending across all development runs. [SUBMISSION.md](../SUBMISSION.md) remains a
draft pending those confirmations and the missing pinned-repository clarification.

## Repository guide

| Location | Contents |
| --- | --- |
| `secrev/` | CLI, orchestrator, providers, tools and safety/accounting boundaries |
| `tests/` | Contract tests, fixture integrations and preflight estimator |
| `samples/` | Reports, provenance, costs and historical attempts |
| `docs/SPEC.md`, `docs/adr/` | Implementation contract and decision history |
| `docs/diagrams.md` | Complete architecture diagrams and detailed flowcharts |
| `README.md` | Complete operational guidance and rationale |
| `docs/PLAN.md`, `AGENTS.md` | Historical plan, validation notes and working agreement |

For changes, run offline tests and lint; regenerate schemas with `make schemas` when models
change. Keep evidence and limitations explicit. No license file is currently included;
public visibility alone would not grant an open-source license. Choose licensing before
presenting the repository as open source; the assignment itself asks for a private repo or archive.
