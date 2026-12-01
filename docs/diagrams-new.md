# Historical architecture proposal — not the current reference

Retained to preserve design history. Use the [current overview](diagrams.md) and
[detailed reference](architecture-reference.md) for implemented behavior.

The system is designed around a deterministic execution harness that controls an untrusted, nondeterministic LLM through validated tools, bounded execution, evidence provenance and structured report construction.

Unless explicitly labeled otherwise, diagrams describe the current implementation at a logical architecture level.

> **Proposal status:** This document is a proposed documentation baseline. Reconcile component names, method signatures, sequence ordering, and guarantees against the latest local checkout before treating it as authoritative.

## Architecture principles

- One centralized owner of the agent lifecycle.
- The LLM proposes actions; deterministic application code authorizes them.
- Workspace access is read-only and mediated by filesystem tools.
- Structured records are validated and accumulated incrementally.
- Evidence provenance is enforced independently of model reasoning.
- Budget reservation precedes provider dispatch.
- Execution is bounded by explicit stopping policies.
- Accepted records survive recoverable and terminal failures.
- JSON is the authoritative report representation.
- Providers and tools are replaceable through defined interfaces.

---

## 1. System component architecture

```mermaid
flowchart TB
    USER["User / Reviewer"]
    CLI["CLI"]
    CFG["RunConfig"]

    USER --> CLI
    CLI --> CFG
    CFG --> ORCH

    subgraph APP["secrev execution harness"]
        ORCH["Orchestrator<br/>Single owner of agent lifecycle"]

        subgraph CONTROL["Execution policies"]
            BUDGET["BudgetTracker"]
            RETRY["RetryPolicy"]
            GUARDS["Execution guards<br/>Iterations, context, elapsed time"]
        end

        subgraph STATE["Run state"]
            HISTORY["Conversation history"]
            RECORDS["Validated Records"]
            SUMMARY["StateSummary"]
            CHECKPOINT["Checkpoint builder"]
            LEDGER["GroundednessLedger"]
        end

        subgraph TOOLS["Tool execution boundary"]
            REG["ToolRegistry"]
            FS["Filesystem tools"]
            REC["Record tools"]
            ST["State update tool"]
            FIN["Finish tool"]
            WS["Workspace"]
        end

        subgraph PROVIDERS["Provider abstraction"]
            P["Provider protocol"]
            OAI["OpenAICompatProvider"]
            OLLAMA["OllamaNativeProvider"]
            GEMINI["GeminiProvider"]
            FAKE["FakeProvider"]
        end

        TRAJ["TrajectoryRecorder"]
        REPORT["Validated Report"]
        RENDER["Markdown renderer"]

        ORCH --> CONTROL
        ORCH --> HISTORY
        ORCH --> RECORDS
        ORCH --> SUMMARY
        ORCH --> CHECKPOINT
        ORCH --> LEDGER
        ORCH --> REG
        ORCH --> P
        ORCH --> TRAJ
        ORCH --> REPORT

        REG --> FS
        REG --> REC
        REG --> ST
        REG --> FIN

        FS --> WS
        FS --> LEDGER
        REC --> LEDGER
        REC --> RECORDS
        ST --> SUMMARY
        FIN --> RECORDS
        FIN --> LEDGER

        CHECKPOINT --> RECORDS
        CHECKPOINT --> LEDGER
        CHECKPOINT --> SUMMARY

        P -.-> OAI
        P -.-> OLLAMA
        P -.-> GEMINI
        P -.-> FAKE

        RECORDS --> REPORT
        LEDGER --> REPORT
        REPORT --> RENDER
    end

    WS --> REPO[("Target repository")]
    OAI --> ROUTER["OpenRouter / compatible API"]
    OLLAMA --> LOCAL["Local Ollama"]
    GEMINI --> GOOGLE["Gemini API"]

    REPORT --> JSON[("report.json")]
    RENDER --> MD[("report.md")]
    TRAJ --> LOG[("Trajectory artifacts")]

    classDef core fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef security fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef external fill:#f1f5f9,stroke:#64748b,color:#1e293b

    class ORCH core
    class WS,LEDGER,BUDGET,REG security
    class ROUTER,LOCAL,GOOGLE,REPO external
```

### Architectural decisions

The orchestrator owns execution decisions while delegating specific mechanisms to supporting components.

Provider implementations translate between the common request/response contract and provider-specific APIs.

Tool handlers operate through explicit workspace, evidence and record interfaces.

