# ADR-0020: Typed per-iteration state summary and one-shot context compaction

**Status:** Accepted
**Supersedes:** ADR-0013 for local 8k GPU runs and any context-limited provider.

## Context

Live GTX 1080 runs with `qwen3:4b-instruct` proved that inference is fast, but the
8192-token context can still be exhausted. The first adversarial-repo run reached an
actual prompt of 8306 tokens while the `chars / 3` estimator reported only ~5584.
A repeated ungrounded-record retry loop amplified growth; quote comparison is now
whitespace-insensitive because indentation-only differences caused false rejections.
The context estimator now projects the next prompt from the previous actual prompt
token count plus new characters at ~2 chars/token, instead of trusting `chars / 3` for
the whole prompt. Ollama 0.33.3/0.40.19 also
hard-enables llama.cpp prompt caching; `cache_prompt:false` is not honored.

The user approved a hybrid strategy:

- mechanical carry-over of exact structured state;
- typed LLM-produced working-memory summary;
- better retry feedback;
- no adoption of 16k context.

## Decision

1. Every normal agent iteration must call `update_state` with a pydantic
   `StateSummary`:

   - `finished: list[str]`
   - `remaining: list[str]`
   - `notes: str`

   This is working memory only. It is not report evidence and cannot create citations.

2. At an estimated prompt above **70% of `context_tokens`**, the orchestrator performs
   **at most one compaction** per run:

   - system prompt;
   - a deterministic `STATE CHECKPOINT` built from accepted `Records`, ledger read
     ranges, and the latest `StateSummary`;
   - the most recent raw messages.

   The checkpoint is mechanical, not model-generated. The model summary supplies
   narrative working memory.

3. If compaction is triggered and no valid latest `StateSummary` exists, the run stops
   with `context_overflow` and a precise stop detail. This was explicitly chosen over
   a mechanical-only fallback.

4. Grounding is unchanged: evidence in the final report must still verify against
   actual `read_file`/`search` results through `GroundednessLedger`. Compaction never
   turns summary text into evidence.

5. Trajectory gains a `context_compaction` event with before/after message and character
   counts plus summary sizes.

## Consequences

- The loop remains one LLM call per iteration; `update_state` is a tool call inside that
  same call, not an extra LLM call.
- Context growth is bounded for one compaction, but not unlimited. A second overflow
  still stops honestly.
- The model carries more per-turn protocol overhead, but the summary is small and typed.
- ADR-0013's full-history-only decision no longer applies once the 70% trigger is hit.
