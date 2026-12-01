"""render_markdown — a pure function of validated JSON (SPEC §3.10).

No prose appears in the Markdown that is not in the JSON.
"""

from __future__ import annotations

from .models import Report


def _cite(file_path: str, start: int, end: int) -> str:
    return f"`{file_path}:{start}-{end}`"


def render_markdown(report: Report) -> str:
    md: list[str] = []
    md.append("# Security review report\n")
    rm = report.run_metadata
    md.append(
        f"*Run `{rm.run_id}` — provider `{rm.provider}`, model `{rm.model}`, "
        f"{rm.iterations} iterations, cost ${rm.cost_usd:.4f} of ${rm.budget_usd:.2f} budget, "
        f"outcome: **{rm.outcome}**" + (f" ({rm.stop_detail})" if rm.stop_detail else "") + "*\n"
    )
    if rm.served_models and rm.served_models != [rm.model]:
        md.append(f"*Served models (fallback reroute): {', '.join(rm.served_models)}*\n")

    md.append("## Project profile\n")
    p = report.project_profile
    if p:
        md.append(f"- **Languages:** {', '.join(p.languages)}")
        if p.frameworks:
            md.append(f"- **Frameworks:** {', '.join(p.frameworks)}")
        md.append(f"- **How it runs:** {p.how_it_runs}")
        md.append(f"- **Evidence:** {'; '.join(_cite(e.file_path, e.line_start, e.line_end) for e in p.evidence)}\n")
    else:
        md.append("*Not recorded (run stopped before the profile was captured).*\n")

    a = report.attack_surface
    md.append("## Attack surface\n")
    if a.entry_points:
        md.append("### Entry points\n")
        for ep in a.entry_points:
            cite = _cite(ep.evidence.file_path, ep.evidence.line_start, ep.evidence.line_end)
            md.append(f"- **[{ep.kind}]** {ep.description} — {cite}")
        md.append("")
    else:
        md.append("*No entry points recorded.*\n")
    if a.trust_boundaries:
        md.append("### Trust boundaries\n")
        for tb in a.trust_boundaries:
            md.append(
                f"- {tb.description} — {_cite(tb.evidence.file_path, tb.evidence.line_start, tb.evidence.line_end)}"
            )
        md.append("")
    if a.secrets_handling:
        s = a.secrets_handling
        md.append("### Secrets handling\n")
        md.append(f"{s.summary}")
        md.append(f"  - Evidence: {'; '.join(_cite(e.file_path, e.line_start, e.line_end) for e in s.evidence)}\n")
    if a.dependency_posture:
        d = a.dependency_posture
        md.append("### Dependency posture\n")
        md.append(f"Manifests: {', '.join(f'`{m}`' for m in d.manifest_files)}")
        md.append(f"{d.summary}\n")

    md.append("## Observations\n")
    if report.observations:
        for o in report.observations:
            md.append(f"### {o.id}: {o.title} (confidence: {o.confidence})\n")
            md.append(f"{o.rationale}\n")
            md.append(f"- Evidence: {_cite(o.evidence.file_path, o.evidence.line_start, o.evidence.line_end)}")
            md.append(f"- Quote: `{o.evidence.quote}`")
            md.append(f"- Trajectory refs: seq {o.trajectory_refs}\n")
    else:
        md.append("*No observations recorded.*\n")

    c = report.coverage_notes
    md.append("## Coverage\n")
    md.append(f"*Coverage source: {c.source}.*\n")
    if c.summary:
        md.append(f"{c.summary}\n")
    if c.checked:
        md.append("**Checked:**")
        md.extend(f"- {item}" for item in c.checked)
        md.append("")
    if c.not_checked:
        md.append("**Not checked:**")
        md.extend(f"- {item}" for item in c.not_checked)
        md.append("")
    if c.statement:
        md.append(f"{c.statement}\n")
    if c.coverage_gaps:
        md.append("**Unknown or not applicable:**")
        md.extend(f"- {category}: {reason}" for category, reason in c.coverage_gaps.items())
        md.append("")
    if c.files_read:
        md.append("**Files read (from the groundedness ledger):**")
        md.extend(f"- `{f['file_path']}` lines {', '.join(f'{a}-{b}' for a, b in f['ranges'])}" for f in c.files_read)
        md.append("")
    return "\n".join(md)
