# Extension memo — two lifecycle stages

The reusable core is the provider protocol, bounded loop, tool registry, budget/retry
policy, trajectory and delivered-source ledger. New tools can be registered without
rewriting the loop. New report types are **not** plug-and-play today: `_build_report`,
`Records`, coverage validation and Markdown rendering are specific to security review.
Before adding another stage, extract those into a stage adapter with explicit completion
rules. That is a contained refactor, not an already-implemented platform interface.

## Scanner triage

**Fixed:** provider abstraction, reservation before every attempt, retry/caps, trajectory,
read-only code tools and evidence verification.

**Changed:** a `read_scanner_output(format: sarif|sast|sca)` tool reads candidates as
untrusted input; scanner assertions themselves are not source evidence. The prompt asks
for deduplication and evidence-based triage, not repository exploration. A `TriageReport`
contains candidate IDs, dedup groups and verdicts. Completion means every candidate has
a verdict or an explicit unresolved status, or the budget stops the run.

```python
record_verdict(finding_id: str,
               verdict: Literal["supported", "unsupported", "needs_human"],
               confidence: Literal["low", "medium", "high"],
               rationale: str, evidence: Evidence) -> Ack
```

**Human gate:** a human approves suppressions and remediation priority. A matching quote
cannot establish that a scanner finding is a false positive; ambiguous reachability or
missing deployment context must remain unresolved. Deduplication is a model judgment,
not a proven equivalence relation.

## Security review preparation

**Fixed:** the same operational core and source-reading boundary. Existing inventory
records supply much of the evidence package.

**Changed:** a `ReviewPackage` holds candidate data flows, authentication mapping and open
questions. Add `cross_reference(symbol: str)` to return source locations through Workspace
and the same delivered-evidence ledger. Prompts target a human reviewer. Completion checks
whether entry points, authentication, secret handling and unresolved flows are addressed;
it does not depend on finding count.

```python
record_candidate_flow(source: Evidence, sink: Evidence,
                      transforms: list[str], unresolved: list[str]) -> Ack
record_open_question(question: str, why_unresolved: str,
                     partial_evidence: list[Evidence]) -> Ack
```

**Human gate:** the reviewer confirms reachability, runtime controls and priorities.
Static source/sink citations do not prove an executable path. Open questions are useful
outputs, not failures to hide.

Secure code generation would require a larger change: a write-capable sandbox with
snapshot/rollback, a proposed-diff representation and human approval before applying it.
The present read-only Workspace cannot provide that boundary; claiming otherwise would
misrepresent the design.
