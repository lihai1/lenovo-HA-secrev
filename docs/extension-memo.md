# Extension memo — `secrev` as a platform

`secrev` is one stage of a secure development lifecycle. Two more stages below; the claim
in both cases is that the **harness** — orchestrator loop, provider seam, budget hard stop,
trajectory, grounding ledger, read-only workspace — is the platform, and each stage is a
new tool set + schema + prompt over the same spine.

## Stage 1: Scanner triage

**What stays fixed.** Everything operational: the orchestrator loop and its stop
conditions, the `Provider` seam, the budget reserve/clamp/abort mechanism, the JSONL
trajectory with observation→event traceability, the read-only workspace enforcement, and
— the core asset — the groundedness ledger. Triage *is* evidence-checking: a scanner
claim is only confirmed if an agent read the code it points at.

**What changes.**
- Input tools: `read_scanner_output(format: sarif|sast|sca)` parses raw findings into
  structured candidates; scanner output is *input*, never ledger evidence.
- One new record tool reusing the existing `Evidence` type and ledger check:

```python
def record_verdict(finding_id: str, verdict: Literal["true_positive", "false_positive", "needs_human"],
                   confidence: Literal["low", "medium", "high"], rationale: str,
                   evidence: Evidence) -> ack
```

- Schemas: `TriageReport` (dedup clusters, verdicts, per-verdict evidence).
- Stopping condition: every input finding verdicted, or budget — replaces
  exploration-driven stopping; the loop already supports explicit stop reasons.
- Prompts: triage-focused system prompt; dedup guidance.

**Human in the loop.** Every `false_positive` verdict needs human sign-off before a
finding is silenced — dismissing a security finding is an accountability decision, and a
confident-but-wrong dismissal is worse than the noise it removes. `needs_human` is a
first-class verdict: the agent escalates rather than guesses. The human consumes the
trajectory to audit *why* each verdict was reached.

**Honest limit.** Dedup quality depends on semantic clustering we do not attempt here;
the schema carries a `dedup_cluster` hint but the agent's grouping is heuristic, not
verified.

## Stage 2: Security review preparation

**What stays fixed.** The same spine. The current build's attack-surface map is already
~80% of this stage's evidence package; `record_*` tools generalize directly.

**What changes.**
- Schemas: `ReviewPackage` — data flows, auth map, open questions:

```json
{"data_flows": [{"source": {"file_path": "...", "line": 0}, "sink": {"file_path": "...", "line": 0},
                 "transforms": ["urldecode", "string-concat"]}],
 "auth_map": [{"endpoint": "/login", "mechanism": "none", "evidence": {"file_path": "...", "line_start": 18, "line_end": 20, "quote": "..."}}],
 "open_questions": [{"question": "...", "why_unresolved": "...", "partial_evidence": {...}}]}
```

- Tools: all read tools reused; one addition, `cross_reference(symbol)` — find
  definitions/usages of a symbol, each result entering the ledger like a search hit.
- Stopping condition: coverage checklist completion (routes enumerated, secrets handling
  recorded, data flows traced) rather than observation count.
- Prompts: audience is a human reviewer; emphasis on unknowns.

**Human in the loop.** The human reviewer is the *consumer* by design: `open_questions`
is the explicit handoff interface — agent-assembled evidence, human judgment calls. The
agent must not resolve ambiguity by guessing; an unresolved question with partial evidence
is a valid, expected output.

**Honest limit.** Data-flow tracing without execution is over-approximate: the agent can
ground sources and sinks but not prove reachability. The schema says "candidate flow",
not "confirmed flow".

## The stage that would force a rewrite

**Secure code generation** inverts the read-only invariant: the agent must write code.
What survives unchanged: loop, orchestration, budget, trajectory, validate-and-retry.
What must change: the workspace security model becomes a write-capable sandbox with
snapshot/rollback and a proposed-diff representation; the grounding ledger would extend to
"diff hunks the agent itself produced". That is a redesign of `Workspace`, not of the
orchestrator — the seam is real, but claiming otherwise would be dishonest.
