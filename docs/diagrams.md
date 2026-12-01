# Architecture diagrams — secrev

Complete visual reference for the implemented security-review agent architecture.
For a short introduction, start with the [architecture overview](architecture-overview.md).
The [README](../README.md) covers setup, commands and trade-offs.

The system is a deterministic execution harness around an untrusted, nondeterministic LLM. The model proposes actions; application code validates them, enforces filesystem and budget boundaries, preserves provenance, and constructs the report.

**Implementation revision:** reconciled against git commit `27e7c2e2853c` plus the uncommitted working-tree implementation present on 2026-12-01, including ADR-0025 through ADR-0028 and `secrev/checkpoint.py`. This document describes current behavior, including limitations; it is not an aspirational design document.

## Reading guide

Read sections 1 and 3 for the overall system and execution order; sections 4–8 explain
the security, validation and accounting boundaries. Sections 9–11 cover state, lifecycle
and deployment. Each section includes implementation references and limitations.

- [Trust and guarantee model](#trust-and-guarantee-model)
- [Architecture principles](#architecture-principles)
- [1. System component architecture](#1-system-component-architecture)
- [2. Core types, interfaces and ownership](#2-core-types-interfaces-and-ownership)
- [3. Agent execution loop](#3-agent-execution-loop)
- [4. Workspace isolation and security boundaries](#4-workspace-isolation-and-security-boundaries)
- [5. Structured validation and corrective feedback](#5-structured-validation-and-corrective-feedback)
- [6. Monetary budget enforcement](#6-monetary-budget-enforcement)
- [7. Provider retry and failure handling](#7-provider-retry-and-failure-handling)
- [8. Evidence grounding and report construction](#8-evidence-grounding-and-report-construction)
- [9. Context management, compaction and durable resume state](#9-context-management-compaction-and-durable-resume-state)
- [10. Run lifecycle and partial-result finalization](#10-run-lifecycle-and-partial-result-finalization)
- [11. Deployment and confidentiality boundaries](#11-deployment-and-confidentiality-boundaries)
- [Architecture invariants](#architecture-invariants)
- [Known architectural limitations](#known-architectural-limitations)

## Trust and guarantee model

### Trust classes

| Class | Meaning | Examples |
| --- | --- | --- |
| Trusted enforcement | Deterministic application components that authorize actions before they execute. “Trusted” means part of the enforcement boundary, not infallible. | `Orchestrator`, `ToolRegistry`, `Workspace`, `GroundednessLedger`, `BudgetTracker`, `RetryPolicy`, record validation |
| Untrusted LLM decisions | Model-generated text, tool names, arguments, citations, summaries, and finish claims. They are inputs to validation, never authorization. | assistant messages, tool calls, record proposals, plain-text finish JSON |
| Untrusted repository content | Files, filenames, manifests, comments, and any instructions embedded in them. Physical locality does not make them trusted. | target source files, README content, configuration literals |
| Sensitive outputs | Artifacts and diagnostic logs that can contain repository source, model reasoning, paths, and security observations. API keys are redacted where implemented, but source content is not inherently secret-free. | reports, trajectories, checkpoints, `--log-llm-payloads` output |

### Guarantee categories

| Category | Meaning | Examples in this system |
| --- | --- | --- |
| Deterministically enforced | Application code performs the check before the protected action, within the same process. | schema validation, path string rejection, evidence containment/quote checks, observation cap, output-location containment, checkpoint compatibility checks |
| Conditional on external assumptions | The control is real but depends on truthful external behavior, correct deployment, or unchanged external state. | provider enforcement of output caps, catalog pricing, remote billing behavior, Docker read-only mount usage, checkpoint resume against an unchanged checkout, local GPU runtime behavior |
| Best-effort behavior | Useful protection or observability that cannot be a hard guarantee. | stream abort timing, wall-clock enforcement between iterations, artifact persistence during filesystem failure, search time budget for pathological regexes, OpenRouter quota freshness |

## Architecture principles

- One centralized owner controls the agent lifecycle.
- The LLM proposes actions; deterministic application code authorizes them.
- Workspace access is read-only and mediated by filesystem tools.
- Structured records are schema-validated and accumulated incrementally.
- Accepted records are provenance-validated, not semantically guaranteed.
- Evidence provenance is enforced independently of model reasoning.
- Budget reservation precedes every provider dispatch.
- Execution is bounded by explicit iteration, context, malformed-output, and elapsed-time policies.
- Accepted records survive ordinary terminal failures when output persistence succeeds.
- JSON is the authoritative report representation; Markdown is a rendering.
- Providers and tools are replaceable through defined interfaces, but provider rotation is not currently implemented.
- Trajectories are audit artifacts; checkpoint files are resumable state snapshots, not a second audit log.

---

## 1. System component architecture

```mermaid
flowchart TB
    USER["User / reviewer"] --> CLI["cli.py<br/>argparse entrypoint"]
    CLI --> CFG["config.py<br/>RunConfig resolution"]
    CFG --> ORCH

    subgraph APP["secrev execution harness — trusted enforcement"]
        ORCH["Orchestrator<br/>single lifecycle owner"]

        BUDGET["BudgetTracker<br/>reservation, meter, accounting"]
        RETRY["RetryPolicy<br/>bounded retry policy"]
        GUARDS["Loop guards<br/>iteration, wall clock, malformed, context"]
        LOCALRT["local_runtime.py<br/>optional GPU/model feasibility planner"]
        CTXBUILD["context_state.py<br/>mechanical compaction checkpoint"]

        HISTORY["Conversation history"]
        RECORDS["Records<br/>schema + provenance accepted"]
        SUMMARY["StateSummary<br/>working memory"]
        LEDGER["GroundednessLedger<br/>delivered source evidence"]

        REG["ToolRegistry<br/>parse, validate, dispatch"]
        FS["Filesystem tools<br/>list_dir, read_file, search"]
        RECTOOLS["Record tools<br/>6 record_* tools"]
        ST["State tool<br/>update_state"]
        FIN["finish tool"]
        WS["Workspace<br/>only target-filesystem boundary"]

        P["Provider protocol<br/>chat(request, on_token)"]
        OLLP["OllamaNativeProvider"]
        ORP["OpenAICompatProvider"]
        GEMP["GeminiProvider"]
        FAKEP["FakeProvider<br/>tests/injected only"]

        TRAJ["TrajectoryRecorder<br/>audit JSONL + final JSON"]
        CKPT["checkpoint.py<br/>iteration snapshots + restore"]
        REPORT["Report builder<br/>validated pydantic Report"]
        RENDER["render.py<br/>Markdown rendering"]

        ORCH --> BUDGET
        ORCH --> RETRY
        ORCH --> GUARDS
        ORCH -->|auto-select local mode only| LOCALRT
        ORCH --> CTXBUILD
        ORCH --> HISTORY
        ORCH --> RECORDS
        ORCH --> SUMMARY
        ORCH --> LEDGER
        ORCH --> REG
        ORCH -->|ChatRequest| P
        ORCH --> TRAJ
        ORCH --> CKPT
        ORCH --> REPORT

        REG --> FS
        REG --> RECTOOLS
        REG --> ST
        REG --> FIN
        FS --> WS
        FS --> LEDGER
        RECTOOLS --> LEDGER
        RECTOOLS --> RECORDS
        ST --> SUMMARY
        FIN --> LEDGER
        FIN --> RECORDS
        RECORDS --> CTXBUILD
        LEDGER --> CTXBUILD
        SUMMARY --> CTXBUILD

        P -.-> OLLP
        P -.-> ORP
        P -.-> GEMP
        P -.-> FAKEP

        RECORDS --> REPORT
        LEDGER --> REPORT
        REPORT --> RENDER
    end

    P --> DECIDE["Untrusted LLM decisions<br/>text and proposed tool calls"]
    DECIDE -->|validated before any action| ORCH

    WS -->|read-only mediated operations| REPO[("Untrusted target repository")]
    OLLP -->|native POST /api/chat| OLL["Local Ollama"]
    ORP -->|POST /chat/completions<br/>GET /models and /key| ROUTER["OpenRouter API"]
    GEMP -->|google-genai generate_content_stream| GOOGLE["Gemini API"]

    REPORT --> JSON[("out-stem.json")]
    RENDER --> MD[("out-stem.md")]
    TRAJ --> TART[("out-stem.trajectory.jsonl<br/>out-stem.trajectory.json")]
    CKPT --> CART[("out-stem.checkpoint.jsonl")]

    classDef enforcement fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef security fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef untrusted fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    classDef sensitive fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef external fill:#f1f5f9,stroke:#64748b,color:#1e293b

    class ORCH,BUDGET,RETRY,GUARDS,REG,CTXBUILD,LOCALRT enforcement
    class WS,LEDGER,FS,RECTOOLS,ST,FIN security
    class REPO,DECIDE untrusted
    class JSON,MD,TART,CART sensitive
    class OLL,ROUTER,GOOGLE external
```

Solid arrows in this diagram are control or data flow; dotted arrows from `Provider protocol` are interface realizations. Provider implementations are trusted transport adapters, while their response content remains untrusted model output. `checkpoint.py` represents both the writer and restore/validation helpers; the durable artifact is sensitive because it includes conversation and source-derived state. `Loop guards` and `Report builder` are logical `Orchestrator` responsibilities rather than separately instantiated classes.

OpenRouter's server-side model fallback chain is implemented. Cross-provider rotation is parsed but rejected during normal CLI orchestrator construction as unfinished. `FakeProvider` is test-only and is not a CLI provider mode.

*Implementation references:* `secrev/orchestrator.py` (`Orchestrator`), `secrev/config.py` (`RunConfig`, `output_paths`), `secrev/tools/registry.py` (`ToolRegistry`), `secrev/workspace.py` (`Workspace`), `secrev/checkpoint.py` (`CheckpointWriter`, `CheckpointState`), `secrev/local_runtime.py` (`plan_local_runtime`), `secrev/providers/base.py` (`Provider`).

---

## 2. Core types, interfaces and ownership

This is a simplified type model. It shows the implemented ownership seams without pretending that a single `RunState` class exists; run state is held in typed `Orchestrator` attributes.

```mermaid
classDiagram
    class Orchestrator {
        +run()
        -_loop()
        -_prepare_context()
        -_call_with_retries()
        -_record_response()
        -_append_response_and_collect()
        -_dispatch_one()
        -_finalize()
        -_checkpoint_state()
        -_restore_checkpoint()
    }

    class RunConfig
    class RunResult {
        +outcome
        +report
        +report_md
        +report_json
        +trajectory_json
    }

    class Provider {
        <<protocol>>
        +name
        +chat(request, on_token)
    }
    class ChatRequest {
        +messages
        +tools
        +max_tokens
    }
    class ChatResponse {
        +text
        +tool_calls
        +usage
        +finish_reason
        +model
        +reasoning
    }
    class RawToolCall {
        +id
        +name
        +arguments
    }
    class Usage {
        +prompt_tokens
        +completion_tokens
        +estimated
    }

    class BudgetTracker {
        +reserve(prompt_chars, input_token_bound)
        +meter(n_new_tokens)
        +charge(usage, prompt_chars)
        +charge_uncertain()
        +release_unbilled()
    }
    class Reservation {
        +max_tokens
        +worst_case_cost
        +est_prompt_tokens
        +est_prompt_cost
    }
    class RetryPolicy {
        +call(fn, on_retry, can_afford)
    }

    class ToolRegistry {
        +register(spec)
        +schemas()
        +names()
        +dispatch(name, raw_arguments, ctx)
    }
    class ToolSpec {
        +name
        +description
        +args_model
        +handler
    }
    class ToolContext {
        +workspace
        +ledger
        +records
        +seq
        +iteration
        +state_summary
    }
    class ToolOutput {
        +ok
        +model_text
        +record_id
        +error_kind
        +meta
    }

    class Workspace {
        +list_dir(rel, depth)
        +read_lines(rel, start_line, end_line)
        +search(pattern, glob, max_results)
    }
    class GroundednessLedger {
        +add_seen(file_path)
        +add_read(file_path, start, lines, seq)
        +verify(evidence)
        +refs_for(evidence)
        +snapshot()
        +from_snapshot(data)
    }

    class Records
    class StateSummary
    class Report
    class TrajectoryRecorder {
        +emit(type, payload, parent_seq, iteration)
        +finalize(summary, out_path)
    }
    class CheckpointWriter {
        +append(run_id, state)
        +close()
    }
    class CheckpointState {
        +messages
        +records
        +ledger
        +budget
        +counters
        +context
        +provider
        +config
    }

    Orchestrator --> RunConfig : configured by
    Orchestrator o-- Workspace : creates and owns
    Orchestrator o-- BudgetTracker : creates and owns
    Orchestrator o-- RetryPolicy : creates and owns
    Orchestrator o-- ToolRegistry : creates and owns
    Orchestrator o-- GroundednessLedger : creates and owns
    Orchestrator o-- Records : creates and owns
    Orchestrator o-- TrajectoryRecorder : creates and owns during run
    Orchestrator --> StateSummary : current working memory
    Orchestrator --> Provider : depends on interface
    Orchestrator ..> RunResult : returns
    Orchestrator ..> Report : builds
    Orchestrator ..> CheckpointWriter : writes through
    Orchestrator ..> CheckpointState : snapshots/restores

    Provider <|.. OllamaNativeProvider
    Provider <|.. OpenAICompatProvider
    Provider <|.. GeminiProvider
    Provider <|.. FakeProvider
    Provider ..> ChatRequest
    Provider ..> ChatResponse
    ChatResponse --> RawToolCall
    ChatResponse --> Usage

    BudgetTracker ..> Reservation
    ToolRegistry o-- ToolSpec
    ToolRegistry ..> ToolContext
    ToolRegistry ..> ToolOutput
    ToolContext --> Workspace
    ToolContext --> GroundednessLedger
    ToolContext --> Records
    ToolContext --> StateSummary
    CheckpointWriter ..> CheckpointState
```

Relationship notation: `o--` means ownership/lifetime control, `-->` means a reference or dependency, `..>` means creation/use without ownership, and `<|..` means implementation of the provider interface. `Orchestrator` creates most policy/state objects itself, but provider implementations can also be injected by tests.

*Implementation references:* `secrev/orchestrator.py` (`Orchestrator`, `RunResult`), `secrev/providers/base.py` (`Provider`, `ChatRequest`, `ChatResponse`, `RawToolCall`, `Usage`), `secrev/budget.py` (`BudgetTracker`, `Reservation`), `secrev/retry.py` (`RetryPolicy`), `secrev/tools/registry.py` (`ToolRegistry`, `ToolSpec`, `ToolContext`, `ToolOutput`), `secrev/checkpoint.py` (`CheckpointWriter`, `CheckpointState`).

---

## 3. Agent execution loop

```mermaid
sequenceDiagram
    autonumber

    participant O as Orchestrator
    participant B as BudgetTracker
    participant P as Provider
    participant T as ToolRegistry
    participant H as Tool handler
    participant K as CheckpointWriter
    participant J as Trajectory

    loop Until terminal outcome
        O->>O: Check iteration and elapsed-time guards
        O->>O: Prepare context and compact once at 70 percent if possible
        O->>O: Build full request snapshot and input bound
        O->>B: Reserve this attempt

        alt Reservation refused
            B-->>O: None through BudgetExhausted path
            O->>J: budget_event action=refuse
            Note over O: No provider dispatch, then finalize partial results
        else Reservation accepted
            B-->>O: Reservation and clamped max_tokens
            O->>J: llm_request full snapshot
            O->>P: chat(request, on_token=meter)
            P-->>O: ChatResponse or ProviderError

            alt Successful ChatResponse
                O->>B: Charge known usage or conservative reservation
                O->>J: llm_response before accepting actions
                alt finish_reason is aborted
                    O->>J: llm_abort
                    Note over O: Model actions are discarded and the run stops budget_exhausted
                else actions may be considered
                    O->>O: Append assistant response
                    opt Narrow local compatibility recovery
                        O->>O: Recover exact plain-text finish JSON<br/>only for ollama-native
                    end

                    loop Each structured tool call
                        O->>J: tool_call raw arguments
                        O->>T: dispatch(name, raw arguments, context)
                        T->>T: parse, schema-validate, limited coercion
                        alt Validation failed
                            T-->>O: corrective ToolOutput error
                        else Validation passed
                            T->>H: execute handler
                            H-->>T: ToolOutput
                            T-->>O: result or domain error
                        end
                        O->>J: tool_result exact result and metadata
                        O->>O: Append tool message to history
                    end

                    O->>J: checkpoint event
                    O->>K: append complete-iteration snapshot
                    O->>O: Evaluate finish and malformed limits
                end
            else ProviderError
                O->>B: Release confirmed-unbilled or charge uncertain reservation
                O->>J: failed llm_response
                Note over O,P: RetryPolicy decides whether another reserved attempt occurs
            end
        end
    end

    O->>O: Finalize structured report
    O->>J: Finalize trajectory
    O->>K: Close checkpoint JSONL
```

The checkpoint boundary is a completed iteration: response accounting is complete and every tool call in that iteration has been dispatched. A crash inside a later multi-tool batch resumes from the previous completed iteration, not the partial batch. Resume creates a new run id and artifact set; it does not append to a completed trajectory.

The plain-text finish recovery is deliberately narrow: local `ollama-native` only, no structured tool calls, the entire assistant text must be one JSON object or exact `{"name": "finish", "arguments": ...}` wrapper, and the payload must pass normal `FinishArgs` validation before dispatch through the same registry path. The original `llm_response` still records the malformed plain-text output; only the synthesized `tool_call` is marked `recovered_from_text: plain_text_json`. It is a compatibility workaround, not evidence of correct structured tool use.

*Implementation references:* `secrev/orchestrator.py` (`Orchestrator._loop`, `_call_with_retries`, `_record_response`, `_append_response_and_collect`, `_dispatch_one`, `_write_checkpoint`, `_restore_checkpoint`), `secrev/checkpoint.py` (`CheckpointWriter.append`, `load_latest_checkpoint`, `validate_compatibility`).

---

## 4. Workspace isolation and security boundaries

```mermaid
flowchart TB
    MODEL["Untrusted LLM tool arguments"] --> REG["ToolRegistry<br/>JSON and schema validation"]
    REG --> FS["Filesystem tool handler"]
    FS --> VALID["Workspace string validation<br/>before path syscalls"]

    VALID --> PATH{"Valid relative path?"}
    PATH -->|No| REJECT["Reject; return corrective feedback"]
    PATH -->|Yes| PLATFORM{"Descriptor-based access available?"}

    PLATFORM -->|Yes, POSIX| FD["Root-relative descriptor traversal<br/>O_NOFOLLOW, O_DIRECTORY, O_CLOEXEC"]
    PLATFORM -->|No, fallback| FALLBACK["Resolved-path containment<br/>lstat plus nonblocking open/fstat"]

    FD --> FILE["Operation-specific checks"]
    FALLBACK --> FILE

    FILE --> SAFE{"Permitted target?"}
    SAFE -->|No| REJECT
    SAFE -->|Yes| READ["Read-only list/read/search operation"]

    READ --> LIMIT["Apply file, line, byte, result,<br/>search and delivery limits"]
    LIMIT --> RESULT["Structured tool result<br/>fenced untrusted content"]

    subgraph OS["Optional independent deployment enforcement"]
        ROMOUNT["Docker read-only bind mount"]
    end
    ROMOUNT -.-> READ

    subgraph OUTPUT["Output isolation"]
        OUTCHECK["validate_output_location<br/>all derived artifacts outside workspace"]
        OUTDIR["Separate writable output location"]
        OUTCHECK --> OUTDIR
    end

    classDef enforcement fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef security fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef reject fill:#fee2e2,stroke:#dc2626,color:#7f1d1d
    classDef untrusted fill:#ffedd5,stroke:#ea580c,color:#7c2d12

    class MODEL untrusted
    class REG,OUTCHECK enforcement
    class VALID,FD,FILE,ROMOUNT,READ,LIMIT security
    class REJECT reject
```

String validation rejects empty paths, NUL bytes, absolute paths, home expansion, drive/UNC forms, backslash-containing components, and `..` traversal before target access. POSIX descriptor traversal refuses symlinks with `O_NOFOLLOW`; final files are opened nonblocking and checked with `fstat`. The fallback path has weaker platform guarantees but still uses containment, `lstat`, nonblocking open, and `fstat` checks.

Operation-specific behavior includes regular-file checks, binary detection, size caps, depth/result caps, and hardlink protection. A multiply-hardlinked regular file is redacted for `read_file`; search skips such files. There is no shell, write, delete, execute, or network tool for target content.

The application boundary is deterministic for validated paths, but it is not a general process sandbox. Docker's read-only mount is an independent kernel control only when the documented mount is actually used. Output paths are validated outside the workspace, including the checkpoint and trajectory artifacts.

*Implementation references:* `secrev/workspace.py` (`_validate`, `Workspace._open_dir`, `_open_file_checked`, `read_lines`, `list_dir`, `search`, `_read_lines_fallback`, `_list_dir_fallback`, `_search_fallback`), `secrev/tools/fs_tools.py` (`list_dir`, `read_file`, `search`), `secrev/config.py` (`validate_output_location`).

---

## 5. Structured validation and corrective feedback

```mermaid
flowchart TD
    RAW["Raw structured LLM tool call"] --> LOOKUP{"Registered tool?"}
    LOOKUP -->|No| FEEDBACK["Actionable corrective feedback"]
    LOOKUP -->|Yes| PARSE["Parse raw arguments as JSON"]
    PARSE --> ISOBJECT{"JSON object?"}
    ISOBJECT -->|No| FEEDBACK
    ISOBJECT -->|Yes| STRICT["Strict pydantic validation<br/>extra fields forbidden"]
    STRICT --> VALID{"Valid arguments?"}

    VALID -->|Yes| DISPATCH["Execute tool handler"]
    VALID -->|No| COERCE["Limited rescue: top-level strings<br/>that parse as objects or arrays"]
    COERCE --> REVALIDATE{"Revalidation successful?"}
    REVALIDATE -->|No| FEEDBACK
    REVALIDATE -->|Yes| DISPATCH

    DISPATCH --> KIND{"Tool category"}
    KIND -->|Filesystem| FS["Workspace security checks"]
    KIND -->|Record| EVIDENCE["Evidence provenance and domain checks"]
    KIND -->|update_state| STATE["Bounded working-memory validation"]
    KIND -->|finish| COVERAGE["Source-read and category coverage checks"]

    FS --> RESULT{"Accepted?"}
    EVIDENCE --> RESULT
    STATE --> RESULT
    COVERAGE --> RESULT

    RESULT -->|Yes| ACCEPT["Mutate accepted state<br/>and append result to history"]
    RESULT -->|No| FEEDBACK

    FEEDBACK --> LOG["Record exact rejection in trajectory"]
    LOG --> LIMITS{"Malformed or iteration limit reached?"}
    LIMITS -->|No| NEXT["Subsequent model decision"]
    LIMITS -->|Yes| STOP["Finalize partial report"]
    ACCEPT --> NEXT

    classDef enforcement fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef untrusted fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    classDef reject fill:#fee2e2,stroke:#dc2626,color:#7f1d1d

    class RAW untrusted
    class PARSE,STRICT,COERCE,DISPATCH,COVERAGE enforcement
    class FEEDBACK,STOP reject
```

Strict validation always runs first. The coercion path is not general normalization: it only replaces top-level string values that fully parse as JSON objects or arrays, then revalidates the entire payload. Coerced keys are persisted in `tool_result.coerced_args`. Raw malformed arguments remain in the trajectory; invalid argument strings are wrapped in assistant history so strict providers can parse replayed tool-call JSON.

The tool surface has 11 tools: `list_dir`, `read_file`, `search`, `update_state`, six `record_*` tools, and `finish`. The prompt requires `update_state` every turn and the orchestrator nudges when it is missing, but this is not enforced as a hard per-turn precondition; missing state becomes fatal only if the 70% compaction trigger is reached without valid state.

Current malformed accounting increments for these tool error kinds: `unknown_tool`, `bad_json`, `schema_violation`, `ungrounded`, `unseen_manifest`, `bad_pattern`, and `empty_range`. A no-tool plain-text assistant response also increments. The cap is three consecutive malformed actions. Successful calls reset the streak; failures outside the defined malformed kinds reset it, and `finish` failures are excluded from incrementing by current implementation. This exact accounting is implementation behavior, not a claim that it is the ideal policy.

*Implementation references:* `secrev/tools/registry.py` (`ToolRegistry.dispatch`, `_coerce_stringified_values`), `secrev/tools/record_tools.py` (`finish`, `_verify_all`, `_accept`, `record_dependencies`), `secrev/tools/state_tools.py` (`update_state`), `secrev/orchestrator.py` (`_MALFORMED_TOOL_ERROR_KINDS`, `_append_response_and_collect`, `_dispatch_one`).

---

## 6. Monetary budget enforcement

```mermaid
flowchart TD
    START["Prepare provider attempt"] --> SNAP["Full request snapshot<br/>messages, tool schemas, settings, model, fallback"]
    SNAP --> BOUND["Input bound<br/>UTF-8 serialized bytes + 1024<br/>+ 128 per message/tool schema"]
    BOUND --> RESERVE["BudgetTracker.reserve"]
    PRICE["Configured or catalog pricing"] --> RESERVE

    RESERVE --> AFFORD{"Worst case affordable<br/>and at least 256 output tokens?"}
    AFFORD -->|No| STOP["budget_exhausted<br/>No provider dispatch"]
    AFFORD -->|Yes| CAP["Clamp max_tokens<br/>and dispatch attempt"]

    CAP --> METER["Streaming meter<br/>provider-specific conservative output deltas"]
    METER --> ABORT{"Abort threshold reached?"}

    ABORT -->|Yes| CANCEL["Best-effort stream cancellation<br/>discard model actions"]
    ABORT -->|No| OUTCOME["Provider attempt outcome"]

    CANCEL --> UNKNOWN["Charge entire reservation<br/>as conservative upper bound"]

    OUTCOME --> BILLING{"Billing/usage outcome"}
    BILLING -->|Known successful usage| ACTUAL["Charge reported usage"]
    BILLING -->|Estimated or unknown usage| UNKNOWN
    BILLING -->|Confirmed unbilled rejection| RELEASE["Release reservation"]
    BILLING -->|Other failure| UNKNOWN

    ACTUAL --> ACCOUNT["Update spent and trajectory cost fields"]
    UNKNOWN --> ACCOUNT
    RELEASE --> ACCOUNT
    ACCOUNT --> NEXT["Continue, retry, or finalize"]
    NEXT -->|Another attempt| START

    classDef control fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef conditional fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef stop fill:#fee2e2,stroke:#dc2626,color:#7f1d1d

    class RESERVE,CAP,ACCOUNT control
    class METER,CANCEL,PRICE conditional
    class STOP stop
```

Reservation is deterministic before dispatch. The monetary guarantee is conditional on correct pricing, provider enforcement of generation caps, truthful usage/billing behavior, and the conservatism of byte/framing input estimates. Stream cancellation is best-effort: a remote provider may already have incurred cost.

The meter callback is conceptually an output-cost estimator, not a provider-neutral tokenizer. OpenAI-compatible and Gemini paths meter byte-oriented generated deltas. Ollama uses character-derived estimates and currently passes cumulative estimates into a meter that also accumulates; in a nonzero-priced local configuration this double-counts output and can abort earlier than intended. These are conservative controls and can overestimate; they are not invoice-grade token measurements.

OpenRouter token pricing is fetched from `/models` before inference, and missing or unparseable token pricing fails closed. Explicit models head the fallback chain and may be paid; `SECREV_ALLOW_PAID=1` is the other paid-consent path. Fallback entries must verify as free. Fixed/request/image charge shapes are outside the token accounting model, and cache-token price fields are not represented in `BudgetTracker`. Gemini has no pricing API in this architecture, so configured per-million-token prices are accounting inputs. Local/free zero-priced runs still execute the same reservation machinery.

*Implementation references:* `secrev/budget.py` (`BudgetTracker.reserve`, `meter`, `charge`, `charge_uncertain`, `release_unbilled`, `MIN_USEFUL_TOKENS`), `secrev/orchestrator.py` (`_input_token_bound`, `_reserve_request`, `_record_response`, `_chat`), `secrev/providers/openai_compat.py` (`model_pricing`), `secrev/providers/ollama_native.py` (`_consume_stream`), `secrev/providers/gemini_native.py` (`chat`).

---

## 7. Provider retry and failure handling

```mermaid
sequenceDiagram
    autonumber

    participant O as Orchestrator
    participant R as RetryPolicy
    participant B as BudgetTracker
    participant P as Provider
    participant J as Trajectory

    O->>R: call(dispatch_attempt, on_retry, can_afford)

    loop Up to 5 attempts
        R->>O: invoke dispatch_attempt
        O->>B: reserve and clamp this attempt independently

        alt Reservation refused
            B-->>O: BudgetExhausted
            O->>J: budget_event action=refuse
            Note over O: Stop budget_exhausted without provider dispatch
        else Reservation accepted
            O->>J: llm_request with attempt number
            O->>P: dispatch streaming chat attempt

            alt Successful response
                P-->>O: ChatResponse
                O-->>R: return response
                R-->>O: return response to loop owner
                O->>B: reconcile usage after return
            else Provider failure
                P-->>O: ProviderError status/retryability/metadata/billable
                O->>B: release confirmed-unbilled or charge uncertain reservation
                O->>J: failed llm_response
                O-->>R: raise ProviderError

                alt Retryable and attempts remain
                    R->>R: compute Retry-After or backoff wait
                    R->>O: invoke can_afford reservation check
                    R->>O: invoke on_retry callback
                    O->>J: llm_retry with wait and metadata
                    R->>R: sleep bounded wait
                else Terminal failure
                    R-->>O: raise ProviderError
                    Note over O: Stop provider_failure and finalize partial results
                end
            end
        end
    end
```

Exact backoff policy: honor `Retry-After` when present; for 429 without it, wait uniformly between 5 seconds and `min(30, 15 × attempt)` seconds; for other retryable failures, use full jitter between 0 and `min(30, 2^(attempt-1))` seconds. The default maximum is five attempts.

OpenAI-compatible transport treats 429 and 5xx as retryable, but OpenRouter quota resets beyond a 120-second horizon are classified as non-retryable quota exhaustion. Structured rate-limit metadata and generation POST counters are recorded for observability; OpenRouter runs also probe `/key` free-model quota at start and end without using it as proactive pacing. Each retry is a new billable-risk attempt with its own reservation and emitted request snapshot.

OpenRouter server-side fallback is model fallback inside one provider request and is distinct from cross-provider rotation. Each generation sends at most three entries: the primary model, one rotating preferred/discovered free fallback, and the `openrouter/free` catch-all when present. Provider-reported served models are recorded in responses and `run_metadata.served_models`. Cross-provider rotation remains unfinished and is rejected during normal CLI orchestrator construction.

*Implementation references:* `secrev/retry.py` (`RetryPolicy.call`, `_rate_limit_wait`, `_jittered`), `secrev/orchestrator.py` (`_call_with_retries`, `_record_retry`, `_chat`), `secrev/providers/openai_compat.py` (`chat`, `_classify_rate_limit`, `_extract_rate_limit`).

---

## 8. Evidence grounding and report construction

```mermaid
flowchart TB
    subgraph EXPLORE["Evidence acquisition — untrusted source content"]
        CALL["Validated read_file or search call"]
        WS["Workspace security boundary"]
        RAW["Candidate numbered source lines"]
        LIMIT["Apply delivery caps before registration"]
        LEDGER[("GroundednessLedger<br/>in-memory exact delivered lines")]
        RESULT["Fenced tool result<br/>in conversation history"]

        CALL --> WS --> RAW --> LIMIT
        LIMIT --> LEDGER
        LIMIT --> RESULT
    end

    RESULT --> MODEL["Untrusted LLM analysis"]

    subgraph RECORD["Record acceptance boundary — trusted enforcement"]
        CLAIM["Structured record proposal"]
        SCHEMA["Pydantic schema validation"]
        CHECK["Ledger provenance verification"]
        VALID{"All evidence accepted?"}
        RULES{"Domain and coverage rules accepted?"}
        STORE[("Accepted Records")]
        FEEDBACK["Corrective feedback<br/>no record mutation"]

        CLAIM --> SCHEMA --> CHECK --> VALID
        LEDGER --> CHECK
        VALID -->|Yes| RULES
        VALID -->|No| FEEDBACK
        RULES -->|Yes| STORE
        RULES -->|No| FEEDBACK
    end

    MODEL --> CLAIM
    FEEDBACK --> MODEL

    subgraph OUTPUT["Deterministic report construction"]
        BUILD["Report builder<br/>attach trajectory references"]
        JSON["Validated Report JSON"]
        MD["Markdown rendering"]
        BUILD --> JSON --> MD
    end

    STORE --> BUILD
    LEDGER --> BUILD

    classDef untrusted fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    classDef evidence fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef core fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef sensitive fill:#fef3c7,stroke:#d97706,color:#78350f

    class RAW,RESULT,MODEL,CLAIM untrusted
    class LEDGER,CHECK,LIMIT,RULES evidence
    class SCHEMA,STORE,BUILD core
    class JSON,MD sensitive
```

`list_dir` marks paths as seen but does not create source evidence. `read_file` registers only lines actually delivered after workspace and tool formatting caps. `search` registers only delivered single-line hits. The ledger stores those lines in memory; citation verification does not reread the workspace.

Evidence is accepted only when the cited range is contained in one delivered interval for the same path and the nonblank quote appears in those lines after whitespace normalization. Normalization removes all whitespace, so the contiguous non-whitespace characters must match exactly. `record_dependency_posture` additionally requires declared manifests to have been seen.

Report references combine the accepting record `tool_call` sequence number with the supplying read/search `tool_call` sequence numbers. These references support auditability; they do not prove the prose interpretation, exploitability, impact, or completeness. Accepted structured records are schema- and provenance-validated, not semantically guaranteed.

*Implementation references:* `secrev/ledger.py` (`GroundednessLedger.add_read`, `verify`, `refs_for`, `snapshot`), `secrev/tools/fs_tools.py` (`read_file`, `search`, `SOURCE_TEXT_CAP`), `secrev/tools/record_tools.py` (`_verify_all`, `_accept`, `record_dependencies`), `secrev/orchestrator.py` (`_with_refs`, `_build_report`).

---

## 9. Context management, compaction and durable resume state

```mermaid
flowchart TD
    HISTORY[("Conversation history")]
    RECORDS[("Accepted Records")]
    LEDGER[("Evidence ledger")]
    SUMMARY[("StateSummary")]

    HISTORY --> EST["Estimate context<br/>chars/3 initially, or last provider prompt tokens<br/>plus delta chars/2"]
    EST --> TRIGGER{"Estimate above 70%<br/>and no compaction used?"}

    TRIGGER -->|No| GUARD{"Estimate above 90% guard?"}
    TRIGGER -->|Yes| VALID{"Valid StateSummary available?"}

    VALID -->|No| STOP["context_overflow<br/>finalize partial report"]
    VALID -->|Yes| BUILD["Build deterministic state checkpoint"]

    RECORDS --> BUILD
    LEDGER --> BUILD
    SUMMARY --> BUILD

    BUILD --> COMPACT["Replace history with<br/>system prompt + checkpoint + last 6 messages"]
    HISTORY -.->|older messages discarded| COMPACT
    COMPACT --> REEST["Re-estimate context"]
    REEST --> GUARD

    GUARD -->|Yes| STOP
    GUARD -->|No| REQUEST["Construct next provider request"]

    REQUEST --> RESPONSE["LLM response and validated tools"]
    RESPONSE -->|appended assistant/tool messages| HISTORY
    RESPONSE -->|accepted record_* calls| RECORDS
    RESPONSE -->|successful read/search metadata| LEDGER
    RESPONSE -.->|accepted update_state only| SUMMARY

    subgraph DURABLE["Separate durable recovery mechanism"]
        ITEREND["Completed iteration boundary"]
        SNAP["Exact CheckpointState JSON snapshot"]
        CFILE[("out-stem.checkpoint.jsonl")]
        ITEREND --> SNAP --> CFILE
    end

    HISTORY --> SNAP
    RECORDS --> SNAP
    LEDGER --> SNAP
    SUMMARY --> SNAP

    classDef persistent fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef sensitive fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef warning fill:#fee2e2,stroke:#dc2626,color:#7f1d1d

    class RECORDS,LEDGER,SUMMARY persistent
    class CFILE sensitive
    class STOP warning
```

Compaction is one-shot. At the first estimate above 70% of configured context, a valid `StateSummary` is required; the orchestrator replaces history with the original system prompt, a deterministic checkpoint built from accepted records/ledger/state, and the last six messages. If the estimate remains above the 90% guard, the run stops with `context_overflow`.

The fixed six-message suffix is a known protocol limitation: it can split an assistant/tool-call transaction or retain a tool response without its initiating assistant call. Some providers may reject such history. This is current implementation behavior and is not depicted as atomic turn preservation. The estimator also counts message `content` characters only; tool-call arguments and reasoning metadata can make actual provider context larger than the estimate.

Durable checkpoints are separate from conversational compaction. Each completed iteration appends an exact validated JSON snapshot containing messages, records, ledger, budget spent, counters, context state, provider state, and a compatibility fingerprint. `--resume-from` loads the latest hash-valid checkpoint, requires the conventional companion trajectory JSONL, copies only the state-relevant trajectory prefix through the selected checkpoint into the new run, refuses already-finished checkpoints, and starts a new linked artifact set without overwriting existing outputs. The current compatibility fingerprint covers workspace, provider, model, budget, iteration/wall-clock/output-token limits, token prices, context size, and system-prompt hash. It does **not** cover base URL or sampling settings, although ADR-0026 names them as intended compatibility inputs.

A resumed report carries `run_metadata.resumed_from` lineage. `state_sha256` is a self-consistency check, not a signature or authentication boundary; resume only from artifact sets the reviewer trusts. The companion trajectory proves artifact pairing and provides lineage, but production resume does not reconstruct and compare the checkpoint against that trajectory; `checkpoint_verify.py` is a test/event-verification aid, not a runtime gate. Resume assumes the target checkout did not change; the system cannot enforce that external condition.

Current write order is checkpoint line first and trajectory `checkpoint` event second, opposite the ordering stated in ADR-0026. A crash between those writes can leave a checkpoint line that fail-closed lineage validation later rejects because the companion trajectory lacks the matching event. Wall-clock elapsed time is not checkpointed, so each resumed attempt receives a fresh `--max-wall-seconds` budget. The original chain-start OpenRouter quota is not restored; a resumed OpenRouter run probes a new start value instead, so chain-wide delta observability can be incomplete even though generation counters are restored.

*Implementation references:* `secrev/orchestrator.py` (`_estimated_context_tokens`, `_prepare_context`, `_compact_context`, `_checkpoint_state`, `_restore_checkpoint`), `secrev/context_state.py` (`build_state_checkpoint`), `secrev/checkpoint.py` (`CheckpointState`, `CheckpointWriter`, `load_latest_checkpoint`, `lineage_events_for_checkpoint`, `validate_compatibility`), `secrev/checkpoint_verify.py` (`verify_checkpoint`, test aid).

---

## 10. Run lifecycle and partial-result finalization

```mermaid
flowchart TD
    INIT["Resolve CLI/env configuration"]
    VALID{"Handled initialization successful?"}

    INIT --> VALID
    VALID -->|No| INITFAIL["Configuration/startup failure<br/>handled errors exit 2"]
    VALID -->|Yes| RESUME{"resume_from supplied?"}

    RESUME -->|No| OPEN["Open new trajectory and checkpoint writers"]
    RESUME -->|Yes| LOAD["Load, hash-check, restore,<br/>and compatibility-check latest checkpoint"]
    LOAD --> LINEAGE["Copy source trajectory prefix<br/>through the selected checkpoint"]
    LINEAGE --> OPEN

    OPEN --> RUN["Emit run_start and optional resume linkage<br/>then execute agent loop"]
    RUN --> DECISION{"Execution outcome"}

    DECISION -->|Continue| RUN
    DECISION -->|finish accepted| SUCCESS["completed"]
    DECISION -->|budget exhausted| PARTIAL["terminal partial outcome"]
    DECISION -->|iteration cap| PARTIAL
    DECISION -->|timeout between iterations| PARTIAL
    DECISION -->|context overflow| PARTIAL
    DECISION -->|malformed output| PARTIAL
    DECISION -->|provider failure| PARTIAL
    DECISION -->|unexpected loop exception| PARTIAL

    SUCCESS --> FINALIZE["Construct validated report<br/>from accepted Records and coverage notes"]
    PARTIAL --> FINALIZE

    FINALIZE --> WRITEJSON["Write output-directory/report.json"]
    WRITEJSON --> WRITEMD["Write output-directory/report.md"]
    FINALIZE -.-> REPORTFAIL["Report build/write failure<br/>best-effort internal_error event"]

    WRITEMD --> QUOTA["OpenRouter end quota probe when applicable"]
    REPORTFAIL --> QUOTA
    QUOTA --> TRACE["Write final validated trajectory JSON<br/>and close checkpoint JSONL"]
    TRACE --> RESULT["Return RunResult<br/>exit 0 completed, 3 degraded"]
    TRACE -.-> TRACEFAIL["Trajectory/checkpoint persistence failure<br/>can escape normal result path"]

    classDef complete fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef partial fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef failure fill:#fee2e2,stroke:#dc2626,color:#7f1d1d

    class SUCCESS complete
    class PARTIAL partial
    class INITFAIL,REPORTFAIL,TRACEFAIL failure
```

An accepted `finish` requires at least one successful source read and either a record or explicit coverage-gap reason for every attack-surface category. Zero observations is valid. Completion is not a claim of exhaustive or semantically correct security coverage.

Exceptions raised inside the main loop converge on common finalization where possible. Report build/write failures are caught only if trajectory emission still works; trajectory emission/finalization and checkpoint close failures are filesystem-dependent and can escape the normal `RunResult` path. Likewise, errors before the loop's protected region are not all guaranteed to produce partial artifacts.

The wall-clock guard is checked between iterations. A blocked provider call or retry sleep can exceed the configured elapsed time; it is not a preemptive deadline.

*Implementation references:* `secrev/cli.py` (`main`), `secrev/orchestrator.py` (`run`, `_loop`, `_finalize`, `_build_report`, `_generated_coverage`), `secrev/trajectory.py` (`TrajectoryRecorder.emit`, `finalize`), `secrev/checkpoint.py` (`CheckpointWriter.close`).

---

## 11. Deployment and confidentiality boundaries

```mermaid
flowchart TB
    USER["Reviewer"] --> NATIVE
    USER --> DOCKER

    subgraph HOST["Host execution environment"]
        subgraph NATIVE["Native execution"]
            NP["secrev Python process"]
            NG["Application-level workspace enforcement"]
            NP --> NG
        end

        subgraph DOCKER["Docker execution"]
            DP["secrev container"]
            DG["Application-level workspace enforcement"]
            ROM["Read-only repository bind mount"]
            OUTM["Writable output bind mount"]
            DP --> DG
            DP --> OUTM
        end

        OLLAMA["Local Ollama inference<br/>native /api/chat"]
        OUTDIR["Writable output directory on host"]
    end

    subgraph UNTRUSTED["Untrusted data"]
        REPO[("Target repository<br/>untrusted regardless of location")]
    end

    subgraph REMOTE["External provider trust boundary"]
        OPENROUTER["OpenRouter API<br/>OPENROUTER_API_KEY"]
        GEMINI["Gemini API<br/>GEMINI_API_KEY"]
    end

    subgraph ARTIFACTS["Potentially sensitive output artifacts"]
        OUT[("reports, trajectories,<br/>checkpoints, diagnostic logs")]
    end

    NG -->|mediated read-only operations| REPO
    ROM -->|kernel-enforced read-only view| REPO
    DG --> ROM

    NP --> OUTDIR
    DP --> OUTM
    OUTM --> OUTDIR
    OUTDIR --> OUT

    NP -->|local inference prompts| OLLAMA
    DP -->|host.docker.internal<br/>local inference prompts| OLLAMA

    NP -->|source excerpts, prompts,<br/>tool schemas/history| OPENROUTER
    NP -->|source excerpts, prompts,<br/>tool schemas/history| GEMINI
    DP -.->|possible with explicit provider flags,<br/>credentials and network env; not Makefile default| OPENROUTER
    DP -.->|possible with explicit provider flags,<br/>credentials and network env; not Makefile default| GEMINI

    classDef enforcement fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef security fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef untrusted fill:#ffedd5,stroke:#ea580c,color:#7c2d12
    classDef sensitive fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef remote fill:#f1f5f9,stroke:#64748b,color:#1e293b

    class NP,DP,NG,DG enforcement
    class ROM security
    class REPO untrusted
    class OUT,OUTM,OUTDIR sensitive
    class OLLAMA,OPENROUTER,GEMINI remote
```

The CLI exposes exactly three provider modes: `local`, `openrouter`, and `gemini`. `local` strips an optional `/v1` suffix and uses Ollama's native `/api/chat`. `openrouter` uses the OpenAI-compatible transport with `/chat/completions` plus `/models` pricing and `/key` quota metadata. `gemini` uses the native `google-genai` SDK. A generic compatible remote endpoint is not currently exposed as a fourth CLI provider mode, even though `OpenAICompatProvider` is reusable transport code.

The Makefile's managed local runtime defaults to `ollama/ollama:0.33.3`, `OLLAMA_LLM_LIBRARY=cuda_v12` in the setup script, the no-mmap custom `qwen3:4b-instruct-secrev` model (`use_mmap=false`), and an 8192-token context. Those are local development/test defaults, not a claim that every environment needs or has a GPU. The CLI's plain local default remains configurable and defaults to `qwen3:8b` unless overridden.

`--auto-select-model` is local-provider-only and invokes `plan_local_runtime` before inference. That planner requires NVIDIA GPU visibility through `nvidia-smi`, queries installed/running Ollama models, estimates weight/KV-cache/runtime memory for known qwen3 variants, and either selects a fitting installed model with a safety reserve or fails before inference. This is conditional on external GPU, driver, and Ollama behavior; it is not proof that Ollama will keep the model resident throughout inference.

Remote inference sends prompts, tool schemas/history, source excerpts, and potentially reasoning outside the host. Reports, trajectories, checkpoints, and opt-in payload logs may contain sensitive repository content. API keys are redacted from trajectory headers and explicit payload logs where implemented, but source and model output are not redacted. Treat all artifacts as sensitive.

*Implementation references:* `secrev/config.py` (`PROVIDERS`, `_resolve_provider_preset`, `build_config`), `secrev/providers/ollama_native.py` (`OllamaNativeProvider`), `secrev/providers/openai_compat.py` (`OpenAICompatProvider`), `secrev/providers/gemini_native.py` (`GeminiProvider`), `secrev/local_runtime.py` (`plan_local_runtime`, `memory_requirement`), `Makefile` (`docker-run`, Ollama defaults), `scripts/ensure_ollama.sh`.

---

## Architecture invariants

| Invariant | Guarantee category | Enforcement/current boundary |
| --- | --- | --- |
| Centralized lifecycle | Deterministically enforced | `Orchestrator` advances the loop and finalization; tools/providers do not call each other. |
| Untrusted model action control | Deterministically enforced | `ToolRegistry` parses, schema-validates, and dispatches; model text never directly authorizes actions. |
| Read-only target access | Deterministic application control; kernel control conditional on Docker usage | `Workspace` exposes no write/execute operation and performs path/file checks. Docker `:ro` is independent only when configured. |
| Output outside target | Deterministically enforced | All derived artifact paths must resolve outside the workspace before the run. |
| Structured records | Deterministically enforced schema/provenance, not semantic truth | Pydantic validation plus ledger verification before mutation. |
| Evidence provenance | Deterministically enforced for delivered source | Single-interval containment plus whitespace-normalized quote match. |
| Observation limit | Deterministically enforced | Record acceptance rejects observations beyond five. |
| Budget control | Deterministic reservation; monetary guarantee conditional externally | Reservation precedes dispatch; remote pricing, generation caps, usage and billing behavior remain external assumptions. |
| Provider retry | Deterministic local policy | Shared `RetryPolicy` bounds attempts and backoff; provider failure classification is input-dependent. |
| Bounded execution | Mixed | Iteration/context/malformed guards are deterministic at loop boundaries; wall-clock is best-effort between iterations. |
| Partial-result preservation | Conditional/best-effort | Incremental records survive ordinary outcomes when artifact writes succeed; filesystem failure can prevent artifacts. |
| Execution traceability | Best-effort persistence | JSONL events are flushed/fsynced, but storage failure can interrupt emission/finalization. |
| Checkpoint compatibility | Deterministically enforced | Hash-valid exact snapshots must match the compatibility fingerprint; unchanged workspace is an external assumption. |
| Report consistency | Deterministic schema/rendering, not semantic guarantee | `Report` is pydantic-validated and Markdown is derived, but claims require human review. |

## Known architectural limitations

- Citation provenance does not validate semantic correctness, exploitability, impact, completeness, or the absence of a vulnerability class.
- The repository can be externally modified during a run; read-only enforcement does not create an immutable snapshot. Checkpoint resume additionally assumes an unchanged checkout and a trusted checkpoint artifact; its hash is not authentication, its fingerprint omits base URL/sampling settings, and production resume does not event-verify the snapshot against the companion trajectory.
- Native Python execution is not a process sandbox. Windows fallback lacks the stronger POSIX descriptor-walk guarantees.
- The search traversal budget cannot preempt a single pathological Python regex.
- Wall-clock enforcement is not preemptive; blocked provider calls and retry sleeps can overrun it, and elapsed time resets across a checkpoint-resume attempt.
- Stream abort is best-effort and cannot undo remote generation or billing already performed.
- Provider meter deltas are conservative output proxies, not normalized tokenizer measurements or invoices; the current Ollama path additionally double-counts cumulative estimates in nonzero-priced configurations.
- OpenRouter cache-token pricing fields are outside the current accounting model, so models using those charge dimensions can be under-accounted even when prompt/completion token prices are known.
- Fixed-suffix compaction can split assistant/tool-call transactions and may be rejected by stricter providers.
- Context estimation counts message content only and can underestimate tool-call/reasoning metadata; the 90% guard is therefore not a provider-protocol proof of fit.
- Provider rotation is accepted design work but currently unfinished and rejected during normal CLI orchestrator construction.
- Gemini is wired through the native SDK, but live validation depends on credentials and remains less established than the fake/local contract paths.
- OpenRouter quota probes are observability, not proactive pacing or enforcement; `/key` usage can lag generation POSTs.
- Artifact persistence is best-effort. Report write failure is handled only when trajectory writing still works; trajectory/checkpoint filesystem failures can escape normal result handling.
- Payload diagnostic logs and all output artifacts may contain repository secrets even when API keys are redacted.
- Report assembly/rendering remains coupled to this security-review lifecycle; adding another lifecycle stage requires adapting those hardcoded paths.
