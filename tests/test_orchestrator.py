"""End-to-end orchestrator contract tests with FakeProvider (ADR-0010 clusters 2-6).

Every graded requirement is pinned here deterministically, network-free.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from secrev.checkpoint_verify import verify_checkpoint
from secrev.config import RunConfig
from secrev.models import Report
from secrev.orchestrator import Orchestrator, RunResult
from secrev.providers.base import ChatRequest, ChatResponse, RawToolCall, TokenMeter
from secrev.providers.fake import FakeProvider, Step, tool_call
from secrev.providers.openai_compat import FreeModelDailyQuota, OpenAICompatProvider
from secrev.tools.fs_tools import build_fs_tools
from secrev.tools.record_tools import build_record_tools
from secrev.tools.registry import ToolRegistry

TEST_COVERAGE_GAPS = {
    "project_profile": "Not assessed by this focused contract test.",
    "entry_points": "Not assessed by this focused contract test.",
    "trust_boundaries": "Not assessed by this focused contract test.",
    "secrets_handling": "Not assessed by this focused contract test.",
    "dependency_posture": "Not assessed by this focused contract test.",
}

APP_PY = "import os\nSECRET = 'hunter2'\nprint('hi')\n"


def mk_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(APP_PY)
    return repo


def mk_cfg(tmp_path: Path, budget: float = 2.0, **kw) -> RunConfig:
    return RunConfig(
        workspace=mk_repo(tmp_path),
        out=tmp_path / "out" / "report.md",
        budget=budget,
        model="fake-model",
        base_url="http://unused/v1",
        api_key=None,
        max_iterations=kw.pop("max_iterations", 30),
        max_wall_seconds=kw.pop("max_wall_seconds", 60),
        max_tokens=kw.pop("max_tokens", 512),
        price_in_per_mtok=kw.pop("price_in_per_mtok", 0.0),
        price_out_per_mtok=kw.pop("price_out_per_mtok", 0.0),
        context_tokens=kw.pop("context_tokens", 32768),
    )


def ev(path: str, start: int, end: int, quote: str) -> dict:
    return {"file_path": path, "line_start": start, "line_end": end, "quote": quote}


def run(tmp_path: Path, steps: list[Step], **kw) -> tuple[Orchestrator, RunResult]:
    cfg = mk_cfg(tmp_path, **kw)
    orch = Orchestrator(cfg, provider=FakeProvider(steps))
    return orch, orch.run()


def traj_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().strip().splitlines()]


# --- happy path: completed run with grounded records --------------------------


def test_completed_run_produces_all_outputs(tmp_path: Path) -> None:
    steps = [
        Step(tool_calls=[tool_call("list_dir", {"path": "."}, "c1")]),
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c2")]),
        Step(
            tool_calls=[
                tool_call(
                    "record_project_profile",
                    {
                        "languages": ["python"],
                        "how_it_runs": "python script",
                        "evidence": [ev("app.py", 1, 3, "print('hi')")],
                    },
                    "c3",
                )
            ]
        ),
        Step(
            tool_calls=[
                tool_call(
                    "record_observation",
                    {
                        "title": "Hardcoded secret",
                        "confidence": "high",
                        "rationale": "SECRET is a literal in source",
                        "evidence": ev("app.py", 2, 2, "SECRET = 'hunter2'"),
                    },
                    "c4",
                )
            ]
        ),
        Step(
            tool_calls=[
                tool_call(
                    "finish",
                    {
                        "coverage_gaps": TEST_COVERAGE_GAPS,
                        "summary": "tiny python script",
                        "checked": ["app.py"],
                        "not_checked": [],
                        "statement": "one grounded finding",
                    },
                    "c5",
                )
            ]
        ),
    ]
    orch, result = run(tmp_path, steps)
    assert result.outcome == "completed"
    assert result.report is not None
    assert len(result.report.observations) == 1
    assert result.report.observations[0].id == "obs-1"
    assert result.report.project_profile is not None
    # outputs exist
    for p in (result.report_md, result.report_json, result.trajectory_json):
        assert p is not None and p.exists()
    assert (tmp_path / "out" / "report.trajectory.jsonl").exists()
    # markdown is a rendering of the JSON
    md = result.report_md.read_text()
    assert "Hardcoded secret" in md
    assert "hunter2" in md
    assert result.report.run_metadata.outcome == "completed"
    # report JSON revalidates against the model
    Report.model_validate_json(result.report_json.read_text())


def test_stringified_evidence_coerced_and_recorded(tmp_path: Path) -> None:
    """ADR-0018 lenient rescue: small models double-encode nested objects as JSON strings."""
    steps = [
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c1")]),
        Step(
            tool_calls=[
                tool_call(
                    "record_observation",
                    {
                        "title": "Hardcoded secret",
                        "confidence": "high",
                        "rationale": "SECRET is a literal in source",
                        # model quirk: nested object sent as a JSON-encoded string
                        "evidence": json.dumps(ev("app.py", 2, 2, "SECRET = 'hunter2'")),
                    },
                    "c2",
                )
            ]
        ),
    ]
    orch, result = run(tmp_path, steps)
    assert len(result.report.observations) == 1  # rescued, not rejected
    events = traj_events(result.trajectory_json.with_suffix(".jsonl"))
    tool_results = [e for e in events if e["type"] == "tool_result"]
    record_result = next(e for e in tool_results if e["payload"]["name"] == "record_observation")
    assert record_result["payload"]["ok"] is True
    assert record_result["payload"]["coerced_args"] == ["evidence"]
    # observability: sizes logged for every call/result
    tool_calls = [e for e in events if e["type"] == "tool_call"]
    assert all(e["payload"]["arguments_chars"] == len(e["payload"]["arguments_raw"]) for e in tool_calls)
    assert all(isinstance(e["payload"]["result_chars"], int) and e["payload"]["result_chars"] > 0 for e in tool_results)


def test_coercion_does_not_rescue_invalid_content(tmp_path: Path) -> None:
    steps = [
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c1")]),
        Step(
            tool_calls=[
                tool_call(
                    "record_observation",
                    {
                        "title": "x",
                        "confidence": "high",
                        "rationale": "y",
                        # parses as a dict but is missing required fields — must NOT pass
                        "evidence": json.dumps({"file_path": "app.py"}),
                    },
                    "c2",
                )
            ]
        ),
    ]
    orch, result = run(tmp_path, steps)
    assert len(result.report.observations) == 0
    tool_results = [e for e in traj_events(result.trajectory_json.with_suffix(".jsonl")) if e["type"] == "tool_result"]
    record_result = next(e for e in tool_results if e["payload"]["name"] == "record_observation")
    assert record_result["payload"]["ok"] is False
    assert record_result["payload"]["error_kind"] == "schema_violation"


def test_json_looking_string_args_stay_strings(tmp_path: Path) -> None:
    steps = [
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c1")]),
        Step(
            tool_calls=[
                tool_call(
                    "finish",
                    {
                        "coverage_gaps": TEST_COVERAGE_GAPS,
                        "summary": '{"not": "json-evidence"}',
                        "checked": ["app.py"],
                        "not_checked": [],
                        "statement": "done",
                    },
                    "c2",
                )
            ]
        ),
    ]
    orch, result = run(tmp_path, steps)
    assert result.outcome == "completed"
    assert result.report.coverage_notes.summary == '{"not": "json-evidence"}'


def test_observation_trajectory_refs_resolve(tmp_path: Path) -> None:
    steps = [
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c1")]),
        Step(
            tool_calls=[
                tool_call(
                    "record_observation",
                    {
                        "title": "Hardcoded secret",
                        "confidence": "high",
                        "rationale": "literal secret in source",
                        "evidence": ev("app.py", 2, 2, "SECRET = 'hunter2'"),
                    },
                    "c2",
                )
            ]
        ),
        Step(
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
                    "c3",
                )
            ]
        ),
    ]
    _, result = run(tmp_path, steps)
    events = traj_events(tmp_path / "out" / "report.trajectory.jsonl")
    seqs = {e["seq"] for e in events}
    obs = result.report.observations[0]
    assert obs.trajectory_refs, "observation must carry refs"
    assert set(obs.trajectory_refs) <= seqs
    types = {e["seq"]: e["type"] for e in events}
    for ref in obs.trajectory_refs:
        assert types[ref] in ("tool_call", "tool_result")


def test_status_line_in_tool_results(tmp_path: Path) -> None:
    steps = [
        Step(tool_calls=[tool_call("list_dir", {"path": "."}, "c1")]),
        Step(
            tool_calls=[
                tool_call(
                    "finish",
                    {
                        "coverage_gaps": TEST_COVERAGE_GAPS,
                        "summary": "summary text",
                        "checked": ["."],
                        "not_checked": [],
                        "statement": "statement text",
                    },
                    "c2",
                )
            ]
        ),
    ]
    _, result = run(tmp_path, steps)
    events = traj_events(tmp_path / "out" / "report.trajectory.jsonl")
    previews = [e["payload"].get("result_preview", "") for e in events if e["type"] == "tool_result"]
    assert any("[status]" in p for p in previews)


# --- grounding enforcement ------------------------------------------------------


def test_ungrounded_citation_rejected_then_accepted(tmp_path: Path) -> None:
    steps = [
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c1")]),
        Step(
            tool_calls=[
                tool_call(
                    "record_observation",
                    {
                        "title": "Title text",
                        "confidence": "low",
                        "rationale": "rationale text",
                        "evidence": ev("auth.py", 1, 2, "xyz"),
                    },
                    "c2",
                )
            ]
        ),
        Step(
            tool_calls=[
                tool_call(
                    "record_observation",
                    {
                        "title": "Title text",
                        "confidence": "low",
                        "rationale": "rationale text",
                        "evidence": ev("app.py", 1, 3, "FABRICATED QUOTE"),
                    },
                    "c3",
                )
            ]
        ),
        Step(
            tool_calls=[
                tool_call(
                    "record_observation",
                    {
                        "title": "Hardcoded secret",
                        "confidence": "high",
                        "rationale": "literal in source",
                        "evidence": ev("app.py", 2, 2, "SECRET = 'hunter2'"),
                    },
                    "c4",
                )
            ]
        ),
        Step(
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
                    "c5",
                )
            ]
        ),
    ]
    _, result = run(tmp_path, steps)
    assert result.outcome == "completed"
    assert len(result.report.observations) == 1  # only the grounded one
    events = traj_events(tmp_path / "out" / "report.trajectory.jsonl")
    errors = [e["payload"].get("error_kind") for e in events if e["type"] == "tool_result"]
    assert errors.count("ungrounded") == 2


def test_manifest_must_be_seen_before_dependency_record(tmp_path: Path) -> None:
    steps = [
        Step(
            tool_calls=[
                tool_call(
                    "record_dependency_posture",
                    {
                        "manifest_files": ["requirements.txt"],
                        "summary": "deps summary",
                        "evidence": [ev("app.py", 1, 1, "import os")],
                    },
                    "c1",
                )
            ]
        ),
        Step(tool_calls=[tool_call("list_dir", {"path": "."}, "c2")]),
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c3")]),
        Step(
            tool_calls=[
                tool_call(
                    "record_dependency_posture",
                    {
                        "manifest_files": ["app.py"],
                        "summary": "deps summary",
                        "evidence": [ev("app.py", 1, 1, "import os")],
                    },
                    "c4",
                )
            ]
        ),
        Step(
            tool_calls=[
                tool_call(
                    "finish",
                    {
                        "coverage_gaps": TEST_COVERAGE_GAPS,
                        "summary": "summary text",
                        "checked": ["."],
                        "not_checked": [],
                        "statement": "statement text",
                    },
                    "c5",
                )
            ]
        ),
    ]
    _, result = run(tmp_path, steps)
    assert result.outcome == "completed"
    assert result.report.attack_surface.dependency_posture is not None
    events = traj_events(tmp_path / "out" / "report.trajectory.jsonl")
    assert "unseen_manifest" in [e["payload"].get("error_kind") for e in events if e["type"] == "tool_result"]


# --- malformed tool calls: fed back, streak, degradation -------------------------


def test_openrouter_startup_quota_survives_constructor(monkeypatch, tmp_path: Path) -> None:
    cfg = mk_cfg(tmp_path)
    cfg.provider = "openrouter"
    cfg.api_key = "test-key"
    cfg.base_url = "https://openrouter.ai/api/v1"

    def fake_setup(self: Orchestrator, _cfg: RunConfig) -> None:
        self._openrouter_quota_start = FreeModelDailyQuota(used=1, limit=50, remaining=49)

    monkeypatch.setattr(Orchestrator, "_setup_openrouter", fake_setup)
    orch = Orchestrator(cfg)
    assert orch._openrouter_quota_start == FreeModelDailyQuota(used=1, limit=50, remaining=49)


def test_openrouter_quota_end_event_includes_delta_and_local_estimate(tmp_path: Path) -> None:
    class QuotaOpenAIProvider(OpenAICompatProvider):
        def __init__(self, steps: list[Step]) -> None:
            super().__init__("http://unused/v1", "test-model")
            self.fake = FakeProvider(steps)

        def chat(self, req: ChatRequest, on_token: TokenMeter) -> ChatResponse:
            self.generation_requests += 1
            return self.fake.chat(req, on_token)

        def fetch_free_model_daily_quota(self) -> FreeModelDailyQuota:
            return FreeModelDailyQuota(used=42, limit=50, remaining=8)

    steps = [
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c1")]),
        Step(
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
                    "c2",
                )
            ]
        ),
    ]
    cfg = mk_cfg(tmp_path)
    cfg.provider = "openrouter"
    provider = QuotaOpenAIProvider(steps)
    orch = Orchestrator(cfg, provider=provider)
    orch._openrouter_quota_start = FreeModelDailyQuota(used=40, limit=50, remaining=10)
    result = orch.run()
    assert result.outcome == "completed"
    events = traj_events(result.trajectory_json.with_suffix(".jsonl"))
    quota_events = [e["payload"] for e in events if e["type"] == "openrouter_quota"]
    assert quota_events[0]["phase"] == "start"
    end = quota_events[-1]
    assert end["run_delta"] == 2
    assert end["local_generation_posts"] == 2
    assert end["estimated_used_from_local_posts"] == 42
    assert end["estimated_remaining_from_local_posts"] == 8


def test_invalid_raw_tool_arguments_are_sanitized_in_history(tmp_path: Path) -> None:
    bad_raw = '{"path": "app.py"'
    steps = [
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c1")]),
        Step(tool_calls=[RawToolCall(id="badraw", name="read_file", arguments=bad_raw)]),
        Step(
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
                    "c3",
                )
            ]
        ),
    ]
    orch, result = run(tmp_path, steps)
    assert result.outcome == "completed"
    assistant = next(m for m in orch.messages if m.get("tool_calls") and m["tool_calls"][0]["id"] == "badraw")
    history_args = assistant["tool_calls"][0]["function"]["arguments"]
    parsed = json.loads(history_args)  # strict fallback providers require a valid object string
    assert parsed["_malformed_arguments"] == bad_raw
    events = traj_events(result.trajectory_json.with_suffix(".jsonl"))
    response_calls = [
        call for e in events if e["type"] == "llm_response" for call in (e["payload"]["tool_calls"] or [])
    ]
    assert any(call["arguments_raw"] == bad_raw for call in response_calls)


def test_malformed_calls_fed_back_not_fatal(tmp_path: Path) -> None:
    steps = [
        Step(tool_calls=[tool_call("read_file", {}, "c1")]),  # schema violation: path missing
        Step(tool_calls=[tool_call("read_file", {"path": "app.py", "start_line": 0}, "c2")]),  # ge=1 violation
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c3")]),  # valid
        Step(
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
                    "c4",
                )
            ]
        ),
    ]
    orch, result = run(tmp_path, steps)
    assert result.outcome == "completed"
    events = traj_events(tmp_path / "out" / "report.trajectory.jsonl")
    kinds = [e["payload"].get("error_kind") for e in events if e["type"] == "tool_result"]
    assert "schema_violation" in kinds
    # the validator text reached the model as the tool message content
    tool_msgs = [m for m in orch.messages if m.get("role") == "tool"]
    assert any("invalid arguments for read_file" in m["content"] for m in tool_msgs)


def test_three_consecutive_malformed_degrades(tmp_path: Path) -> None:
    bad = Step(tool_calls=[tool_call("read_file", {}, "cb")])
    _, result = run(tmp_path, [bad, bad, bad], max_iterations=10)
    assert result.outcome == "malformed_output"
    assert result.report is not None
    assert result.report.run_metadata.outcome == "malformed_output"
    assert "3 consecutive malformed responses" in result.report.run_metadata.stop_detail
    assert result.report.coverage_notes.source == "generated_on_stop"
    report_md = result.report_md.read_text()
    assert "outcome: **malformed_output**" in report_md
    assert "3 consecutive malformed responses" in report_md
    assert result.report_md.exists()  # partial output, not a stack trace


def test_text_without_tool_call_counts_as_malformed(tmp_path: Path) -> None:
    text = Step(text="I will just describe things without tools.")
    _, result = run(tmp_path, [text, text, text])
    assert result.outcome == "malformed_output"


def finish_payload() -> dict:
    return {
        "coverage_gaps": TEST_COVERAGE_GAPS,
        "summary": "tiny python script",
        "checked": ["app.py"],
        "not_checked": [],
        "statement": "review complete",
    }


def run_with_provider_name(tmp_path: Path, steps: list[Step], provider_name: str) -> tuple[Orchestrator, RunResult]:
    cfg = mk_cfg(tmp_path)
    provider = FakeProvider(steps)
    provider.name = provider_name
    orch = Orchestrator(cfg, provider=provider)
    return orch, orch.run()


@pytest.mark.parametrize("wrapped", [False, True])
def test_ollama_plain_text_finish_recovers_through_normal_finish_validation(tmp_path: Path, wrapped: bool) -> None:
    payload = finish_payload()
    text = json.dumps({"name": "finish", "arguments": payload} if wrapped else payload)
    steps = [Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "cr")]), Step(text=text)]
    _, result = run_with_provider_name(tmp_path, steps, "ollama-native")
    assert result.outcome == "completed"
    events = traj_events(tmp_path / "out" / "report.trajectory.jsonl")
    response = next(e for e in events if e["type"] == "llm_response" and e["payload"].get("text") == text)
    assert response["payload"]["tool_calls"] == []
    finish_call = next(e for e in events if e["type"] == "tool_call" and e["payload"]["name"] == "finish")
    assert finish_call["payload"]["recovered_from_text"] == "plain_text_json"
    assert json.loads(finish_call["payload"]["arguments_raw"]) == payload


def test_plain_text_finish_is_not_recovered_for_non_ollama_provider(tmp_path: Path) -> None:
    text = json.dumps(finish_payload())
    steps = [Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "cr")])] + [Step(text=text)] * 3
    _, result = run(tmp_path, steps, max_iterations=4)
    assert result.outcome == "malformed_output"


def test_missing_file_tool_error_does_not_count_as_malformed(tmp_path: Path) -> None:
    missing = Step(tool_calls=[tool_call("read_file", {"path": "missing.txt"}, "cm")])
    finish = Step(
        tool_calls=[
            tool_call(
                "finish",
                {
                    "coverage_gaps": TEST_COVERAGE_GAPS,
                    "summary": "summary text",
                    "checked": ["missing.txt"],
                    "not_checked": [],
                    "statement": "statement text",
                },
                "cf",
            )
        ]
    )
    _, result = run(
        tmp_path, [missing, missing, missing, Step(tool_calls=[tool_call("read_file", {"path": "app.py"})]), finish]
    )
    assert result.outcome == "completed"


def test_state_summary_and_one_shot_compaction(tmp_path: Path) -> None:
    cfg = mk_cfg(tmp_path, context_tokens=4000)
    (cfg.workspace / "big.txt").write_text("x" * 1000 + "\n")
    update = Step(
        tool_calls=[
            tool_call(
                "update_state",
                {"finished": ["mapped root"], "remaining": ["review app.py"], "notes": "one big file"},
                "cs",
            )
        ]
    )
    read = Step(
        tool_calls=[
            tool_call(
                "update_state",
                {"finished": ["read big.txt"], "remaining": ["review app.py"], "notes": "one big file"},
                "crs",
            ),
            tool_call("read_file", {"path": "big.txt"}, "cr"),
        ]
    )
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
                "cf",
            )
        ]
    )
    orch = Orchestrator(cfg, provider=FakeProvider([update, read, read, read, read, finish]))
    result = orch.run()
    assert result.outcome == "completed"
    assert orch.compactions == 1
    assert orch.messages[1]["content"].startswith("STATE CHECKPOINT")
    assert "finished: read big.txt" in orch.messages[1]["content"]
    events = traj_events(tmp_path / "out" / "report.trajectory.jsonl")
    assert any(e["type"] == "context_compaction" for e in events)
    assert any(e["type"] == "tool_call" and e["payload"]["name"] == "update_state" for e in events)
    assert (
        verify_checkpoint(tmp_path / "out" / "report.checkpoint.jsonl", tmp_path / "out" / "report.trajectory.jsonl")
        == []
    )


def test_missing_state_summary_at_compaction_stops(tmp_path: Path) -> None:
    cfg = mk_cfg(tmp_path, context_tokens=4000)
    orch = Orchestrator(cfg, provider=FakeProvider([Step(tool_calls=[tool_call("list_dir", {"path": "."}, "c1")])]))
    orch.messages.append({"role": "user", "content": "x" * 9000})
    result = orch.run()
    assert result.outcome == "context_overflow"
    assert "state summary missing" in result.report.run_metadata.stop_detail


# --- runaway loop cap (Req. 5) ----------------------------------------------------


def test_iteration_cap_stops_cleanly(tmp_path: Path) -> None:
    looping = Step(tool_calls=[tool_call("list_dir", {"path": "."}, "cl")])
    _, result = run(tmp_path, [looping] * 50, max_iterations=5)
    assert result.outcome == "iteration_cap"
    assert result.report is not None
    assert result.report.coverage_notes.source == "generated_on_stop"
    assert result.report_md.exists()


# --- budget hard stop (Req. 6) -----------------------------------------------------


def test_budget_refuse_before_dispatch(tmp_path: Path) -> None:
    _, result = run(tmp_path, [Step(text="never reached")], budget=0.0001, price_out_per_mtok=1.0)
    assert result.outcome == "budget_exhausted"
    events = traj_events(tmp_path / "out" / "report.trajectory.jsonl")
    assert not any(e["type"] == "llm_request" for e in events)
    assert any(e["type"] == "budget_event" and e["payload"]["action"] == "refuse" for e in events)
    assert result.report_md.exists()


def test_budget_stream_abort(tmp_path: Path) -> None:
    chunks = ["x"] * 1000
    _, result = run(tmp_path, [Step(stream_chunks=chunks)], budget=0.0005, price_out_per_mtok=1.0)
    assert result.outcome == "budget_exhausted"
    events = traj_events(tmp_path / "out" / "report.trajectory.jsonl")
    assert any(e["type"] == "llm_abort" for e in events)


def test_budget_charge_accumulates(tmp_path: Path) -> None:
    steps = [
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c1")], usage=None),
        Step(
            tool_calls=[
                tool_call(
                    "finish",
                    {
                        "coverage_gaps": TEST_COVERAGE_GAPS,
                        "summary": "summary text",
                        "checked": ["."],
                        "not_checked": [],
                        "statement": "statement text",
                    },
                    "c2",
                )
            ],
            usage=None,
        ),
    ]
    from secrev.providers.base import Usage

    steps[0].usage = Usage(1000, 100)
    steps[1].usage = Usage(1500, 50)
    orch, result = run(tmp_path, steps, budget=10.0, price_in_per_mtok=2.0, price_out_per_mtok=5.0)
    assert result.outcome == "completed"
    expected = (1000 * 2 + 100 * 5 + 1500 * 2 + 50 * 5) / 1e6
    assert result.report.run_metadata.cost_usd == pytest.approx(expected, rel=1e-3)


# --- provider failure after retries (Req. 5) ----------------------------------------


def test_provider_failure_degrades_gracefully(tmp_path: Path) -> None:
    from secrev.providers.base import ProviderError

    faults = [Step(fault=ProviderError("429", status=429, retryable=True)) for _ in range(5)]
    orch = Orchestrator(mk_cfg(tmp_path), provider=FakeProvider(faults))
    orch.retry._sleep = lambda seconds: None  # exercise retry policy without wall-clock delay
    result = orch.run()
    assert result.outcome == "provider_failure"
    assert result.report_md.exists()
    events = traj_events(tmp_path / "out" / "report.trajectory.jsonl")
    assert len([e for e in events if e["type"] == "llm_retry"]) == 4


# --- context overflow guard ----------------------------------------------------------


def test_context_overflow_stops(tmp_path: Path) -> None:
    _, result = run(tmp_path, [Step(text="never")], context_tokens=50)
    assert result.outcome == "context_overflow"
    assert result.report_md.exists()


def test_tool_schemas_inline_pydantic_refs_for_strict_parsers() -> None:
    registry = ToolRegistry()
    for spec in [*build_fs_tools(), *build_record_tools()]:
        registry.register(spec)
    for schema in registry.schemas():
        encoded = json.dumps(schema.parameters)
        assert "$defs" not in encoded
        assert "$ref" not in encoded


def test_progress_logs_precede_requests_and_retries_without_source_or_secrets(tmp_path, caplog):
    from secrev.providers.base import ProviderError

    caplog.set_level("INFO", logger="secrev")

    class LoggedProvider(FakeProvider):
        def chat(self, request, on_token):
            assert "Model request starting:" in caplog.messages[-1]
            return super().chat(request, on_token)

    cfg = mk_cfg(tmp_path, max_iterations=1)
    cfg.api_key = "credential-must-not-appear"
    provider = LoggedProvider(
        [
            Step(fault=ProviderError("credential-must-not-appear", status=503, retryable=True)),
            Step(tool_calls=[tool_call("read_file", {"path": "app.py"})]),
        ]
    )
    orch = Orchestrator(cfg, provider=provider)

    def check_wait(seconds):
        assert "Retry waiting:" in caplog.messages[-1]

    orch.retry._sleep = check_wait
    result = orch.run()
    assert result.outcome == "iteration_cap"
    assert "Tool starting:" in caplog.text
    assert "Tool finished:" in caplog.text
    assert "Writing report JSON and Markdown:" in caplog.text
    assert "Run finished:" in caplog.text
    assert "hunter2" not in caplog.text
    assert cfg.api_key not in caplog.text


def test_payload_logging_disabled_by_default(tmp_path, caplog):
    caplog.set_level("INFO", logger="secrev")
    steps = [
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c1")]),
        Step(
            tool_calls=[
                tool_call(
                    "finish",
                    {
                        "coverage_gaps": TEST_COVERAGE_GAPS,
                        "summary": "summary text",
                        "checked": ["app.py"],
                        "not_checked": [],
                        "statement": "statement",
                    },
                    "c2",
                )
            ]
        ),
    ]
    orch, result = run(tmp_path, steps)
    assert result.outcome == "completed"
    assert "LLM request payload begin" not in caplog.text
    assert "LLM response payload begin" not in caplog.text


def test_full_payload_logging_opt_in_and_redacts_api_key(tmp_path, caplog):
    caplog.set_level("INFO", logger="secrev")
    cfg = mk_cfg(tmp_path, max_iterations=5)
    cfg.log_llm_payloads = True
    cfg.api_key = "credential-must-not-appear"
    steps = [
        Step(text="credential-must-not-appear"),
        Step(tool_calls=[tool_call("read_file", {"path": "app.py"}, "c1")]),
        Step(
            tool_calls=[
                tool_call(
                    "finish",
                    {
                        "coverage_gaps": TEST_COVERAGE_GAPS,
                        "summary": "summary text",
                        "checked": ["app.py"],
                        "not_checked": [],
                        "statement": "statement",
                    },
                    "c2",
                )
            ]
        ),
    ]
    orch = Orchestrator(cfg, provider=FakeProvider(steps))
    result = orch.run()
    assert result.outcome == "completed"
    assert "LLM request payload begin" in caplog.text
    assert "LLM response payload begin" in caplog.text
    assert "static security reviewer" in caplog.text
    assert "max_tokens" in caplog.text
    assert "prompt_sha256" in caplog.text
    assert "arguments_raw" in caplog.text
    assert "coverage_gaps" in caplog.text
    assert "credential-must-not-appear" not in caplog.text
    assert "<redacted-api-key>" in caplog.text
