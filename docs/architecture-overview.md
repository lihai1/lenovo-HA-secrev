# Architecture overview

`secrev` is a deterministic execution harness around an untrusted LLM. The model chooses
what to inspect; application code authorizes reads and accepted records. Diagrams describe
the working-tree implementation reviewed on 2026-12-01, not a future platform.

[README](../README.md) · [Specification](SPEC.md) · [Detailed diagrams](diagrams.md)

## Components and trust boundaries

```mermaid
flowchart TB
    U[User configuration] --> O[Orchestrator: lifecycle owner]
    O --> B[Budget reservation and retry policy]
    O <--> P[Provider adapter]
    P <--> L[Untrusted LLM]
    O --> T[ToolRegistry: parse and validate]
    T --> W[Workspace: validated read-only access]
    W --> S[Untrusted repository content]
    W --> D[Delivered source lines]
    D --> G[GroundednessLedger]
    T --> V[Record schemas and evidence validation]
    G --> V
    V --> R[Accepted incremental records]
    O --> H[Conversation and typed working state]
    O --> A[Sensitive trajectory and checkpoints]
    R --> J[Validated Report JSON]
    J --> M[Markdown view]
```

Only `Workspace` reads target files for tools. Linux descriptor walking rejects symlinks
and nonregular files; hardlink content is redacted. Docker's read-only bind adds the kernel
boundary. Native execution has no process sandbox. Repository text is fenced as untrusted,
but fencing does not guarantee immunity to prompt injection.

Evidence validation requires a nonblank quote within source lines actually delivered to
the model. It establishes provenance, not the truth of the model's interpretation.
Trajectory, checkpoints and reports can contain repository secrets.

## One iteration, including failures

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

## Artifacts and linked resume

```mermaid
flowchart LR
    RUN[Original run] --> EVENTS[Trajectory events]
    RUN --> SNAP[Completed-iteration snapshots]
    SNAP --> CHECK[Hash and compatibility validation]
    EVENTS --> PREFIX[Copy state-relevant trajectory prefix]
    CHECK --> NEW[New run and output directory]
    PREFIX --> NEW
    NEW --> LINK[Resume linkage and continued events]
    NEW --> REPORT[New report and checkpoints]
```

`--out` and `--resume-from` take directories. Each contains the fixed `report.*` artifact
names; Python's internal `RunConfig.out` is a report path. Resume keeps the original
artifacts intact, restores the last completed iteration and preserves prior citation
references. It assumes the repository has not changed externally. Filesystem failures can
prevent finalization; artifacts are not guaranteed when storage fails.

## Detailed reference

The original detailed diagrams and their explanatory notes are retained together:

- [Components and interfaces](diagrams.md#1-system-component-architecture)
- [Execution sequence](diagrams.md#3-agent-execution-loop)
- [Workspace isolation](diagrams.md#4-workspace-isolation-and-security-boundaries)
- [Validation feedback](diagrams.md#5-structured-validation-and-corrective-feedback)
- [Budget enforcement](diagrams.md#6-monetary-budget-enforcement)
- [Retries and provider failure](diagrams.md#7-provider-retry-and-failure-handling)
- [Evidence and report construction](diagrams.md#8-evidence-grounding-and-report-construction)
- [Context and resume](diagrams.md#9-context-management-compaction-and-durable-resume-state)
- [Finalization](diagrams.md#10-run-lifecycle-and-partial-result-finalization)
- [Deployment and confidentiality](diagrams.md#11-deployment-and-confidentiality-boundaries)

[The earlier proposal](diagrams-new.md) is retained as historical design material and is
not the current behavior contract. Provider rotation and stage adapters remain unfinished.
