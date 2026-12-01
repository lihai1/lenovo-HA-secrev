.PHONY: help setup sync test test-live test-live-existing test-openrouter test-gemini lint schemas run docker-build docker-run ollama ollama-existing preflight-cost clean clean-tests

.DEFAULT_GOAL := help

UV ?= $(HOME)/.local/bin/uv
# Override the configured quiet mode and show test names/output/logs immediately.
PYTEST_ARGS ?= -o addopts= -vv --capture=no --log-cli-level=INFO
WORKSPACE ?= tests/fixtures/repos/vuln-flask-app
OUT ?= ./samples/run
BUDGET ?= 1.00
PROVIDER ?= local
OLLAMA_IMAGE ?= ollama/ollama:0.33.3
OLLAMA_CONTEXT_LENGTH ?= 8192
OLLAMA_API_ROOT ?= http://localhost:11434
OLLAMA_MODEL ?= qwen3:4b-instruct-secrev

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

sync: ## Install dependencies with uv
	$(UV) sync

setup: sync ollama ## uv sync + start Ollama in Docker

ollama: ## Ensure the Ollama Docker container is running
	@OLLAMA_IMAGE=$(OLLAMA_IMAGE) OLLAMA_CONTEXT_LENGTH=$(OLLAMA_CONTEXT_LENGTH) OLLAMA_API_ROOT=$(OLLAMA_API_ROOT) OLLAMA_MODEL=$(OLLAMA_MODEL) ./scripts/ensure_ollama.sh

ollama-existing: ## Check and warm an existing Ollama endpoint without changing containers/models
	@OLLAMA_EXISTING=1 OLLAMA_API_ROOT=$(OLLAMA_API_ROOT) OLLAMA_MODEL=$(OLLAMA_MODEL) ./scripts/ensure_ollama.sh

test: ## Contract + integration tests with FakeProvider (deterministic)
	PYTHONUNBUFFERED=1 $(UV) run pytest $(PYTEST_ARGS) --llm=fake

test-live: ollama ## Integration tests against local Ollama GPU (strict assertions)

test-live-existing: ollama-existing ## Strict GPU tests using an existing endpoint (OLLAMA_API_ROOT=...)

test-live test-live-existing:
	SECREV_BASE_URL=$(OLLAMA_API_ROOT)/v1 SECREV_MODEL=$(OLLAMA_MODEL) SECREV_CONTEXT_TOKENS=$(OLLAMA_CONTEXT_LENGTH) PYTHONUNBUFFERED=1 $(UV) run pytest $(PYTEST_ARGS) --llm=local tests/test_integration.py

test-openrouter: ## Live OpenRouter vuln-flask-app integration test (full payload diagnostics)
	SECREV_LOG_LLM_PAYLOADS=1 PYTHONUNBUFFERED=1 $(UV) run pytest $(PYTEST_ARGS) --llm=openrouter 'tests/test_integration.py::test_integration_fixture[vuln-flask-app]'

test-gemini: ## Integration tests against native Gemini (requires GEMINI_API_KEY; may incur charges)
	SECREV_TEST_BUDGET=$(BUDGET) PYTHONUNBUFFERED=1 $(UV) run pytest $(PYTEST_ARGS) --llm=gemini tests/test_integration.py

lint: ## ruff check + ruff format --check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

schemas: ## Regenerate docs/schemas from secrev.models
	$(UV) run python -m secrev.schemas_gen

run: ## Run secrev CLI (WORKSPACE=, OUT=output directory, BUDGET=, PROVIDER=local|openrouter|gemini)
	$(UV) run secrev --workspace $(WORKSPACE) --out $(OUT) --budget $(BUDGET) --provider $(PROVIDER)

preflight-cost: ## Estimate run cost/context before a live run (PREFLIGHT_ARGS=)
	@$(UV) run python -m tests.tools.preflight_cost --workspace $(WORKSPACE) $(PREFLIGHT_ARGS)

docker-build: ## Build the secrev Docker image
	docker build -t secrev .

docker-run: ## Run secrev in Docker (WORKSPACE=, OUT=output directory, BUDGET=)
	mkdir -p "$(OUT)"
	docker run --rm \
	  --add-host=host.docker.internal:host-gateway \
	  --mount "type=bind,src=$(abspath $(WORKSPACE)),dst=/workspace,readonly" \
	  --mount "type=bind,src=$(abspath $(OUT)),dst=/out" \
	  -e SECREV_BASE_URL=http://host.docker.internal:11434/v1 \
	  secrev --workspace /workspace --out /out --budget $(BUDGET)

clean: ## Remove .venv, caches, and dist
	rm -rf .venv .pytest_cache .ruff_cache dist

clean-tests: ## Remove integration-test full-flow artifacts: tests/output/ runs, pytest tmp runs, the default `make run` stem, scratch out/ dir, and test caches
	rm -rf tests/output
	rm -rf "$${TMPDIR:-/tmp}/pytest-of-$(USER)"
	rm -f samples/run.md samples/run.json samples/run.trajectory.jsonl samples/run.trajectory.json samples/run.checkpoint.jsonl
	rm -rf out
	rm -rf .pytest_cache .ruff_cache
	find . -type d -name __pycache__ -not -path "./.venv/*" -exec rm -rf {} +
