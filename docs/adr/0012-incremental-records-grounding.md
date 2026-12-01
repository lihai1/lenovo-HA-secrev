# ADR-0012: Incremental `record_*` tools; grounding = containment + verbatim quote

**Status:** Accepted

## Context
The attack surface map is graded hardest; every claim must trace to code read. Rev 1 had
one monolithic `finish(attack_surface={...})` payload and an overlap-only citation check.

## Options considered
- Report assembly: **incremental record tools** (chosen) vs monolithic finish payload
  (hardest thing for an 8B model to emit; all-or-nothing on failure).
- Grounding: **containment + quote check** (chosen) vs containment only vs overlap only.

## Decision
- Tools `record_project_profile`, `record_entry_point`, `record_trust_boundary`,
  `record_secrets_handling`, `record_dependency_posture`, `record_observation` (≤5),
  `finish(summary, checked, not_checked, statement)`.
- Every evidence item `{file_path, line_start, line_end, quote}` must be fully contained
  in ranges the agent received, and `quote` must appear verbatim (whitespace-insensitively normalized)
  in those lines. Rejections are fed back with the fix.
- `GroundednessLedger` stores per-file merged intervals, the line text, and the
  `tool_result` seq that supplied each interval → `trajectory_refs`.

## Consequences
- Fabricated quotes and unread citations are mechanically impossible in the report.
- Partial runs (budget/cap) still produce a rich, valid report with no extra LLM call.
- Paraphrase claims (`description`, `rationale`) are prose anchored to verified evidence,
  not themselves verified — stated in README.
