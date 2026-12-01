"""Assignment-first regression contracts; no live API or target execution needed."""

import json
import re
from dataclasses import asdict
from pathlib import Path

import httpx
import pytest

from secrev.orchestrator import Orchestrator
from secrev.providers.base import ChatRequest, ProviderError
from secrev.providers.fake import FakeProvider, Step, tool_call
from secrev.providers.openai_compat import OpenAICompatProvider
from tests.test_orchestrator import ev, mk_cfg, traj_events


@pytest.mark.parametrize("name", ["read_file", "search"])
def test_integration_citation_requires_exact_delivered_range(name):
    from secrev.ledger import Evidence
    from tests.test_integration import delivered_citation_matches

    call = {"seq": 1, "payload": {"name": name, "arguments_raw": '{"path":"app.py"}'}}
    body = "    1 | visible" if name == "read_file" else "1: visible"
    result = {
        "payload": {"result": f'<untrusted_file_content path="app.py" lines="1-1">\n{body}\n</untrusted_file_content>'}
    }
    assert delivered_citation_matches(call, result, Evidence("app.py", 1, 1, "visible"))
    assert not delivered_citation_matches(call, result, Evidence("app.py", 2, 2, "visible"))
    assert not delivered_citation_matches(call, result, Evidence("other.py", 1, 1, "visible"))
    assert not delivered_citation_matches(call, result, Evidence("app.py", 1, 1, "undelivered"))


def test_submission_sample_is_a_coherent_grounded_artifact():
    """Verify the saved real run, not a freshly scripted imitation of its report."""
    from secrev.ledger import Evidence, GroundednessLedger
    from secrev.models import Report
    from secrev.render import render_markdown
    from secrev.trajectory import TrajectoryDoc

    stem = Path(__file__).parents[1] / "samples" / "assignment-flask"
    report = Report.model_validate_json(stem.with_suffix(".json").read_text())
    trajectory = TrajectoryDoc.model_validate_json(stem.with_suffix(".trajectory.json").read_text())
    events = traj_events(stem.with_suffix(".trajectory.jsonl"))
    assert [event.model_dump() for event in trajectory.events] == events
    assert stem.with_suffix(".md").read_text() == render_markdown(report)
    assert trajectory.summary.outcome == report.run_metadata.outcome == "completed"
    assert trajectory.summary.total_cost_usd == report.run_metadata.cost_usd == 0
    assert report.run_metadata.budget_usd == 0
    by_seq = {event["seq"]: event for event in events}
    ledger = GroundednessLedger()
    for event in events:
        if event["type"] == "llm_request":
            assert event["payload"]["messages"][0]["role"] == "system"
            assert event["payload"]["tools"]
        if event["type"] != "tool_result" or not event["payload"]["ok"]:
            continue
        call = by_seq[event["parent_seq"]]
        if call["payload"]["name"] == "read_file":
            path = json.loads(call["payload"]["arguments_raw"])["path"]
            lines = [
                (int(number), text)
                for number, text in re.findall(r"^\s*(\d+) \| (.*)$", event["payload"]["result"], re.MULTILINE)
            ]
            assert lines
            ledger.add_read(path, lines[0][0], lines, call["seq"])
    surface = report.attack_surface
    records = [
        report.project_profile,
        surface.secrets_handling,
        surface.dependency_posture,
        *surface.entry_points,
        *surface.trust_boundaries,
        *report.observations,
    ]
    assert all(record is not None for record in records)
    for record in records:
        evidence = record.evidence if isinstance(record.evidence, list) else [record.evidence]
        for item in evidence:
            citation = Evidence(item.file_path, item.line_start, item.line_end, item.quote)
            assert ledger.verify(citation)[0]
            assert set(ledger.refs_for(citation)) & set(record.trajectory_refs)


