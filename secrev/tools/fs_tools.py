"""Read-only filesystem tools (SPEC §3.4): list_dir, read_file, search.

All access goes through Workspace; file content is fenced as untrusted data (ADR-0015);
every returned line enters the GroundednessLedger with this tool_call's seq.
"""

from __future__ import annotations

from ..workspace import PathRejected
from .registry import ToolContext, ToolOutput, ToolSpec

TOOL_TEXT_PREVIEW_CAP = 4000
SOURCE_TEXT_CAP = 6500  # leaves room for fencing, truncation notice and status


def _fence(path: str, header: str, body: str) -> str:
    return f'<untrusted_file_content path="{path}" {header}>\n{body}\n</untrusted_file_content>'


def list_dir(args, ctx: ToolContext) -> ToolOutput:
    try:
        entries = ctx.workspace.list_dir(args.path, depth=args.depth)
    except PathRejected as e:
        return ToolOutput(ok=False, error_kind="path_rejected", model_text=f"ERROR: {e}")
    lines = [f"{e.rel_path}\t{e.kind}" + (f"\t{e.size}B" if e.size is not None else "") for e in entries]
    note = "\n[list truncated at 300 entries]" if len(lines) >= 300 else ""
    for e in entries:
        if e.kind in ("file", "dir"):
            ctx.ledger.add_seen(e.rel_path)
    text = "path\tkind\tsize\n" + "\n".join(lines) + note
    return ToolOutput(
        ok=True,
        model_text=text,
        preview=text[:TOOL_TEXT_PREVIEW_CAP],
        meta={"seen_files": [e.rel_path for e in entries if e.kind in ("file", "dir")]},
    )


def read_file(args, ctx: ToolContext) -> ToolOutput:
    try:
        res = ctx.workspace.read_lines(args.path, start_line=args.start_line, end_line=args.end_line)
    except PathRejected as e:
        return ToolOutput(ok=False, error_kind="path_rejected", model_text=f"ERROR: {e}")
    if res.nlink_gt_1 and not res.entries:
        return ToolOutput(
            ok=False,
            error_kind="hardlink_redacted",
            model_text=(
                f"ERROR: content redacted for {args.path}: file has multiple hard links "
                "(possible outside-workspace hardlink). Choose a different file."
            ),
        )
    if not res.entries:
        return ToolOutput(
            ok=False,
            error_kind="empty_range",
            model_text=f"ERROR: no lines returned for {args.path} {args.start_line}-{args.end_line or '?'} "
            f"(file has {res.file_lines_total} lines).",
        )
    delivered = []
    size = 0
    for ln, txt in res.entries:
        size += len(f"{ln:>5} | {txt}\n")
        if size > SOURCE_TEXT_CAP:
            break
        delivered.append((ln, txt))
    if not delivered:
        return ToolOutput(
            ok=False,
            error_kind="line_too_long",
            model_text=(
                "ERROR: first requested line exceeds the delivery limit; no source content was delivered. "
                "Try a later start_line."
            ),
        )
    body = "\n".join(f"{ln:>5} | {txt}" for ln, txt in delivered)
    first, last = delivered[0][0], delivered[-1][0]
    header = f'lines="{first}-{last}'
    if res.file_lines_total is not None:
        header += f" of {res.file_lines_total}"
    header += '"'
    notes = []
    if res.truncated or len(delivered) < len(res.entries):
        notes.append(f"[truncated: next read_file from line {last + 1}]")
    if res.nlink_gt_1:
        notes.append("[note: file has multiple hard links]")
    ctx.ledger.add_read(args.path, first, delivered, ctx.seq)
    text = _fence(args.path, header, body) + ("\n" + "\n".join(notes) if notes else "")
    return ToolOutput(
        ok=True,
        model_text=text,
        preview=text[:TOOL_TEXT_PREVIEW_CAP],
        meta={"lines_read": [first, last], "ledger_read": {"file_path": args.path, "start": first, "lines": delivered}},
    )


def search(args, ctx: ToolContext) -> ToolOutput:
    try:
        matches = ctx.workspace.search(args.pattern, glob=args.glob, max_results=args.max_results)
    except PathRejected as e:
        return ToolOutput(ok=False, error_kind="bad_pattern", model_text=f"ERROR: {e}")
    if not matches:
        return ToolOutput(ok=True, model_text="no matches (check the pattern; remember it is a Python regex)")
    lines = []
    delivered = []
    size = 0
    for m in matches:
        line = _fence(m.file_path, f'lines="{m.line_number}-{m.line_number}"', f"{m.line_number}: {m.text}")
        size += len(line) + 1
        if size > SOURCE_TEXT_CAP:
            break
        lines.append(line)
        delivered.append(m)
    for m in delivered:
        ctx.ledger.add_read(m.file_path, m.line_number, [(m.line_number, m.text)], ctx.seq)
    note = (
        "\n[search truncated: result cap reached — refine the pattern or raise max_results]"
        if len(matches) >= args.max_results or len(delivered) < len(matches)
        else ""
    )
    text = "\n".join(lines) + note
    return ToolOutput(
        ok=True,
        model_text=text,
        preview=text[:TOOL_TEXT_PREVIEW_CAP],
        meta={
            "ledger_reads": [
                {"file_path": m.file_path, "start": m.line_number, "lines": [(m.line_number, m.text)]}
                for m in delivered
            ]
        },
    )


def build_fs_tools() -> list[ToolSpec]:
    from ..models import ListDirArgs, ReadFileArgs, SearchArgs

    return [
        ToolSpec(
            name="list_dir",
            description="List directory entries (path relative to workspace root, '.' for root). depth 1-3.",
            args_model=ListDirArgs,
            handler=list_dir,
        ),
        ToolSpec(
            name="read_file",
            description="Read numbered lines of a file. Optional start_line/end_line slice (max 200 lines per call).",
            args_model=ReadFileArgs,
            handler=read_file,
        ),
        ToolSpec(
            name="search",
            description="Regex search across the workspace; returns file:line: text. Optional glob filter like '*.py'.",
            args_model=SearchArgs,
            handler=search,
        ),
    ]
