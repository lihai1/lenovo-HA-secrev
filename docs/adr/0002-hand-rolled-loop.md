# ADR-0002: Hand-rolled orchestrator loop; pydantic + httpx, no agent framework

**Status:** Accepted (rev 2 — supersedes rev 1 "PydanticAI for validation")

## Context

The loop, budget stop, and stopping conditions are what is graded. The budget must stop
"in that exact moment" — including mid-call — and token usage must be controllable.

## Options considered

|  | Hand-rolled + pydantic | PydanticAI `Agent.iter()` | LangGraph |
| --- | --- | --- | --- |
| Loop ownership | ours, fully visible | shared with framework | framework |
| Pre-dispatch $ reservation | trivial | `UsageLimits` is tokens, $ needs hooks | custom node |
| Mid-stream abort | trivial (we own the stream) | hard (inside framework) | hard |
| Token control | full | framework rebuilds history | medium |
| Validate-and-retry | ~40 lines ours | built-in | partial |
| Our `Provider` protocol | meaningful | redundant | redundant |
| Deps | pydantic, httpx | medium | heavy |

## Decision

Hand-rolled `Orchestrator` (SPEC §3.2). pydantic v2 for every schema, httpx for HTTP
streaming.

## Consequences
- +~1 h to write validate-and-retry and SSE tool-call assembly ourselves.
- Every graded behavior is in our code; nothing to explain away as framework magic.
- Malformed-call handling becomes cheap enough to build, not just describe.
