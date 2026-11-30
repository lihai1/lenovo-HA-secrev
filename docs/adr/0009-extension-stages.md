# ADR-0009: Extension memo stages — scanner triage + security review preparation

**Status:** Accepted

## Context
The memo must pick two of four lifecycle stages and argue the architecture is a platform.

## Decision
1. **Scanner triage** — dedupe/prioritize raw SAST/SCA output with evidence checking.
2. **Security review preparation** — assemble evidence package for human reviewers.

## Rationale
- Scanner triage is the strongest reuse story: it is fundamentally a *grounding* problem
  (every scanner claim must be evidence-checked against real code) — and the groundedness
  ledger + read-only tools transfer verbatim. What changes: input tools (parse SARIF),
  schemas, prompts, stopping conditions.
- Security review preparation exercises breadth: attack-surface mapping generalizes to
  data-flow/auth-map assembly, and the human-in-the-loop discussion is natural (the human
  reviewer is the consumer).
- PR-review-in-CI was the easy alternative but overlaps too much with the core build to
  demonstrate range. Secure code generation was rejected as a pick because it breaks the
  read-only invariant — better material for the "honest limits" paragraph *within* the
  memo than as a chosen stage.

## Consequences
- Memo structure per stage: what stays fixed (loop, orchestration, budget, trajectory) /
  what changes (tools, schemas, prompts, stopping conditions) / human-in-the-loop and why /
  one schema or tool-signature sketch each. One page total.
- The honest-limits statement: secure code generation would require inverting the
  read-only workspace invariant — write-capable sandbox with diff isolation — stated as
  the place where architecture *would* change.
