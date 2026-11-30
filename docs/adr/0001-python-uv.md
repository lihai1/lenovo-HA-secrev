# ADR-0001: Python 3.12 + uv

**Status:** Accepted

## Context
Language choice for an 8-hour agent-loop build. Candidates: Python, TypeScript, Go, Rust.

## Decision
Python 3.12 with `uv` for dependency management and one-command runs.

## Rationale
- Highest productivity in LLM/tooling ecosystem within the hard time cap.
- Pydantic v2 gives schema-as-source-of-truth, which the structured-I/O requirement
  effectively demands.
- httpx gives first-class streaming needed for the mid-call budget abort (ADR-0011).
- `uv` gives reproducible, fast, single-command execution (`uv run secrev ...`).
- Go/Rust cost too much of the 8-hour budget in boilerplate; TypeScript was viable but
  the pydantic ecosystem tip it.

## Consequences
- Host assumption: Python 3.12+ / uv installed for the non-Docker path.
- Dynamic typing risk is contained by strict pydantic validation at every boundary.
