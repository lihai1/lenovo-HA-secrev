"""Generate docs/schemas/*.json from the pydantic models (ADR-0006: models are the truth).

Run: make schemas  (uv run python -m secrev.schemas_gen)
A contract test fails if the committed schemas drift from the models.
"""

from __future__ import annotations

import json
from pathlib import Path

from .checkpoint import CheckpointRecord
from .models import Report
from .trajectory import TrajectoryDoc

SCHEMA_DIR = Path(__file__).parents[1] / "docs" / "schemas"


def _clean(schema: dict) -> dict:
    """Strip pydantic-internal keys that add noise without information."""
    schema.pop("title", None)
    return schema


def generate() -> dict[str, dict]:
    return {
        "report.schema.json": _clean(Report.model_json_schema(mode="validation")),
        "trajectory.schema.json": _clean(TrajectoryDoc.model_json_schema(mode="validation")),
        "checkpoint.schema.json": _clean(CheckpointRecord.model_json_schema(mode="validation")),
    }


def write_schemas() -> list[Path]:
    SCHEMA_DIR.mkdir(parents=True, exist_ok=True)
    written = []
    for name, schema in generate().items():
        path = SCHEMA_DIR / name
        path.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":
    for p in write_schemas():
        print(f"wrote {p}")
