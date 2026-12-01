# ADR-0024: Gemini 3.8 Flash default and free-tier test budget

Status: Accepted (user approval, 2026-12-01).

The previous default, Gemini 2.5 Flash, returned 404 for this account. The user
approved the API-recommended `gemini-3.8-flash` replacement and specified a free-tier
account with a $1 maximum. Native google-genai transport remains unchanged.

`make test-gemini` splits a $1 ceiling across four fixtures ($0.25 each). No paid
fallback is enabled. Default model accounting conservatively uses $1.50 input and
$7.50 output per million tokens, including thinking: the announced standard rates
from January 2027, above December 2026 rates ($0.75/$3.75). Environment price
overrides remain supported; unknown model overrides require explicit positive rates
for live tests. These are accounting bounds, not claims about actual free-tier billing.

Source: https://ai.google.dev/gemini-api/docs/pricing#gemini-3.8-flash

Confirmed Gemini HTTP 4xx/5xx rejections before streaming are unbilled and release
reservations; unknown transport/interrupted-stream failures retain them. This corrects
the generic worst-case treatment using Google's documented billing semantics:
https://ai.google.dev/gemini-api/docs/billing#am-i-charged-for-failed-requests

Validation: 214 offline tests passed (1 live-only skip); live fixture validation remains
incomplete because of repeated upstream 503 responses. The successful first model
response in the initial attempt exposed a history replay defect, now regression-tested.
