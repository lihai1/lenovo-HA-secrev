# ADR-0025: OpenRouter interaction observability and free-tier quota visibility

Status: Accepted (user approval, 2026-12-01).

OpenRouter free-tier failures were hard to diagnose because progress logs deliberately
omitted model/source payloads and no run reported the account-wide daily request
window. This ADR adds explicit observability without changing the agent loop, retry
policy, or provider selection.

## Decision

1. **Full-payload diagnostic mode.** `--log-llm-payloads` /
   `SECREV_LOG_LLM_PAYLOADS=1` logs complete request snapshots and assembled model
   responses. Default progress logs remain metadata-only. The configured API key is
   redacted defensively, but repository source and model output are not redacted:
   these logs may contain repository secrets and are intended for local diagnostics.
   `make test-openrouter` enables the mode for its live diagnostic run.
2. **Generation POST counting.** Every `/chat/completions` POST is counted locally,
   including retries and server-side fallback windows. `/models` and `/key` metadata
   calls are not generation requests and are not counted. Logs and trajectory events
   carry both process-wide and provider-instance generation numbers.
3. **Authoritative quota probe.** `GET /api/v1/key` is fetched at OpenRouter run
   start and end. Its `free_model_daily_requests.used/limit/remaining` is the
   authoritative UTC-day free-model window. The run reports start/end values, the
   authoritative delta, and the local POST count. The endpoint's usage can lag behind
   generation POSTs, so the end event also reports estimated used/remaining values
   derived from the run-start quota plus local POST count. Probe failure warns but does
   not fail the run; it is observability, not pricing enforcement.
4. **Structured rate-limit context.** OpenRouter 429 metadata
   (`X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`, reset time,
   and `limit_source`) is parsed into `ProviderError.metadata`, included in retry and
   failure logs, and persisted in trajectory events.
5. **Narrow live diagnostic target.** `make test-openrouter` runs only
   `tests/test_integration.py::test_integration_fixture[vuln-flask-app]` for now. The
   four-fixture suite and OpenRouter smoke test are excluded to conserve the 50/day
   account-wide free quota.

## Consequences

- Full payload logging is opt-in because it can expose secrets in terminal/CI output.
- The quota delta can differ from local POST count when the same account/key is used
  elsewhere concurrently, and it can temporarily undercount a just-finished run because
  `/key` usage is eventually consistent. Both authoritative and local-count-derived
  values are logged rather than reconciled silently.
- This ADR does not add proactive pacing or redesign mandatory `update_state` turns.
  It improves diagnosis and reduces the daily quota consumed by the live test target,
  but burst-rate 429s remain possible.
