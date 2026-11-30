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
make setup        # uv sync + ollama pull qwen3:8b (native install)
make ollama       # Ollama in Docker (user's choice): port 11434, OLLAMA_CONTEXT_LENGTH=32768, CPU-only
make test         # pytest --llm=fake (default, deterministic)
make test-live    # pytest --llm=live -m live (requires Ollama on :11434)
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
- `os.supports_fd` lists functions with *optional* dir_fd and does NOT contain `os.open`;
  detect POSIX fd support via `hasattr(os, "O_NOFOLLOW")` etc. instead.
- The realpath fallback path must lstat + O_NONBLOCK before reading, or a FIFO hangs the
  tool forever (found via adversarial fixture).
- This WSL2 environment: `uv` at ~/.local/bin; NVIDIA GPU present but no NVIDIA container
  toolkit → Ollama runs in Docker CPU-only (user decision: container, not native install).
- Ollama Docker GPU discovery hangs the server when the toolkit is missing → run WITHOUT
  `--gpus=all`; server takes ~30-60 s to become responsive after start.
- Ollama 0.33.3 container: `docker exec ollama ollama pull qwen3:8b`; ~5.2 GB, slow mirror
  (~2 MB/s).

## 8. Task log

| Task | Status | Actual time | Notes |
| --- | --- | --- | --- |
| Spec rev 2 (decisions with user) | done | — | 16 ADRs accepted; see §3 |
| T01 skeleton | done | ~0:25 | uv_build needs `module-root = ""` for flat layout; README.md must exist (pyproject readme ref) |
| T02 workspace + adversarial tests | done | ~0:50 | 30 contract tests green, ruff clean |
| T03 providers + probe script | done | ~0:35 | FakeProvider + OpenAICompat (SSE, abort); probe ready, Ollama not installed in env |
| T04 retry + budget | done | ~0:30 | reserve/clamp/meter/charge + retry tests |
| T05 trajectory + ledger | done | ~0:30 | JSONL + finalize w/ TrajectoryDoc validation; quote-check ledger |
| T06 tools + orchestrator | done | ~1:10 | 14 e2e contract tests; gotchas: pydantic model iteration, min_length in test payloads, streak reset |
| T07 render + schemas | done | ~0:25 | schemas generated from models, drift test; TrajectoryDoc pydantic |
| T08 fixtures + integration suite | done | ~0:45 | 4 fixture repos + scripted transcripts; fake mode green |
| T09 sample runs + Docker e2e | partial | ~0:30 | Docker image builds+runs; scripted samples in samples/scripted-*; **real-model run deferred to next session** |
| T10 README + memo + reflection | done | ~0:40 | README, docs/extension-memo.md, docs/reflection.md |

## 9. Next-session checklist (real-LLM integration)

1. Ollama Docker container `ollama` is running (CPU-only, port 11434,
   `OLLAMA_CONTEXT_LENGTH=32768`); `qwen3:4b` (2.5 GB) and `qwen3:8b` (5.2 GB) both pulled.
   If the container is gone: `make ollama` (pulls 4b is NOT included — add
   `docker exec ollama ollama pull qwen3:4b`).
2. First inference on CPU is slow (model load ~1-2 min); use generous timeouts.
3. Run the smoke probe: `uv run python scripts/probe.py --model qwen3:4b`.
4. Run live tests: `make test-live` (invariant assertions; skips if endpoint unreachable).
5. Real sample runs → `samples/ollama-<fixture>/` (report.md/json, trajectories, cost
   line $0.00); prefer `vuln-flask-app` + `adversarial-repo`.
6. Decide default model 4b vs 8b from probe/live results → update ADR-0003 + SPEC §2 +
   README (user decides; present data).
7. Update AGENTS.md task log; mark T09 done.
