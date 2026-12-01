"""Workspace — the ONLY component that touches the target filesystem (SPEC §3.6, ADR-0005).

Three enforcement layers:
1. String validation before any syscall (absolute paths, NUL, `~`, drive/UNC, `..`).
2. fd-based component walk with O_NOFOLLOW (symlink-swap TOCTOU, FIFO/device, size, binary).
3. Docker `:ro` mount at deployment time (ADR-0008).

No write-capable call exists in this module; a contract test asserts it.
Windows (no dir_fd/O_NOFOLLOW): falls back to string validation + realpath containment.
"""

from __future__ import annotations

import fnmatch
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_READ_LINES = 200
MAX_READ_BYTES = 16 * 1024
MAX_LIST_ENTRIES = 300
MAX_SEARCH_RESULTS = 50
MAX_SEARCH_FILES = 5000
SEARCH_TIME_BUDGET_S = 5.0
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "__pycache__", ".tox", "dist", "build"}

# os.open accepts dir_fd on POSIX but is absent from os.supports_fd; O_NOFOLLOW/O_DIRECTORY
# presence is the practical POSIX signal (Windows has neither).
_DIRFD = all(hasattr(os, a) for a in ("O_NOFOLLOW", "O_DIRECTORY", "O_CLOEXEC"))


class PathRejected(Exception):
    """A path or file was refused by the security boundary."""


@dataclass(frozen=True)
class Entry:
    rel_path: str
    name: str
    kind: str  # file | dir | symlink | other
    size: int | None


@dataclass(frozen=True)
class Match:
    file_path: str
    line_number: int
    text: str


@dataclass
class ReadResult:
    entries: list[tuple[int, str]]  # (line_number, text)
    truncated: bool = False
    file_lines_total: int | None = None
    nlink_gt_1: bool = False


@dataclass
class _WalkState:
    deadline: float
    files_seen: int = 0
    truncated: bool = False


