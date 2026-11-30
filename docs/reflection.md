# Reflection (half a page)

**What surprised me.** The hardest part of building an agent was not the loop — the loop
is ~200 lines and boring by design. It was making a *small* model produce small, valid,
structured outputs. The original design had the model emit one monolithic `finish`
payload containing the whole attack surface. Watching an 8B model try to emit 40 lines of
nested JSON with exact line numbers made the failure mode obvious: not refusal, but
confident near-misses — a quote paraphrased by two words, a line number off by one. The
fix was architectural, not prompt engineering: split the payload into many tiny
`record_*` calls, each validated and ledger-checked at call time. The same change made
budget-exhausted runs produce *better* reports, because everything accepted before the
stop is already in the report — no final assembly step to lose.

**What I got wrong on the first attempt.** The grounding check. My first version accepted
a citation if its range *overlapped* anything the agent had read. That is a loophole: a
model citing lines 40–55 after reading 1–50 gets 5 fabricated lines past the check. The
containment-plus-verbatim-quote rule caught a second, subtler bug in my own test suite
before it ever reached a model: my scripted transcripts contained quotes that did not
appear in the fixture files, and the ledger rejected them. The anti-fabrication mechanism
worked — against me, first.

**What I would revisit.** Full-history context. It is the simplest correct choice and the
right one for an 8-hour build, but the prompt grows quadratically, and on a small-context
local model the run dies of `context_overflow` before the iteration cap on larger repos.
The elision design (compact state summary + last-K turns + stubs for old tool results) is
a contained change in the message builder — the loop would not change — and it is the
first thing I would build with another week. Second: I would budget *wall-clock* as a
first-class citizen alongside dollars from the start; on a CPU-only local model, latency,
not cost, is what actually stops a run.
