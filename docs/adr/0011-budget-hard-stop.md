# ADR-0011: Budget hard stop — reserve + clamp + stream abort

**Status:** Accepted

## Context
Req. 6: when the budget is exhausted the run stops cleanly with partial output — not a
warning. User requirement: stop "in that exact moment", best option for token cost.

## Options considered
- **Reserve only** — pre-dispatch worst-case check with `max_tokens` cap. Never overspends;
  but a reserved call that would have been cheap is refused early.
- **Reserve + stream abort** — additionally meter streamed tokens and close the connection
  when the budget is reached. Chosen.

## Decision
`BudgetTracker` (SPEC §3.7): (1) reserve worst case before dispatch, (2) clamp
`max_tokens` to what remaining budget affords, (3) `on_token` meter aborts the stream
at the threshold. Charge actual usage when reported, else conservative estimate.

## Consequences
- Overspend is impossible by construction for providers honoring `max_tokens`; abort
  covers providers that don't.
- Aborted partial responses are discarded (never parsed as tool calls).
- Zero-price providers run identical code; tests use non-zero prices.
