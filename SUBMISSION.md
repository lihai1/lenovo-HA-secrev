# Submission note — draft awaiting author confirmation

> The paragraph below is retained from the existing draft. Confirm total hours and
> total API spend before sending; commit timestamps do not establish focused work.
> The current sample cost is verified separately in `samples/assignment-flask.COST.txt`.
> The final submission note should be one line, as requested by the assignment.

Roughly 16 hours of focused work (estimated from git commit timestamps: ~11h of
commit-visible sessions, plus the recorded task log of ~14h40 before a late compliance
audit and its repairs). The assignment's 8-hour cap was knowingly exceeded; the README
documents what that extra time went to and what was cut. Provider: OpenRouter free-tier
fallback chain (`baidu/ernie-5.5-flash-preview:free` configured; served models recorded
per call in the sample trajectory) with a local Ollama path as the alternative. Total
measured LLM cost: **$0.00** — free models are rate-limited by request count (20/min,
50/day), not cost; the sample run used 4 requests. All samples, trajectory, and
contract tests are included; the pinned repository named in the brief was never
supplied, so the documented fixture repo stands in (disclosed in `samples/REVIEW.md`).
