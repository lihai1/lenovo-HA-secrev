# ADR-0018: OpenRouter provider preset, free-only default model

**Status:** Accepted

## Options considered

|  | Provider preset (`--provider openrouter`) | Env-only (`SECREV_BASE_URL` + `SECREV_API_KEY`) |
| --- | --- | --- |
| Correctness | key env (`OPENROUTER_API_KEY`), attribution headers, default model all wired in one place | easy to misconfigure (wrong key var, missing headers) |
| Code | small preset resolver in `config.py` | zero new code |
| Back-compat | `local` preset preserves ADR-0003 defaults | unchanged |

Default-model scoping:

|  | Provider-aware default | Global default |
| --- | --- | --- |
| Ollama runs | unaffected (`qwen3:8b`) | broken (slug does not exist locally) |
| Matches request | yes (OpenRouter default = ernie slug) | literally |

Free-model enforcement:

|  | Runtime pricing check (`/models`) | Trust the `:free` slug |
| --- | --- | --- |
| Budget safety | hard gate: non-zero pricing → exit 2 unless `SECREV_ALLOW_PAID=1` | slug can point to a paid model; `:free` is not a contract |
| Cost | one extra GET at startup | none |
| Failure mode | fetch fails → warn + continue (degraded, not blocked) | silent overspend possible |

## Decision

- `--provider openrouter` / `SECREV_PROVIDER=openrouter` preset: base URL
  `https://openrouter.ai/api/v1`, API key from `OPENROUTER_API_KEY` (required, never
  hardcoded), optional `HTTP-Referer` / `X-Title` headers via `SECREV_HTTP_REFERER` /
  `SECREV_X_TITLE`.
- Default model `baidu/ernie-5.5-flash-preview:free` (verified present in OpenRouter's
  `/models`), configurable via `--model` / `SECREV_MODEL`. Local preset default stays
  `qwen3:8b` (ADR-0003 untouched).
- Free-only guard: `verify_model_free()` checks prompt+completion pricing == $0 before
  the first LLM call; paid → config error (exit 2) unless `SECREV_ALLOW_PAID=1`;
  unknown (fetch failure) → warn and continue.
- Standard params: `max_tokens`, `stream`, `tools`, `tool_choice` already supported;
  `temperature`, `top_p`, `reasoning`, `response_format` exposed via env
  (`SECREV_TEMPERATURE`, `SECREV_TOP_P`, `SECREV_REASONING`, `SECREV_RESPONSE_FORMAT`).
- Reasoning passthrough: `reasoning_details` / `reasoning` deltas are captured and
  echoed back in the assistant message history on subsequent turns (OpenRouter
  multi-turn requirement), and recorded in the trajectory `llm_response` event.
- Retry/backoff for 429/5xx stays in `RetryPolicy` (honors `Retry-After`); Qianfan-side
  rate limits need no new code.

## Consequences

Live test `tests/test_openrouter_live.py` FAILS (not skips) when `OPENROUTER_API_KEY`
is unset — deliberate user decision so misconfiguration is loud; `make test-live`
therefore requires the key. `make test-openrouter` runs only the OpenRouter live test.

## Amendment (2026-11-30): stringified-JSON argument coercion

Live runs showed ernie-5.5-flash double-encodes single nested objects (e.g. `evidence`)
as JSON strings while emitting arrays of objects correctly — a tool-call training quirk
no prompt wording fixed (8 rejections → 3 → 3 across prompt iterations). Decision
(user, option C): the validation path is strict-first; on failure, string arguments
that parse as JSON objects/arrays are coerced and re-validated, with the coerced keys
recorded in the trajectory (`coerced_args`). Grounding and schema strictness apply to
the coerced value — nothing unvalidated enters a report. Result: 0 rejections and a
completed run. See ADR-0021 for the fallback chain that followed.

## Amendment (2026-11-30): naming and scope updates

- `SECREV_PROVIDER` renamed to `SECREV_PROVIDER_MODE` (ADR-0022) — one axis, one name;
  `--provider` CLI flag unchanged.
- The free-only guard now applies to the fallback chain behind the primary; an
  explicitly chosen model is exempt (choosing it is the consent) — see ADR-0021
  amendment and ADR-0022.
