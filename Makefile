.PHONY: setup sync test test-live test-openrouter lint schemas run docker-build docker-run ollama preflight-cost clean

UV ?= $(HOME)/.local/bin/uv
WORKSPACE ?= tests/fixtures/repos/vuln-flask-app
OUT ?= ./samples/run
BUDGET ?= 2.00
PROVIDER ?= local
OLLAMA_IMAGE ?= ollama/ollama:latest
OLLAMA_CONTEXT_LENGTH ?= 8192

sync:
	$(UV) sync

setup: sync ollama

ollama:
	@OLLAMA_IMAGE=$(OLLAMA_IMAGE) OLLAMA_CONTEXT_LENGTH=$(OLLAMA_CONTEXT_LENGTH) ./scripts/ensure_ollama.sh

test:
	$(UV) run pytest --llm=fake

test-live: ollama
	$(UV) run pytest --llm=local -m live

test-openrouter:
	$(UV) run pytest --llm=openrouter tests/test_integration.py tests/test_openrouter_live.py

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .

schemas:
	$(UV) run python -m secrev.schemas_gen

run:
	$(UV) run secrev --workspace $(WORKSPACE) --out $(OUT).md --budget $(BUDGET) --provider $(PROVIDER)

preflight-cost:
	@$(UV) run python -m tests.tools.preflight_cost --workspace $(WORKSPACE) $(PREFLIGHT_ARGS)

docker-build:
	docker build -t secrev .

docker-run:
	docker run --rm \
	  --add-host=host.docker.internal:host-gateway \
	  --mount type=bind,src=$(abspath $(WORKSPACE)),dst=/workspace,readonly \
	  --mount type=bind,src=$(abspath $(dir $(OUT))),dst=/out \
	  -e SECREV_BASE_URL=http://host.docker.internal:11434/v1 \
	  secrev --workspace /workspace --out /out/$(notdir $(OUT)).md --budget $(BUDGET)

clean:
	rm -rf .venv .pytest_cache .ruff_cache dist