def test_paid_retry_holds_unknown_usage_and_reclamps(tmp_path):
    cfg = mk_cfg(tmp_path, budget=0.0009, price_out_per_mtok=1.0)
    provider = FakeProvider([Step(fault=ProviderError("stream disconnected", retryable=True)) for _ in range(3)])
    orch = Orchestrator(cfg, provider=provider)
    orch.retry._sleep = lambda seconds: None
    result = orch.run()
    assert result.outcome == "budget_exhausted"
    assert len(provider.requests) == 2
    assert provider.requests[0].max_tokens == 512
    assert 256 <= provider.requests[1].max_tokens < 512
    assert 0 < orch.budget.spent <= cfg.budget
    events = traj_events(result.trajectory_json.with_suffix(".jsonl"))
    requests = [event for event in events if event["type"] == "llm_request"]
    failures = [event for event in events if event["type"] == "llm_response"]
    assert len(requests) == len(failures) == 2
    assert all(event["payload"]["cost_is_upper_bound"] for event in failures)
    assert [event["payload"]["max_tokens"] for event in requests] == [req.max_tokens for req in provider.requests]


def test_finish_requires_categories_but_allows_zero_observations(tmp_path):
    cfg = mk_cfg(tmp_path, max_iterations=3)
    finish = {"summary": "Partial mapping", "checked": ["app.py"], "not_checked": [], "statement": "No observations"}
    corrected = {
        **finish,
        "coverage_gaps": {
            category: "Not assessed in this limited review."
            for category in (
                "project_profile",
                "entry_points",
                "trust_boundaries",
                "secrets_handling",
                "dependency_posture",
            )
        },
    }
    provider = FakeProvider(
        [
            Step(tool_calls=[tool_call("read_file", {"path": "app.py"})]),
            Step(tool_calls=[tool_call("finish", finish)]),
            Step(tool_calls=[tool_call("finish", corrected)]),
        ]
    )
    result = Orchestrator(cfg, provider=provider).run()
    assert result.outcome == "completed"
    assert result.report.observations == []
    assert result.report.coverage_notes.coverage_gaps == corrected["coverage_gaps"]
    events = traj_events(result.trajectory_json.with_suffix(".jsonl"))
    assert any(event["payload"].get("error_kind") == "incomplete_coverage" for event in events)


def test_search_only_registers_delivered_matches(tmp_path):
    from secrev.ledger import Evidence

    cfg = mk_cfg(tmp_path, max_iterations=1)
    (cfg.workspace / "many.txt").write_text("\n".join(f"match {i} " + "x" * 250 for i in range(50)))
    orch = Orchestrator(
        cfg, provider=FakeProvider([Step(tool_calls=[tool_call("search", {"pattern": "match", "max_results": 50})])])
    )
    result = orch.run()
    events = traj_events(result.trajectory_json.with_suffix(".jsonl"))
    delivered = next(e["payload"]["result"] for e in events if e["type"] == "tool_result")
    assert "match 49 " not in delivered
    assert not orch.ledger.verify(Evidence("many.txt", 50, 50, "match 49"))[0]
    assert orch.ledger.verify(Evidence("many.txt", 1, 1, "match 0"))[0]
    assert "<untrusted_file_content" in delivered


@pytest.mark.parametrize(
    "delta",
    [
        {"reasoning": "thinking"},
        {"tool_calls": [{"index": 0, "function": {"name": "read_file", "arguments": '{"path":"app.py"}'}}]},
    ],
)
def test_budget_meter_covers_nontext_channels(delta):
    body = f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\ndata: [DONE]\n\n"
    provider = OpenAICompatProvider(
        "http://unused/v1", "fake", transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    )
    try:
        response = provider.chat(ChatRequest([], [], 100), lambda count: False)
        assert response.finish_reason == "aborted"
        assert response.tool_calls == []
    finally:
        provider.close()


def test_output_cannot_modify_reviewed_workspace(tmp_path):
    cfg = mk_cfg(tmp_path)
    cfg.out = cfg.workspace / "reports" / "report.md"
    with pytest.raises(SystemExit, match="outside --workspace"):
        Orchestrator(cfg, provider=FakeProvider([]))
    assert not cfg.out.parent.exists()


def test_output_symlink_into_workspace_is_rejected(tmp_path):
    cfg = mk_cfg(tmp_path)
    cfg.out.parent.mkdir()
    cfg.out.symlink_to(cfg.workspace / "app.py")
    before = (cfg.workspace / "app.py").read_bytes()
    with pytest.raises(SystemExit, match="outside --workspace"):
        Orchestrator(cfg, provider=FakeProvider([]))
    assert (cfg.workspace / "app.py").read_bytes() == before


