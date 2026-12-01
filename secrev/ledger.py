"""GroundednessLedger — the anti-fabrication mechanism (Req. 1 of the report contract,
SPEC §3.5, ADR-0012).

A citation is grounded only if:
1. [line_start, line_end] is fully contained in a single interval the agent actually
   received for that file (via read_file or search), and
2. the quote appears verbatim (whitespace-normalized) in those lines.

Every accepted citation maps back to the trajectory seq of the tool result that supplied
the lines — report → trajectory traceability is mechanical.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_WS = re.compile(r"\s+")


def normalize(text: str) -> str:
    """Whitespace-insensitive comparison for verbatim quotes.

    Collapsing alone rejected valid quotes around JSON/indentation boundaries; removing
    all whitespace still requires the same contiguous non-whitespace characters.
    """
    return _WS.sub("", text)


@dataclass(frozen=True)
class Evidence:
    file_path: str
    line_start: int
    line_end: int
    quote: str


@dataclass
class _FileReads:
    intervals: list[tuple[int, int]] = field(default_factory=list)
    lines: dict[int, str] = field(default_factory=dict)
    sources: dict[tuple[int, int], int] = field(default_factory=dict)  # (start, end) -> seq


class GroundednessLedger:
    def __init__(self) -> None:
        self._reads: dict[str, _FileReads] = {}
        self._seen: set[str] = set()  # paths listed/searched but not necessarily read

    # -- recording -------------------------------------------------------------

    def add_read(self, file_path: str, start: int, lines: list[tuple[int, str]], seq: int) -> None:
        if not lines:
            return
        fr = self._reads.setdefault(file_path, _FileReads())
        end = lines[-1][0]
        fr.intervals.append((start, end))
        fr.sources[(start, end)] = seq
        for ln, text in lines:
            fr.lines[ln] = text
        self._seen.add(file_path)

    def add_seen(self, file_path: str) -> None:
        self._seen.add(file_path)

    # -- verification ------------------------------------------------------------

    def verify(self, ev: Evidence) -> tuple[bool, str]:
        """(ok, feedback). feedback names the fix when not ok."""
        if not normalize(ev.quote):
            return False, "quote must contain non-whitespace source text"
        fr = self._reads.get(ev.file_path)
        if fr is None:
            if ev.file_path in self._seen:
                return (
                    False,
                    f"'{ev.file_path}' was listed but never read — read it with read_file first",
                )
            return False, f"'{ev.file_path}' was never read — read it with read_file first"
        covering = [iv for iv in fr.intervals if iv[0] <= ev.line_start and ev.line_end <= iv[1]]
        if not covering:
            have = ", ".join(f"{a}-{b}" for a, b in sorted(fr.intervals))
            return False, (
                f"lines {ev.line_start}-{ev.line_end} of '{ev.file_path}' were not fully read (read so far: {have})"
            )
        hay = normalize(" ".join(fr.lines.get(n, "") for n in range(ev.line_start, ev.line_end + 1)))
        if normalize(ev.quote) not in hay:
            return (
                False,
                f"quote not found verbatim in lines {ev.line_start}-{ev.line_end} of '{ev.file_path}'",
            )
        return True, ""

    def refs_for(self, ev: Evidence) -> list[int]:
        fr = self._reads.get(ev.file_path)
        if fr is None:
            return []
        return [fr.sources[iv] for iv in fr.intervals if iv[0] <= ev.line_start and ev.line_end <= iv[1]]

    # -- reporting -----------------------------------------------------------------

    def files_read(self) -> dict[str, list[list[int]]]:
        return {path: [[a, b] for a, b in sorted(fr.intervals)] for path, fr in sorted(self._reads.items())}

    def seen_files(self) -> set[str]:
        return set(self._seen)

    def stats(self) -> tuple[int, int]:
        files = len(self._reads)
        lines = sum(len(fr.lines) for fr in self._reads.values())
        return files, lines

    # -- checkpoint serialization (ADR-0026) ------------------------------------

    def snapshot(self) -> dict:
        """JSON-serializable exact ledger state for resume checkpoints."""
        return {
            "seen": sorted(self._seen),
            "reads": {
                path: {
                    "intervals": [[start, end] for start, end in fr.intervals],
                    "lines": {str(line_no): text for line_no, text in fr.lines.items()},
                    "sources": {f"{start}:{end}": seq for (start, end), seq in fr.sources.items()},
                }
                for path, fr in sorted(self._reads.items())
            },
        }

    @classmethod
    def from_snapshot(cls, data: dict) -> GroundednessLedger:
        """Restore `snapshot()` data with explicit shape validation."""
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("seen"), list)
            or not isinstance(data.get("reads"), dict)
        ):
            raise ValueError("invalid ledger checkpoint shape")
        ledger = cls()
        ledger._seen = {str(path) for path in data["seen"]}
        for path, raw_fr in data["reads"].items():
            fr = _FileReads()
            intervals = raw_fr.get("intervals")
            lines = raw_fr.get("lines")
            sources = raw_fr.get("sources")
            if not isinstance(intervals, list) or not isinstance(lines, dict) or not isinstance(sources, dict):
                raise ValueError(f"invalid ledger checkpoint for {path}")
            for item in intervals:
                if not isinstance(item, list) or len(item) != 2:
                    raise ValueError(f"invalid ledger interval for {path}")
                start, end = int(item[0]), int(item[1])
                fr.intervals.append((start, end))
            fr.lines = {int(line_no): str(text) for line_no, text in lines.items()}
            for key, seq in sources.items():
                start_s, sep, end_s = str(key).partition(":")
                if not sep:
                    raise ValueError(f"invalid ledger source key for {path}: {key}")
                fr.sources[(int(start_s), int(end_s))] = int(seq)
            ledger._reads[str(path)] = fr
        return ledger
