# ADR-0023: Assignment compliance before provider expansion

Status: accepted by user, 2026-12-01. The user selected the audit's recommended
"Focus on assignment compliance" direction, then requested clearer function boundaries
and comments in core orchestration. This implements corrections within the existing
Python/Pydantic/httpx architecture; it does not introduce a new framework/provider.

## Decision

- Apply whole-line/hit delivery limits before registering ledger evidence. Reject
  whitespace-only citations. Preserve full delivered tool results in trajectories.
- Require a successful source read and a record or explicit coverage-gap explanation
  for each required mapping category before finish. Zero observations remains allowed.
- Persist self-contained request snapshots per attempt, rather than relying on incomplete
  message deltas. Record compaction replacements, full outputs and conservative cost flags.
- Use real HTTP streaming and meter text, reasoning and arguments. Reserve complete
  serialized input with a generous byte/framing token bound. On failed/aborted/unknown
  usage retain the entire reservation; re-clamp retries. Fail closed on unknown prices.
- Preserve the accepted shared retry policy. Keep unavailable Gemini/rotation explicitly
  rejected and documented as unfinished, rather than implementing unrelated expansion.
- Refactor the loop into named context, request/reservation, retry, accounting and dispatch
  steps. Keep one owner of iteration and finalization.
- Retain historical samples with their defects documented; generate new artifacts instead
  of rewriting trajectories. Correct claims about time spent and guarantees.

## Alternatives and trade-offs

| Approach | Trade-off |
| --- | --- |
| Compliance first (chosen) | Repairs graded contracts; defers optional feature completion |
| Finish provider/GPU expansion | Broader support but leaves the assignment's central risks |
| Submit unchanged with disclosures | Honest about gaps, but hard requirements remain broken |

Full snapshots cost disk space; byte-bound reservations can stop paid runs earlier than a
model-specific tokenizer would. Unknown-usage accounting may exceed the actual invoice.
These conservative choices avoid treating missing information as permission to spend.
Provider enforcement/pricing assumptions and semantic interpretation limits remain explicit.