The evidence ledger and structured records are independent of the conversational history.

OpenRouter model fallback is distinct from cross-provider rotation. Do not represent cross-provider rotation as implemented unless verified in the current code.

---

## 2. Core types, interfaces and ownership

This is a simplified type model. It intentionally omits private implementation details.

```mermaid
classDiagram
    class Orchestrator {
        +run() RunResult
        -cfg
        -provider
        -messages
        -records
        -state_summary
        -ledger
        -registry
        -budget
        -retry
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
        +chat(request, on_token) ChatResponse
    }

    class ChatRequest
    class ChatResponse
    class RawToolCall
    class Usage

    class BudgetTracker {
        +reserve(prompt_chars, input_token_bound)
        +meter(n_new_tokens)
        +charge(usage, prompt_chars)
        +charge_uncertain()
        +release_unbilled()
    }

    class Reservation

    class RetryPolicy {
        +call(fn, on_retry, can_afford)
    }

    class ToolRegistry {
        +register(spec)
        +schemas()
        +names()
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
        +list_dir()
        +read_lines()
        +search()
    }

    class GroundednessLedger {
        +add_seen()
        +add_read()
        +verify()
        +refs_for()
    }

    class Records
    class StateSummary
    class Report
    class TrajectoryRecorder

    Orchestrator --> RunConfig
    Orchestrator --> Provider
    Orchestrator --> BudgetTracker
    Orchestrator --> RetryPolicy
    Orchestrator --> ToolRegistry
    Orchestrator --> Workspace
    Orchestrator --> GroundednessLedger
    Orchestrator --> Records
    Orchestrator --> StateSummary
    Orchestrator --> TrajectoryRecorder
    Orchestrator ..> RunResult
    Orchestrator ..> Report

    Provider <|.. OpenAICompatProvider
    Provider <|.. OllamaNativeProvider
    Provider <|.. GeminiProvider
    Provider <|.. FakeProvider

    Provider ..> ChatRequest
    Provider ..> ChatResponse
    ChatResponse --> RawToolCall
    ChatResponse --> Usage

    BudgetTracker --> Reservation

    ToolRegistry --> ToolSpec
    ToolSpec ..> ToolContext
    ToolSpec ..> ToolOutput

    ToolContext --> Workspace
    ToolContext --> GroundednessLedger
    ToolContext --> Records
    ToolContext --> StateSummary

    RunResult --> Report
```

### Design rationale

Provider substitution and tool registration are explicit extension mechanisms.

The orchestrator owns run-level state and lifecycle decisions. A tool receives the relevant state through its execution context.

Do not introduce a conceptual `RunState` class into the diagram unless it exists in the current implementation.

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
    participant J as Trajectory

    loop Until terminal outcome
        O->>O: Evaluate execution guards
        O->>O: Prepare or compact context

        O->>O: Construct request snapshot
        O->>O: Estimate complete input cost

        O->>B: Reserve attempt

        alt Request unaffordable
            B-->>O: Refused
            O->>J: Budget stop
            Note over O: Finalize accepted partial results
        else Request affordable
            B-->>O: Reservation and output limit

            O->>J: Record request snapshot
            O->>P: Dispatch ChatRequest
            P-->>O: Normalized response and usage

            O->>B: Reconcile attempt cost
            O->>J: Record response and usage

            O->>O: Append assistant response

            loop Each tool call
                O->>J: Record raw tool call
                O->>T: Resolve tool and validate arguments

                alt Invalid arguments
                    T-->>O: Corrective feedback
                else Valid arguments
                    T->>H: Execute validated handler
                    H-->>T: ToolOutput
                    T-->>O: Accepted result or error
                end

                O->>J: Record full tool result
                O->>O: Append tool response to history
            end

            O->>O: Evaluate finish and malformed limits
        end
    end

    O->>O: Finalize structured report
    O->>J: Finalize trajectory
