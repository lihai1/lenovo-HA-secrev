import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_existing_setup_warms_selected_endpoint_without_docker(tmp_path):
    calls = tmp_path / "calls"
    curl = tmp_path / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$SETUP_CALLS"\n'
        'case "$*" in\n'
        '  */api/version*) printf \'{"version":"test"}\' ;;\n'
        "  */api/ps*) printf '{\"models\":[]}' ;;\n"
        "  */api/generate*) printf '{\"done\":true}' ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    curl.chmod(0o755)
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\nprintf "DOCKER\\n" >> "$SETUP_CALLS"\nexit 1\n')
    docker.chmod(0o755)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/ensure_ollama.sh")],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "SETUP_CALLS": str(calls),
            "OLLAMA_EXISTING": "1",
            "OLLAMA_SKIP_WARM": "0",
            "OLLAMA_API_ROOT": "http://localhost:11435/",
            "OLLAMA_MODEL": "qwen3:4b-instruct-secrev",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    observed = calls.read_text()
    assert "DOCKER" not in observed
    assert "http://localhost:11435/api/generate" in observed
    assert '"model":"qwen3:4b-instruct-secrev"' in observed
    assert '"use_mmap":false' in observed
    assert "version=test" in result.stdout


@pytest.mark.parametrize(
    "overrides",
    [
        {"OLLAMA_API_ROOT": "http://localhost:11435"},
        {"OLLAMA_API_ROOT": "http://localhost:11434", "OLLAMA_MODEL": "qwen3:8b"},
    ],
)
def test_managed_setup_rejects_conflicting_settings_before_mutation(overrides):
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/ensure_ollama.sh")],
        env={**os.environ, "OLLAMA_EXISTING": "0", **overrides},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert "test-live-existing" in result.stderr


def test_make_live_existing_uses_same_endpoint_model_and_context():
    result = subprocess.run(
        [
            "make",
            "-n",
            "test-live-existing",
            "OLLAMA_API_ROOT=http://localhost:11435",
            "OLLAMA_MODEL=qwen3:4b-instruct-secrev",
            "OLLAMA_CONTEXT_LENGTH=8192",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "OLLAMA_EXISTING=1 OLLAMA_API_ROOT=http://localhost:11435" in result.stdout
    assert "SECREV_BASE_URL=http://localhost:11435/v1" in result.stdout
    assert "SECREV_MODEL=qwen3:4b-instruct-secrev SECREV_CONTEXT_TOKENS=8192" in result.stdout
