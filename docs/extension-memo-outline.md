# Extension memo — working outline (deliverable: 1 page, written post-implementation)

Per ADR-0009: scanner triage + security review preparation. For each stage, the memo must
state concretely: **what stays fixed / what changes / where a human stays in the loop and
why / one tool-signature-or-schema sketch**. Plus the honest-limits paragraph.

---

## Stage 1: Scanner triage

**What stays fixed:** orchestrator loop, provider seam, budget hard stop, trajectory
recorder, groundedness ledger (the core asset — triage IS evidence-checking), read-only
workspace enforcement.

**What changes:**
- New tools: `read_scanner_output` (parse SARIF/SAST/SCA formats into structured findings),
  `record_verdict(finding_id, verdict, evidence)` — a new `record_*` tool reusing the same
  `Evidence{file_path, line_start, line_end, quote}` + ledger check; everything else reused.
  Scanner output is an *input* file, not ledger evidence: a verdict must cite code read.
- New schemas: `TriageReport` — deduplicated findings with verdicts.
- New prompts: triage-focused system prompt.
- Stopping condition: all input findings verdicted OR budget — replaces exploration-driven
  stopping.

**Human in the loop:** final accept/reject of each "not-a-vulnerability" verdict —
dismissals of security findings need human accountability; the agent prepares, the human
disposes.

**Schema sketch (worth more than a paragraph):**

```json
{
  "finding_id": "sast-0042",
  "verdict": "true_positive | false_positive | needs_human",
  "confidence": "low|medium|high",
  "evidence": {"file_path": "...", "line_start": 0, "line_end": 0, "quote": "..."},
  "dedup_cluster": "sqli-user-controller",
  "trajectory_refs": [12, 15]
}
```

`needs_human` is a first-class verdict — the agent escalates rather than guesses.

## Stage 2: Security review preparation

**What stays fixed:** same platform spine — loop, orchestration, budget, trajectory,
groundedness. Attack-surface mapping is already 80% of this stage's evidence package.

**What changes:**
- Schemas: `ReviewPackage` — data flows, auth map, open questions.
- Tools: reuse all read tools; possibly add `cross_reference(symbol)` for data-flow tracing.
- Prompts: audience is a human reviewer, emphasis on unknowns.
- Stopping condition: coverage checklist completion rather than observation count.

**Human in the loop:** the human reviewer is the *consumer* by design — the package's
`open_questions` section is the explicit handoff interface; agent-assembled evidence,
human-driven judgment calls.

**Schema sketch:**

```json
{
  "data_flows": [{"source": {"file_path": "...", "line": 0}, "sink": {...}, "transforms": [...]}],
  "auth_map": [{"endpoint": "...", "mechanism": "...", "evidence": {...}}],
  "open_questions": [{"question": "...", "why_unresolved": "...", "partial_evidence": {...}}]
}
```

## Honest limits paragraph (required content)

Secure code generation — the stage **not** picked — is where the architecture would bend:
it requires inverting the read-only invariant into write-capable sandboxed workspaces with
diff isolation and a self-review pass. What survives even there: the loop, orchestration,
budget, trajectory, and the validate-and-retry boundaries. What must change: the workspace
security model (write sandbox, snapshot/rollback, proposed-diff representation). The memo
states this plainly — honest limits beat claimed universality.
