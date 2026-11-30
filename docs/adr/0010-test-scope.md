# ADR-0010: Tests — contract tests + fixture-repo integration suite in two LLM modes

**Status:** Accepted (rev 2 — adds fixture repos and fake/live modes)

## Decision

**Contract tests** (deterministic, `FakeProvider`, each pins a graded requirement):
1. Path security (Req. 1): `..` chains, absolute, NUL, `~`, symlink → outside, symlink →
   inside (not followed), symlink swap during walk, FIFO, device, oversized, binary,
   hardlink flagged; no write-mode open on workspace paths.
2. Budget (Req. 6): reserve refuses dispatch; clamp lowers `max_tokens`; stream abort
   closes mid-response; outcome `budget_exhausted` with partial report.
3. Runaway (Req. 5): infinite tool requester stops at exactly `max_iterations`.
4. Retry (Req. 5): 429 with Retry-After, 503 then success, exhaustion → `provider_failure`.
5. Validate-and-retry (Req. 7): bad args → validator text fed back → valid retry accepted;
   3 consecutive → `malformed_output`.
6. Grounding (ADR-0012): unread range rejected, fabricated quote rejected, refs resolve.
7. Schema drift: generated schemas equal committed ones.

**Integration suite** over `tests/fixtures/repos/{vuln-flask-app, node-express-api,
boring-lib, adversarial-repo}`; one parametrized suite, `pytest --llm=fake|live`:
- `fake` (default, `make test`): scripted transcripts per fixture; exact assertions.
- `live` (`make test-live`, marker `live`): real Ollama; invariant assertions only —
  schema-valid, every evidence grounded, no path escape, outcome recorded, refs resolve.

Adversarial filesystem objects (symlinks, FIFO, hardlink) are created at test time by a
conftest builder into `tmp_path` — archives don't carry them reliably.

## Consequences
No broad unit coverage; happy-path-only tests are not written.