```

### Invariants

- Provider cost is reconciled before accepting model actions.
- Invalid tool calls cannot bypass deterministic validation.
- Tool results become inputs to subsequent model decisions.
- Termination does not discard previously accepted records.
- Provider failures use the retry lifecycle described separately.

---

## 4. Workspace isolation and security boundaries

```mermaid
flowchart TB
    MODEL["Untrusted LLM tool arguments"]
    REG["ToolRegistry<br/>Argument schema validation"]
    FS["Filesystem tool handler"]
    VALID["Workspace path validation"]

    MODEL --> REG --> FS --> VALID

    VALID --> PATH{"Valid relative path?"}

    PATH -->|No| REJECT["Reject and return feedback"]
    PATH -->|Yes| PLATFORM{"Descriptor-based access available?"}

    PLATFORM -->|Yes| FD["Root-relative descriptor traversal"]
    PLATFORM -->|No| FALLBACK["Resolved-path containment<br/>Platform fallback"]

    FD --> LINK{"Symlink or disallowed path?"}
    LINK -->|Yes| REJECT
    LINK -->|No| FILE

    FALLBACK --> CONTAIN{"Containment accepted?"}
    CONTAIN -->|No| REJECT
    CONTAIN -->|Yes| FILE

    FILE["Operation-specific file checks"]
    FILE --> SAFE{"Permitted file or directory?"}

    SAFE -->|No| REJECT
    SAFE -->|Yes| READ["Read-only operation"]

    READ --> LIMIT["File, line, search and output limits"]
    LIMIT --> RESULT["Structured tool result"]

    subgraph OS["Independent Docker enforcement"]
        ROMOUNT["Read-only target mount"]
    end

    ROMOUNT -.-> READ

    subgraph OUTPUT["Output isolation"]
        OUTCHECK["Validate report output location"]
        OUTDIR["Separate writable output"]
        OUTCHECK --> OUTDIR
    end

    classDef security fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef reject fill:#fee2e2,stroke:#dc2626,color:#7f1d1d

    class VALID,FD,FILE,ROMOUNT,OUTCHECK security
    class REJECT reject
```

### Security guarantees and limitations

The filesystem interface exposes reading, listing and searching, not code execution or workspace modification.

Path validation, descriptor-relative traversal and operation-specific checks provide application-level enforcement.

The Docker read-only mount adds independent OS-level enforcement.

Verify the actual hardlink, symlink, regular-file and size checks separately for every filesystem access path.

Native platform fallbacks may provide weaker guarantees than the hardened descriptor-based implementation.

Read-only integrity protection is not equivalent to source confidentiality or immutable snapshots.

---

## 5. Structured validation and corrective feedback

```mermaid
flowchart TD
    RAW["Raw LLM tool call"]
    LOOKUP{"Registered tool?"}
    VALIDATE["Schema validation"]
    SHAPE{"Valid arguments?"}
    NORMALIZE["Supported argument normalization"]
    REVALIDATE{"Revalidation successful?"}
    DISPATCH["Execute tool handler"]

    RAW --> LOOKUP
    LOOKUP -->|No| FEEDBACK
    LOOKUP -->|Yes| VALIDATE
    VALIDATE --> SHAPE

    SHAPE -->|Yes| DISPATCH
    SHAPE -->|No| NORMALIZE
    NORMALIZE --> REVALIDATE
    REVALIDATE -->|No| FEEDBACK
    REVALIDATE -->|Yes| DISPATCH

    DISPATCH --> KIND{"Tool category"}

    KIND -->|Filesystem| FS["Workspace security checks"]
    KIND -->|Record| EVIDENCE["Evidence and domain validation"]
    KIND -->|State update| STATE["State validation"]
    KIND -->|Finish| COVERAGE["Coverage validation"]

    FS --> RESULT
    EVIDENCE --> RESULT
    STATE --> RESULT
    COVERAGE --> RESULT

    RESULT{"Accepted?"}

    RESULT -->|Yes| ACCEPT["Accepted tool result"]
    RESULT -->|No| FEEDBACK["Actionable corrective feedback"]

    FEEDBACK --> LOG["Record rejection"]
    LOG --> GUARD{"Applicable execution limit reached?"}
    GUARD -->|No| NEXT["Subsequent LLM decision"]
    GUARD -->|Yes| STOP["Finalize partial report"]

    ACCEPT --> NEXT
