# AGENTS.md — working agreement for agents on `secrev`

Read this first. It exists so future tasks don't re-litigate settled decisions.
**Update it at the end of every task** (see §5).

## 1. Project in one paragraph

`secrev` is an interview home assignment: a CLI that mounts a repo read-only and runs a
hand-rolled LLM agent loop (Ollama `qwen3:8b` via OpenAI-compatible `/v1`) to produce a
grounded security report (attack surface map + ≤5 observations) as validated JSON →
Markdown, with a full trajectory. Spec: `docs/SPEC.md`. Plan/tasks: `docs/PLAN.md`.
ADRs: `docs/adr/`. Diagrams: `docs/diagrams.md`. 8-hour hard cap — harness over polish.

## 2. User preferences (how to work with this user)

- **The user decides every architecture/technology decision.** Never decide silently.
- Before asking, present a **trade-off table + a recommendation with the reason**. The user
  asks for this explicitly whenever it's missing.
- Use popular, clear options (2–4), not exotic ones.
- Keep questions short; don't over-deliberate implementation details that follow from
  accepted ADRs — just apply them.
- Grading lens: "definitely hire" principal-engineer quality: groundedness, honest gaps,
  real security boundary.

## 3. Accepted decisions (do NOT reopen without a new user request)

| Area | Accepted | Rejected (why) | ADR |
| --- | --- | --- | --- |
| Language | Python 3.12 + uv | TS/Go/Rust (time) | 0001 |
| Loop | Hand-rolled orchestrator, pydantic + httpx | PydanticAI (no clean mid-stream abort, $ budget needs hooks), LangGraph (hides loop) | 0002 |
| Model | Ollama `qwen3:8b` | DictaLM-1.7B (tool-call risk), OpenRouter free (rate limits/key), Gemini (key) | 0003 |
| Provider | One `OpenAICompatProvider` + `FakeProvider` behind `Provider` protocol | native Ollama impl (more code), LiteLLM (supply chain) | 0004 |
| Read-only | String validation + `O_NOFOLLOW` fd walk + fstat regular-file + Docker `:ro`; symlinks never followed | realpath-only (TOCTOU), bubblewrap (cost, Linux-only → gap) | 0005 |
| Validation | pydantic `extra="forbid"`, own `validate_or_feedback`, 3-strike malformed cap | PydanticAI retry | 0006 |
| Trajectory | JSONL append (fsync) + final `trajectory.json` | single-JSON rewrite, SQLite | 0007 |
| Packaging | uv + Docker, Makefile | — | 0008 |
| Memo stages | Scanner triage + review prep | PR review (overlaps core), codegen (breaks read-only → honest-limits para) | 0009 |
| Tests | Contract tests + fixture integration suite `pytest --llm=fake\|live` | live-only, separate dirs | 0010 |
| Budget | Reserve worst-case + clamp `max_tokens` + stream abort via `on_token` | reserve-only | 0011 |
| Report build | Incremental `record_*` tools; evidence = containment + verbatim quote | monolithic finish payload, overlap-only check | 0012 |
| Context | Full history + output caps + `context_overflow` guard | elision (→ another week), LLM summarization | 0013 |
| Search | Pure-Python `re` through Workspace, caps + 5 s budget | ripgrep subprocess | 0014 |
| Injection | `<untrusted_file_content>` fencing; mechanical defense | regex heuristic flagging | 0015 |
| CLI | argparse + Makefile | Typer, just | 0016 |
| Sample repo | Pinned repo not in brief → fixtures under `tests/fixtures/repos/` + pinned repo when known | — | SPEC §6 |

## 4. Invariants (break one = bug)

1. Only `workspace.py` touches the target filesystem; nothing opens workspace paths for write.
2. Only `orchestrator.py` advances the loop; tools/providers never call each other.
3. No LLM call is dispatched unless `BudgetTracker.reserve` approved it.
4. Every evidence item in a report passed `GroundednessLedger.verify` (containment + quote).
5. Every stop reason goes through `finalize()`; outputs are always written.
6. `docs/schemas/*.json` are generated (`make schemas`), never hand-edited after T07.
7. No secrets in logs/trajectory (`base_url` stored, API key never).

## 5. Commands (fill in as they become real)

```
make setup        # uv sync + ollama pull qwen3:8b (needs OLLAMA_CONTEXT_LENGTH=32768)
make test         # pytest --llm=fake (default, deterministic)
make test-live    # pytest --llm=live -m live (requires Ollama)
make lint         # ruff check + ruff format --check
make schemas      # regenerate docs/schemas from secrev.models
make run WORKSPACE=… OUT=… BUDGET=…
make docker-run WORKSPACE=… OUT=… BUDGET=…
```

## 6. Efficiency rules for future tasks

- Start from `docs/PLAN.md` task table; do the next unchecked task; don't re-explore docs
  beyond SPEC sections the task names.
- If a decision is in §3, apply it. If a task needs a *new* decision, ask the user with a
  trade-off table + recommendation, then **append it to §3 and add an ADR** once accepted.
- When something took long to figure out (a library quirk, a model behaviour, a failed
  approach), record the conclusion in §7 so the next agent skips the detour.
- Verify with the task's "Done when" column before marking done.

## 7. Learned facts / gotchas (append-only)

- Ollama's `/v1` endpoint cannot set context length per request; set
  `OLLAMA_CONTEXT_LENGTH` on the server.
- Symlinks, FIFOs, hardlinks don't survive zip archives reliably → create them in a
  conftest builder at test time.
- Assignment brief references a "pinned repository" that was not included in the text.

## 8. Task log

| Task | Status | Actual time | Notes |
| --- | --- | --- | --- |
| Spec rev 2 (decisions with user) | done | — | 16 ADRs accepted; see §3 |
