# Next-session follow-ups (handoff, written 2026-12-01)

Ordered by severity. Verified against the working tree at the end of the session;
the tree is **uncommitted** — see §5 before touching anything.

## 1. Real breakage — `make docker-run` is broken (bug, not docs)

`Makefile` line ~69 passes `--out /out/$(notdir $(OUT)).md`. The new strict output-directory
semantics reject any `--out` with a suffix, so the target fails as a config error on every
invocation. Fix: pass the directory (`--out /out/$(notdir $(OUT))`) — the parent mount
`$(dir $(OUT))` → `/out` is already correct. The README's direct `docker run` example is
already correct; only the Make target is stale.

## 2. Decision records missing or outdated

Per AGENTS.md rules, these session decisions must be recorded (ADR + AGENTS.md §3 rows):

| Decision | Required update | Current stale text |
| --- | --- | --- |
| Error-driven fallback rotation ("Option A"): the rotating slot in the fallback window advances ONLY after a retryable failure that did not consume a rate-limit counter (5xx/timeout/connect); successes and quota-consuming 429s keep the same window. Implemented in `secrev/providers/openai_compat.py` (`_note_failure_for_rotation`); also fixed a latent double-increment bug where the log showed a different window than was sent. | Amend ADR-0021 or write ADR-0029; AGENTS.md §3 row | ADR-0021 lines 39–40 still say "rotating per turn to spread burst load" |
| `--out` is an output DIRECTORY; the code injects the constant stem `report` (`REPORT_BASENAME` in `secrev/config.py`) producing `report.md/.json/.trajectory.jsonl/.trajectory.json/.checkpoint.jsonl`. `--resume-from` takes the source run's output DIRECTORY; `report.checkpoint.jsonl` is injected. File-path forms are rejected with a clear config error. RunConfig/tests still use concrete file paths internally. | AGENTS.md §3 row + ADR note; §5 commands (`make run` OUT= is now a directory) | not recorded |
| Integration-test artifacts default to `tests/output/<fixture-repo>/`, overridable with pytest `--secrev-out-dir`; `make clean-tests` removes them; directory wiped per test for fresh results. | AGENTS.md §3/§5 | README covers it, AGENTS.md does not |
| Logging labels: `configured_model` vs `served_model` in start/finish/first-chunk lines; "Run finished" includes the served_models list; aborted responses keep the served model. | AGENTS.md §7 learned fact (minor) | not recorded |

## 3. Factual drift in the architecture docs

- **docs/diagrams.md** — three stale spots: artifact nodes `out-stem.*` (lines ~157–160) →
  now constant `report.*` inside a directory; the fallback-rotation paragraph (line ~666)
  doesn't mention error-driven advancement; checkpoint/resume section still describes
  `<stem>.checkpoint.jsonl` and `--resume-from` as a file path. Refresh the recorded
  reconciliation baseline line (the tree has moved on since).
- **docs/SPEC.md** — line ~133 still says `<stem>.checkpoint.jsonl` (lines 183–187 already
  updated to directory semantics).
- **README.md** — two small stale phrases: line ~230 `<stem>.checkpoint.jsonl`, line ~238
  "new artifact stem" (should be directory/artifact set).
- Leave alone: ADR-0026 `<stem>` mentions (immutable point-in-time record);
  docs/usage.md, docs/quick-start.md, docs/architecture-overview.md (verified consistent).

## 4. Optional but valuable additions

- `samples/REVIEW.md`: document live call-count variance (4/4/8/9 calls across identical
  runs — free-model-pool variance) and the ungrounded-citation repair loop observed live
  twice (glued-fragment quotes rejected, corrective feedback, re-read, repaired and
  accepted) — strong follow-up-interview evidence for requirement 7.
- AGENTS.md §7: `/key` free-quota counter lags generation POSTs (live-verified twice:
  delta 4 of 8 posts, delta 0 of 9 posts).
- AGENTS.md §7: minimum grounded run = 4 LLM calls (list→read→records→finish); 1 total
  call is structurally impossible (tool protocol + grounding + assignment hard
  requirement #2) — this question was asked repeatedly this session.

## 5. State at handoff (read first)

- **Uncommitted tree**: everything since the last commit `27e7c2e` plus this session's
  work (rotation fix, directory semantics, tests/output, logging labels, SUBMISSION.md,
  samples refresh, user's README rewrite). The user approved a single finalize commit
  but it has not happened yet — confirm before committing.
- Tests: 255 passed + 1 skipped (live-openrouter-only skip), lint clean, at end of session.
- OpenRouter quota: ~29/50 free requests remained at 14:50 UTC; counter resets 00:00 UTC.
- **Deferred, user undecided**: crash-resume live demo (kill-at-iteration-2 then resume;
  note a COMPLETED checkpoint cannot be resumed — the partial source must be a timeout,
  crash, or quota-limited run); whether `max_wall_seconds` should be exempt from the
  resume compatibility fingerprint (currently required to match — a timeout-forced
  partial run is only resumable with the same wall-clock value, which is flaky).
- User has been editing README.md themselves — re-read before editing docs.