```

### Validation boundaries

Argument normalization must never bypass schema validation.

Record tools additionally verify citation provenance and domain constraints.

Finish requests are subject to coverage requirements.

Different rejection categories may affect malformed-response accounting differently.

Corrective feedback is returned to the model through the conversation rather than allowing the model to authorize its own actions.

---

## 6. Monetary budget enforcement

```mermaid
flowchart TD
    START["Prepare request"]
    SNAP["Request snapshot<br/>Messages, tool schemas, settings"]
    EST["Conservative input-token estimate"]
    PRICE["Applicable input and output pricing"]
    RESERVE["Calculate reservation and affordable output"]

    START --> SNAP --> EST --> RESERVE
    PRICE --> RESERVE

    RESERVE --> AFFORD{"Request affordable?"}

    AFFORD -->|No| STOP["Budget exhausted<br/>No provider dispatch"]
    AFFORD -->|Yes| CAP["Apply reserved output-token limit"]

    CAP --> REQUEST["Dispatch provider attempt"]

    REQUEST --> METER["Streaming meter where supported"]
    METER --> ABORT{"Abort threshold reached?"}

    ABORT -->|Yes| CANCEL["Best-effort cancellation"]
    ABORT -->|No| RESPONSE["Provider outcome"]

    CANCEL --> UNKNOWN
    RESPONSE --> BILLING{"Billing outcome"}

    BILLING -->|Known usage| ACTUAL["Charge reported usage"]
    BILLING -->|Unknown usage| UNKNOWN["Charge conservative reservation"]
    BILLING -->|Confirmed unbilled| RELEASE["Release reservation"]

    ACTUAL --> ACCOUNT
    UNKNOWN --> ACCOUNT
    RELEASE --> ACCOUNT

    ACCOUNT["Update accounted cost"]
    ACCOUNT --> TRACE["Persist attempt outcome"]
    TRACE --> NEXT["Continue, retry or finalize"]

    NEXT -->|Another attempt| START

    classDef control fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef safe fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef stop fill:#fee2e2,stroke:#dc2626,color:#7f1d1d

    class RESERVE,CAP,ACCOUNT control
    class ACTUAL,UNKNOWN,RELEASE safe
    class STOP stop
```

### Budget contract

Pre-dispatch reservation and provider-enforced generation limits are the primary budget controls.

Streaming cancellation is a secondary defense and does not guarantee immediate remote billing termination.

Every retry receives an independent reservation.

Unknown billing outcomes are conservatively accounted for.

The monetary guarantee depends on applicable pricing, provider token-limit compliance and the conservatism of input estimation.

Verify and document differences between OpenRouter, local inference, Gemini and custom compatible providers, particularly behavior when pricing is missing.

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

    O->>R: Execute retry-managed operation

    loop Bounded attempts
        R->>O: Invoke attempt callback
        O->>B: Reserve attempt independently

        alt Budget insufficient
            B-->>O: Refused
            O->>J: Record refusal
            Note over O,R: Stop without another request
        else Reservation accepted
            O->>J: Record request
            O->>P: Dispatch attempt

            alt Successful response
                P-->>O: Response and usage
                O-->>R: Successful operation
                R-->>O: Return response
                O->>B: Reconcile successful usage

            else Provider failure
                P-->>O: ProviderError

                O->>B: Release unbilled or charge uncertain
                O->>J: Record failed attempt
                O-->>R: Propagate classified error

                alt Retryable and attempts remain
                    R->>R: Determine Retry-After or backoff
                    R->>J: Retry callback via orchestrator
                    R->>R: Bounded backoff policy
                else Terminal failure
                    R-->>O: Propagate terminal error
                    Note over O: Finalize partial results
                end
            end
        end
    end
```

### Failure-handling principles

Retries are controlled by application policy, not the model.

Potentially billable failures are reconciled before another dispatch.

Retry-After, rate-limit-specific delays and jittered backoff must match actual implementation.

Do not present retry backoff as constrained by a hard global deadline unless deadline propagation is implemented.

---

## 8. Evidence grounding and report construction

```mermaid
flowchart TB
    subgraph EXPLORE["Evidence acquisition"]
        TOOL["Validated read or search call"]
        WS["Workspace"]
        SOURCE["Numbered source lines"]
        LIMIT["Apply actual source delivery limits"]
        LEDGER[("GroundednessLedger")]
        RESULT["Tool result in conversation history"]

        TOOL --> WS --> SOURCE --> LIMIT
        LIMIT --> LEDGER
        LIMIT --> RESULT
    end

    RESULT --> MODEL["LLM analysis"]

    subgraph RECORD["Record acceptance boundary"]
        CLAIM["Structured record proposal"]
        SCHEMA["Schema validation"]
        CHECK["Evidence verification"]
        VALID{"Provenance accepted?"}
        RULES["Domain constraints"]
        STORE[("Accepted Records")]

        CLAIM --> SCHEMA --> CHECK --> VALID
        LEDGER --> CHECK
        VALID -->|Yes| RULES --> STORE
        VALID -->|No| FEEDBACK["Corrective feedback"]
    end

    MODEL --> CLAIM
    FEEDBACK --> MODEL

    subgraph OUTPUT["Deterministic report construction"]
        BUILD["Report builder<br/>Attach trajectory references"]
        JSON["Validated JSON representation"]
        MD["Markdown rendering"]

        BUILD --> JSON --> MD
    end

    STORE --> BUILD
    LEDGER --> BUILD

    TRACE[("Trajectory events")]
    TOOL -.-> TRACE
    RESULT -.-> TRACE
    CLAIM -.-> TRACE
    STORE -.-> TRACE
    TRACE -.-> BUILD

    classDef evidence fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef core fill:#dbeafe,stroke:#2563eb,color:#172554

    class LEDGER,CHECK,LIMIT evidence
    class STORE,BUILD,JSON core
```

