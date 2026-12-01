# ADR-0021: OpenRouter free-model fallback chain

**Status:** Accepted

## Context

OpenRouter's free tier rate-limits hard: 20 req/min burst and 50 req/day account-wide.
A single-model run dies with `provider_failure` when its one model is rate-limited or
congested, even though other free models are idle. The 50/day quota is account-wide and
cannot be retried around (ADR-0018's fail-fast handles it honestly); per-minute bursts
and per-model congestion can.

## Options considered

|  | Server-side fallback chain (`models` + `route: "fallback"`) | Client-side rotation on 429 | Catch-all router only |
| --- | --- | --- | --- |
| Resilience | OpenRouter reroutes mid-request to the first available free model | we re-send and hope a different model wins | widest, but no quality control |
| Code | body gets 2 keys; chain built at startup | retry loop couples to model selection | trivial |
| Observability | `response.model` reports the served model | same | same |
| Determinism | primary stays first — preferred model wins when available | order not guaranteed | none |

## Decision

- **Fallback applies to the default path only.** An explicit model (`--model` /
  `SECREV_MODEL`) runs alone — the user's deliberate choice is never silently rerouted.
  The default path (no explicit model) gets the chain.
- **Chain composition** (`build_fallback_chain`, pure): preferred list
  (`OPENROUTER_PREFERRED_FREE_MODELS`, comma-separated; default verified live on
  2026-11-30 — ernie first per ADR-0018, then nemotron-3.5-lightning,
  nemotron-3-ultra-550b-a55b, gemma-4-31b-it, gemma-4-26b-a4b-it), then dynamically
  discovered free text→text models from `/models` (6h in-memory cache), then
  `openrouter/free` (OpenRouter's Free Models Router, verified $0/$0) as catch-all.
  Deduplicated, order-preserving. `liquid/lfm-3-1.7b:free` is excluded from the default
  preferred list: 1.7B-class tool-call risk (same reasoning as ADR-0003's DictaLM
  rejection).
- **Request format:** when the chain is active the body carries `models` +
  `route: "fallback"`. OpenRouter caps the `models` array at **3 entries** (verified
  live — a longer array is rejected with HTTP 400), so each LLM turn sends a window of
  `[primary, one rotating free model, openrouter/free]`, rotating per turn to spread
  burst load across the chain while keeping the router as the final safety net.
- **Free-only guard extends to the chain:** every entry must price at $0 in the
  catalog. A paid entry → config error (exit 2). Entries missing from `/models` are
  dropped with a warning (delisted models degrade the chain, never block the run).
  Discovery filter: `:free` slug or $0/$0 pricing, output modality exactly `["text"]`
  (excludes embeddings/rerank and audio-capable generators — live smoke caught
  google/lyria music models advertising `text+audio` output and passing a looser
  `"text" in outputs` check).
- **Pricing fetched at startup:** the same cached `/models` call wires the primary
  model's real pricing into `BudgetTracker` — budget accounting is accurate for any
  model, free or paid, with no manual price config.
- **Retry policy unchanged (ADR-0011 + hardening):** 5 attempts, 429-scaled per-minute
  backoff, `Retry-After` honored, 120s quota fail-fast. Client-side model rotation on
  retry rejected: the server-side chain already reroutes, and coupling retry to model
  selection duplicates it badly.
- **Served model recorded:** `ChatResponse.model` captures `response.model` from the
  stream; the trajectory `llm_response` event carries it per call, and report
  `run_metadata.served_models` lists the distinct models in call order. Markdown shows
  the served list when it differs from the requested model.

## Consequences

- Per-minute bursts and per-model congestion no longer kill a default-path run.
- The 50/day account-wide quota still ends the run — fail-fast (120s horizon) reports
  the reset time; no fallback can help.
- One extra `/models` GET at startup, cached 6h; discovery failure degrades to
  preferred + catch-all with a warning.
- Report metadata gains `served_models` (schema regenerated).

## Amendment (2026-11-30): explicit model = head of chain; rotation scope

Two corrections after live use (ADR-0022):

1. **Explicit model = head of chain** (replaces "explicit model runs alone"): an
   explicit `--model`/`SECREV_MODEL` leads the chain — free-only fallback behind it,
   explicit model exempt from the free-only guard. The alone-rule gave the most
   deliberate users the least resilience for no cost-safety benefit (fallback entries
   are free regardless).
2. **Rotation scope clarified (user):** rotation means *providers*, not LLMs within
   OpenRouter. The chain keeps its niche (per-model congestion, per-minute bursts);
   terminal provider death (daily quota) is handled by provider-level rotation
   (ADR-0022). A "paid tail" of OpenRouter models inside the chain was considered and
   rejected in favor of rotating to the Gemini provider.
