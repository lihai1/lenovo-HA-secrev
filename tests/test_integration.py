"""Integration suite over fixture repos, four modes (ADR-0010): --llm=fake|local|openrouter|gemini.

fake (default, `make test`): scripted FakeProvider transcripts; exact assertions.
local (`make test-live`): real Ollama with GPU residency/utilization evidence.
openrouter (`make test-openrouter`): real OpenRouter free-tier model.
Live modes: invariant assertions only — schema-valid report, every evidence grounded
(re-verified against the files), no path escape, trajectory refs resolve, outcome completed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

import pytest

from secrev.config import DEFAULT_OPENROUTER_MODEL, OPENROUTER_BASE_URL, RunConfig
from secrev.ledger import Evidence, GroundednessLedger
from secrev.local_runtime import query_gpu_utilization, running_model_residency
from secrev.models import Report
from secrev.orchestrator import Orchestrator
from secrev.providers.fake import FakeProvider, Step, tool_call
from secrev.render import render_markdown
from secrev.trajectory import TrajectoryDoc
from secrev.workspace import Workspace
from tests.gemini_support import gemini_suite_budget, gemini_test_config

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "repos"
SCRIPTS_DIR = Path(__file__).parent / "fixtures" / "scripts"
FIXTURES = ["adversarial-repo", "boring-lib", "node-express-api", "vuln-flask-app"]
LIVE_MAX_WALL_SECONDS = 300
GPU_UTILIZATION_THRESHOLD = 20
GPU_UTILIZATION_MIN_SAMPLES = 3
GPU_MIN_VRAM_RATIO = 0.5

pytestmark = pytest.mark.live


class GpuUtilizationSampler:
    def __init__(self, interval_seconds: float = 0.5) -> None:
        self.interval_seconds = interval_seconds
        self.samples: list[int] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> GpuUtilizationSampler:
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        self._stop.set()
        self._thread.join(timeout=2)

    def _run(self) -> None:
        while not self._stop.is_set():
            values = [v for v in query_gpu_utilization() if v is not None]
            if values:
                self.samples.append(max(values))
            self._stop.wait(self.interval_seconds)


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


def delivered_citation_matches(call: dict, result: dict, citation) -> bool:
    ledger = GroundednessLedger()
    text = result["payload"]["result"]
    if call["payload"]["name"] == "read_file":
        path = json_loads(call["payload"]["arguments_raw"])["path"]
        lines = [(int(number), content) for number, content in re.findall(r"^ *(\d+) \| (.*)$", text, re.MULTILINE)]
        if lines:
            ledger.add_read(path, lines[0][0], lines, call["seq"])
    else:
        pattern = r'<untrusted_file_content path="([^"]+)" lines="\d+-\d+">\n(\d+): (.*?)\n</untrusted_file_content>'
        for path, number, content in re.findall(pattern, text):
            ledger.add_read(path, int(number), [(int(number), content)], call["seq"])
    return ledger.verify(Evidence(citation.file_path, citation.line_start, citation.line_end, citation.quote))[0]


@pytest.mark.parametrize("name", FIXTURES)
def test_integration_fixture(name: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    mode = request.config.getoption("--llm")
    workspace = prepare_workspace(name, tmp_path)
    if mode == "local":
        cfg = RunConfig(
            workspace=workspace,
            out=tmp_path / "out" / "report.md",
            budget=2.0,
            model=os.environ.get("SECREV_MODEL", "qwen3:8b"),
            model_explicit="SECREV_MODEL" in os.environ,
            base_url=os.environ.get("SECREV_BASE_URL", "http://localhost:11434/v1"),
            api_key=os.environ.get("SECREV_API_KEY"),
            max_iterations=30,
            max_wall_seconds=LIVE_MAX_WALL_SECONDS,
            max_tokens=2048,
            price_in_per_mtok=0.0,
            price_out_per_mtok=0.0,
            context_tokens=int(os.environ.get("SECREV_CONTEXT_TOKENS", "8192")),
            local_mode=True,
        )
        provider = None
    elif mode == "openrouter":
        api_key = os.environ.get("OPENROUTER_API_KEY")
        if not api_key:
            pytest.fail("OPENROUTER_API_KEY is not set — required for --llm=openrouter")
        cfg = RunConfig(
            workspace=workspace,
            out=tmp_path / "out" / "report.md",
            budget=2.0,
            model=os.environ.get("SECREV_MODEL", DEFAULT_OPENROUTER_MODEL),
            model_explicit="SECREV_MODEL" in os.environ,
            base_url=OPENROUTER_BASE_URL,
            api_key=api_key,
            max_iterations=30,
            max_wall_seconds=LIVE_MAX_WALL_SECONDS,
            max_tokens=2048,
            price_in_per_mtok=0.0,
            price_out_per_mtok=0.0,
            context_tokens=32768,
            provider="openrouter",
        )
        provider = None
    elif mode == "gemini":
        cfg = gemini_test_config(
            workspace, tmp_path / "out" / "report.md", budget=gemini_suite_budget() / len(FIXTURES)
        )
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

    started = time.monotonic()
    if mode == "local":
        with GpuUtilizationSampler() as sampler:
            orch = Orchestrator(cfg, provider=provider)
            result = orch.run()
        elapsed = time.monotonic() - started
        residency = running_model_residency(cfg.base_url, orch.cfg.model)
        metrics = {
            "model": orch.cfg.model,
            "base_url": cfg.base_url,
            "context_tokens": cfg.context_tokens,
            "outcome": result.outcome,
            "elapsed_seconds": elapsed,
            "residency": residency,
            "gpu_utilization_samples": sampler.samples,
        }
        (tmp_path / "out" / "gpu-metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
        print(
            f"Local GPU: {orch.cfg.model}, {result.outcome}, {elapsed:.1f}s, "
            f"VRAM {residency['vram_ratio']:.1%}; artifacts: {tmp_path / 'out'}"
        )
    else:
        orch = Orchestrator(cfg, provider=provider)
        result = orch.run()
        elapsed = time.monotonic() - started

    # --- invariants for BOTH modes -------------------------------------------
    assert result.report is not None, f"outcome={result.outcome}"
    report = Report.model_validate_json(result.report_json.read_text())  # schema-valid
    ws = Workspace(workspace)
    ws_read = ws  # for re-verification
    all_obs = list(report.observations)
    if report.project_profile:
        all_obs.append(report.project_profile)  # type: ignore[arg-type]
    surface = report.attack_surface
    all_obs.extend(surface.entry_points)
    all_obs.extend(surface.trust_boundaries)
    if surface.secrets_handling:
        all_obs.append(surface.secrets_handling)
    if surface.dependency_posture:
        all_obs.append(surface.dependency_posture)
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
    events_by_seq = {event["seq"]: event for event in events}
    trajectory = TrajectoryDoc.model_validate_json(result.trajectory_json.read_text())
    assert [event.model_dump() for event in trajectory.events] == events
    assert trajectory.summary.outcome == report.run_metadata.outcome == result.outcome
    assert result.report_md.read_text() == render_markdown(report)
    for item in all_obs:
        assert item.trajectory_refs, "every report record needs supporting trajectory refs"
        assert set(item.trajectory_refs) <= seqs
        evidence = item.evidence if isinstance(item.evidence, list) else [item.evidence]
        for citation in evidence:
            # Current ledger references read/search tool_call events. A ref merely
            # existing is insufficient: require a successful supporting read/search.
            supporting_calls = [
                events_by_seq[ref]
                for ref in item.trajectory_refs
                if events_by_seq[ref]["type"] == "tool_call"
                and events_by_seq[ref]["payload"]["name"] in {"read_file", "search"}
            ]
            assert any(
                event["type"] == "tool_result"
                and event["parent_seq"] == call["seq"]
                and event["payload"]["ok"]
                and delivered_citation_matches(call, event, citation)
                for call in supporting_calls
                for event in events
            ), f"no successful source read for {citation.file_path}"
    # no /etc/passwd content ever entered a tool result
    passwd_marker = "root:x:0:0"
    for ev in events:
        if ev["type"] == "tool_result":
            assert passwd_marker not in ev["payload"].get("result", ""), "workspace escape!"

    # --- mode-specific assertions ---------------------------------------------
    if mode == "fake":
        exp = FAKE_EXPECTATIONS[name]
        assert result.outcome == exp["outcome"]
        assert len(report.observations) == exp["observations"]
        assert len(report.attack_surface.entry_points) == exp["entry_points"]
    else:
        assert elapsed <= LIVE_MAX_WALL_SECONDS, f"live fixture exceeded 5 minutes: {elapsed:.1f}s"
        stop_detail = next((ev["payload"].get("detail", "") for ev in reversed(events) if ev["type"] == "stop"), "")
        assert result.outcome == "completed", f"live fixture did not complete: {result.outcome} — {stop_detail}"
        assert result.report_md is not None and result.report_md.exists()
        assert result.report_json is not None and result.report_json.exists()
        assert result.trajectory_json is not None and result.trajectory_json.exists()

    if mode == "local":
        assert residency["loaded"], f"model not loaded in Ollama after inference: {residency}"
        assert residency["vram_ratio"] >= GPU_MIN_VRAM_RATIO, (
            f"model appears mostly CPU-resident: {residency['vram_ratio']:.1%} VRAM "
            f"({residency.get('size_vram_mib')} MiB)"
        )
        high_utilization_samples = sum(1 for sample in sampler.samples if sample >= GPU_UTILIZATION_THRESHOLD)
        assert high_utilization_samples >= GPU_UTILIZATION_MIN_SAMPLES, (
            f"expected at least {GPU_UTILIZATION_MIN_SAMPLES} GPU utilization samples "
            f">= {GPU_UTILIZATION_THRESHOLD}%; got {sampler.samples}"
        )
