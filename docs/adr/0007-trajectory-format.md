# ADR-0007: Trajectory as JSONL append log + finalized JSON document

**Status:** Accepted (rev 2 — rev 1 was single JSON with atomic rewrite per event)

## Context
Req. 4: reconstruct what the agent did and why; trace any observation to its supporting
calls; tokens/latency/cost per call.

## Options considered
- **JSONL append + final JSON** — crash-safe by construction, O(1) per event, `tail -f`
  friendly; final JSON for whole-document inspection. Chosen.
- Single JSON atomic rewrite — one artifact, O(n²) bytes, more code.
- SQLite — queryability not needed for a single-run artifact.

## Decision
`<out>.trajectory.jsonl` (flush + fsync per event) is the source; at finalize
`<out>.trajectory.json` = `{header, events, summary}`. Events carry `seq`, `parent_seq`.
`llm_request` stores only new messages + count + prompt sha256 (no O(n²) duplication
under full history). Schema: [trajectory.schema.json](../schemas/trajectory.schema.json).

## Consequences
- A crash leaves a valid JSONL prefix; finalize is also run from the top-level exception
  handler.
- Record `trajectory_refs` point to `seq` values present in both files.
