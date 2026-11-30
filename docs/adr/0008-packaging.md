# ADR-0008: Packaging — uv locally, Docker as the reproducible path, Makefile entry points

**Status:** Accepted (rev 2)

## Decision
- `make setup` — `uv sync`, `ollama pull qwen3:8b`, prints the `OLLAMA_CONTEXT_LENGTH`
  requirement.
- `make run WORKSPACE=… OUT=… BUDGET=…` — `uv run secrev …` (one command).
- `make docker-run …` — `docker run --rm --add-host=host.docker.internal:host-gateway
  --mount type=bind,src=$WORKSPACE,dst=/workspace,readonly -v $OUTDIR:/out
  -e SECREV_BASE_URL=http://host.docker.internal:11434/v1 secrev …` (Layer-3 enforcement;
  `--add-host` makes it work on Linux as well as Mac/Windows).
- `make test` / `make test-live` / `make schemas` / `make lint`.

## Consequences
Host assumptions in README: Python 3.12 + uv **or** Docker; Ollama running with
`qwen3:8b` pulled and `OLLAMA_CONTEXT_LENGTH=32768`; optional `SECREV_API_KEY` for
remote providers. Image contains no secrets.
