# ADR-0003: Ollama self-hosted, `qwen3:8b`

**Status:** Accepted (rev 2 — supersedes rev 1 "DictaLM-3.0-1.7B primary")

## Context
Free/self-hosted path, $0, no rate limits, reproducible by graders. Rev 1 chose a 1.7B
"thinking" model; sub-2B models are the least reliable band for multi-turn tool calling,
putting the sample run itself at risk.

## Options considered
- **Ollama `qwen3:8b`** — reliable tool calling, ~6 GB, local, no rate limits. Chosen.
- OpenRouter `:free` — stronger models, $0, but rate-limited and needs a key.
- DictaLM-1.7B — rev 1 default; high risk of no usable sample run.
- Gemini free tier — strong, needs key, external dependency.

## Decision
Default `qwen3:8b` via Ollama's OpenAI-compatible `/v1`. Any other model/provider is a
flag/env change (ADR-0004).

## Consequences
- Cost $0; budget mechanism still exercised in tests at non-zero prices (ADR-0011).
- qwen3 "thinking" output: system prompt carries `/no_think`; any reasoning content is
  recorded in the trajectory, not fed back. Verified in the smoke probe (PLAN T03).
- Ollama must run with `OLLAMA_CONTEXT_LENGTH=32768` (ADR-0013).
- Ollama rarely returns 429; retry is proven against `FakeProvider` fault injection.