def test_cannot_cite_content_removed_from_tool_response(tmp_path):
    cfg = mk_cfg(tmp_path, max_iterations=2)
    marker = "UNDELIVERED_EVIDENCE_MARKER"
    (cfg.workspace / "large.txt").write_text("x" * 9000 + "\n" + marker + "\n")
    provider = FakeProvider(
        [
            Step(tool_calls=[tool_call("read_file", {"path": "large.txt"})]),
            Step(
                tool_calls=[
                    tool_call(
                        "record_observation",
                        {
                            "title": "Undelivered content",
                            "confidence": "high",
                            "rationale": "This line was never delivered to the model",
                            "evidence": ev("large.txt", 2, 2, marker),
                        },
                    )
                ]
            ),
        ]
    )
    orch = Orchestrator(cfg, provider=provider)
    result = orch.run()
    delivered = next(m["content"] for m in orch.messages if m.get("role") == "tool")
    assert marker not in delivered  # establish the reproduction's precondition
    assert result.report.observations == []


def test_whitespace_only_evidence_is_rejected(tmp_path):
    cfg = mk_cfg(tmp_path, max_iterations=2)
    provider = FakeProvider(
        [
            Step(tool_calls=[tool_call("read_file", {"path": "app.py"})]),
            Step(
                tool_calls=[
                    tool_call(
                        "record_observation",
                        {
                            "title": "Unsupported claim",
                            "confidence": "high",
                            "rationale": "Whitespace supplies no supporting source text",
                            "evidence": ev("app.py", 1, 1, "   "),
                        },
                    )
                ]
            ),
        ]
    )
    result = Orchestrator(cfg, provider=provider).run()
    assert result.report.observations == []


def test_finish_without_any_review_cannot_complete(tmp_path):
    cfg = mk_cfg(tmp_path, max_iterations=1)
    provider = FakeProvider(
        [
            Step(
                tool_calls=[
                    tool_call(
                        "finish",
                        {
                            "summary": "Nothing notable",
                            "checked": ["all source files"],
                            "not_checked": [],
                            "statement": "The repository has been reviewed",
                        },
                    )
                ]
            )
        ]
    )
    result = Orchestrator(cfg, provider=provider).run()
    assert result.report.coverage_notes.files_read == []
    assert result.outcome != "completed"


def test_trajectory_contains_initial_model_instructions(tmp_path):
    cfg = mk_cfg(tmp_path, max_iterations=1)
    orch = Orchestrator(cfg, provider=FakeProvider([Step(tool_calls=[tool_call("list_dir", {})])]))
    initial_system = orch.messages[0]["content"]
    result = orch.run()
    trajectory = json.loads(result.trajectory_json.read_text())
    assert json.dumps(initial_system, ensure_ascii=False) in json.dumps(trajectory, ensure_ascii=False)


def test_paid_reservation_includes_tool_schema_input(tmp_path):
    cfg = mk_cfg(tmp_path, max_iterations=1, price_in_per_mtok=1.0)
    provider = FakeProvider([Step(tool_calls=[tool_call("list_dir", {})])])
    orch = Orchestrator(cfg, provider=provider)
    initial_messages = json.dumps(orch.messages)
    result = orch.run()
    request = next(e for e in traj_events(result.trajectory_json.with_suffix(".jsonl")) if e["type"] == "llm_request")
    # Even under the implementation's own chars/3 heuristic, schemas are input.
    full_input_chars = len(initial_messages) + len(json.dumps([asdict(tool) for tool in provider.requests[0].tools]))
    assert request["payload"]["est_prompt_tokens"] >= orch.budget.est_tokens(full_input_chars)


def test_budget_abort_stops_consuming_network_stream():
    class CountingStream(httpx.SyncByteStream):
        consumed = 0

        def __iter__(self):
            for _ in range(10):
                self.consumed += 1
                yield b'data: {"choices":[{"delta":{"content":"abcdef"}}]}\n\n'
            yield b"data: [DONE]\n\n"

    stream = CountingStream()
    provider = OpenAICompatProvider(
        "http://unused/v1",
        "fake-model",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=stream)),
    )
    try:
        response = provider.chat(ChatRequest(messages=[], tools=[], max_tokens=100), lambda n: False)
    finally:
        provider.close()
    assert response.finish_reason == "aborted"
    assert stream.consumed < 10, "budget callback ran only after the entire network response was consumed"
