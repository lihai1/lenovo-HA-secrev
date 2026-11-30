"""ToolRegistry — one place maps tool names to args models + handlers (SPEC §3.4).

Adding a tool = one ToolSpec registration; the orchestrator loop is untouched.
Handlers are pure functions (args, ctx) -> ToolOutput; all filesystem access goes
through ctx.workspace, all grounding through ctx.ledger.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from ..ledger import GroundednessLedger
from ..models import Records
from ..providers.base import ToolSchema
from ..workspace import Workspace


@dataclass
class ToolContext:
    workspace: Workspace
    ledger: GroundednessLedger
    records: Records
    seq: int = 0  # trajectory seq of the tool_call being dispatched
    iteration: int = 0
    status_line: str = ""


@dataclass
class ToolOutput:
    ok: bool
    model_text: str  # exact content returned to the model as the tool message
    preview: str = ""  # truncated copy for the trajectory
    record_id: str | None = None
    error_kind: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


Handler = Callable[[BaseModel, ToolContext], ToolOutput]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Handler

    def schema(self) -> ToolSchema:
        js = self.args_model.model_json_schema(mode="validation")
        js.pop("$defs", None)
        js.pop("title", None)
        return ToolSchema(name=self.name, description=self.description, parameters=js)


class ToolRegistry:
    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._specs[spec.name] = spec

    def names(self) -> list[str]:
        return sorted(self._specs)

    def schemas(self) -> list[ToolSchema]:
        return [self._specs[n].schema() for n in self.names()]

    def dispatch(self, name: str, raw_arguments: str, ctx: ToolContext) -> ToolOutput:
        """Parse → validate → handler. Every failure becomes feedback, never an exception."""
        spec = self._specs.get(name)
        if spec is None:
            return ToolOutput(
                ok=False,
                error_kind="unknown_tool",
                model_text=f"ERROR: unknown tool '{name}'. Available tools: {', '.join(self.names())}",
            )
        try:
            raw: Any = json.loads(raw_arguments) if raw_arguments.strip() else {}
        except json.JSONDecodeError as e:
            return ToolOutput(
                ok=False,
                error_kind="bad_json",
                model_text=f"ERROR: arguments for {name} are not valid JSON ({e.msg} at line {e.lineno}). "
                f"Send a JSON object matching the tool's parameter schema.",
            )
        if not isinstance(raw, dict):
            return ToolOutput(
                ok=False,
                error_kind="bad_json",
                model_text=f"ERROR: arguments for {name} must be a JSON object.",
            )
        try:
            args = spec.args_model.model_validate(raw)
        except ValidationError as e:
            return ToolOutput(
                ok=False,
                error_kind="schema_violation",
                model_text=f"ERROR: invalid arguments for {name}: {_compact_validation_error(e)} "
                f"Fix the arguments and call {name} again.",
            )
        return spec.handler(args, ctx)


def _compact_validation_error(e: ValidationError) -> str:
    parts = [f"{'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}" for err in e.errors()]
    return "; ".join(parts[:6])
