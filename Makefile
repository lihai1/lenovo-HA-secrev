.PHONY: setup sync test test-live lint schemas run docker-build docker-run ollama clean

UV ?= $(HOME)/.local/bin/uv
WORKSPACE ?= tests/fixtures/repos/vuln-flask-app
OUT ?= ./samples/run
BUDGET ?= 2.00

sync:
	$(UV) sync

setup: sync
	ollama pull qwen3:8b
	@echo "NOTE: Ollama must run with OLLAMA_CONTEXT_LENGTH=32768 (see README)."

ollama:
	docker rm -f ollama 2>/dev/null || true
	docker run -d --name ollama -p 11434:11434 -v ollama:/root/.ollama \
	  -e OLLAMA_CONTEXT_LENGTH=32768 ollama/ollama
	@sleep 5
	docker exec ollama ollama pull qwen3:8b
	@echo "Ollama ready on http://localhost:11434 (CPU-only; add --gpus=all if the NVIDIA container toolkit is installed)."

test:
	$(UV) run pytest --llm=fake

test-live:
	$(UV) run pytest --llm=live -m live

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .

schemas:
	$(UV) run python -m secrev.schemas_gen

run:
	$(UV) run secrev --workspace $(WORKSPACE) --out $(OUT).md --budget $(BUDGET)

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
