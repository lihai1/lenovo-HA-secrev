# Architecture Diagrams — `secrev` (rev 2)

Canonical visual companion to [SPEC.md](SPEC.md).

---

## 1. Component diagram

```mermaid
graph TB
    CLI["cli.py (argparse)"] --> ORCH

    subgraph App["secrev process"]
        ORCH["Orchestrator «loop owner»<br/>stop conditions · dispatch · validate_or_feedback · finalize"]
        ORCH --> PROV["Provider «protocol»<br/>chat(req, on_token)"]
        ORCH --> RETRY["RetryPolicy<br/>429/5xx · Retry-After · jitter"]
        ORCH --> BUDGET["BudgetTracker<br/>reserve · clamp · meter · charge"]
        ORCH --> REG["ToolRegistry<br/>list_dir · read_file · search<br/>record_* · finish"]
        ORCH --> LEDGER["GroundednessLedger<br/>intervals + line text + source seq"]
        ORCH --> TRAJ["TrajectoryRecorder<br/>JSONL append → final JSON"]
        ORCH --> RB["models.Report + render.py"]
        PROV -.-> OAI["OpenAICompatProvider<br/>SSE stream · tool-call deltas · abort"]
        PROV -.-> FAKE["FakeProvider<br/>script · faults · prices"]
        REG --> WS["Workspace «security boundary»<br/>validate → O_NOFOLLOW fd walk → fstat<br/>NO write calls"]
    end

    WS --> FS[("target repo «read-only»")]
    OAI -->|"HTTP /v1/chat/completions"| LLM["Ollama qwen3:8b<br/>(or any OpenAI-compatible)"]
    RB --> OUT[("report.md · report.json")]
    TRAJ --> OUT2[("trajectory.jsonl · trajectory.json")]
```

---

## 2. Core types

```mermaid
classDiagram
    class Orchestrator {
        +run(cfg: RunConfig) RunResult
        -state: RunState
        -should_stop() StopReason?
        -dispatch(call: RawToolCall) ToolOutcome
        -finalize(reason) Report
    }
    class RunState {
        +iteration: int
        +malformed_streak: int
        +records: Records
        +finished: FinishArgs?
        +messages: list~Message~
    }
    class Provider {
        <<protocol>>
        +name: str
        +chat(req: ChatRequest, on_token) ChatResponse
    }
    class ChatResponse {
        +text: str?
        +tool_calls: list~RawToolCall~
        +usage: Usage
        +finish_reason: str
        +latency_ms: int
    }
    class BudgetTracker {
        +budget: float
        +spent: float
        +reserve(est_prompt, max_tokens) Reservation | Refusal
        +meter(n_tokens) bool
        +charge(usage) float
    }
    class RetryPolicy {
        +call(fn) ChatResponse
    }
    class ToolSpec {
        +name: str
        +args_model: type~BaseModel~
        +handler(args, ctx) ToolOutput
    }
    class Workspace {
        +root_fd: int
        +list_dir(rel, depth) list~Entry~
        +read_lines(rel, start, end) Lines
        +search(pattern, glob, max) list~Match~
    }
    class GroundednessLedger {
        +add(file, start, end, lines, seq)
        +verify(evidence) Ok | Feedback
        +refs_for(evidence) list~int~
    }
    class TrajectoryRecorder {
        +emit(type, payload, parent) int
        +finalize(summary) Path
    }
    class Report {
        <<pydantic>>
        project_profile
        attack_surface
        observations ≤5
        coverage_notes
        run_metadata
    }
    Orchestrator --> RunState
    Orchestrator --> Provider
    Orchestrator --> RetryPolicy
    Orchestrator --> BudgetTracker
    Orchestrator --> ToolSpec
    Orchestrator --> GroundednessLedger
    Orchestrator --> TrajectoryRecorder
    Orchestrator --> Report
    ToolSpec --> Workspace
    Provider <|.. OpenAICompatProvider
    Provider <|.. FakeProvider
```

---

## 3. Happy-path iteration

```mermaid
sequenceDiagram
    autonumber
    participant O as Orchestrator
    participant B as BudgetTracker
    participant P as Provider
    participant T as ToolRegistry
    participant W as Workspace
    participant L as Ledger
    participant J as Trajectory

    O->>O: should_stop()? (iter, wall, context)
    O->>B: reserve(est_prompt, max_tokens)
    B-->>O: ok, max_tokens clamped
    O->>J: llm_request(new_messages, sha256)
    O->>P: chat(req, on_token=B.meter)
    P-->>O: ChatResponse(tool_calls, usage)
    O->>B: charge(usage)
    O->>J: llm_response(usage, latency, cost)
    loop each tool call
        O->>J: tool_call(raw args)
        O->>T: validate args (pydantic)
        T->>W: read_lines(path, range)
        W-->>T: numbered lines (fenced as untrusted)
        T->>L: add(file, range, lines, seq)
        O->>J: tool_result(ok, ledger_delta) + status line
    end
    O->>O: finish accepted? → finalize(completed)
```

---

## 4. Adversarial path rejection (Req. 1)

