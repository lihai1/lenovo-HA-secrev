# Sample review and provenance

## Current assignment sample

Use [`assignment-flask.md`](assignment-flask.md), the matching
[validated JSON](assignment-flask.json), [JSONL trajectory](assignment-flask.trajectory.jsonl)
and [final trajectory](assignment-flask.trajectory.json).

Generated on 2026-12-01 against `tests/fixtures/repos/vuln-flask-app`, using the live
OpenRouter free fallback chain. Outcome **completed**, 7 iterations / 7 model calls,
18 tool calls, 0 rejected calls, 0 retries, **31.357 seconds**, **$0.00** with a $0 budget.
The trajectory records each served model; the configured model alone does not describe
all seven calls. The input repository was only read, never executed.

Manual source review:

- The project profile describes the Flask instance and the guarded debug listener;
  the route inventory and trust boundaries identify form/query input entering SQL text.
- The two SQL observations match f-string/concatenated queries at app.py:24–25 and 38.
  They contain no exploitation payloads or claims about tested runtime exploitation.
- Debug configuration is visible at app.py:45. Actual network reachability, deployment
  controls and debugger access were not tested; the report is static analysis.
- The secret literal is correctly described as a module variable whose connection to
  Flask configuration was not established. No session-forgery claim is made.
- Dependency versions are observed pins; the report explicitly declines to assert CVE status.
- Coverage names all three files actually read and lists runtime/deployment/database
  limitations. The network listener is described in the profile and debug observation,
  rather than duplicated as a separate entry-point record.

Automated artifact checks validate schemas, exact JSON-to-Markdown rendering, equality
of JSONL and finalized trajectory events, and every citation against source text present
in successful read-file tool results. This does not mechanically validate prose semantics.

This is a tiny, intentionally vulnerable fixture. It is not proof of quality on arbitrary
repositories and is not the missing assignment-pinned repository.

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
