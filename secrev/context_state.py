"""Mechanical state checkpoint for bounded context compaction (ADR-0020).

The checkpoint is deterministic working memory, not report evidence. Report evidence
continues to be verified by GroundednessLedger from actual read/search results.
"""

from __future__ import annotations

from .ledger import GroundednessLedger
from .models import Records, StateSummary

_MAX_LIST_ITEMS = 40
_MAX_TEXT = 240


def _clip(text: str, limit: int = _MAX_TEXT) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _items(values: list[str], label: str) -> list[str]:
    if not values:
        return [f"{label}: none"]
    shown = [_clip(str(v)) for v in values[:_MAX_LIST_ITEMS]]
    if len(values) > _MAX_LIST_ITEMS:
        shown.append(f"… (+{len(values) - _MAX_LIST_ITEMS} more)")
    return [f"{label}: {v}" for v in shown]


def build_state_checkpoint(
    records: Records,
    ledger: GroundednessLedger,
    summary: StateSummary,
    iteration: int,
    max_iterations: int,
) -> str:
    lines = [
        "STATE CHECKPOINT — older raw messages were compacted.",
        "This checkpoint and the latest update_state are authoritative working memory.",
        "Report evidence still must come from read_file/search and pass grounding checks.",
        f"iteration: {iteration}/{max_iterations}",
        "",
        "ACCEPTED REPORT STATE",
    ]

    if records.profile:
        r = records.profile[0]
        lines.append(
            f"profile: languages={','.join(r.languages)}; frameworks={','.join(r.frameworks) or 'none'}; "
            f"how_it_runs={_clip(r.how_it_runs)}"
        )
    else:
        lines.append("profile: not recorded")

    lines.append(f"entry_points: {len(records.entry_points)}")
    lines.extend(_items([f"{rid} {r.kind}: {_clip(r.description)}" for rid, r, _ in records.entry_points], "-"))
    lines.append(f"trust_boundaries: {len(records.trust_boundaries)}")
    lines.extend(_items([f"{rid}: {_clip(r.description)}" for rid, r, _ in records.trust_boundaries], "-"))

    if records.secrets:
        lines.append(f"secrets: {_clip(records.secrets[0].summary)}")
    else:
        lines.append("secrets: not recorded")

    if records.dependencies:
        r = records.dependencies[0]
        lines.append(f"dependencies: manifests={','.join(r.manifest_files)}; {_clip(r.summary)}")
    else:
        lines.append("dependencies: not recorded")

    lines.append(f"observations: {len(records.observations)}/5")
    obs_lines = [f"{rid} {r.confidence}: {_clip(r.title)} — {_clip(r.rationale)}" for rid, r, _ in records.observations]
    lines.extend(_items(obs_lines, "-"))

    files = ledger.files_read()
    lines.extend(["", "GROUNDED FILE READS"])
    if not files:
        lines.append("none")
    else:
        for path, ranges in list(files.items())[:_MAX_LIST_ITEMS]:
            shown = ",".join(f"{a}-{b}" for a, b in ranges[:10])
            if len(ranges) > 10:
                shown += f",…(+{len(ranges) - 10} ranges)"
            lines.append(f"- {path}: {shown}")
        if len(files) > _MAX_LIST_ITEMS:
            lines.append(f"… (+{len(files) - _MAX_LIST_ITEMS} more files)")

    lines.extend(
        [
            "",
            "LATEST WORKING SUMMARY (update_state)",
            *_items(summary.finished, "finished"),
            *_items(summary.remaining, "remaining"),
            f"notes: {_clip(summary.notes, 1200) if summary.notes else 'none'}",
            "",
            "Continue without repeating accepted records. Include update_state in the same batch as the next action.",
        ]
    )
    return "\n".join(lines)
