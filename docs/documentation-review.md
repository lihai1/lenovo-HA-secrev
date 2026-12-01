# Documentation alignment review — 2026-12-01

## Updated layout after author review

The author requested the full diagrams and README guidance back in their established
locations. `README.md` now retains the detailed operations, tool reference, examples,
trade-offs and requirement mapping, with contents links and two overview flowcharts.
`diagrams.md` again contains all 11 detailed diagrams and their notes, with a reading guide.
`quick-start.md` and `architecture-overview.md` provide optional shorter reading paths.
`usage.md` and `architecture-reference.md` retain section links to the restored material.
The reorganization descriptions below record the earlier draft and are superseded by
this layout; the implementation findings remain applicable.

Scope: compare the current checkout with `assignment.txt`, SPEC, README, diagrams,
submission note and reflection. This is a documentation review, not fresh live-provider
certification or a claim that all assignment constraints were met.

## Findings and disposition

| Finding | Evidence | Disposition |
| --- | --- | --- |
| README mixed output directories with filename stems | `cli.parse_args`, `config.build_config`, `output_paths` | Commands and artifact descriptions now use directories; internal report-path convention remains documented. |
| Docker Make target still passes a `.md` path rejected by CLI | `Makefile: docker-run`; suffix check in `build_config` | Fixed after author request: creates and mounts `OUT` itself, passes `--out /out`, and retains the read-only workspace mount. |
| Cleanup targets legacy sample files rather than current default output directory | `Makefile: clean-tests`, `OUT=./samples/run` | Usage reference explicitly describes the limitation. |
| Gemini status was inconsistent across historical/current docs | `Orchestrator.__init__`, `GeminiProvider`, config and tests | Current docs say implemented, live validation incomplete; historical records retained. |
| Unknown-model Gemini CLI prices may remain zero | Constructor warns; live test pricing checks reject zero | Explicit gap in README; do not claim universal fail-closed paid accounting. |
| Failed-call budget prose omitted confirmed-unbilled exception | `Orchestrator._chat` | README/reference now distinguish confirmed unbilled rejections from uncertain usage. |
| Plan still said local runtime validation was blocked | AGENTS §17 records narrowed strict Flask success | Current plan status corrected; no full four-fixture pass inferred. |
| Two long architecture documents competed for authority | `diagrams.md`, `diagrams-new.md` | Concise overview plus preserved detailed reference; old proposal clearly historical. |
| Hours, personal experience and total spend are not established by source inspection | Reflection and submission note; task estimates | Author questions pending. Existing prose retained and marked draft. |
| Assignment cap exceeded and pinned sample unavailable | Assignment, task log and sample review | Kept prominent; fixture sample is not represented as satisfying the missing pinned deliverable. |

## Information preservation

The previous README's detailed content is retained in `usage.md`, with corrected links,
commands and status. The previous `diagrams.md` is retained in `architecture-reference.md`,
with navigation and corrected output labels. The proposal, ADRs, sample artifacts and
personal reflection text remain available. No historical trajectory was rewritten.

The one-page extension memo retains both requested stages, concrete tool signatures,
fixed/changed components, human gates and the limitation of stage-specific report assembly.
The reflection remains short; its first-person claims need the author's confirmation.
No license, public release, new architecture decision or final commit is inferred.

## Review before submission

Confirm the reflection, total focused hours, total API spend and whether the pinned
repository was supplied elsewhere. Then replace the draft submission note with the brief's
requested one-line disclosure. The Docker Make target is now repaired; the legacy sample cleanup mismatch remains. The assignment requests a private repo
or archive; public licensing/publication is a separate owner decision.

## Validation performed

- CLI help checked against the documented directory-based options.
- Offline assignment-contract and checkpoint/resume tests passed.
- Local Markdown file links, overview/reference heading links and code-fence balance checked.
- `git diff --check` passed. Mermaid source was inspected, but no graphical renderer
  was available in this review; rendered layout remains a visual review item.
- No live API calls, Docker runs or full-suite validation were performed for this
  documentation-only change. Existing unrelated code/test edits were preserved.
