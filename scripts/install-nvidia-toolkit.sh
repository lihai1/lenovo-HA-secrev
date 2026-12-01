#!/usr/bin/env bash
set -euo pipefail

echo "== NVIDIA Container Toolkit safe installer for WSL2 Docker =="

if ! grep -qi microsoft /proc/version; then
  echo "ERROR: this does not appear to be WSL." >&2
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: docker CLI not found." >&2
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Docker daemon is not reachable." >&2
  exit 1
fi

if [[ ! -e /dev/dxg ]]; then
  echo "ERROR: /dev/dxg is missing; WSL GPU paravirtualization is unavailable." >&2
  exit 1
fi

if ! /usr/lib/wsl/lib/nvidia-smi >/dev/null 2>&1 && ! nvidia-smi >/dev/null 2>&1; then
  echo "ERROR: nvidia-smi does not work inside WSL. Fix the Windows NVIDIA driver first." >&2
  exit 1
fi

echo "Preflight checks passed."
echo "This will install packages with apt and restart Docker."
echo "A Docker restart can interrupt active pulls/containers."
read -r -p "Continue? [y/N] " answer
case "${answer,,}" in
  y|yes) ;;
  *) echo "Aborted before making changes."; exit 0 ;;
esac

echo "== Installing repository key =="
tmpkey="$(mktemp)"
trap 'rm -f "$tmpkey"' EXIT
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
  | gpg --dearmor > "$tmpkey"
sudo install -m 0644 "$tmpkey" /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg

echo "== Adding NVIDIA container-toolkit apt repository =="
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list >/dev/null

echo "== Installing nvidia-container-toolkit =="
sudo apt-get update
sudo apt-get install -y nvidia-container-toolkit

echo "== Backing up Docker daemon configuration if present =="
if [[ -f /etc/docker/daemon.json ]]; then
  backup="/etc/docker/daemon.json.backup-$(date +%Y%m%d-%H%M%S)"
  sudo cp -a /etc/docker/daemon.json "$backup"
  echo "Backup written to $backup"
fi

echo "== Configuring Docker NVIDIA runtime =="
sudo nvidia-ctk runtime configure --runtime=docker

echo "== Generating CDI NVIDIA device specification =="
sudo mkdir -p /etc/cdi
if [[ -f /etc/cdi/nvidia.yaml ]]; then
  echo "Keeping existing /etc/cdi/nvidia.yaml"
else
  if ! sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml; then
    echo "WARNING: CDI generation failed. Legacy --gpus runtime may still work." >&2
  fi
fi

echo "== Restarting Docker =="
sudo systemctl restart docker

echo "== Waiting for Docker =="
for _ in $(seq 1 30); do
  if docker info >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
docker info >/dev/null

echo "== Verifying --gpus all =="
if docker run --rm --gpus all nvidia/cuda:12.6.2-base-ubuntu22.04 nvidia-smi; then
  echo "GPU verification with --gpus all: PASS"
else
  echo "GPU verification with --gpus all: FAIL" >&2
  exit 1
fi

echo "== Verifying CDI device mode =="
if docker run --rm --device nvidia.com/gpu=all nvidia/cuda:12.6.2-base-ubuntu22.04 nvidia-smi >/dev/null 2>&1; then
  echo "GPU verification with CDI: PASS"
else
  echo "WARNING: CDI verification failed, but --gpus all works; continuing is acceptable." >&2
fi

echo "== Done =="
nvidia-ctk --version || true
docker info 2>/dev/null | grep -i -A2 runtime || true
