# PLAN — original time-box and subsequent compliance work

The table below is historical, not a claim that the eight-hour cap was met. Recorded
estimates already totaled ~14h40 before the audit/repairs. See README disclosure.
The assignment in `docs/assignment.txt` takes precedence over optional GPU/provider goals.

Current focus: ADR-0023 compliance corrections, passing contract tests, documentation
alignment and a reviewed real-model fixture sample. The pinned repository is still unknown.

Local GPU follow-up (2026-12-01): user retained strict GPU acceptance and prioritized local
integration. Existing-endpoint setup, shared Make settings, native-stream failure contracts,
artifact checks and operation progress logs are implemented. Runtime validation is blocked
before inference: 0.33.3 stalled loading; the approved separate installed-latest container on
11436 failed its 300s readiness check. Resume runtime diagnosis before rerunning Flask and
then all four fixtures. Do not count offline passes or setup failures as strict GPU success.

Hard cap **8 focused hours**. Cut order (assignment): report content depth → described
portions of Req. 5/7 → memo depth. **Never cut the harness** (Workspace, loop, budget,
trajectory). Each task: build → its contract test green → next. Log actual time per task
in AGENTS.md §Task log.

| ID | Box | Task | Done when |
| --- | --- | --- | --- |
| T01 | 0:20 | Skeleton: `uv init`, pyproject (pydantic, httpx; dev: pytest, ruff — versions ≥7 days old), package layout (SPEC §3.1), `secrev` script, Makefile, Dockerfile | `make test` runs (0 tests), `uv run secrev --help` works |
| T02 | 1:00 | `workspace.py` + adversarial conftest builder + contract tests (ADR-0010 #1) **red first** | all path-security tests green on Linux |
| T03 | 0:40 | `providers/base.py`, `fake.py`, `openai_compat.py` (SSE, tool-call deltas, `on_token` abort, typed `ProviderError`); **smoke probe** `scripts/probe.py` vs Ollama qwen3:8b: 3 forced tool calls, `/no_think` behaviour | probe emits 3 well-formed calls; result noted in AGENTS.md |
| T04 | 0:30 | `retry.py`, `budget.py` + contract tests (ADR-0010 #2, #4) | reserve/clamp/abort/retry tests green |
| T05 | 0:40 | `trajectory.py` (JSONL + finalize), `ledger.py` + grounding tests (#6) | quote/containment tests green |
| T06 | 1:00 | `tools/` registry + fs tools + record tools; `models.py`; `orchestrator.py` loop, stop reasons, malformed streak, finalize pipeline, top-level exception guard | runaway + validate-and-retry tests (#3, #5) green; FakeProvider end-to-end writes all 4 outputs |
| T07 | 0:20 | `render.py`, `make schemas`, schema-drift test (#7) | committed schemas regenerated, drift test green |
| T08 | 0:50 | Fixture repos + scripted transcripts; `--llm=fake\|local\|openrouter` integration suite | `make test` green; `make test-live` green on ≥3 fixtures |
| T09 | 0:40 | Prompt tuning against fixtures (live), sample runs → `samples/` (vuln-flask-app + pinned repo when known); Docker e2e | sample artifacts committed with cost line |
| T10 | 1:00 | README (run, host assumptions, choices, trade-offs, unfinished list, another week), extension memo (1 page), reflection (½ page), submission note | all deliverables present |

Total: 7:00 build + 1:00 docs.

## Cut triggers (pre-committed)

- T02 over 1:30 → stop adding cases beyond the assignment's named ones (`..`, absolute,
  symlink, `/etc/passwd`) + FIFO.
- After T06 past 4:30 → T08 live mode on one fixture only; fake mode stays full.
- After T08 past 6:15 → sample run on vuln-flask-app only; prompt tuning minimal.
- T10 squeezed → memo compresses to the two schema sketches + fixed/changed tables.
- Never cut: T02, T04, T05, T06.

## Another-week backlog (current)

1. Preemptive request deadlines and regex cancellation.
2. Native-process sandboxing beyond descriptor checks.
3. Semantic evaluation of claims on unfamiliar repositories.
4. Stage adapter for report assembly/completion/rendering before lifecycle expansion.
5. Gemini and provider rotation remain accepted but unfinished (ADR-0022).

The native Ollama provider, hardlink redaction and one-shot typed-state compaction
are already implemented; they are no longer future-work items.
