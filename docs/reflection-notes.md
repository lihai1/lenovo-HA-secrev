# Reflection drafting notes — not a submission deliverable

The author confirmed that AI-assisted initial specification work and parallel local/OpenRouter
testing took longer than expected, and that OpenRouter was the faster, more stable choice
in their testing. The revised reflection uses this account. Its proposed next-time lesson
still needs author approval.

## Commit-supported prompts for further reflection

- `9309a8c`: the initial documentation established 16 ADRs before implementation.
  Possible lesson: decide which decisions need up-front detail and which can wait for a live run.
- `49f9ef4`: the initial harness had scripted tests while real-model samples were deferred.
  Possible lesson: an early real-model run can expose issues that fake-provider tests cannot.
- `2304536`: local prompt-cache stalls, context pressure and model output recovery appeared
  alongside hosted quota handling, fallback and stringified-JSON coercion.
  Possible lesson: parallel sessions do not eliminate provider-specific validation work.
- `27e7c2e`: later compliance repairs covered delivered evidence, actual streaming and
  accounting. Possible lesson: verify observable contracts, not only intended API behavior.

Commit messages are historical descriptions, not independent proof of correctness, elapsed
focused hours, or personal feelings. Older claims can be superseded by later fixes.

## Previous reflection draft, preserved for reference

The following text was AI-drafted and has not been confirmed as the author's experience.
It is retained for technical ideas, not presented as an approved personal account.

# Reflection

> Draft: first-person experience awaits the author’s confirmation before submission.

The most useful surprise was that incremental records solved two problems at once:
small models had less nested JSON to emit, and a stopped run retained every accepted
record without needing one final successful model response. Schema feedback and partial
output mattered more than adding another tool.

The grounding design needed more scrutiny than I first gave it. Containment is stronger
than overlapping line ranges, but even containment was insufficient when the ledger
registered text before a later truncation removed it from the model's response. The
assignment audit reproduced a citation to a line the model never received. Moving the
delivery boundary before ledger registration fixed the actual contract. A valid quote
still does not establish that the model's explanation follows from it; the real sample
made that distinction concrete.

Another incorrect assumption was that requesting `stream: true` made the HTTP client
stream. Its buffered `post` consumed the response before the budget callback. A transport
regression that counts consumed chunks exposed what the earlier callback test missed.
Failed calls also need conservative accounting because missing usage is not proof of
zero cost.

I would revisit scope discipline first. The recorded work exceeded the assignment's
8-hour cap while provider fallback and GPU tuning expanded. Those features did not repair
the core grading risks. The next iteration should establish the read-only, evidence,
budget and trajectory contracts first, produce a thin real-model report, and stop at the
time cap with an accurate disclosure. The current README acknowledges that overrun.
