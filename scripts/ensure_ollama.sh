#!/usr/bin/env bash
set -euo pipefail

IMAGE="${OLLAMA_IMAGE:-ollama/ollama:0.33.3}"
CONTEXT_LENGTH="${OLLAMA_CONTEXT_LENGTH:-8192}"
LOAD_TIMEOUT="${OLLAMA_LOAD_TIMEOUT:-15m}"
LLM_LIBRARY="${OLLAMA_LLM_LIBRARY:-cuda_v12}"
BASE_MODEL=qwen3:4b-instruct
SECREV_MODEL="${OLLAMA_MODEL:-qwen3:4b-instruct-secrev}"
NAME=ollama
API_ROOT="${OLLAMA_API_ROOT:-http://localhost:11434}"
API_ROOT="${API_ROOT%/}"
EXISTING="${OLLAMA_EXISTING:-0}"

log() {
  printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2
}

if [[ "$EXISTING" != 1 ]]; then
  if [[ "$API_ROOT" != http://localhost:11434 ]]; then
    echo "Managed setup uses localhost:11434; use make test-live-existing for another endpoint" >&2
    exit 1
  fi
  if [[ "$SECREV_MODEL" != qwen3:4b-instruct-secrev ]]; then
    echo "Managed setup creates qwen3:4b-instruct-secrev; use test-live-existing for another model" >&2
    exit 1
  fi
  log "Checking Ollama Docker image $IMAGE"
  if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    log "Downloading Ollama image; this may take several minutes"
    docker pull "$IMAGE"
  fi

  recreate=1
  if docker ps --format '{{.Names}}' | grep -qx "$NAME"; then
    current_image="$(docker inspect -f '{{.Config.Image}}' "$NAME")"
    current_env="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$NAME")"
    current_devices="$(docker inspect -f '{{json .HostConfig.DeviceRequests}}' "$NAME")"
    if [[ "$current_image" == "$IMAGE" ]] \
      && grep -qx "OLLAMA_CONTEXT_LENGTH=$CONTEXT_LENGTH" <<<"$current_env" \
      && grep -qx "OLLAMA_LOAD_TIMEOUT=$LOAD_TIMEOUT" <<<"$current_env" \
      && grep -qx "OLLAMA_LLM_LIBRARY=$LLM_LIBRARY" <<<"$current_env" \
      && [[ "$current_devices" == *gpu* ]]; then
      recreate=0
    fi
  fi

  if [[ "$recreate" == 1 ]]; then
    log "Starting compatible GPU container $NAME; preserving model volume"
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker run -d --name "$NAME" -p 11434:11434 -v ollama:/root/.ollama \
      --gpus all \
      -e "OLLAMA_CONTEXT_LENGTH=$CONTEXT_LENGTH" \
      -e "OLLAMA_LOAD_TIMEOUT=$LOAD_TIMEOUT" \
      -e "OLLAMA_LLM_LIBRARY=$LLM_LIBRARY" \
      "$IMAGE" >/dev/null
  fi
fi

ready=0
started=$SECONDS
next_progress=0
log "Waiting for Ollama readiness (300s limit)"
while (( SECONDS - started < 300 )); do
  if curl -fsS --max-time 2 "$API_ROOT/api/version" >/dev/null 2>&1; then
    ready=1
    break
  fi
  elapsed=$((SECONDS - started))
  if (( elapsed >= next_progress )); then
    log "Still waiting for Ollama readiness: ${elapsed}s elapsed"
    next_progress=$((elapsed + 15))
  fi
  sleep 2
done
if [[ "$ready" != 1 ]]; then
  echo "Ollama did not become ready within 300s; recent logs:" >&2
  if [[ "$EXISTING" != 1 ]]; then docker logs --tail 100 "$NAME" >&2 || true; fi
  exit 1
fi

if [[ "$EXISTING" != 1 ]]; then
  log "Checking installed base model $BASE_MODEL"
  if ! docker exec "$NAME" ollama show "$BASE_MODEL" >/dev/null 2>&1; then
    log "Downloading base model $BASE_MODEL"
    docker exec "$NAME" ollama pull "$BASE_MODEL"
  fi

  log "Creating $SECREV_MODEL with no mmap and context $CONTEXT_LENGTH"
  printf 'FROM %s\nPARAMETER use_mmap false\nPARAMETER num_ctx %s\n' "$BASE_MODEL" "$CONTEXT_LENGTH" \
    | docker exec -i "$NAME" sh -c 'cat > /tmp/secrev.Modelfile && ollama create "$1" -f /tmp/secrev.Modelfile' sh "$SECREV_MODEL" >/dev/null
fi

if [[ "${OLLAMA_SKIP_WARM:-0}" != 1 ]]; then
  log "Checking model residency before warm-up"
  if ! curl -fsS --max-time 3 "$API_ROOT/api/ps" 2>/dev/null | grep -q '"model":"'"$SECREV_MODEL"'"'; then
    log "Warming $SECREV_MODEL on the GPU (900s limit); first cold load can take several minutes"
    started=$SECONDS
    if ! curl -fsS --max-time 900 "$API_ROOT/api/generate" \
      -H 'Content-Type: application/json' \
      -d '{"model":"'"$SECREV_MODEL"'","prompt":"ok","options":{"num_predict":1,"use_mmap":false},"keep_alive":"30m","stream":false}' \
      -o /dev/null; then
      echo "Ollama GPU warm-up failed; recent logs:" >&2
      if [[ "$EXISTING" != 1 ]]; then docker logs --tail 120 "$NAME" >&2 || true; fi
      exit 1
    fi
    log "Warm-up completed in $((SECONDS - started))s"
  fi
fi

version="$(curl -fsS --max-time 3 "$API_ROOT/api/version" 2>/dev/null | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' || true)"
echo "Ollama ready on $API_ROOT image=$IMAGE version=${version:-unknown} model=$SECREV_MODEL context=$CONTEXT_LENGTH gpu=required"
