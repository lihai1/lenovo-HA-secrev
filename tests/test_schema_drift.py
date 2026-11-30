"""Schema drift test (ADR-0010 #7): committed docs/schemas must equal generated ones."""

from __future__ import annotations

import json

from secrev.schemas_gen import SCHEMA_DIR, generate


def test_committed_schemas_match_models() -> None:
    generated = generate()
    for name, schema in generated.items():
        committed_path = SCHEMA_DIR / name
        assert committed_path.exists(), f"{name} missing — run `make schemas`"
        committed = json.loads(committed_path.read_text())
        assert committed == schema, f"{name} drifted from the pydantic models — run `make schemas`"
