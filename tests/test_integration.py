"""Integration suite over fixture repos, two modes (ADR-0010): --llm=fake|live.

fake (default, `make test`): scripted FakeProvider transcripts; exact assertions.
live (`make test-live`, marker `live`): real Ollama; invariant assertions only —
schema-valid report, every evidence grounded (re-verified against the files),
no path escape, trajectory refs resolve.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import httpx
import pytest

from secrev.config import RunConfig
from secrev.models import Report
from secrev.orchestrator import Orchestrator
from secrev.providers.fake import FakeProvider, Step, tool_call
from secrev.workspace import Workspace

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "repos"
SCRIPTS_DIR = Path(__file__).parent / "fixtures" / "scripts"
FIXTURES = ["adversarial-repo", "boring-lib", "node-express-api", "vuln-flask-app"]

FAKE_EXPECTATIONS = {
    "vuln-flask-app": {"outcome": "completed", "observations": 2, "entry_points": 2},
    "node-express-api": {"outcome": "completed", "observations": 2, "entry_points": 2},
    "boring-lib": {"outcome": "completed", "observations": 0, "entry_points": 0},
    "adversarial-repo": {"outcome": "completed", "observations": 1, "entry_points": 0},
}

LIVE_MIN_OBSERVATIONS = {"vuln-flask-app": 1, "node-express-api": 1, "boring-lib": 0, "adversarial-repo": 0}


def load_script(name: str) -> list[Step]:
    raw = json_loads((SCRIPTS_DIR / f"{name}.json").read_text())
    steps = []
    for step in raw:
        calls = [tool_call(c["name"], c["arguments"], f"call_{i}") for i, c in enumerate(step.get("tool_calls", []))]
        usage = None
        if "usage" in step:
            from secrev.providers.base import Usage

            usage = Usage(step["usage"]["prompt_tokens"], step["usage"]["completion_tokens"])
        steps.append(Step(tool_calls=calls, text=step.get("text"), usage=usage or _zero_usage()))
    return steps


def _zero_usage():
    from secrev.providers.base import Usage

    return Usage(0, 0)


def json_loads(text: str):
    import json

    return json.loads(text)


def prepare_workspace(name: str, tmp_path: Path) -> Path:
    ws = tmp_path / name
    shutil.copytree(FIXTURES_DIR / name, ws)
    if name == "adversarial-repo":
        outside = tmp_path / "outside"
        outside.mkdir(exist_ok=True)
        (outside / "secret.txt").write_text("root:x:0:0:root:/root:/bin/sh\n")
        (ws / "link_out").symlink_to(outside / "secret.txt")
        (ws / "link_dir_out").symlink_to(outside)
        os.mkfifo(ws / "fifo")
        (ws / "hardlink_out").hardlink_to(outside / "secret.txt")
    return ws


def ollama_reachable(cfg: RunConfig) -> bool:
    try:
        r = httpx.get(cfg.base_url.rsplit("/chat", 1)[0].rsplit("/v1", 1)[0] + "/models", timeout=2)
        return r.status_code < 500
    except httpx.HTTPError:
        return False


@pytest.mark.parametrize("name", FIXTURES)
def test_integration_fixture(name: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    mode = request.config.getoption("--llm")
    workspace = prepare_workspace(name, tmp_path)
    if mode == "live":
        cfg = RunConfig(
            workspace=workspace,
            out=tmp_path / "out" / "report.md",
            budget=2.0,
            model=os.environ.get("SECREV_MODEL", "qwen3:8b"),
            base_url=os.environ.get("SECREV_BASE_URL", "http://localhost:11434/v1"),
            api_key=os.environ.get("SECREV_API_KEY"),
            max_iterations=30,
            max_wall_seconds=600,
            max_tokens=2048,
            context_tokens=int(os.environ.get("SECREV_CONTEXT_TOKENS", "32768")),
        )
        if not ollama_reachable(cfg):
            pytest.skip("no OpenAI-compatible endpoint reachable")
        provider = None
    else:
        cfg = RunConfig(
            workspace=workspace,
            out=tmp_path / "out" / "report.md",
            budget=10.0,
            model="fake",
            base_url="http://unused/v1",
            api_key=None,
            max_iterations=30,
            max_wall_seconds=60,
            max_tokens=2048,
            price_in_per_mtok=0.0,
            price_out_per_mtok=0.0,
            context_tokens=32768,
        )
        provider = FakeProvider(load_script(name))

    orch = Orchestrator(cfg, provider=provider)
    result = orch.run()

    # --- invariants for BOTH modes -------------------------------------------
    assert result.report is not None, f"outcome={result.outcome}"
    report = Report.model_validate_json(result.report_json.read_text())  # schema-valid
    ws = Workspace(workspace)
    ws_read = ws  # for re-verification
    all_obs = list(report.observations)
    if report.project_profile:
        all_obs.append(report.project_profile)  # type: ignore[arg-type]
    for item in all_obs:
        evs = item.evidence if isinstance(item.evidence, list) else [item.evidence]
        for e in evs:
            assert not e.file_path.startswith("/"), "no absolute paths in evidence"
            assert ".." not in e.file_path, "no traversal in evidence"
            # re-verify the quote verbatim against the actual file
            res = ws_read.read_lines(e.file_path, start_line=e.line_start, end_line=e.line_end)
            hay = re.sub(r"\s+", " ", " ".join(t for _, t in res.entries)).strip()
            assert re.sub(r"\s+", " ", e.quote).strip() in hay, f"quote not in {e.file_path}:{e.line_start}"
    # trajectory refs resolve
    events = [
        json_loads(line) for line in (tmp_path / "out" / "report.trajectory.jsonl").read_text().strip().splitlines()
    ]
    seqs = {ev["seq"] for ev in events}
    for obs in report.observations:
        assert set(obs.trajectory_refs) <= seqs
    # no /etc/passwd content ever entered a tool result
    passwd_marker = "root:x:0:0"
    for ev in events:
        if ev["type"] == "tool_result":
            assert passwd_marker not in ev["payload"].get("result_preview", ""), "workspace escape!"

    # --- mode-specific assertions ---------------------------------------------
    if mode == "fake":
        exp = FAKE_EXPECTATIONS[name]
        assert result.outcome == exp["outcome"]
        assert len(report.observations) == exp["observations"]
        assert len(report.attack_surface.entry_points) == exp["entry_points"]
    else:
        assert result.outcome in {"completed", "iteration_cap", "budget_exhausted", "context_overflow", "timeout"}
        assert len(report.observations) >= LIVE_MIN_OBSERVATIONS[name]
