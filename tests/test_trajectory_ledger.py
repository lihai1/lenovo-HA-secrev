"""Contract tests: trajectory (Req. 4, ADR-0007) + groundedness ledger (ADR-0012)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from secrev.ledger import Evidence, GroundednessLedger
from secrev.trajectory import TrajectoryRecorder

# --- trajectory ---------------------------------------------------------------


def full_header(**extra) -> dict:
    h = {
        "run_id": "r1",
        "started_at": "2026-01-01T00:00:00Z",
        "workspace": "/repo",
        "budget_usd": 2.0,
        "provider": "fake",
        "model": "fake-model",
        "base_url": "http://x/v1",
        "max_iterations": 30,
        "max_wall_seconds": 900,
        "max_tokens": 2048,
        "price_in_per_mtok": 0.0,
        "price_out_per_mtok": 0.0,
    }
    h.update(extra)
    return h


def full_summary(outcome="completed") -> dict:
    return {
        "outcome": outcome,
        "iterations": 1,
        "llm_calls": 1,
        "tool_calls": 1,
        "rejected_tool_calls": 0,
        "retries": 0,
        "total_cost_usd": 0.0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "wall_ms": 5,
    }


@pytest.fixture
def rec(tmp_path: Path) -> TrajectoryRecorder:
    return TrajectoryRecorder(tmp_path / "t.trajectory.jsonl", header=full_header())


def test_emit_appends_and_finalizes(rec: TrajectoryRecorder, tmp_path: Path) -> None:
    s1 = rec.emit("run_start", {"config": "x"})
    rec.emit("tool_call", {"name": "read_file"}, parent_seq=s1, iteration=1)
    out = rec.finalize(full_summary(), out_path=tmp_path / "t.json")
    doc = json.loads(out.read_text())
    assert doc["schema_version"] == "2.0"
    assert [e["seq"] for e in doc["events"]] == [1, 2]
    assert doc["events"][1]["parent_seq"] == 1
    assert doc["summary"]["outcome"] == "completed"
    lines = (tmp_path / "t.trajectory.jsonl").read_text().strip().splitlines()
    assert json.loads(lines[1])["type"] == "tool_call"


def test_unknown_event_type_rejected(rec: TrajectoryRecorder) -> None:
    with pytest.raises(ValueError):
        rec.emit("bogus", {})


def test_openrouter_quota_event_type_accepted(rec: TrajectoryRecorder, tmp_path: Path) -> None:
    rec.emit("openrouter_quota", {"phase": "end", "used": 33, "limit": 50, "remaining": 17})
    out = rec.finalize(full_summary(), out_path=tmp_path / "quota.json")
    assert json.loads(out.read_text())["events"][0]["type"] == "openrouter_quota"


def test_jsonl_prefix_valid_after_crash(rec: TrajectoryRecorder, tmp_path: Path) -> None:
    rec.emit("run_start", {})
    rec.emit("llm_request", {"prompt_sha256": "abc"})
    # simulate crash: no finalize; jsonl must still be valid JSON lines
    lines = (tmp_path / "t.trajectory.jsonl").read_text().strip().splitlines()
    assert [json.loads(line)["type"] for line in lines] == ["run_start", "llm_request"]


def test_header_and_payload_redact_credentials(tmp_path: Path) -> None:
    r = TrajectoryRecorder(
        tmp_path / "x.trajectory.jsonl",
        header=full_header(api_key="sk-secret"),
    )
    r.emit("run_start", {"authorization": "Bearer sk-x", "model": "m"})
    out = r.finalize(full_summary(), out_path=tmp_path / "x.json")
    doc = json.loads(out.read_text())
    assert "api_key" not in doc["header"]
    assert "authorization" not in doc["events"][0]["payload"]
    assert "sk-secret" not in out.read_text()


# --- groundedness ledger ---------------------------------------------------------


def mk_ledger() -> GroundednessLedger:
    led = GroundednessLedger()
    lines = [(1, "def main():"), (2, "    password = 'hunter2'"), (3, "    return 0")]
    led.add_read("app.py", 1, lines, seq=14)
    return led


def test_contained_and_quoted_passes() -> None:
    led = mk_ledger()
    ev = Evidence("app.py", 2, 2, "password = 'hunter2'")
    ok, fb = led.verify(ev)
    assert ok and fb == ""
    assert led.refs_for(ev) == [14]


def test_quote_with_different_whitespace_passes() -> None:
    led = mk_ledger()
    ok, _ = led.verify(Evidence("app.py", 1, 2, "def   main():\n    password"))
    assert ok


def test_quote_with_json_spacing_and_indentation_passes() -> None:
    led = GroundednessLedger()
    led.add_read("package.json", 1, [(1, "{"), (2, '  "name": "x",'), (3, "}")], seq=7)
    ok, _ = led.verify(Evidence("package.json", 1, 3, '{"name": "x",}'))
    assert ok


def test_unread_file_rejected() -> None:
    led = mk_ledger()
    ok, fb = led.verify(Evidence("auth.py", 1, 2, "x"))
    assert not ok and "never read" in fb


def test_partially_unread_range_rejected() -> None:
    led = mk_ledger()
    ok, fb = led.verify(Evidence("app.py", 2, 99, "return"))
    assert not ok and "not fully read" in fb


def test_fabricated_quote_rejected() -> None:
    led = mk_ledger()
    ok, fb = led.verify(Evidence("app.py", 1, 3, "DROP TABLE users"))
    assert not ok and "quote not found" in fb


def test_gap_across_two_reads_rejected() -> None:
    led = GroundednessLedger()
    led.add_read("f.py", 1, [(1, "a")], seq=1)
    led.add_read("f.py", 10, [(10, "b")], seq=2)
    ok, _ = led.verify(Evidence("f.py", 1, 10, "a"))
    assert not ok  # spans a gap: not contained in a single received interval


def test_seen_but_not_read_message() -> None:
    led = mk_ledger()
    led.add_seen("manifest.json")
    ok, fb = led.verify(Evidence("manifest.json", 1, 1, "x"))
    assert not ok and "listed but never read" in fb


def test_files_read_for_coverage() -> None:
    led = mk_ledger()
    assert led.files_read() == {"app.py": [[1, 3]]}
    assert led.stats() == (1, 3)
