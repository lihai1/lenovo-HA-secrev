# ADR-0026: JSONL checkpoint snapshots and linked resume attempts

Status: Accepted (user decision, 2026-12-01).

Live agent runs can fail after several successful model calls. Repeating those calls wastes
free-tier quota and loses the partial progress already grounded in the incremental report.
The system needs a durable checkpoint that can seed a later resume without relying on
process memory.

## Decision

1. **JSONL checkpoint files, not a database service.** Each run writes
   `<stem>.checkpoint.jsonl` beside the existing artifacts. Every line is one complete,
   validated JSON checkpoint snapshot, flushed and fsynced at a completed iteration
   boundary. Postgres and embedded SQLite are rejected for now: this CLI is single-user
   and single-workspace, and a service or embedded DB would duplicate the artifact store
   without improving the required recovery model.
2. **Exact snapshots plus verifier.** Checkpoints store exact JSON — never Python pickles —
   for message history, incremental `record_*` state, groundedness ledger, budget spent,
   counters, compaction state, provider rotation/generation state, and the original OpenRouter
   chain-start quota probe. A separate event-sourced verifier reconstructs the same core state
   from trajectory events in tests. Recorded post-checkpoint provider responses are not
   resumable state, but their count carries into the resumed local generation counter because
   they may already have consumed remote quota.
3. **Linked new attempt.** Resume never appends after `run_end` and never overwrites the
   failed run's artifacts. A resumed run gets a new run id and artifact set, emits linkage
   to the source checkpoint/run, and starts at the next iteration after the checkpoint.
   To keep prior `trajectory_refs` resolvable inside that linked artifact set, the new
   trajectory copies the state-relevant source trajectory prefix through the selected
   checkpoint. Failed post-checkpoint activity is not copied; it remains immutable in the
   original artifact set. `run_metadata.resumed_from` and a `resume` event link the attempt
   to its source.
4. **Compatibility is fail-closed.** Resume requires the same workspace path, provider,
   model, base URL, sampling settings, loop limits, prices, budget, and system-prompt hash.
   A completed checkpoint or a missing/invalid/incompatible checkpoint is rejected before
   inference.
5. **Checkpoint granularity.** The recovery boundary is a completed iteration, after the
   response has been accounted and all its tool calls have been dispatched. A provider
   failure during the next model call therefore loses no completed prior iteration. A hard
   crash in the middle of a multi-tool batch can still resume only from the previous
   completed iteration. The trajectory `checkpoint` event is emitted/fsynced before the
   checkpoint line is appended, so every durable checkpoint line has matching trajectory
   lineage even if the process crashes between the two artifact writes.

## Consequences

- Checkpoint JSONL duplicates some trajectory content, especially message history. That is
  deliberate: resume correctness is more important than artifact minimality.
- The trajectory remains the audit log; the checkpoint is the resumable state snapshot.
  Read/search tool results therefore carry structured delivered-line metadata and `list_dir`
  carries seen-file metadata, allowing the verifier to rebuild ledger state without relying
  on presentation formatting.
- Resumed reports may combine evidence gathered across attempts, but the workspace is
  expected to be unchanged. The read-only mount prevents writes by `secrev`, not external
  modification; operators should not resume against a changed checkout.
- Checkpoint events are observability metadata, not proof that the workspace is unchanged.
