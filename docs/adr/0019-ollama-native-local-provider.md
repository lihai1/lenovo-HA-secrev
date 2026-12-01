# ADR-0019: Ollama-native provider for local GPU runs

**Status:** Accepted

## Context

The OpenAI-compatible `/v1/chat/completions` endpoint can use a GPU-resident warm
model, but it cannot pass Ollama runner controls such as `shift`. Early WSL2 runs also
showed multi-minute llama.cpp prompt-cache saves; later no-mmap warm runs were much
faster, but cache saves remain measurable.

Ollama's OpenAI compatibility layer intentionally supports only OpenAI-shaped request
fields. The native `/api/chat` endpoint accepts runner controls, although source
inspection of 0.33.3 and 0.40.19 shows prompt caching itself remains hard-enabled.

## Options considered

- **Ollama-native provider for local mode** (chosen) — add a small provider adapter
  for `/api/chat`; keep the OpenAI-compatible provider for OpenRouter/remote use.
- Try a newer Ollama first — still useful, but does not change the OpenAI API's
  inability to pass `cache_prompt`; not sufficient as the primary fix.
- Accept prompt-cache copies — risky on this WSL2 setup, but no public Ollama request
  field disables it in the inspected versions.
- Batching/state carry-over — initially premature for the cache blocker, later adopted
  separately in ADR-0020 for real 8k context pressure.

## Decision

Local Ollama runs use `OllamaNativeProvider`. The provider sends native `/api/chat`
requests with:

- `cache_prompt: false` as a forward-compatible hint; measured Ollama 0.33.3 and source
  inspection of 0.40.19 show llama-server still receives `cache_prompt: true`;
- `shift: false`, because the orchestrator enforces a client-side guard and silent
  shifting would hide real context pressure;
- `truncate: false`, so overflow is loud rather than silent where supported;
- `keep_alive: 10m` so consecutive integration fixtures can reuse the warm GPU runner.

The provider converts OpenAI-shaped internal history into native Ollama history,
including assistant tool calls, `tool_call_id`/`tool_name` tool results, and thinking
text. Usage comes from native `prompt_eval_count` and `eval_count`.

`OpenAICompatProvider` remains the correct provider for OpenRouter and other genuinely
OpenAI-compatible remote endpoints.

## Consequences

- Native requests do **not** reliably disable llama.cpp prompt caching in current
  releases. Cache saves still occur, but warm no-mmap inference was fast enough for the
  fixture budget. Direct llama-server control remains a possible future optimization.
- Local mode now depends on Ollama's native API rather than only its OpenAI shim.
- This partially supersedes ADR-0004 for local Ollama only; it does not affect remote
  OpenAI-compatible providers.
