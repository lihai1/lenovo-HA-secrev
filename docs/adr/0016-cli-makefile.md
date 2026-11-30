# ADR-0016: CLI `argparse` + `Makefile`

**Status:** Accepted

## Options considered
- **argparse + Makefile** (chosen) — zero extra deps; make ubiquitous on Linux/macOS.
- Typer + Makefile — nicer help, one more dependency.
- argparse + justfile — cleaner syntax, requires `just`.

## Decision
`secrev` console script via `[project.scripts]`; Makefile targets per ADR-0008.
