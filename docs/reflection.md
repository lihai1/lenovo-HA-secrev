# Reflection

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
