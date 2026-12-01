# ADR-0013: Context strategy — full history, bounded

**Status:** Superseded by ADR-0020 for runs that reach the 70% compaction trigger.

## Options considered
- **Full history** (chosen) — simplest, model sees everything; prompt cost grows ~O(n²)
  across a run; small context windows overflow.
- Working memory + elision of old tool results — 60–80% fewer prompt tokens; risk of
  re-reads.
- LLM summarization — extra calls and ungrounded summary text (conflicts with
  anti-fabrication).

## Decision
Full history, bounded by: per-tool output caps (read 200 lines/16 KB, search 50 results,
list 300 entries), iteration cap, and a context guard (`est_prompt_tokens >
0.9 × SECREV_CONTEXT_TOKENS` → stop `context_overflow`, partial report).
Ollama runs with `OLLAMA_CONTEXT_LENGTH=32768`.

## Consequences
- $0 locally so quadratic prompt cost is irrelevant for the sample run; for paid providers
  the budget stop bounds it. Elision is the first "another week" item, and is a contained
  change in the message builder (loop untouched).