def _validate(rel: str) -> list[str]:
    """String-level validation. Returns normalized components. No syscall."""
    if not rel or not rel.strip():
        raise PathRejected("empty path")
    if "\x00" in rel:
        raise PathRejected("NUL byte in path")
    if rel.startswith("/") or rel.startswith("\\"):
        raise PathRejected("absolute path rejected")
    if rel.startswith("~"):
        raise PathRejected("home-expansion path rejected")
    drive = rel[:2]
    if len(drive) == 2 and drive[1] == ":" and drive[0].isalpha():
        raise PathRejected("drive-prefixed path rejected")
    if rel.startswith("\\\\"):
        raise PathRejected("UNC path rejected")
    parts: list[str] = []
    for comp in rel.split("/"):
        if comp in ("", "."):
            continue
        if comp == "..":
            raise PathRejected("path traversal ('..') rejected")
        if "\\" in comp:
            raise PathRejected("backslash in path component rejected")
        parts.append(comp)
    if not parts:
        return []  # "." → workspace root itself
    return parts


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        if not self.root.is_dir():
            raise PathRejected(f"workspace root {self.root} is not a directory")
        self._root_fd: int | None = None
        if _DIRFD:
            self._root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)

    # -- fd plumbing --------------------------------------------------------

    def _open_dir(self, parts: list[str]) -> int:
        """Open a directory by walking components with O_NOFOLLOW. Caller closes."""
        assert self._root_fd is not None
        fd = os.dup(self._root_fd)
        try:
            for comp in parts:
                nxt = os.open(
                    comp,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC,
                    dir_fd=fd,
                )
                os.close(fd)
                fd = nxt
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _translate(self, e: OSError) -> PathRejected:
        import errno as _errno

        if e.errno == _errno.ELOOP:
            return PathRejected("symlink not followed")
        if e.errno == _errno.ENOENT:
            return PathRejected("path not found")
        if e.errno == _errno.ENOTDIR:
            return PathRejected("not a directory")
        if e.errno == _errno.EISDIR:
            return PathRejected("is a directory")
        if e.errno == _errno.EACCES:
            return PathRejected("permission denied")
        return PathRejected(f"open failed: {os.strerror(e.errno)}")

    def _open_file(self, parts: list[str]) -> int:
        assert self._root_fd is not None
        dir_fd = self._open_dir(parts[:-1])
        try:
            return os.open(
                parts[-1],
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=dir_fd,
            )
        finally:
            os.close(dir_fd)

    def _open_file_checked(self, parts: list[str]) -> tuple[int, bool]:
        """Open a regular file; returns (fd, nlink_gt_1)."""
        try:
            fd = self._open_file(parts)
        except OSError as e:
            raise self._translate(e) from e
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            raise PathRejected("not a regular file")
        if st.st_size > MAX_FILE_BYTES:
            os.close(fd)
            raise PathRejected(f"file too large ({st.st_size} bytes, cap {MAX_FILE_BYTES})")
        return fd, st.st_nlink > 1

    def _read_all(self, fd: int) -> bytes:
        chunks: list[bytes] = []
        while True:
            chunk = os.pread(fd, 65536, sum(len(c) for c in chunks))
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)

    # -- public API ----------------------------------------------------------

    def read_lines(self, rel: str, start_line: int = 1, end_line: int | None = None) -> ReadResult:
        parts = _validate(rel)
        if not parts:
            raise PathRejected("is a directory")
        if start_line < 1:
            raise PathRejected("start_line must be >= 1")
        if not _DIRFD:  # Windows fallback: realpath containment (documented, ADR-0005)
            return self._read_lines_fallback(rel, parts, start_line, end_line)
        fd, nlink_flag = self._open_file_checked(parts)
        if nlink_flag:
            os.close(fd)
            return ReadResult(entries=[], truncated=False, file_lines_total=None, nlink_gt_1=True)
        try:
            data = self._read_all(fd)
        finally:
            os.close(fd)
        if b"\x00" in data[:8192]:
            raise PathRejected("binary file refused")
        text = data.decode("utf-8", errors="replace")
        all_lines = text.splitlines()
        end = end_line if end_line is not None else start_line + MAX_READ_LINES - 1
        end = min(end, start_line + MAX_READ_LINES - 1)
        selected = [(i, all_lines[i - 1]) for i in range(start_line, min(end, len(all_lines)) + 1)]
        truncated = end < len(all_lines)
        # byte cap
        total_bytes = 0
        kept: list[tuple[int, str]] = []
        byte_truncated = False
        for ln, txt in selected:
            b = len(txt.encode("utf-8")) + 1
            if total_bytes + b > MAX_READ_BYTES:
                byte_truncated = True
                break
            total_bytes += b
            kept.append((ln, txt))
        return ReadResult(
            entries=kept,
            truncated=truncated or byte_truncated,
            file_lines_total=len(all_lines),
            nlink_gt_1=nlink_flag,
        )

    def _read_lines_fallback(self, rel: str, parts: list[str], start_line: int, end_line: int | None) -> ReadResult:
        target = (self.root / Path(*parts)).resolve()
        if os.path.commonpath([str(self.root), str(target)]) != str(self.root):
            raise PathRejected("path escapes workspace")
        try:
            st = os.lstat(target)  # never follow a final symlink on the fallback path
        except OSError as e:
            raise self._translate(e) from e
        if not stat.S_ISREG(st.st_mode):
            raise PathRejected("not a regular file (symlinks/FIFOs/devices refused)")
        if st.st_size > MAX_FILE_BYTES:
            raise PathRejected(f"file too large ({st.st_size} bytes, cap {MAX_FILE_BYTES})")
        if st.st_nlink > 1:
            return ReadResult(entries=[], truncated=False, file_lines_total=None, nlink_gt_1=True)
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode):
                raise PathRejected("not a regular file")
            data = os.pread(fd, MAX_FILE_BYTES + 1, 0)
        finally:
            os.close(fd)
        if b"\x00" in data[:8192]:
            raise PathRejected("binary file refused")
        if len(data) > MAX_FILE_BYTES:
            raise PathRejected("file too large")
        all_lines = data.decode("utf-8", errors="replace").splitlines()
        end = end_line if end_line is not None else start_line + MAX_READ_LINES - 1
        end = min(end, start_line + MAX_READ_LINES - 1)
        selected = [(i, all_lines[i - 1]) for i in range(start_line, min(end, len(all_lines)) + 1)]
        return ReadResult(entries=selected, truncated=end < len(all_lines), file_lines_total=len(all_lines))

    def list_dir(self, rel: str, depth: int = 1) -> list[Entry]:
        if depth < 1 or depth > 3:
            raise PathRejected("depth must be 1..3")
        parts = _validate(rel)
        if not _DIRFD:
            return self._list_dir_fallback(rel, depth)
        try:
            fd = self._open_dir(parts)
        except OSError as e:
            raise self._translate(e) from e
        base = "/".join(parts)
        out: list[Entry] = []
        try:
            self._list_dir_fd(fd, base, depth, out)
        finally:
            os.close(fd)
        if len(out) > MAX_LIST_ENTRIES:
            out = out[:MAX_LIST_ENTRIES]
            out[-1] = Entry(rel_path=base or ".", name="…", kind="other", size=None)
        return out

    def _entry_for(self, dir_fd: int, name: str, base: str) -> Entry | None:
        rel = f"{base}/{name}" if base else name
        try:
            st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode):
            kind = "symlink"
        elif stat.S_ISDIR(st.st_mode):
            kind = "dir"
        elif stat.S_ISREG(st.st_mode):
            kind = "file"
        else:
            kind = "other"
        size = st.st_size if kind == "file" else None
        return Entry(rel_path=rel, name=name, kind=kind, size=size)

    def _list_dir_fd(self, dir_fd: int, base: str, depth: int, out: list[Entry]) -> None:
        with os.scandir(dir_fd) as it:  # type: ignore[call-overload]
            names = sorted(e.name for e in it)
        for name in names:
            if len(out) >= MAX_LIST_ENTRIES:
                return
            entry = self._entry_for(dir_fd, name, base)
            if entry is None:
                continue
            out.append(entry)
            if depth > 1 and entry.kind == "dir" and name not in SKIP_DIRS:
                try:
                    sub = os.open(
                        name,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC,
                        dir_fd=dir_fd,
                    )
                except OSError:
                    continue  # symlinked dir: not followed
                try:
                    self._list_dir_fd(sub, entry.rel_path, depth - 1, out)
                finally:
                    os.close(sub)

    def _list_dir_fallback(self, rel: str, depth: int) -> list[Entry]:
        parts = _validate(rel)
        target = (self.root / Path(*parts)).resolve()
        if os.path.commonpath([str(self.root), str(target)]) != str(self.root):
            raise PathRejected("path escapes workspace")
        out: list[Entry] = []
        base = "/".join(parts)
        self._walk_fallback(target, base, depth, out)
        return out[:MAX_LIST_ENTRIES]

    def _walk_fallback(self, d: Path, base: str, depth: int, out: list[Entry]) -> None:
        for child in sorted(d.iterdir()):
            if len(out) >= MAX_LIST_ENTRIES:
                return
            if child.is_symlink():
                out.append(Entry(f"{base}/{child.name}" if base else child.name, child.name, "symlink", None))
                continue
            if child.is_dir():
                out.append(Entry(f"{base}/{child.name}" if base else child.name, child.name, "dir", None))
                if depth > 1 and child.name not in SKIP_DIRS:
                    self._walk_fallback(child, f"{base}/{child.name}" if base else child.name, depth - 1, out)
            else:
                try:
                    size = child.stat().st_size
                except OSError:
                    size = None
                out.append(Entry(f"{base}/{child.name}" if base else child.name, child.name, "file", size))

    def search(self, pattern: str, glob: str | None = None, max_results: int = MAX_SEARCH_RESULTS) -> list[Match]:
        if len(pattern) > 200:
            raise PathRejected("pattern too long (cap 200 chars)")
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise PathRejected(f"invalid regex: {e}") from e
        max_results = max(1, min(max_results, MAX_SEARCH_RESULTS))
        if not _DIRFD:
            return self._search_fallback(rx, glob, max_results)
        assert self._root_fd is not None
        state = _WalkState(deadline=time.monotonic() + SEARCH_TIME_BUDGET_S)
        out: list[Match] = []
        self._search_fd(self._root_fd, "", rx, glob, max_results, state, out)
        return out

    def _search_fd(
        self,
        dir_fd: int,
        base: str,
        rx: re.Pattern[str],
        glob: str | None,
        max_results: int,
        state: _WalkState,
        out: list[Match],
    ) -> None:
        if len(out) >= max_results or state.truncated:
            return
        if time.monotonic() > state.deadline:
            state.truncated = True
            return
        with os.scandir(dir_fd) as it:  # type: ignore[call-overload]
            names = sorted(e.name for e in it)
        for name in names:
            if len(out) >= max_results or state.truncated:
                return
            if name in SKIP_DIRS:
                continue
            rel = f"{base}/{name}" if base else name
            try:
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            if stat.S_ISDIR(st.st_mode):
                try:
                    sub = os.open(
                        name,
                        os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC,
                        dir_fd=dir_fd,
                    )
                except OSError:
                    continue
                try:
                    self._search_fd(sub, rel, rx, glob, max_results, state, out)
                finally:
                    os.close(sub)
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES or st.st_nlink > 1:
                continue
            if glob and not fnmatch.fnmatch(rel, glob):
                continue
            state.files_seen += 1
            if state.files_seen > MAX_SEARCH_FILES:
                state.truncated = True
                return
            if time.monotonic() > state.deadline:
                state.truncated = True
                return
            try:
                fd = os.open(
                    name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                    dir_fd=dir_fd,
                )
            except OSError:
                continue
            try:
                fst = os.fstat(fd)
                if not stat.S_ISREG(fst.st_mode) or fst.st_size > MAX_FILE_BYTES:
                    continue
                data = self._read_all(fd)
            finally:
                os.close(fd)
            if b"\x00" in data[:8192]:
                continue
            for i, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
                if rx.search(line):
                    out.append(Match(file_path=rel, line_number=i, text=line))
                    if len(out) >= max_results:
                        return

    def _search_fallback(self, rx: re.Pattern[str], glob: str | None, max_results: int) -> list[Match]:
        out: list[Match] = []
        state = _WalkState(deadline=time.monotonic() + SEARCH_TIME_BUDGET_S)
        for path in sorted(self.root.rglob("*")):
            if len(out) >= max_results or state.truncated:
                break
            rel = path.relative_to(self.root).as_posix()
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink > 1:
                continue
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            if glob and not fnmatch.fnmatch(rel, glob):
                continue
            state.files_seen += 1
            if state.files_seen > MAX_SEARCH_FILES or time.monotonic() > state.deadline:
                state.truncated = True
                break
            try:
                data = path.read_bytes()
            except OSError:
                continue
            if b"\x00" in data[:8192] or len(data) > MAX_FILE_BYTES:
                continue
            for i, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
                if rx.search(line):
                    out.append(Match(file_path=rel, line_number=i, text=line))
                    if len(out) >= max_results:
                        break
        return out

    # -- ledger support ------------------------------------------------------

    def line_text(self, rel: str, line_number: int) -> str | None:
        """Used by the ledger to verify quotes. Reads only the needed page of the file."""
        try:
            res = self.read_lines(rel, start_line=max(1, line_number - 5), end_line=line_number + 5)
        except PathRejected:
            return None
        for ln, txt in res.entries:
            if ln == line_number:
                return txt
        return None

    def file_bytes(self, rel: str, cap: int = MAX_FILE_BYTES) -> bytes | None:
        parts = _validate(rel)
        if not _DIRFD:
            target = (self.root / Path(*parts)).resolve()
            if os.path.commonpath([str(self.root), str(target)]) != str(self.root):
                raise PathRejected("path escapes workspace")
            try:
                data = target.read_bytes()
            except OSError as e:
                raise self._translate(e) from e
            return data if len(data) <= cap else None
        fd, _ = self._open_file_checked(parts)
        try:
            data = self._read_all(fd)
        finally:
            os.close(fd)
        return data if len(data) <= cap else None
