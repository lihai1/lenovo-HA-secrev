"""ADR-0026 checkpoint/resume regression tests.

The important property is statelessness: the second orchestrator and provider are new
objects, and all model/report/ledger state comes from JSONL artifacts rather than the
first process.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from secrev.checkpoint import CheckpointState, _canonical_state, load_latest_checkpoint
from secrev.checkpoint_verify import verify_checkpoint
from secrev.cli import parse_args
from secrev.config import RunConfig, build_config
from secrev.models import Report
from secrev.orchestrator import Orchestrator
from secrev.providers.base import ChatRequest, ChatResponse, ProviderError, TokenMeter
from secrev.providers.fake import FakeProvider, Step, tool_call
from secrev.providers.openai_compat import FreeModelDailyQuota, OpenAICompatProvider
from tests.test_integration import load_script, prepare_workspace
from tests.test_orchestrator import TEST_COVERAGE_GAPS


def cfg(workspace: Path, out: Path, resume_from: Path | None = None, **overrides) -> RunConfig:
    values = {
        "workspace": workspace,
        "out": out,
        "budget": 10.0,
        "model": "fake",
        "base_url": "http://unused/v1",
        "api_key": None,
        "max_iterations": 30,
        "max_wall_seconds": 60,
        "max_tokens": 2048,
        "price_in_per_mtok": 0.0,
        "price_out_per_mtok": 0.0,
        "context_tokens": 32768,
        "resume_from": resume_from,
    }
    values.update(overrides)
    return RunConfig(**values)


def run(workspace: Path, out: Path, steps, resume_from: Path | None = None, **overrides):
    return Orchestrator(cfg(workspace, out, resume_from, **overrides), provider=FakeProvider(steps)).run()


def events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_checkpoints_written_and_event_verifier_passes(tmp_path: Path) -> None:
    workspace = prepare_workspace("vuln-flask-app", tmp_path)
    result = run(workspace, tmp_path / "out" / "report.md", load_script("vuln-flask-app"))

    checkpoint_path = tmp_path / "out" / "report.checkpoint.jsonl"
    lines = checkpoint_path.read_text().splitlines()
    assert result.outcome == "completed"
    assert len(lines) == 9
    trajectory_events = events(tmp_path / "out" / "report.trajectory.jsonl")
    assert sum(event["type"] == "checkpoint" for event in trajectory_events) == 9

    latest = load_latest_checkpoint(checkpoint_path)
    assert latest.iteration == 9
    assert latest.state.counters.llm_calls == 9
    assert latest.state.counters.tool_calls > 0
    assert len(latest.state.records["observations"]) == 2
    assert "app.py" in latest.state.ledger["reads"]
    assert latest.state.messages[0]["role"] == "system"
    assert verify_checkpoint(checkpoint_path, tmp_path / "out" / "report.trajectory.jsonl") == []


def test_resume_after_provider_failure_preserves_progress_in_fresh_attempt(tmp_path: Path) -> None:
    workspace = prepare_workspace("vuln-flask-app", tmp_path)
    first_steps = load_script("vuln-flask-app")
    first_steps[3].fault = ProviderError("simulated terminal fault", status=500, retryable=False)
    first = run(workspace, tmp_path / "first" / "report.md", first_steps)

    first_checkpoint = tmp_path / "first" / "report.checkpoint.jsonl"
    first_trajectory = tmp_path / "first" / "report.trajectory.jsonl"
    assert first.outcome == "provider_failure"
    assert len(first_checkpoint.read_text().splitlines()) == 3
    assert verify_checkpoint(first_checkpoint, first_trajectory) == []
    original_hashes = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (tmp_path / "first").iterdir()
        if path.is_file()
    }

    # Fresh provider and fresh orchestrator: no object or generator state is shared.
    second_steps = load_script("vuln-flask-app")[3:]
    second = run(workspace, tmp_path / "second" / "report.md", second_steps, resume_from=first_checkpoint)

    assert second.outcome == "completed"
    report = Report.model_validate_json((tmp_path / "second" / "report.json").read_text())
    assert report.run_metadata.iterations == 9
    assert report.run_metadata.prompt_tokens > 0
    assert len(report.observations) == 2
    assert len(report.attack_surface.entry_points) == 2
    assert report.run_metadata.resumed_from is not None
    assert report.run_metadata.resumed_from["run_id"] == first.report.run_metadata.run_id
    assert report.run_metadata.resumed_from["checkpoint_seq"] == 3
    assert report.run_metadata.resumed_from["iteration"] == 3

    resumed_events = events(tmp_path / "second" / "report.trajectory.jsonl")
    assert sum(event["type"] == "resume" for event in resumed_events) == 1
    resume_event = next(event for event in resumed_events if event["type"] == "resume")
    assert resume_event["payload"]["source_run_id"] == first.report.run_metadata.run_id
    assert resume_event["payload"]["next_iteration"] == 4

    # Copied lineage makes old evidence references resolvable inside the linked attempt.
    seqs = {event["seq"] for event in resumed_events}
    report_items = [
        report.project_profile,
        *report.attack_surface.entry_points,
        *report.attack_surface.trust_boundaries,
        report.attack_surface.secrets_handling,
        report.attack_surface.dependency_posture,
        *report.observations,
    ]
    for item in report_items:
        if item is not None:
            assert set(item.trajectory_refs) <= seqs

    # The linked attempt must not mutate the failed attempt's evidence.
    for path in (tmp_path / "first").iterdir():
        if path.is_file():
            assert hashlib.sha256(path.read_bytes()).hexdigest() == original_hashes[path.name]

    second_checkpoint = tmp_path / "second" / "report.checkpoint.jsonl"
    assert verify_checkpoint(second_checkpoint, tmp_path / "second" / "report.trajectory.jsonl") == []


def _without_trajectory_refs(value):
    if isinstance(value, dict):
        return {key: _without_trajectory_refs(item) for key, item in value.items() if key != "trajectory_refs"}
    if isinstance(value, list):
        return [_without_trajectory_refs(item) for item in value]
    return value


def test_resumed_report_matches_uninterrupted_report_content(tmp_path: Path) -> None:
    workspace = prepare_workspace("vuln-flask-app", tmp_path)
    baseline = run(workspace, tmp_path / "baseline" / "report.md", load_script("vuln-flask-app"))

    failing_steps = load_script("vuln-flask-app")
    failing_steps[3].fault = ProviderError("simulated terminal fault", status=500, retryable=False)
    first = run(workspace, tmp_path / "first" / "report.md", failing_steps)
    assert first.outcome == "provider_failure"
    resumed = run(
        workspace,
        tmp_path / "resumed" / "report.md",
        load_script("vuln-flask-app")[3:],
        resume_from=tmp_path / "first" / "report.checkpoint.jsonl",
    )

    assert baseline.report is not None and resumed.report is not None
    baseline_report = baseline.report.model_dump(mode="json")
    resumed_report = resumed.report.model_dump(mode="json")
    for key in ("project_profile", "attack_surface", "observations", "coverage_notes"):
        assert _without_trajectory_refs(resumed_report[key]) == _without_trajectory_refs(baseline_report[key])


def test_resume_openrouter_quota_delta_uses_original_chain_start(tmp_path: Path) -> None:
    class QuotaProvider(OpenAICompatProvider):
        def __init__(self, steps: list[Step], used: int) -> None:
            super().__init__("http://unused/v1", "test-model")
            self.fake = FakeProvider(steps)
            self.quota = FreeModelDailyQuota(used=used, limit=50, remaining=50 - used)

        def chat(self, req: ChatRequest, on_token: TokenMeter) -> ChatResponse:
            self.generation_requests += 1
            return self.fake.chat(req, on_token)

        def fetch_free_model_daily_quota(self) -> FreeModelDailyQuota:
            return self.quota

    workspace = prepare_workspace("vuln-flask-app", tmp_path)
    first_steps = [
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "read_before_failure")]),
        Step(fault=ProviderError("simulated terminal fault", status=500, retryable=False)),
    ]
    first_provider = QuotaProvider(first_steps, used=41)
    first_orch = Orchestrator(
        cfg(workspace, tmp_path / "first" / "report.md", provider="openrouter"),
        provider=first_provider,
    )
    first_orch._openrouter_quota_start = FreeModelDailyQuota(used=40, limit=50, remaining=10)
    first_orch._openrouter_chain_quota_start = first_orch._openrouter_quota_start
    first = first_orch.run()
    first_checkpoint = tmp_path / "first" / "report.checkpoint.jsonl"
    assert first.outcome == "provider_failure"
    assert first_provider.generation_requests == 2  # one completed iteration plus the failed POST

    finish = Step(
        tool_calls=[
            tool_call(
                "finish",
                {
                    "coverage_gaps": TEST_COVERAGE_GAPS,
                    "summary": "summary text",
                    "checked": ["app.py"],
                    "not_checked": [],
                    "statement": "statement text",
                },
                "finish_after_resume",
            )
        ]
    )
    resumed_provider = QuotaProvider([finish], used=43)
    resumed_orch = Orchestrator(
        cfg(workspace, tmp_path / "second" / "report.md", first_checkpoint, provider="openrouter"),
        provider=resumed_provider,
    )
    # A real OpenRouter resume probes current quota in the constructor. The checkpoint's
    # chain start must still be the original 40/50 probe, not this attempt's 42/50 probe.
    resumed_orch._openrouter_quota_start = FreeModelDailyQuota(used=42, limit=50, remaining=8)
    resumed_orch._openrouter_chain_quota_start = resumed_orch._openrouter_quota_start
    resumed = resumed_orch.run()

    assert resumed.outcome == "completed"
    assert resumed_provider.generation_requests == 3
    quota_events = [
        event["payload"]
        for event in events(tmp_path / "second" / "report.trajectory.jsonl")
        if event["type"] == "openrouter_quota"
    ]
    start = next(payload for payload in quota_events if payload["phase"] == "start" and "chain_start" in payload)
    assert start["chain_start"] == {"used": 40, "limit": 50, "remaining": 10}
    end = quota_events[-1]
    assert end["start"] == {"used": 40, "limit": 50, "remaining": 10}
    assert end["attempt_start"] == {"used": 42, "limit": 50, "remaining": 8}
    assert end["run_delta"] == 3
    assert end["attempt_delta"] == 1
    assert end["local_generation_posts"] == 3
    assert end["estimated_used_from_local_posts"] == 43
    assert end["estimated_remaining_from_local_posts"] == 7


def test_resume_after_compaction_preserves_compacted_state(tmp_path: Path) -> None:
    workspace = prepare_workspace("vuln-flask-app", tmp_path)
    (workspace / "big.txt").write_text("x" * 1000 + "\n")

    def read_step(index: int) -> Step:
        return Step(
            tool_calls=[
                tool_call(
                    "update_state",
                    {"finished": [f"read big.txt {index}"], "remaining": ["finish"], "notes": "compaction fixture"},
                    f"state_{index}",
                ),
                tool_call("read_file", {"path": "big.txt"}, f"read_{index}"),
            ]
        )

    first_steps = [read_step(index) for index in range(1, 7)]
    first_steps.append(Step(fault=ProviderError("post-compaction fault", status=500, retryable=False)))
    first_orch = Orchestrator(
        cfg(workspace, tmp_path / "first" / "report.md", context_tokens=4000),
        provider=FakeProvider(first_steps),
    )
    first = first_orch.run()
    first_checkpoint = tmp_path / "first" / "report.checkpoint.jsonl"
    assert first.outcome == "provider_failure"
    assert first_orch.compactions == 1
    assert first_orch.messages[1]["content"].startswith("STATE CHECKPOINT")
    assert verify_checkpoint(first_checkpoint, tmp_path / "first" / "report.trajectory.jsonl") == []

    finish = Step(
        tool_calls=[
            tool_call(
                "finish",
                {
                    "coverage_gaps": TEST_COVERAGE_GAPS,
                    "summary": "summary text",
                    "checked": ["big.txt"],
                    "not_checked": [],
                    "statement": "statement text",
                },
                "finish_after_resume",
            )
        ]
    )
    resumed_orch = Orchestrator(
        cfg(
            workspace,
            tmp_path / "second" / "report.md",
            first_checkpoint,
            context_tokens=4000,
        ),
        provider=FakeProvider([finish]),
    )
    resumed = resumed_orch.run()

    assert resumed.outcome == "completed"
    assert resumed.report.run_metadata.iterations == 7
    assert resumed_orch.compactions == 1
    assert resumed_orch.messages[1]["content"].startswith("STATE CHECKPOINT")
    assert (
        verify_checkpoint(
            tmp_path / "second" / "report.checkpoint.jsonl", tmp_path / "second" / "report.trajectory.jsonl"
        )
        == []
    )


def test_corrupted_checkpoint_hash_is_rejected(tmp_path: Path) -> None:
    workspace = prepare_workspace("vuln-flask-app", tmp_path)
    run(workspace, tmp_path / "out" / "report.md", load_script("vuln-flask-app"))
    checkpoint_path = tmp_path / "out" / "report.checkpoint.jsonl"
    lines = checkpoint_path.read_text().splitlines()
    corrupted = json.loads(lines[-1])
    corrupted["state"]["messages"].append({"role": "user", "content": "tampered"})
    checkpoint_path.write_text("\n".join([*lines[:-1], json.dumps(corrupted)]) + "\n")

    with pytest.raises(ValueError, match="state hash mismatch"):
        load_latest_checkpoint(checkpoint_path)


def test_event_verifier_catches_rehashed_tampering(tmp_path: Path) -> None:
    workspace = prepare_workspace("vuln-flask-app", tmp_path)
    run(workspace, tmp_path / "out" / "report.md", load_script("vuln-flask-app"))
    artifact_dir = tmp_path / "copied"
    artifact_dir.mkdir()
    for path in (tmp_path / "out").iterdir():
        shutil.copy2(path, artifact_dir / path.name)

    checkpoint_path = artifact_dir / "report.checkpoint.jsonl"
    lines = checkpoint_path.read_text().splitlines()
    tampered = json.loads(lines[-1])
    tampered["state"]["messages"].append({"role": "user", "content": "tampered but rehashed"})
    state = CheckpointState.model_validate(tampered["state"])
    tampered["state_sha256"] = hashlib.sha256(_canonical_state(state).encode()).hexdigest()
    checkpoint_path.write_text("\n".join([*lines[:-1], json.dumps(tampered, sort_keys=True)]) + "\n")

    assert load_latest_checkpoint(checkpoint_path).state_sha256 == tampered["state_sha256"]
    mismatches = verify_checkpoint(checkpoint_path, artifact_dir / "report.trajectory.jsonl")
    assert any("messages differ" in mismatch for mismatch in mismatches)


def test_incompatible_checkpoint_is_rejected_before_outputs_or_inference(tmp_path: Path) -> None:
    workspace = prepare_workspace("vuln-flask-app", tmp_path)
    first_steps = load_script("vuln-flask-app")
    first_steps[3].fault = ProviderError("simulated terminal fault", status=500, retryable=False)
    first = run(workspace, tmp_path / "first" / "report.md", first_steps)
    assert first.outcome == "provider_failure"

    provider = FakeProvider(load_script("vuln-flask-app")[3:])
    orchestrator = Orchestrator(
        cfg(
            workspace,
            tmp_path / "second" / "report.md",
            tmp_path / "first" / "report.checkpoint.jsonl",
            max_iterations=31,
        ),
        provider=provider,
    )
    with pytest.raises(ValueError, match="incompatible"):
        orchestrator.run()
    assert not (tmp_path / "second").exists()
    assert provider.requests == []


def test_cli_and_env_resume_from_resolve_to_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source_dir = tmp_path / "prior-run"
    source_dir.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    out = tmp_path / "artifacts"  # --out is an output directory; the stem is injected
    expected = (source_dir / "report.checkpoint.jsonl").resolve()
    args = parse_args(
        [
            "--workspace",
            str(workspace),
            "--out",
            str(out),
            "--budget",
            "1",
            "--resume-from",
            str(source_dir),
        ]
    )
    assert build_config(args).resume_from == expected

    monkeypatch.setenv("SECREV_RESUME_FROM", str(source_dir))
    args = parse_args(["--workspace", str(workspace), "--out", str(out), "--budget", "1"])
    assert build_config(args).resume_from == expected


def test_out_and_resume_from_reject_file_paths(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with pytest.raises(SystemExit, match="--out is an output directory"):
        build_config(
            parse_args(["--workspace", str(workspace), "--out", str(tmp_path / "x" / "report.md"), "--budget", "1"])
        )
    with pytest.raises(SystemExit, match="--resume-from is the source run's output directory"):
        build_config(
            parse_args(
                [
                    "--workspace",
                    str(workspace),
                    "--out",
                    str(tmp_path / "x"),
                    "--budget",
                    "1",
                    "--resume-from",
                    str(tmp_path / "y" / "report.checkpoint.jsonl"),
                ]
            )
        )


def test_completed_checkpoint_is_not_resumable(tmp_path: Path) -> None:
    workspace = prepare_workspace("vuln-flask-app", tmp_path)
    run(workspace, tmp_path / "first" / "report.md", load_script("vuln-flask-app"))
    orchestrator = Orchestrator(
        cfg(
            workspace,
            tmp_path / "second" / "report.md",
            tmp_path / "first" / "report.checkpoint.jsonl",
        ),
        provider=FakeProvider(load_script("vuln-flask-app")),
    )
    with pytest.raises(ValueError, match="already contains an accepted finish"):
        orchestrator.run()
    assert not (tmp_path / "second").exists()
