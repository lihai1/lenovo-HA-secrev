# Sample review and provenance

## Current assignment sample

Use [`assignment-flask.md`](assignment-flask.md), the matching
[validated JSON](assignment-flask.json), [JSONL trajectory](assignment-flask.trajectory.jsonl)
and [final trajectory](assignment-flask.trajectory.json).

Generated on 2026-12-01 against `tests/fixtures/repos/vuln-flask-app`, using the live
OpenRouter free fallback chain. Outcome **completed**, 4 iterations / 4 model calls,
16 tool calls, 0 rejected calls, 0 retries, **19.5 seconds**, **$0.00** with a $0 budget.
The trajectory records each served model (`nvidia/nemotron-3-ultra-550b-a55b:free`,
`particle-ai/particle-1:free`, `nvidia/nemotron-3.5-lightning:free`); the configured model
(`baidu/ernie-5.5-flash-preview:free`) alone does not describe the run. The input
repository was only read, never executed. A `assignment-flask.checkpoint.jsonl` with
per-iteration resume snapshots is also delivered.

Manual source review:

- The project profile describes the Flask instance and the guarded debug listener;
  the route inventory and trust boundaries identify form/query input entering SQL text.
- The three observations match the source: f-string SQL at app.py:24–25, concatenated
  SQL at app.py:38, and debug configuration visible at app.py:45. They contain no
  exploitation payloads or claims about tested runtime exploitation.
- The secret literal is correctly described as a module variable not connected to
  Flask `app.config`. No session-forgery claim is made.
- Dependency versions are observed pins; the report explicitly declines to assert CVE
  status. `not_checked` is empty and lists no unsupported absence claims.
- Coverage names all three files actually read and records runtime/deployment/database
  limitations. The network listener is described in the profile and debug observation,
  rather than duplicated as a separate entry-point record.

Automated artifact checks validate schemas, exact JSON-to-Markdown rendering, equality
of JSONL and finalized trajectory events, and every citation against source text present
in successful read-file tool results. This does not mechanically validate prose semantics.

This is a tiny, intentionally vulnerable fixture. It is not proof of quality on arbitrary
repositories and is not the missing assignment-pinned repository.

## Quota-limited attempt (2026-12-01, not the submission sample)

An earlier same-day attempt started with 2 of 50 free-tier daily requests remaining and
was terminated by OpenRouter's terminal `429 openrouter_free_tier_daily` limit at
iteration 5. It degraded as designed: exit code 3, a partial report with
`outcome=provider_failure`, the full 429 record, and every record accepted before the
quota wall. This is live confirmation that free runs are bounded by request count
(20/min, 50/day), not cost. Its artifacts were overwritten by the successful re-run
above and are summarized here rather than retained.

## Retained attempts

- `openrouter-vuln-flask.*`: older real run. Contains an exploit payload, unsupported
  advisory/impact claims and an incorrect implication that a module literal configures
  Flask signing. Not recommended for submission. Original artifacts remain unchanged.
- `compliance-vuln-flask.*`: first repair run (9 calls, $0), still ambiguously labeled the
  module variable a Flask key. Retained as evidence of semantic-validation limits.
- `assignment-vuln-flask.*`: second repair run (5 calls, $0), corrected configuration
  wording but made an unsupported absence assertion about unassessed vulnerability
  classes in coverage notes. Retained unchanged.

The two follow-up prompt corrections ask for explicit configuration linkage and prevent
absence claims in `not_checked`. They are guidance, not a semantic correctness proof.
All three repair runs were free ($0 total). Historical trajectory files were not edited
to make them appear compliant.

`scripted-*` directories are regenerated deterministic demonstrations of the current
pipeline. They are not real model runs and must not be presented as such.
