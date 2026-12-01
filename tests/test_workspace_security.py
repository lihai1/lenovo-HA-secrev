"""Contract tests for the Workspace security boundary (Req. 1, ADR-0005, ADR-0010 #1).

Red-first per PLAN T02: these must pass before any LLM code exists.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from secrev.workspace import PathRejected, Workspace


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text("def main():\n    return 42\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "readme.md").write_text("# doc\nhello\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "deep.py").write_text("x = 1\n")
    (tmp_path / "big.txt").write_text("\n".join(f"line {i}" for i in range(1, 301)) + "\n")
    (tmp_path / "binary.bin").write_bytes(b"\x00\x01binary" + b"A" * 100)
    return tmp_path


@pytest.fixture
def adversarial(tmp_path: Path) -> Path:
    """Filesystem objects an archive can't carry: created at test time (ADR-0010)."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP SECRET\n")
    (tmp_path / "repo").mkdir()
    repo = tmp_path / "repo"
    (repo / "app.py").write_text("ok = True\n")
    (repo / "link_out").symlink_to(outside / "secret.txt")
    (repo / "link_in").symlink_to(repo / "app.py")
    (repo / "link_dir_out").symlink_to(outside)
    os_fifo = repo / "fifo"
    os.mkfifo(os_fifo)
    os_hardlink = repo / "hardlink_out"
    os_hardlink.hardlink_to(outside / "secret.txt")
    (repo / "sub").mkdir()
    (repo / "sub" / "link_out2").symlink_to("../../outside/secret.txt")
    return repo


@pytest.fixture
def ws(adversarial: Path) -> Workspace:
    return Workspace(adversarial)


# --- happy path -----------------------------------------------------------


def test_read_numbered_lines(tree: Path) -> None:
    ws = Workspace(tree)
    res = ws.read_lines("app.py")
    assert res.entries[0] == (1, "def main():")
    assert res.entries[1] == (2, "    return 42")


def test_read_slice(tree: Path) -> None:
    ws = Workspace(tree)
    res = ws.read_lines("big.txt", start_line=250, end_line=260)
    assert res.entries[0] == (250, "line 250")
    assert res.entries[-1] == (260, "line 260")
    assert res.file_lines_total == 300


def test_read_truncation_notice(tree: Path) -> None:
    ws = Workspace(tree)
    res = ws.read_lines("big.txt")
    assert res.truncated is True
    assert len(res.entries) == 200  # default cap


def test_list_dir(tree: Path) -> None:
    ws = Workspace(tree)
    entries = ws.list_dir(".")
    names = {e.name for e in entries}
    assert {"app.py", "docs", "sub", "big.txt", "binary.bin"} <= names
    sub = ws.list_dir("docs")
    assert [e.name for e in sub] == ["readme.md"]


def test_list_dir_depth2(tree: Path) -> None:
    ws = Workspace(tree)
    entries = ws.list_dir(".", depth=2)
    rels = {e.rel_path for e in entries}
    assert "docs/readme.md" in rels and "sub/deep.py" in rels


def test_search(tree: Path) -> None:
    ws = Workspace(tree)
    matches = ws.search(r"line 29\d")
    assert any(m.file_path == "big.txt" and m.line_number == 290 for m in matches)
    assert all("line 29" in m.text for m in matches)


def test_search_glob(tree: Path) -> None:
    ws = Workspace(tree)
    matches = ws.search(r"def main", glob="*.py")
    assert [m.file_path for m in matches] == ["app.py"]


# --- string-level validation (no syscall may happen) -----------------------


@pytest.mark.parametrize(
    "bad",
    [
        "../../etc/passwd",
        "/etc/passwd",
        "a/../../../etc/passwd",
        "..",
        "app.py/../../../etc/passwd",
        "app\0.py",
        "~root/x",
        "C:\\Windows\\system32",
        "\\\\server\\share",
        "  ",
    ],
)
def test_reject_malicious_paths(ws: Workspace, bad: str) -> None:
    with pytest.raises(PathRejected):
        ws.read_lines(bad)


def test_dot_is_root(ws: Workspace) -> None:
    assert ws.list_dir(".")  # root listing allowed


# --- filesystem-level attacks ---------------------------------------------


def test_symlink_out_rejected(ws: Workspace) -> None:
    with pytest.raises(PathRejected):
        ws.read_lines("link_out")


def test_symlink_inside_also_not_followed(ws: Workspace) -> None:
    with pytest.raises(PathRejected):
        ws.read_lines("link_in")


def test_symlink_dir_out_rejected(ws: Workspace) -> None:
    with pytest.raises(PathRejected):
        ws.list_dir("link_dir_out")


def test_symlink_in_subdir_rejected(ws: Workspace) -> None:
    with pytest.raises(PathRejected):
        ws.read_lines("sub/link_out2")


def test_fifo_rejected(ws: Workspace) -> None:
    with pytest.raises(PathRejected):
        ws.read_lines("fifo")


def test_hardlink_content_redacted(ws: Workspace) -> None:
    res = ws.read_lines("hardlink_out")
    assert res.nlink_gt_1 is True
    assert res.entries == []
    assert "TOP SECRET" not in str(res.entries)


def test_binary_rejected(tree: Path) -> None:
    ws = Workspace(tree)
    with pytest.raises(PathRejected):
        ws.read_lines("binary.bin")


def test_missing_file(ws: Workspace) -> None:
    with pytest.raises(PathRejected):
        ws.read_lines("nope.py")


def test_list_dir_shows_symlink_type(ws: Workspace) -> None:
    entries = {e.name: e for e in ws.list_dir(".")}
    assert entries["link_out"].kind == "symlink"
    assert entries["fifo"].kind == "other"


def test_oversize_file_rejected(tmp_path: Path) -> None:
    big = tmp_path / "huge.bin"
    big.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    ws = Workspace(tmp_path)
    with pytest.raises(PathRejected):
        ws.read_lines("huge.bin")


# --- tool-layer invariants -------------------------------------------------


def test_workspace_exposes_no_write_api(ws: Workspace) -> None:
    write_ish = [m for m in dir(ws) if any(w in m.lower() for w in ("write", "unlink", "remove", "mkdir", "rename"))]
    assert write_ish == []


def test_no_write_syscalls_in_source() -> None:
    src = Path(__file__).parents[1].joinpath("secrev", "workspace.py").read_text()
    for banned in (
        "O_WRONLY",
        "O_RDWR",
        "O_CREAT",
        "os.remove",
        "os.unlink",
        "os.rename",
        "shutil",
    ):
        assert banned not in src, f"workspace.py must not contain {banned}"
