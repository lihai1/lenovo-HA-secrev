# ADR-0004: `Provider` protocol with a single OpenAI-compatible implementation

**Status:** Accepted (rev 2 — rev 1 had separate native Ollama + OpenAI impls)

## Context

Req. 3: swapping the provider must not touch the loop; graders may inject their own.
Ollama, OpenRouter, OpenAI, Gemini, vLLM, LM Studio all speak `/v1/chat/completions`
with tools, streaming, and usage.

## Options considered

|  | One OpenAI-compat + Fake | Native Ollama + OpenAI-compat | LiteLLM |
| --- | --- | --- | --- |
| Code | ~120 lines | ~250 lines | ~30 lines + big dep |
| Coverage | all OpenAI-compatible | same + native Ollama knobs | 100+ providers |
| Stream abort | yes | yes (two formats) | through abstraction |
| Cost table | ours (env) | ours | built-in |
| Risk | Ollama `/v1` lacks some native options | more surface | supply-chain churn in a security tool; hides retry/usage |

## Decision

`Provider.chat(req, on_token) -> ChatResponse` (SPEC §3.3). Implementations:
`OpenAICompatProvider` (env: `SECREV_BASE_URL`, `SECREV_API_KEY`, `SECREV_MODEL`, prices)
and `FakeProvider` (scripted responses, fault injection, metered cost).

## Consequences

- Grader swap = env vars, or implement one method.
- Provider raises typed `ProviderError`; retry decisions live in `RetryPolicy`, not the
  provider.
- Ollama-native knobs (`num_ctx`) set server-side instead (ADR-0013).