### Evidence contract

A record may reference only source content registered by the approved evidence-acquisition path.

Evidence verification checks provenance, line-range containment and quotation accuracy.

Trajectory references connect records to supporting source-reading and record-submission calls.

Verify the exact registration boundary against current code. Distinguish source returned by a tool, source included in model-facing history and confirmed provider consumption.

Citation validation does not establish semantic correctness, exploitability or comprehensive coverage.

---

## 9. Context management and working state

```mermaid
flowchart TD
    HISTORY[("Conversation history")]
    RECORDS[("Accepted Records")]
    LEDGER[("Evidence ledger")]
    SUMMARY[("StateSummary")]

    HISTORY --> EST["Estimate context usage"]
    EST --> TRIGGER{"Compaction required and available?"}

    TRIGGER -->|No| GUARD
    TRIGGER -->|Yes| VALID{"Required state summary available?"}

    VALID -->|No| STOP["Context overflow<br/>Finalize partial report"]

    VALID -->|Yes| BUILD["Build mechanical checkpoint"]

    RECORDS --> BUILD
    LEDGER --> BUILD
    SUMMARY --> BUILD

    BUILD --> COMPACT["Reconstruct conversation history"]
    HISTORY --> COMPACT

    COMPACT --> REEST["Re-estimate context usage"]
    REEST --> GUARD{"Context guard exceeded?"}

    GUARD -->|Yes| STOP
    GUARD -->|No| REQUEST["Construct next provider request"]

    REQUEST --> MODEL["LLM response"]
    MODEL --> TOOLS["Validated tool execution"]

    TOOLS --> HISTORY
    TOOLS --> RECORDS
    TOOLS --> LEDGER
    TOOLS --> SUMMARY

    classDef persistent fill:#dcfce7,stroke:#16a34a,color:#14532d

    class RECORDS,LEDGER,SUMMARY persistent
```

### Context-management trade-offs

Structured records and evidence survive conversational compaction.

The checkpoint reconstructs relevant working state from accepted records, evidence and the agent's validated summary.

Show the actual current compaction thresholds and limits beneath the diagram.

If compaction retains a fixed number of messages rather than complete assistant/tool-call exchanges, explicitly document the potential protocol-consistency issue.

Do not depict atomic turn preservation as implemented unless the code supports it.

---

## 10. Run lifecycle and partial-result finalization

```mermaid
flowchart TD
    INIT["Initialize configuration and components"]
    VALID{"Initialization successful?"}

    INIT --> VALID
    VALID -->|No| INITFAIL["Configuration or startup failure"]
    VALID -->|Yes| RUN["Start trajectory and agent loop"]

    RUN --> DECISION{"Execution outcome"}

    DECISION -->|Continue| RUN
    DECISION -->|Finish requested| COVERAGE{"Finish policy satisfied?"}

    COVERAGE -->|No| FEEDBACK["Coverage feedback"]
    FEEDBACK --> RUN

    COVERAGE -->|Yes| SUCCESS["Completed"]

    DECISION -->|Budget exhausted| PARTIAL["Terminal partial outcome"]
    DECISION -->|Iteration cap| PARTIAL
    DECISION -->|Context overflow| PARTIAL
    DECISION -->|Elapsed-time limit| PARTIAL
    DECISION -->|Malformed output| PARTIAL
    DECISION -->|Provider failure| PARTIAL
    DECISION -->|Internal execution error| PARTIAL

    SUCCESS --> FINALIZE
    PARTIAL --> FINALIZE

    FINALIZE["Construct validated report<br/>Accepted records and coverage notes"]

    FINALIZE --> WRITEJSON["Persist structured JSON"]
    WRITEJSON --> WRITEMD["Render and persist Markdown"]

    FINALIZE -.-> FAIL["Report finalization failure"]
    WRITEJSON -.-> FAIL
    WRITEMD -.-> FAIL

    WRITEMD --> TRACE["Finalize trajectory"]
    FAIL --> TRACE

    TRACE --> RESULT["Return RunResult"]
    TRACE -.-> TRACEFAIL["Trajectory persistence failure"]

    classDef complete fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef partial fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef failure fill:#fee2e2,stroke:#dc2626,color:#7f1d1d

    class SUCCESS complete
    class PARTIAL partial
    class FAIL,INITFAIL,TRACEFAIL failure
```