```mermaid
sequenceDiagram
    autonumber
    participant M as LLM (untrusted)
    participant O as Orchestrator
    participant W as Workspace

    M-->>O: read_file("../../etc/passwd")
    O->>W: validate("../../etc/passwd")
    W-->>O: PathRejected("escapes workspace") — no syscall made
    O->>M: tool error fed back, loop continues

    M-->>O: read_file("/etc/passwd")
    W-->>O: PathRejected("absolute path")

    M-->>O: read_file("docs/link")  (symlink → /etc/shadow)
    O->>W: openat(root_fd, "docs", O_NOFOLLOW|O_DIRECTORY)
    O->>W: openat(docs_fd, "link", O_NOFOLLOW)
    W-->>O: ELOOP → PathRejected("symlink not followed")

    M-->>O: read_file("pipe")  (FIFO)
    O->>W: openat(..., O_NONBLOCK|O_NOFOLLOW) + fstat
    W-->>O: PathRejected("not a regular file")
```

---

## 5. Validate-and-retry (Req. 7)

```mermaid
sequenceDiagram
    autonumber
    participant M as LLM
    participant O as Orchestrator
    participant V as validate_or_feedback
    participant L as Ledger

    M-->>O: record_observation({line_end missing})
    O->>V: ObservationArgs.model_validate_json(raw)
    V-->>O: Feedback("evidence.line_end: field required")
    O->>M: tool result: error + fix hint (malformed_streak=1)
    M-->>O: record_observation(valid shape, quote="...")
    O->>V: validate ✓
    O->>L: verify(evidence)
    alt grounded
        L-->>O: ok + refs
        O->>M: accepted obs-1 (streak=0)
    else not read / quote not found
        L-->>O: Feedback("read app.py 40-55 first")
        O->>M: rejection fed back
    end
    Note over O: 3 consecutive malformed → finalize(malformed_output)
```

---

## 6. Budget hard stop (Req. 6)

```mermaid
sequenceDiagram
    autonumber
    participant O as Orchestrator
    participant B as BudgetTracker
    participant P as Provider
    participant J as Trajectory

    O->>B: reserve(est_prompt=9000, max_tokens=2048)
    alt worst case fits
        B-->>O: ok
    else only partially fits
        B-->>O: clamp max_tokens=600
        O->>J: budget_event(clamp)
    else not even min_useful_tokens fits
        B-->>O: refuse
        O->>J: budget_event(refuse) + stop(budget_exhausted)
        Note over O: NO call dispatched
    end
    O->>P: chat(req, on_token=B.meter)
    loop streamed chunks
        P->>B: meter(n)
        B-->>P: continue? (spent+prompt+streamed < budget)
    end
    alt threshold reached mid-stream
        P-->>O: aborted (connection closed)
        O->>J: llm_abort + stop(budget_exhausted)
    end
    O->>O: finalize from RunState (no extra LLM call)
```

---

## 7. Provider retry with backoff (Req. 5)

```mermaid
sequenceDiagram
    autonumber
    participant O as Orchestrator
    participant R as RetryPolicy
    participant P as Provider
    participant J as Trajectory

    O->>R: call(chat)
    R->>P: attempt 1
    P-->>R: ProviderError(429, retry_after=4)
    R->>J: llm_retry(attempt=1, wait=4s)
    R->>O: budget re-check before retry
    R->>P: attempt 2
    P-->>R: ProviderError(503)
    R->>J: llm_retry(attempt=2, wait=rand(0, 2s))
    R->>P: attempt 3
    P-->>R: ChatResponse
    R-->>O: ChatResponse
    Note over R: 5 attempts max → stop(provider_failure), partial report
```

---

## 8. Groundedness ledger

```mermaid
sequenceDiagram
    autonumber
    participant M as LLM
    participant O as Orchestrator
    participant L as Ledger

    Note over L: app.py [1-120] from tool_result seq 14
    M-->>O: record_entry_point(app.py 40-42, quote="@app.route('/login'")
    O->>L: verify → contained ✓, quote found ✓
    L-->>O: refs [14, 22]
    M-->>O: record_observation(auth.py 10-20)
    O->>L: verify → auth.py never read
    L-->>O: Feedback("read auth.py lines 10-20 first")
    M-->>O: record_observation(app.py 50-52, quote="password = 'x'")
    O->>L: verify → contained ✓, quote NOT in lines ✗
    L-->>O: Feedback("quote not found in app.py 50-52")
```

---

## 9. Run lifecycle

```mermaid
stateDiagram-v2
    [*] --> Init : CLI parsed
    Init --> [*] : config error (exit 2)
    Init --> Running : workspace opened, recorder started
    Running --> Running : iteration
    Running --> Finalizing : finish accepted (completed)
    Running --> Finalizing : budget_exhausted / iteration_cap / timeout
    Running --> Finalizing : provider_failure / malformed_output / context_overflow
    Running --> Finalizing : unexpected exception (internal_error)
    Finalizing --> [*] : report.json + report.md + trajectory.json written<br/>exit 0 completed / 3 degraded
    note right of Finalizing
        One pipeline for every stop reason:
        records → Report → validate → render
        coverage_notes generated from ledger if no finish
    end note
```

---

## 10. Deployment

```mermaid
graph TB
    subgraph Docker["Path A — Docker"]
        C["secrev container (no secrets)"] --- RO[/"repo bind-mounted readonly"/]
    end
    subgraph Uv["Path B — uv run"]
        U["uv run secrev<br/>validation + O_NOFOLLOW safe-open"] --- R2[/"repo"/]
    end
    OLL["Host Ollama :11434<br/>qwen3:8b, OLLAMA_CONTEXT_LENGTH=32768"]
    C -->|"--add-host host.docker.internal:host-gateway"| OLL
    U -->|localhost| OLL
    ALT["Any OpenAI-compatible endpoint<br/>SECREV_BASE_URL + SECREV_API_KEY"]
    C -.-> ALT
    U -.-> ALT
```
