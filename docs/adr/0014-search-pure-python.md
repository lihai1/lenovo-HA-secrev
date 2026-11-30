# ADR-0014: `search` tool — pure-Python `re` walk through Workspace

**Status:** Accepted

## Options considered

|  | Pure Python `re` | ripgrep subprocess |
| --- | --- | --- |
| Security boundary | single choke point (same safe-open) | second path surface (rg flags, output filtering) |
| Grounding | exact lines enter ledger | re-read needed |
| Speed | ~50–200 MB/s, capped | GB/s |
| Host deps | none | `rg` binary |
| Subprocess | none | yes, LLM-influenced args |
| ReDoS | risk → caps + time budget | none |

## Decision

Pure Python. Walk via Workspace (no symlink follow, regular files only, skip binary,
skip `.git/`, size cap), pattern ≤200 chars, compile errors fed back, max 50 results,
max 5000 files, 5 s total time budget → explicit "search truncated" notice.

## Consequences

The tool never spawns a process. True regex timeouts (`regex` package) = another-week item.