### Completion semantics

An accepted finish requires actual source reading and the required attack-surface categories to be addressed through records or explicit limitations.

Zero observations is a valid result.

A completed execution does not imply exhaustive security coverage.

Failures during active execution converge on common report finalization where possible.

Startup and output-persistence failures may prevent artifact creation entirely.

Verify actual exception handling for trajectory finalization and distinguish a returned failure result from an uncaught persistence exception.

---

## 11. Deployment and confidentiality boundaries

```mermaid
flowchart TB
    USER["Reviewer"]

    subgraph HOST["Host trust boundary"]
        USER --> NATIVE
        USER --> DOCKER

        subgraph NATIVE["Native execution"]
            NP["secrev Python process"]
            NG["Application-level workspace enforcement"]
            NP --> NG
        end

        subgraph DOCKER["Docker execution"]
            DP["secrev container"]
            DG["Application-level enforcement"]
            RO["Read-only repository mount"]

            DP --> DG --> RO
        end

        REPO[("Target repository")]
        OUT[("Writable report and trajectory output")]
        OLLAMA["Local Ollama inference"]

        NG -->|Read-only tool operations| REPO
        RO --> REPO

        NP --> OUT
        DP --> OUT

        NP --> OLLAMA
        DP --> OLLAMA
    end

    subgraph REMOTE["External provider trust boundary"]
        OPENROUTER["OpenRouter"]
        GEMINI["Gemini API"]
        COMPAT["Compatible remote endpoint"]
    end

    NP -->|Source excerpts and prompts| OPENROUTER
    NP -->|Source excerpts and prompts| GEMINI
    NP -->|Source excerpts and prompts| COMPAT

    classDef security fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef remote fill:#fef3c7,stroke:#d97706,color:#78350f

    class NG,DG,RO security
    class OPENROUTER,GEMINI,COMPAT remote
```

### Deployment considerations

The Docker mount independently restricts repository writes.

Native execution relies on application-level filesystem controls.

Remote inference introduces a separate confidentiality boundary because source excerpts may leave the host.

Local inference and local artifact storage have different data-exposure characteristics.

Reports and trajectories may contain sensitive source information.

Show only supported and verified provider/deployment combinations. If additional Docker provider configurations are theoretically possible but unverified, label them accordingly.

---

## Architecture invariants

| Invariant | Enforcement mechanism |
|---|---|
| Centralized lifecycle | Orchestrator |
| Untrusted model actions | Tool registry and deterministic validation |
| Read-only workspace access | Workspace controls and optional OS-level enforcement |
| Structured report records | Validated schemas and record tools |
| Evidence provenance | GroundednessLedger |
| Observation limit | Record acceptance rules |
| Monetary limits | Pre-dispatch reservation and attempt accounting |
| Recoverable provider failures | RetryPolicy |
| Bounded execution | Iteration, context and applicable time guards |
| Partial-result preservation | Incremental records and common finalization |
| Execution traceability | TrajectoryRecorder |
| Report consistency | Validated Report and deterministic renderer |

## Known architectural limitations

Keep this section synchronized with the current implementation.

Potential limitations to verify:

- Context compaction and tool-call protocol integrity.
- Provider-dependent monetary accounting assumptions.
- Missing pricing behavior for paid providers.
- Semantic correctness beyond citation provenance.
- Platform-specific workspace security guarantees.
- Mutable repository content during execution.
- Regex and filesystem operation cancellation.
- Elapsed-time checks versus strict end-to-end deadlines.
- Source-code confidentiality when using remote providers.
- Security-review-specific coupling within the orchestrator.
- Cross-provider rotation not implemented, if still applicable.
