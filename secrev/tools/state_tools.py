"""Per-iteration working-memory state summary (ADR-0020).

This is not a report record and never creates evidence. It exists so the orchestrator
can compact raw history while preserving the model's own view of finished/remaining work.
"""

from __future__ import annotations

from ..models import StateSummary
from .registry import ToolContext, ToolOutput, ToolSpec


def update_state(args: StateSummary, ctx: ToolContext) -> ToolOutput:
    ctx.state_summary = args
    text = "OK: state summary updated."
    return ToolOutput(ok=True, model_text=text, preview=text, record_id="state")


def build_state_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="update_state",
            description=(
                "Update working-memory state every turn with concise finished items, "
                "remaining items, and notes. Not report evidence."
            ),
            args_model=StateSummary,
            handler=update_state,
        ),
    ]
