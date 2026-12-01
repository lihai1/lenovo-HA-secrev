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
| Model | Local GPU: Ollama `qwen3:4b-instruct-secrev` (8k, no mmap); original CPU/default path may still use `qwen3:8b` | DictaLM-1.7B (tool-call risk), OpenRouter free for strict local validation, Gemini (key), qwen3:4b thinking variant (reasoning pollutes agent context) | 0003, 0017, 0019 |
| Provider | OpenAI-compatible remote provider + native Ollama provider for local mode + `FakeProvider` behind `Provider` protocol | LiteLLM (supply chain) | 0004, 0019 |
| Read-only | String validation + `O_NOFOLLOW` fd walk + fstat regular-file + Docker `:ro`; symlinks never followed | realpath-only (TOCTOU), bubblewrap (cost, Linux-only → gap) | 0005 |
| Validation | pydantic `extra="forbid"`, own `validate_or_feedback`, 3-strike malformed cap | PydanticAI retry | 0006 |
| Trajectory | JSONL append (fsync) + final `trajectory.json` | single-JSON rewrite, SQLite | 0007 |
| Packaging | uv + Docker, Makefile | — | 0008 |
| Memo stages | Scanner triage + review prep | PR review (overlaps core), codegen (breaks read-only → honest-limits para) | 0009 |
| Tests | Contract tests + fixture integration suite `pytest --llm=fake\|local\|openrouter` (extended from fake\|live, user request) | live-only, separate dirs | 0010 |
| Budget | Reserve worst-case + clamp `max_tokens` + stream abort via `on_token` | reserve-only | 0011 |
| Report build | Incremental `record_*` tools; evidence = containment + verbatim quote | monolithic finish payload, overlap-only check | 0012 |
| Context | Typed per-iteration `update_state` + one-shot 70% mechanical/summary compaction + `context_overflow` guard; full history before trigger | unlimited elision, separate summarizer LLM call | 0013, 0020 |
| Search | Pure-Python `re` through Workspace, caps + 5 s budget | ripgrep subprocess | 0014 |
| Injection | `<untrusted_file_content>` fencing; mechanical defense | regex heuristic flagging | 0015 |
| CLI | argparse + Makefile | Typer, just | 0016 |
| Sample repo | Pinned repo not in brief → fixtures under `tests/fixtures/repos/` + pinned repo when known | — | SPEC §6 |
| Preflight cost estimator | Test-only `tests/tools/preflight_cost.py`; chars/3 heuristic + explicit model/VRAM table; no tokenizer dependency | production integration or tokenizer dependency (not requested yet) | user request |
| OpenRouter | `--provider openrouter`/`SECREV_PROVIDER` preset; key in `OPENROUTER_API_KEY`; default model `baidu/ernie-5.5-flash-preview:free` (configurable), free-only pricing gate (`SECREV_ALLOW_PAID=1` overrides); reasoning_details echoed in history | global default model (breaks Ollama), env-only config (misconfig-prone), trust `:free` slug without pricing check | 0018 |
| OpenRouter free fallback | server-side chain (`models` + `route: fallback`) on the default path only: preferred list (env, verified live) + discovered free text→text models (6h cache) + `openrouter/free` catch-all; explicit model runs alone; served model recorded in trajectory + `run_metadata.served_models`; startup `/models` fetch feeds real pricing to the budget | client-side model rotation on retry (duplicates server-side reroute), paid models anywhere in the chain | 0021 |
| Provider modes | `SECREV_PROVIDER_MODE` (renamed from `SECREV_PROVIDER`) selects local \| openrouter \| gemini; gemini = native `google-genai` SDK (official first-party SDK — categorically distinct from the LiteLLM third-party rejection in 0004), `GEMINI_API_KEY` fail-loud, default `gemini-2.5-flash`; no free-only guard (selecting gemini IS the paid consent, `--budget` hard cap is the rail); no pricing API → `SECREV_PRICE_IN/OUT_PER_MTOK` + warn when unset | OpenAI-compat reuse for Gemini (user chose native SDK), `fake` as a CLI provider (stays test-only) | 0022 |
| Provider rotation | `SECREV_PROVIDER_ROTATION` (comma-separated modes, e.g. `gemini,local`): on terminal provider failure the orchestrator switches provider (per-provider key/base URL/default model), emits `provider_switch`, continues the run — messages/records/ledger/budget persist; budget prices = worst case across rotation; applies to CLI AND tests | paid tail of OpenRouter models inside the chain (user correction: rotate providers, not LLMs in openrouter), per-call cross-provider load balancing | 0022 |
| Explicit model = head of chain | explicit `--model`/`SECREV_MODEL` leads the OpenRouter fallback chain, exempt from the free-only guard (choosing it is the consent); free-only chain behind it unchanged | explicit runs alone (replaced: least resilience for the most deliberate users, no cost-safety benefit) | amends 0021 |
| OpenRouter observability/quota | `--log-llm-payloads`/`SECREV_LOG_LLM_PAYLOADS=1` opt-in full request/response logging (API key redacted, repo source not); every `/chat/completions` POST counted locally incl. retries, metadata calls excluded; `GET /api/v1/key` probed at run start/end for authoritative `free_model_daily_requests`; structured 429 metadata in logs/trajectory; `make test-openrouter` = vuln-flask-app integration test only for now | always-on payload logging (can expose repo secrets), local count as the sole quota truth (misses account usage elsewhere), keeping the 4-fixture + smoke target (quota waste) | 0025 |
| Run checkpoints/resume | `<stem>.checkpoint.jsonl` exact validated snapshots at completed iteration boundaries; `--resume-from`/`SECREV_RESUME_FROM` creates a linked new artifact set, copies the state-relevant trajectory prefix for resolvable lineage, verifies snapshot hash/compatibility, and tests reconstruct core state from trajectory events | Postgres/SQLite service or embedded DB for this single-workspace CLI (user chose JSONL only), appending after `run_end`/overwriting failed artifacts, pickles or process-memory resume, event-only reconstruction | 0026 |
| Stringified-JSON arg coercion | strict validation first; on failure, string args that parse as JSON objects/arrays are coerced and re-validated; coerced keys recorded in trajectory `coerced_args` | schema aliases (`file`/`from`/`lines`) — weakens §3.9 strictness; prompt-only fix (hit ernie's capability ceiling) | user decision (option C) |
| Local GPU runtime | `--auto-select-model`/`SECREV_AUTO_SELECT_MODEL` (renamed from `--local`/`SECREV_LOCAL` to avoid collision with `--provider local`); local provider only, config error otherwise | keep `--local` (ambiguous next to `--provider local`), silently ignore the openrouter combo | 0017 |
| Local model/runtime | `qwen3:4b-instruct` + no-mmap custom `qwen3:4b-instruct-secrev` at 8k context; native `/api/chat` provider for local mode | default thinking `qwen3:4b` (cannot disable thinking; pollutes history), 16k context (fits but user chose 8k + compaction) | 0017/0019/0020 |
| Local Ollama runtime pin | `ollama/ollama:0.33.3` + `OLLAMA_LLM_LIBRARY=cuda_v12` by default in the managed container; future upgrades require explicit GPU validation | mutable `latest`/0.40.19 on this WSL2 GTX 1080 (GPU discovery/readiness failure), weakening strict GPU assertions | 0027 |
| Local plain-text finish recovery | `ollama-native` only: the entire plain-text response must be one valid finish payload; it is validated/dispatched through the normal finish path and marked `recovered_from_text=plain_text_json`; the original `llm_response` remains a no-tool-call text response | broad regex/embedded-JSON recovery, recovery for remote providers, increasing the malformed cap, silently rewriting the original response | 0028 |
| Context compaction | typed `update_state` every turn + one-shot mechanical checkpoint at 70%; invalid/missing summary at trigger stops `context_overflow` | separate summarizer call, mechanical-only fallback, unlimited compaction | 0020 |
| Assignment compliance | Deliver-before-ledger limits; nonblank quotes; explicit per-category coverage gaps; full per-attempt trajectory snapshots; actual HTTP streaming; complete-input reservations and conservative failed-call charges; fail-closed pricing; core-loop helper refactor | further provider/GPU expansion before repairing graded contracts; submitting unchanged with only disclosures | 0023 (user chose compliance first, then requested refactoring) |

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
make ollama       # Ollama in Docker: port 11434, pinned 0.33.3, GPU required, 8k context
make test         # pytest --llm=fake (default, deterministic)
make test-live    # pytest --llm=local -m live (Ollama on :11434, GPU evidence strict)
make test-openrouter  # pytest --llm=openrouter: vuln-flask-app integration test only, full payload diagnostics (fails loudly without OPENROUTER_API_KEY)
make test-gemini   # four native Gemini fixtures; $1 total accounting ceiling, free-tier account
make lint         # ruff check + ruff format --check
make schemas      # regenerate docs/schemas from secrev.models
make run WORKSPACE=… OUT=… BUDGET=… [PROVIDER=local|openrouter]
make docker-run WORKSPACE=… OUT=… BUDGET=…
make preflight-cost WORKSPACE=… PREFLIGHT_ARGS="--gpu-free-mib … [--json]"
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

- Compliance repair (2026-12-01, ADR-0023) supersedes the audit's xfail status below:
  all six regressions are ordinary passing tests. Core loop now calls named context,
  reservation/retry and response-accounting helpers. Output paths cannot resolve into
  the reviewed workspace. Unknown/failed/aborted paid usage retains its reservation;
  retries are re-clamped and independently logged. Catalog pricing fails closed.
- Current real sample: `samples/assignment-flask.*`, completed in 31.357 s, 7 model calls,
  18 tool calls, $0.00. All report evidence replays from delivered trajectory source;
  manual review and earlier attempts are documented in `samples/REVIEW.md`. New test
  checks JSON/Markdown equality and JSONL/final-event equality. Scripted samples are
  regenerated demos, not evidence of model reasoning. Pinned repository remains absent.
- Gemini and provider rotation remain accepted but unfinished; selecting them now fails
  explicitly. Do not describe them as operational or revive --llm=gemini docs prematurely.
- Paid reservation uses complete UTF-8 serialized request input plus framing allowance,
  independent of context chars/3. Cost on uncertain calls is a conservative upper bound,
  not an invoice. Client.post buffers even when JSON says stream=true; use send(stream=True).
- Prompt corrections improve but cannot guarantee semantic grounding. Live follow-up
  caught both an unconnected literal described as a framework key and an unsupported
  absence claim in not_checked; preserve original traces and review new samples manually.

- Assignment-source audit (2026-12-01): `tests/test_assignment_contracts.py` tracks six
  reproduced gaps with strict xfails (use `--runxfail` to expose them): ledger records
  content beyond the 8000-character delivered tool result; whitespace-only evidence
  normalizes to an empty match; finish can complete without reading any files or mapping
  attack surface; trajectory omits initial system instructions; paid input reservation
  excludes tool schemas; OpenAICompat `Client.post` buffers the response before the
  budget callback, so its apparent stream abort happens after network consumption.
- Assignment-source audit: existing OpenRouter sample includes an exploit payload
  (brief forbids payloads), unsupported advisory claims, and a session-forgery claim
  for a module-level SECRET_KEY never assigned to Flask config. Citation matching does
  not validate claim semantics. README's "fabrication is mechanically impossible" is
  overstated. Do not silently edit historical trajectory to make the sample look valid.
- Assignment-source audit: recorded task durations before this audit total 880 minutes
  (~14h40), inconsistent with README's ~8h. This is recorded estimates, not independent
  elapsed-time measurement. Correct the submission disclosure honestly; the brief's
  8-hour cap is explicit. GPU residency/utilization and multi-provider rotation are
  project goals, not assignment requirements. The supplied brief still lacks a pinned
  repository identifier. Gemini/rotation docs describe accepted but unwired behavior.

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
- GTX 1080 Docker GPU path requires NVIDIA container toolkit; cold CUDA/model loading is slow.
  `use_mmap=false` is essential: mmap model loading stalls in WSL2 GPU-PV, while no-mmap loads
  reach 100% VRAM residency and ~50 tok/s generation after warmup.
- Ollama/llama.cpp hard-enables prompt-cache state saving in tested versions; cache_prompt:false
  is ignored and multi-GB prompt_save operations can stall requests for tens of seconds.
- qwen3:4b thinking output is not disabled by think:false; use qwen3:4b-instruct for agent loops.
- Qwen3 4B/8B both use 36 layers × 8 KV heads × 128 head-dim: fp16 KV cache is 144 KiB/token,
  so 32k context needs 4.5 GiB KV before weights/runtime. Local GGUF blobs: 4B = 2,497,280,480 B,
  8B = 5,225,374,496 B.
- OpenRouter slug `baidu/ernie-5.5-flash-preview:free` verified present via `/api/v1/models`
  (2026-11-30); canonical dated sibling is `baidu/ernie-5.5-flash-preview-20261110`.
- Standalone `httpx.Response` (MockTransport) does not support `with resp:` — the provider
  stream consumer uses try/finally `resp.close()` instead; keep it that way.
- Qwen3 `qwen3:4b` is the thinking variant; `think:false` does not stop reasoning (it leaks
  into `content`). Use `qwen3:4b-instruct` for non-thinking local runs.
- ernie-5.5-flash double-encodes single nested objects as JSON strings in tool args
  but emits arrays of objects correctly — the asymmetry that motivated coercion.
- OpenRouter free tier: 20 req/min burst, 50 req/day ACCOUNT-WIDE (all free models;
  model fallback cannot escape it). A full 4-fixture integration pass spends ~40 of
  the 50. Daily reset at midnight UTC (`X-RateLimit-Reset` in the 429 body).
- OpenRouter caps the fallback `models` array at **3 entries** (longer → HTTP 400);
  request window is [primary, one rotating free model, openrouter/free], rotating per turn.
- Free `$0` models on OpenRouter include non-chat generators (google/lyria music models
  output text+audio) — discovery must require output modality exactly `["text"]`.
- llama.cpp/Ollama rejects pydantic tool schemas containing unresolved `$ref` after
  `$defs` removal; inline refs in `ToolSpec.schema`.
- Ollama 0.33.3 and 0.40.19 hard-enable llama.cpp prompt caching; `cache_prompt:false`
  is ignored. Cache saves can copy 0.9–1.8 GiB and take 30–50 s on WSL2 GPU-PV.
- No-mmap custom model (`use_mmap false`) is required for reliable GTX 1080 loading;
  warm load is ~3–5 s and `/api/ps` shows 100% VRAM residency.
- Linux/WSL `nvidia-smi` can hang during CUDA activity; prefer Windows
  `nvidia-smi.exe` when `/dev/dxg` exists.
- Qwen3 prompt growth can be ~2x the old `chars/3` estimate; project next prompt from
  the previous actual prompt token count plus new chars at ~2 chars/token.
- Quote grounding now ignores all whitespace; JSON indentation differences otherwise
  cause false ungrounded loops.
- Hardlinks with `nlink > 1` are content-redacted in reads and skipped in search; a live
  adversarial run read a hardlink to `/etc/passwd` under flag-only behavior.
- `rg` is not installed in this WSL; use the grep tool. `ruff` is not on PATH; use `uv run ruff`.
- Live local test command: `SECREV_BASE_URL=http://localhost:11435/v1 python3 -m pytest --llm=local -m live tests/test_integration.py -q`
  (11435 = the `ollama-gpu-test` container). `--llm=live` is invalid; choices are fake|local|openrouter.
- Live assertions: `run_end.outcome == completed` per fixture, plus ≤300 s wall time, ≥50% VRAM,
  ≥3 GPU-utilization samples ≥20%. Read per-fixture `run_end` from
  `/tmp/pytest-of-lihai/pytest-N/test_integration_fixture_*/out/report.trajectory.jsonl`; never trust a bare pass count.
- Ollama 0.33.3 llama-server runs with `--cache-ram 8192` (default prompt cache). Prompt-cache
  "update" steps reached 142–261 s with ~5.2 GiB cache state on the vuln fixture. No Ollama
  env var or request field was found that passes `--cache-ram 0` through to the runner.
- The orchestrator checks the 5-minute wall clock only between iterations, so a single stalled
  LLM call can overshoot the limit (observed 388 s).
- RetryPolicy (ADR-0011 / SPEC §3.8) is shared by all providers. Do not change its attempt count
  or caps to fit one local run; the user has already reverted one such hand-edit.
- OpenRouter `/api/v1/key` free-model daily usage is eventually consistent: a just-finished
  9-POST run showed only +3 immediately, then settled hours/minutes later. Use local generation
  POST count for the conservative in-run estimate and `/key` for the authoritative settled value.
- Strict OpenRouter upstream fallback providers can reject a later request when exact malformed
  streamed `tool_calls[].function.arguments` are replayed in history. Raw malformed arguments
  stay exact in trajectory; history wraps them in a valid `_malformed_arguments` object.
- Ollama 0.40.19 was separately validated on this WSL2 GTX 1080 host and failed before
  inference/readiness with GPU-discovery problems; do not treat `latest` as interchangeable with
  the pinned 0.33.3 image. The working managed container uses `OLLAMA_LLM_LIBRARY=cuda_v12`.
- `qwen3:4b-instruct` often performs normal tool calls but emits final finish JSON as plain text.
  This is a model-protocol failure. The approved local-only recovery is deliberately narrow and
  trajectory-visible; it must not be copied to remote providers or broadened to embedded JSON.

## 8. Task log

| Task | Status | Actual time | Notes |
| --- | --- | --- | --- |
| Assignment compliance repairs + core refactor (2026-12-01) | done | — | ADR-0023; six audit regressions fixed, additional retry/delivery/output/sample contracts, complete request snapshots, truthful docs and time disclosure; reviewed live fixture sample $0. Pinned repo remains unavailable; no new full GPU or Docker validation claimed. |
| Assignment-source requirements/test audit (2026-12-01) | done | — | Added six strict-xfail reproductions; expanded all four fixture integrations to verify attack-surface citations and successful source-call references. Implementation fixes remain outstanding; no new live-provider or Docker validation claimed. |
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
| Preflight cost estimator | done | ~0:25 | test-only CLI/module under `tests/tools/`; 7 integration tests; 90 total tests green |
| GPU VRAM report | done | ~0:15 | `docs/gpu-vram-report.md` + README; qwen3:4b fits GTX 1080 at 8k fp16 or 16k q8, not current 32k config |
| OpenRouter provider (ADR-0018) | done | ~0:50 | preset + free-only gate + reasoning passthrough; 124 tests green; live test not yet run against real API (needs OPENROUTER_API_KEY) |
| Mode alignment + SPEC sync | done | ~0:20 | ADR renumber 0017→0018 (collision with local-GPU ADR); `--local`→`--auto-select-model`, `SECREV_LOCAL`→`SECREV_AUTO_SELECT_MODEL`; openrouter+auto-select combo now a config error; SPEC §3.3/§5/§6 synced |
| .env fallback loading | done | ~0:10 | `config.load_dotenv_file` (hand-rolled, no dep); CLI + pytest conftest load cwd `.env` fallback-only (real env wins, CLI args win over both); `.env` gitignored |
| OpenRouter e2e + coercion + observability | done | ~0:45 | lenient stringified-JSON rescue in registry (strict-first, coerced keys in trajectory); tool_call/result sizes + retry reason/flag in trajectory; live run **completed** — full grounded 5-observation report in `samples/openrouter-vuln-flask.*`; gotcha: ernie-5.5-flash double-encodes single nested objects but handles arrays fine |
| Three-mode test axis | done | ~0:20 | `--llm=fake\|local\|openrouter`; integration suite runs in openrouter mode (no GPU assertions — local-only); `make test-openrouter` = 4 fixtures + smoke, **6 passed in 70s** incl. strict outcome==completed; fixed other session's broken `test-openrouter` make target |
| GPU feasibility + native provider | done | ~2:00 | NVIDIA toolkit installed; no-mmap qwen3:4b-instruct custom model; 100% VRAM; native provider; schema/ref + malformed-streak fixes |
| Typed state compaction | done | ~1:00 | ADR-0020; `update_state`, one-shot 70% checkpoint, dynamic context estimator, whitespace-insensitive quotes |
| Rate-limit retry hardening | done | ~0:20 | 429 without Retry-After backs off on per-minute scale (floor 5 s, 15 s×attempt toward cap); mid-stream SSE error objects (OpenRouter) detected → retryable ProviderError; SPEC §3.8 synced |
| Rate-limit quota fail-fast | done | ~0:20 | 429 with X-RateLimit-Reset beyond 120 s horizon → non-retryable, message names reset time; live test failures surface wait-for-reset guidance; gotcha: OpenRouter free tier is 50 req/day account-wide — a full integration pass spends ~40 |
| Free-model fallback chain (ADR-0021) | done | ~0:50 | `models`+`route:fallback` on default path; preferred env + discovery (6h cache) + catch-all; chain filtered against catalog (missing→drop+warn, paid→exit 2); startup pricing → BudgetTracker; served model in trajectory + report; explicit model runs alone; docs audit gaps closed (coercion §3 row, SPEC §3.9, ADR-0018 amendment) |
|   ↳ live smoke fixes | done | ~0:15 | OpenRouter caps the `models` array at **3 entries** (13-entry chain → HTTP 400) → request window is now [primary, one rotating free model, openrouter/free], rotating per LLM turn; discovery filter required output modality exactly `["text"]` (google/lyria music models output text+audio and slipped through); quota-dead smoke verified: clean chain, honest fail-fast with reset time |
| Provider modes + Gemini + rotation (ADR-0022) | paused | ~0:30 | decision records fully landed (ADR-0022 + amendments + SPEC §2/§3.3/§5/§6 + AGENTS + README + .env); code partial: rename/retry-revert/head-of-chain done, `gemini_native.py` written, google-genai 3.6.1 added; **pending: orchestrator gemini wiring + rotation loop + gemini tests + --llm=gemini axis + Makefile target** |
| README tool + Makefile usage docs | done | ~0:25 | Documented CLI/provider env knobs, all 11 agent tools and the evidence contract, Makefile test/live/setup/package targets, `PYTEST_ARGS` overrides, provider status, submission gaps, and `vuln-flask-app` e2e examples for local/OpenRouter/Gemini/Docker; verified `make help`, `make lint`, `make test` (225 passed, 1 skipped), and `git diff --check` |
| OpenRouter observability/quota + narrowed live target (ADR-0025) | done | ~1:30 | Full-payload opt-in logs, generation POST counters, structured 429 metadata, `/key` start/end quota events with local-count estimate, vuln-only `make test-openrouter`; fixed quota-start constructor reset and malformed-argument history replay found by live runs; offline `make test` 238 passed/1 skipped, lint and diff checks clean; live rerun intentionally stopped because free quota settled at 48/50 used |
| vuln-flask-app local GPU integration (ADR-0027/0028) | done | ~1:00 | Exact narrowed `make test-live` passed in 107.33 s: outcome completed, 24 iterations/LLM calls, 0 retries, 100% VRAM residency, 149/159 GPU-utilization samples >=20% (max 100%). Runtime pinned to Ollama 0.33.3+cuda_v12; narrow plain-text finish recovery approved and trajectory-marked. Offline `make test` 241 passed/1 skipped, `make lint` clean. Caveat: pass validates runtime/protocol/loop, not report depth (0 observations, 1 entry point, explicit trust-boundary gap). |
 decision records landed first (user order); SECREV_PROVIDER→SECREV_PROVIDER_MODE rename; GeminiProvider (native google-genai); SECREV_PROVIDER_ROTATION failover continuing the run; explicit=head-of-chain; retry hand-edit reverted to ADR-0011 spec per user |

## 9. Handoff: local GPU integration (state at end of session 2026-11-30)

> **Superseded by §17.** The plain-text finish recovery was later user-approved in narrowed form;
> the RetryPolicy relaxation described below was not kept; Ollama 0.40.19 was validated and failed
> in this environment. Keep the rest of this section only as historical diagnostic context.

### Verified
- GPU path works: GTX 1080 via Docker (NVIDIA toolkit 1.20.2, `--gpus all`).
  `qwen3:4b-instruct-secrev` (8k, `use_mmap false`) → 100% VRAM, ~45–50 tok/s, warm load ~5 s.
- Strict live run (last full pass): `adversarial-repo`, `boring-lib`, `node-express-api` completed
  under the strict assertions (in separate runs). `vuln-flask-app` did not.
- Fake suite was green (144 passed, 1 skipped) before the last patches below. Not rerun since.

### Uncommitted changes that need a decision
1. `secrev/orchestrator.py` `_recover_tool_call_from_text`: promotes a plain-text
   `{"name":"finish",...}` into a real finish call. This hides a model-protocol failure. Workaround.
2. `secrev/orchestrator.py`: `RetryPolicy(max_attempts=2, base_s=0.5, cap_s=2.0)` and
   `tests/test_orchestrator.py` expectation 4 → 1 retry. **This violates ADR-0011/SPEC §3.8 and
   the earlier user revert.** Recommend reverting it before anything else.
3. `secrev/tools/record_tools.py` ungrounded message and `secrev/prompts.py` nudges: "decoded
   quote, no added backslashes" and "plain-text JSON is not a tool call". Keep if the tests pass.
4. `tests/tools/test_preflight_cost.py` golden values (2676 chars / 3753 tokens). Brittle; update
   whenever the prompt changes.

### Open problems
- `vuln-flask-app` fails. Trace of the last run: prompt-cache update of 142–261 s stalls the loop,
  wall clock hits 388 s, and the run ends `timeout`. Earlier attempts also failed on context
  overflow, malformed output (tool JSON in text, escaped quotes), and an `internal_error` (fixed).
- The wall-clock check only runs between iterations (see §7).
- Ollama is 0.33.3 in the test container. Remote `latest` is 0.40.19, not validated.
- README and §3 previously said the GPU path was validated. That was overstated; README is corrected.
- Worktree also contains other in-progress work (ADR-0021/0022, provider modes, Gemini). Not part of
  the GPU task; do not revert it.

### Options (user decides)
- **A.** Run `llama-server` directly with `--cache-ram 0` for local mode, keeping the same model and GPU checks.
- **B.** Upgrade the container to 0.40.19 and rerun the strict suite.
- **C.** Loosen the target: accept `completed` or an honest `degraded` on the time limit and report measured numbers.
- **D.** Revert the RetryPolicy change and the recovery parser (items 1–2 above). Fix wall-clock
  enforcement inside the LLM call. Then try A.

Recommendation: D first, then A. Then correct any remaining claims to match measurements.

### Commands
- Live: `SECREV_BASE_URL=http://localhost:11435/v1 python3 -m pytest --llm=local -m live tests/test_integration.py -q`
- Fake: `python3 -m pytest --llm=fake -q`; lint: `uv run ruff check secrev tests`
- Container: `ollama-gpu-test` on 11435; model `qwen3:4b-instruct-secrev`.

## 10. Final compliance validation (2026-12-01)

- Supersedes the historical fake-suite status in §9: project Python 3.12.13,
  `pytest --llm=fake -ra`: **181 passed, 1 skipped** (OpenRouter-only live test).
  Ruff check, format check (94 files), and `git diff --check` passed.
- The suite includes schema drift and saved live-artifact validation: JSON/Markdown
  consistency, finalized trajectory/JSONL agreement, and replayed citation grounding.
- Recommended real sample: `samples/assignment-flask.*`; completed in 31.357 s,
  7 model calls, 18 tool calls, no rejected calls/retries, $0. See `samples/REVIEW.md`
  for manual review and limitations of the retained earlier attempts.
- No fresh Docker or strict local GPU suite was run in this compliance pass. The pinned
  assignment repository is still unspecified, and the historical eight-hour cap was exceeded.

## 11. Gemini test target implementation (2026-12-01)

- `make test-gemini` / `pytest --llm=gemini tests/test_integration.py` now exercise
  native Gemini through the orchestrator on all four fixtures. CLI env/model/pricing
  resolution is reused; missing `GEMINI_API_KEY` fails. No GPU requirements.
- ADR-0022 Gemini wiring and offline SDK contracts are implemented; provider rotation
  remains pending and explicitly rejected. Preserve the accepted model/SDK choice.
- Native tool results resolve call IDs to function names; signature-bearing model parts
  survive JSON trajectory/history roundtrips; thinking usage is counted. Tool/thought/text
  output is metered, streams close on abort/error, truncated streams fail for retry.
- User supplied a free-tier Gemini key. The first network run returned 404: the
  accepted `gemini-2.5-flash` is unavailable to new users, despite appearing in the
  model catalog. API recommends `gemini-3.8-flash`; default change awaits user choice.
- User requested a $1 maximum. Make run defaults to $1; Gemini integration suite
  splits $1 into $0.25 per fixture and requires positive accounting rates even for
  free-tier keys. No paid fallback or billing changes. SDK retries disabled so each
  real retry goes through the orchestrator’s reservation.
- Final offline validation for Gemini target/budget follow-up: Python 3.12,
  200 passed, 1 OpenRouter-only live test skipped; Ruff lint/format and diff checks pass.
  Live `make test-gemini` reached the API but all four fixtures failed at the model
  availability gate (404); no completed Gemini run is claimed.

## 12. Approved Gemini default (2026-12-01)

- User explicitly approved `gemini-3.8-flash` after 2.5 returned 404. ADR-0024
  supersedes the default model in ADR-0022 and the pending decision in §11.
- Default model uses conservative $1.50/$7.50 per-million input/output-token
  accounting (January 2027 announced rates); actual free-tier billing is expected
  to be $0. Suite ceiling remains $1 total; no paid fallback.

- Gemini 3.8 live attempts exposed a missing synthetic initial user turn in history;
  fixed replay and added a regression. Retried suite ($0.75 total allowance) encountered
  repeated Google 503 high-demand errors; first fixture finalized provider_failure,
  second was interrupted after prolonged retry latency. No full live pass claimed.
- User correctly questioned failed-request costs. Google explicitly documents HTTP
  4xx/5xx as unbilled (still count against quota). ProviderError now carries optional
  billable status; Gemini SDK HTTP rejections before chunks release reservations.
  Unknown transport/stream failures retain the upper bound. Other providers unchanged.
- Final offline validation: 214 passed, 1 skipped; lint, formatting and diff checks pass.
  Historical failed-run trajectories retain their original conservative accounting.

## 13. Verbose Makefile tests (2026-12-01)

- All four pytest Make targets share `PYTEST_ARGS`: clear the project quiet addopts,
  use `-vv`, disable capture, and show live INFO logs. `PYTHONUNBUFFERED=1` flushes
  Python output promptly. Override with `make test PYTEST_ARGS="..."` if needed.
- Existing running pytest processes keep their original settings; restart the target
  to use these flags. Verbosity displays emitted logs, not per-token progress.

## 14. User terminal run diagnosis (2026-12-01)

- Matched terminal's 4 failures / 454.10 s to `/tmp/pytest-of-lihai/pytest-210`.
  Gemini requests/retries: adversarial 5/4, boring 9/7, node 5/4, Flask 5/4.
  Total 24 requests, 19 retries, one successful response (boring first iteration).
- Google 429 details explicitly name 20 requests/day/project/model free-tier quota,
  with RetryInfo around 19,600–19,860 seconds; 503 high-demand errors also occur.
  Gemini currently does not parse that RetryInfo, so short retries waste quota/time
  after known daily exhaustion. Recommend terminal daily-quota classification.
- Initial system prompt 3,952 chars; 11 tools; serialized interchange messages+tools
  13,389 chars. Google measured 3,372 prompt tokens on the successful initial request.
  Budget `est_prompt_tokens` 16,043 is a byte-based upper bound, not tokenizer output.
  Boring second turn: 15,607 serialized chars, bound 18,645, no returned actual usage.
- All stops were provider_failure, not context overflow or dollar exhaustion.
  Accounting total $0.006213 for the one successful response; rejected calls $0.

## 15. Strict local GPU integration and progress logs (2026-12-01)

- User chose assignment compliance plus strict GPU goals, with this session focused on
  local integration. Keep all four completed outcomes, 300s per fixture, >=50% VRAM
  residency and >=3 utilization samples >=20%; no thresholds or retry policy were relaxed.
- `make test-live-existing OLLAMA_API_ROOT=http://localhost:11435` now supports an
  existing endpoint without replacing containers/models. Setup and pytest share endpoint,
  model (`qwen3:4b-instruct-secrev`) and 8k context. Readiness/warm-up precede fixture timing.
  Managed setup remains on 11434 and refuses conflicting endpoint/model settings.
- Added timestamped CLI INFO logs before model requests, GPU planning, tools, retry waits,
  compaction and artifact writes; completion logs include elapsed times. Ollama logs
  response-header/first-chunk milestones. Setup logs readiness every ~15s and announces
  downloads/model creation/warm-up. Progress logs omit source/prompt/credential payloads.
- Four reproduced native-stream regressions fixed: missing done, invalid JSON, streamed
  error objects and tool-only abort metering. Incomplete streams cannot dispatch actions.
  Integration verifies exact delivered citation ranges, full tool results for escape markers,
  Markdown/JSON and JSONL/final trajectory equality; local runs save gpu-metrics.json.
- Live diagnostic on original 0.33.3 `ollama-gpu-test` (11435) stalled in GPU discovery/model
  startup before any response; interrupted after 236.20s. Trace remains at pytest-214.
  Restart did not promptly restore readiness. This is not a completed fixture or pass.
- User approved testing the already-installed latest image separately. Created
  `secrev-ollama-validation` on loopback port 11436 with the existing model volume, GPU,
  8192 context and 15m load timeout; image ID 7e8c7ba387b1. Its 300s readiness check failed
  before inference with reset connections and no startup logs. Version was not obtained.
  Original container is preserved but stopped to avoid competing GPU loads; new container
  is left running. User declined the terminating SIGQUIT stack-dump diagnostic; do not
  perform it without renewed authorization. No Docker/WSL host reset was attempted.
- Strict GPU integration remains unverified in this pass. Final offline validation:
  225 passed, 1 OpenRouter-only test skipped; Ruff lint, format (98 files), shell syntax
  and diff checks passed. No live inference succeeded in this session.

## 16. OpenRouter observability, quota visibility, and narrowed live target (2026-12-01)

- User requested full LLM interaction logs, authoritative OpenRouter 50/day visibility,
  and a temporarily narrowed live target. Accepted ADR-0025: opt-in full payload logging
  (`--log-llm-payloads` / `SECREV_LOG_LLM_PAYLOADS=1`), local generation POST counting,
  and `GET /api/v1/key` quota probes at run start/end.
- Provider transport now logs dispatch/response-header/first-chunk milestones with
  process/provider generation numbers and prompt hash. `/models` and `/key` are metadata
  calls and are not counted as generation POSTs. OpenRouter 429 metadata (limit,
  remaining, reset, `limit_source`) is parsed into `ProviderError.metadata`, logged, and
  persisted in retry/failure trajectory events.
- Orchestrator logs now include run id, trajectory seq, provider/model/fallback context,
  token/reservation/budget context, served model, tool names, cost, and cumulative calls.
  Full request/response payload logging is off by default and redacts the configured API
  key; repository source/model output is intentionally not redacted in diagnostic mode.
- `make test-openrouter` now runs only
  `tests/test_integration.py::test_integration_fixture[vuln-flask-app]`, enables payload
  diagnostics, and excludes the OpenRouter smoke test to conserve free-tier quota.
- Live validation evidence: the first narrowed live run completed the agent review but exposed
  that `openrouter_quota` was missing from the trajectory schema; the event type and generated
  schema were fixed. The second live run no longer crashed on quota events and showed detailed
  payload/transport logs. It ended as `provider_failure` after upstream fallback rate limiting
  routed history with model-generated malformed tool arguments to a stricter provider; history
  replay is now sanitized offline while raw arguments remain exact in trajectory.
- The second live run also exposed an implementation bug: constructor initialization reset the
  startup quota after `_setup_openrouter`, so the start event/estimate were missing. That is fixed
  and regression-tested offline. `/key` showed start 40/50 used, immediate end 43/50 despite 9 local
  generation POSTs, then later settled at 48/50 used (2 remaining). This demonstrates endpoint lag;
  the run now logs local-count-derived estimated used/remaining values.
- Final offline validation: `make test` 238 passed, 1 skipped; `make lint` clean;
  `git diff --check` clean. No further live rerun was attempted because only 2 free-tier requests
  remained for the UTC day.

## 17. vuln-flask-app local GPU pass and runtime pin (2026-12-01)

- User asked to loop on the single `vuln-flask-app` local integration test until it worked.
  Two implementation decisions were explicitly approved/recorded: ADR-0027 pins the managed
  runtime to Ollama 0.33.3 with `OLLAMA_LLM_LIBRARY=cuda_v12`; ADR-0028 permits only the narrow,
  trajectory-visible plain-text finish recovery for `ollama-native`.
- Exact validation command:
  `make test-live PYTEST_ARGS='-o addopts= -vv --capture=no --log-cli-level=INFO -k vuln-flask-app --basetemp=/tmp/secrev-live-vuln-makefinal'`
- Result: **1 passed in 107.33 s**. The run itself completed in about 107 s, within the strict
  300 s fixture budget: outcome `completed`, 24 iterations/LLM calls, 24 tool calls, 2 rejected
  tool calls, 0 retries, one context compaction, cost $0. GPU evidence: model resident 100%
  (3693.9 MiB VRAM), 159 utilization samples, 149 samples >=20%, max 100%.
- The model emitted finish as plain-text JSON twice. Iteration 22 was recovered but rejected by
  the ordinary finish validator as `incomplete_coverage`; iteration 24 was recovered and accepted.
  Both `tool_call` events carry `recovered_from_text: plain_text_json`; their corresponding
  `llm_response` events remain text/no-tool-call responses. This is the intended audit trail.
- Artifacts: `/tmp/secrev-live-vuln-makefinal/test_integration_fixture_vuln_0/out/`.
- Important scope caveat: this pass validates the local GPU runtime, strict assertions, grounded
  tool loop, and finish recovery. It is **not** evidence of a deep security review: the final
  report has 0 observations, only 1 recorded entry point, and no trust-boundary records (the
  coverage gap is explicit). Treat semantic completeness/report quality as separate future work.
- Offline validation after the live pass: `make test` **241 passed, 1 skipped**; `make lint`
  clean. The skipped test is the OpenRouter-only live test under the fake default.

## 18. JSONL checkpoints and linked resume attempts (2026-12-01)

- User explicitly chose JSONL checkpoint files only, linked new resume attempts, and exact
  snapshots plus an event-sourced verifier (ADR-0026). Do not substitute Postgres/SQLite,
  append after `run_end`, overwrite failed artifacts, or use Python pickles/process memory.
- Implemented `<stem>.checkpoint.jsonl` on every run: one complete validated snapshot per
  completed iteration containing messages, incremental records, exact ledger state, budget
  spent, counters, compaction/context state, provider fallback/generation state, original
  OpenRouter chain-start quota, and a compatibility fingerprint. Trajectory `checkpoint`
  events are emitted/fsynced before checkpoint lines so durable lines have lineage.
- `--resume-from`/`SECREV_RESUME_FROM` loads the latest checkpoint, requires the companion
  trajectory JSONL, copies the state-relevant trajectory prefix into a new artifact set (so
  old evidence refs resolve), restores fresh objects, emits `resume`, and records
  `run_metadata.resumed_from`. Compatibility covers workspace/provider/model/base URL/
  sampling settings/limits/prices/budget/system-prompt hash. Completed/incompatible/corrupt
  checkpoints fail before inference/output creation.
- Recorded post-checkpoint `llm_response` events are not copied as state but are added back
  to the resumed provider generation count because those POSTs may have consumed quota.
  A crash after dispatch but before a response event cannot be counted.
- Filesystem tool results now include structured delivered-line/seen-file metadata;
  `secrev.checkpoint_verify` reconstructs messages, records, ledger, state summary, token
  totals, counters, and budget/cost consistency from trajectory events. Integration tests
  verify checkpoints for every fixture; resume tests cover fresh-object recovery, exact
  report-content equivalence apart from sequence refs, original-artifact immutability,
  post-compaction resume, rehashed tampering, CLI/env parsing, and OpenRouter chain quota.
- Offline validation after implementation: `make test` **251 passed, 1 skipped**; schema
  drift passes with generated `checkpoint.schema.json`. No live OpenRouter rerun was
  attempted, preserving free-tier quota.

## Documentation alignment review (2026-12-01)

- README is the concise entry point; detailed former README content is preserved in
  `docs/usage.md`. `docs/diagrams.md` is the overview; all prior detailed diagrams are
  retained in `docs/architecture-reference.md`. `docs/diagrams-new.md` is historical.
- CLI `--out` and `--resume-from` take suffix-free directories with fixed `report.*`
  names; internal config retains a report path. `make docker-run` still passes a `.md`
  path and is incompatible; `clean-tests` still targets legacy `samples/run.*` files.
  These are documented gaps, not repaired in this documentation-only task.
- Gemini is wired in the current checkout, superseding earlier unfinished-provider
  statements. Rotation remains rejected. Unknown-model CLI zero pricing only warns;
  avoid blanket fail-closed claims. Confirmed unbilled errors release reservations.
- Personal reflection, total hours/API spend and missing pinned-repository confirmation
  were requested from the author; submission/reflection drafts are labeled accordingly.
- See `docs/documentation-review.md` for evidence, preservation and remaining review items.
- Validation: offline assignment-contract and checkpoint/resume tests passed; CLI help,
  local documentation links/anchors, fence balance and diff whitespace checked. Mermaid
  was not graphically rendered; no live-provider/Docker/full-suite result is claimed.

## Author reflection draft (2026-12-01)

- Author reports surprise at the time required for AI-assisted initial specifications
  and parallel local/OpenRouter testing; chose OpenRouter as faster and more stable
  in their testing. Updated `docs/reflection.md` around that account.
- Inspected five commits and their messages; history supplies technical examples, not
  proof of focused hours or subjective experience. Prior reflection retained in
  `docs/reflection-notes.md` as unconfirmed drafting material. Proposed next-time lesson
  awaits author approval; total hours/spend and pinned repository remain unanswered.
- Documentation-only change; checked whitespace and reflection length. No runtime tests needed.

## Full documentation restored after author review (2026-12-01)

- Author rejected shortening the main README/diagrams at the expense of visible detail.
  Full operational README content is restored, with contents navigation, requirement
  mapping, and component/execution flowcharts. All 11 detailed diagrams and explanatory
  notes are restored to `docs/diagrams.md`, with a section reading guide.
- Short alternatives live in `docs/quick-start.md` and `docs/architecture-overview.md`.
  `docs/usage.md` and `docs/architecture-reference.md` retain compatible section links.
  This supersedes the earlier layout decision; preserve rich diagrams and explanations.
- Documentation-only: local links/anchors, Mermaid block preservation and whitespace
  checked; no runtime code changed or live-provider validation claimed.

## Docker output target correction (2026-12-01)

- User requested fixing `make docker-run` before preparing the final commit message.
  Target now creates `OUT`, mounts that directory at `/out`, and passes `--out /out`;
  workspace remains mounted read-only. README and quick-start commands reflect this.
- Verified Make dry-run plus real recipe execution against a Docker argument-capture
  stub and CLI config artifact mapping. All five artifacts resolve inside `OUT`.
  Whitespace check passed; no real Docker/model run claimed. Legacy sample cleanup
  remains a separate documented gap. No commit or staging performed.

## Commit-message coverage check (2026-12-01)

- Compared staged, unstaged and untracked files with the proposed message. Expanded
  scope to include directory-based CLI output, error-driven OpenRouter fallback,
  configured/served-model logging, test artifact locations/cleanup, generated schemas,
  Gemini test adaptations and editor settings. New documentation files remain untracked;
  scratch `out/` is not part of the proposed submission commit. No staging/commit performed.

## Final commit preparation (2026-12-01)

- User authorized committing and pushing the reviewed working tree on `main`.
  Include tracked changes and companion documentation; exclude scratch `out/` artifacts.
- Pre-commit validation: full offline pytest suite passed (255 passed, 1 skipped),
  Ruff check and format check passed (115 files), and diff whitespace check passed.

## Author-led submission reflection (2026-12-01)

- Created `SUBMISSION_REFLECTION.md` as the combined submission summary and personal
  reflection, based on the author's answers and inspected commit history. Covers original
  plan, completed work, remaining priorities, trade-offs, and a short personal reflection.
- Author confirms parallel local/free-hosted exploration, OpenRouter as the practical
  submission route, retry-driven quota pressure, and $0 actual OpenRouter API spending.
  Work began Saturday night, mostly developed Monday, aligned Tuesday; numerical focused
  hours remain unconfirmed. Do not infer hours from commits or extend OpenRouter cost
  confirmation to all providers or coding-assistant subscriptions.
- Read Lenovo Gmail thread `1a20dc34d440b909`: original email explicitly allows extra
  time beyond eight hours and a repository of the candidate's choice. This supersedes
  earlier interpretations of a mandatory eight-hour cap/missing pinned repository for
  this submission. Latest email requests original plan, completed/unfinished work, and
  decisions/trade-offs/limitations. Older documents still contain the earlier interpretation.
- Current saved sample COST file confirms four LLM calls; historical summaries have
  different counts. Latest commit records 255 offline tests passed, one skipped;
  no tests or live runs were rerun for this prose-only task.

## Approved reflection time estimate (2026-12-01)

- Author approved approximately 16 focused hours: 2 Saturday night for requirements
  and planning, 10 Monday for implementation/integration testing, 4 Tuesday for
  diagnosis and final alignment. Retrospective estimate, not tracked time; excludes
  unattended test/model waiting. Supersedes the unconfirmed-hours note above.
- Updated `SUBMISSION_REFLECTION.md`; documentation-only whitespace check passed.

## Submission commit message and email preparation (2026-12-01)

- Prepared a documentation commit message scoped to `SUBMISSION_REFLECTION.md` and
  `AGENTS.md`; scratch `out/` excluded. No staging, commit, push, or email send performed.
- Prepared an in-chat reply to Ziv covering original plan, completed/unfinished work,
  trade-offs, approved ~16-hour estimate, OpenRouter model and $0 OpenRouter cost.
  Repository URL comes from origin; recipient access and publication of the new
  reflection have not been verified. Publish the reflection before sending its link.

## Reflection publication and Gmail reply (2026-12-01)

- Author authorized committing/pushing the reflection and creating an unsent Gmail
  reply to Ziv. Commit scope is `SUBMISSION_REFLECTION.md` and this log; excludes `out/`.
- Reply covers all four latest-email status questions and original submission details:
  repository/deliverables, approximate hours, provider/model, and cost. Links directly
  to the combined reflection and distinguishes offline tests from live validation.
- Documentation whitespace checked; no new runtime test claims. Email sending is not
  authorized by this request. Recipient repository access remains unverified.
