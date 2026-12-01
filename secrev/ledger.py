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
