# ADR-0022: provider modes, Gemini provider, provider-level rotation

**Status:** Accepted

## Context

OpenRouter's free tier is fragile for development: 50 requests/day account-wide, 20/min
burst, per-model congestion. A run dies terminally when its provider is exhausted even
when other providers (Gemini) are idle. Separately, the user clarified the rotation
intent: **rotate providers, not LLMs within OpenRouter** — paid models enter as a
*provider* (Gemini), not as chain entries.

## Options considered

|  | Provider-level rotation (chosen) | Paid tail inside the OpenRouter chain | Cross-provider per-call load balancing |
| --- | --- | --- | --- |
| Failure coverage | terminal provider death (daily quota, key/billing issues) | only within-OpenRouter failures | all, but doubles every call's latency/complexity |
| Cost isolation | per-provider key + pricing; budget persists across switch | paid entries mixed into a free chain — guard contortions | worst |
| Complexity | one switch point in the orchestrator loop | small but muddies ADR-0018's free-only story | high |
| Matches intent | yes ("rotate providers not llm's") | no (user correction) | no |

## Decision

- **Provider modes** via `SECREV_PROVIDER_MODE` (renamed from `SECREV_PROVIDER` — one
  axis, one name): `local` (Ollama, default), `openrouter`, `gemini`. `fake` remains
  test-only (`--llm`), never a CLI provider.
- **Gemini provider** — native `google-genai` SDK behind the existing `Provider`
  protocol: streaming, function calling, usage metadata, thought/reasoning capture,
  served-model capture. `GEMINI_API_KEY` required, fail-loud (invariant 7 posture).
  Default model `gemini-2.5-flash`, configurable via `--model`/`SECREV_MODEL`.
  No free-only guard and no pricing API: selecting gemini **is** the paid consent;
  budget pricing comes from `SECREV_PRICE_IN_PER_MTOK`/`SECREV_PRICE_OUT_PER_MTOK`
  with a warning when unset (accounting underestimates until configured).
  SDK posture note: ADR-0004 rejected *LiteLLM* (third-party abstraction layer,
  supply chain). `google-genai` is Google's official first-party SDK — a different
  category; accepted by explicit user decision.
- **Provider rotation** — `SECREV_PROVIDER_ROTATION` (comma-separated provider modes,
  e.g. `gemini,local`): on a terminal provider failure (retry exhaustion →
  `provider_failure`), the orchestrator switches to the next provider, rebuilds its
  config (per-provider base URL / key / default model), emits a `provider_switch`
  trajectory event, and **continues the run** — messages, records, ledger, and budget
  spend all persist. Unset → single provider (current behavior). Applies to CLI runs
  and tests alike; a quota-dead `make test-openrouter` completes via Gemini when
  `GEMINI_API_KEY` is set.
- **Explicit model = head of chain** (amends ADR-0021): an explicit
  `--model`/`SECREV_MODEL` leads the OpenRouter fallback chain instead of running
  alone — the free-only chain behind it is unchanged, and the explicit model itself is
  exempt from the free-only guard (choosing it is the consent). Replaces the earlier
  "explicit = alone" rule, which gave the most deliberate users the least resilience.
- **Retry policy unchanged** (ADR-0011 + hardening): 5 attempts, 429-scaled
  per-minute backoff, `Retry-After` honored, 120s quota fail-fast. An experimental
  hand-weakened policy (2 attempts, 2s cap) was reverted to spec — burst-limit 429s
  hit every model simultaneously, so only waiting outlasts them; the fallback chain is
  dead weight without adequate backoff.
- **Budget across rotation:** when rotation is configured, budget prices are the
  worst case (max) across the rotation's providers — reserve-worst-case per ADR-0011;
  cumulative spend persists across switches.

## Consequences

- A quota-dead OpenRouter run completes on Gemini instead of dying — the dev loop no
  longer stalls on the daily reset.
- New dependency: `google-genai` (pinned). Gemini contract tests run against an
  injected fake client — no network in fake mode.
- Rotation adds one orchestrator branch + one trajectory event type; per-provider
  misconfiguration (missing key) skips that provider with a warning, and an exhausted
  rotation ends in `provider_failure` as before.
- ADR-0021's chain keeps its role: per-model congestion and per-minute bursts inside
  OpenRouter; provider rotation covers what the chain cannot (account-wide quota).

## Implementation status (2026-12-01)

Native Gemini is now wired into the orchestrator. `make test-gemini` selects the four
fixture integration tests via `--llm=gemini`, using CLI configuration resolution and
the same completion/grounding checks as other live modes. Offline SDK contracts are
part of `make test`. Live verification needs `GEMINI_API_KEY`. Provider rotation is
still pending and fails explicitly; the rotation consequences above describe the
accepted design, not current behavior.

ADR-0024 updates the approved default to `gemini-3.8-flash` and supplies conservative
accounting rates for that default. The live suite ceiling is now $1 total.
