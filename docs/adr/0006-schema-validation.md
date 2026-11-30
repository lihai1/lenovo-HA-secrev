# ADR-0006: Pydantic models as single source of truth; hand-written validate-and-retry

**Status:** Accepted (rev 2 — retry is ours, no PydanticAI)

## Context
Req. 7: validate-and-retry at tool-call args and the final report/observation object,
validator error fed back. Do not trust the model.

## Decision
- Pydantic v2 models (`extra="forbid"`) for every tool's args, every record, and `Report`.
- `docs/schemas/*.json` are **generated** (`make schemas`); a test fails on drift.
- `validate_or_feedback(model, raw) -> Ok | Feedback` — one helper used at every boundary;
  on failure the compact validator text (field path + message) is returned to the model as
  the tool result; the model retries next turn.
- Semantic validation (grounding, ADR-0012) runs after schema validation through the same
  feedback path.
- 3 consecutive malformed outputs → `malformed_output` degradation (no infinite retry).

## Consequences
- Any new LLM boundary = new pydantic model + the same helper.
- Schema shape is pydantic's; no hand-tuned cosmetics.
