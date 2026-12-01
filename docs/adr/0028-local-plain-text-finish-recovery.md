# ADR-0028: Narrow plain-text finish recovery for local qwen runs

Status: Accepted (user approval, 2026-12-01).

## Context

`qwen3:4b-instruct` can use tools correctly for most of a run but repeatedly emits the
final `finish` payload as plain-text JSON instead of a structured tool call. The system
prompt already forbids this, and Ollama 0.33.3 does not support enforcing
`tool_choice=required` through either the native or OpenAI-compatible API. Treating the
output as malformed is architecturally correct but makes the strict local integration
fixture unable to complete.

## Decision

For `ollama-native` responses only, the orchestrator may recover a finish call when all
of these are true:

1. the model emitted no structured tool calls;
2. the entire assistant text is one JSON object;
3. the object is either valid `finish` arguments or exactly
   `{"name": "finish", "arguments": {...}}`;
4. the arguments pass the normal `FinishArgs` pydantic validation before dispatch.

The recovered call is dispatched through the same registry, grounding, coverage, and
report-finalization path as a real tool call. The original `llm_response` remains
plain-text/no-tool-call in the trajectory, and the emitted `tool_call` is marked with
`recovered_from_text: plain_text_json`.

Rejected alternatives: broad regex/embedded-JSON recovery, recovery for all providers,
increasing the malformed-response cap, and silently rewriting the original response as
if the model had emitted a proper tool call.

## Consequences

This is an explicit compatibility workaround for the approved local small-model path,
not evidence that the model followed the tool protocol. The trajectory preserves that
distinction. Remote providers remain strict. If a future local model/runtime reliably
enforces structured tool use, this recovery should be removed or narrowed further.
