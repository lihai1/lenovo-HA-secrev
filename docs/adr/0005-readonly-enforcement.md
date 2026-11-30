# ADR-0005: Read-only enforcement — validation + fd-based O_NOFOLLOW safe-open + Docker `:ro`

**Status:** Accepted (rev 2)

## Context

Req. 1 is tested directly: `/etc/passwd`, `../../../`, absolute paths, symlink escapes.
"This is a security tool. It should not itself be the vulnerability."

## Options considered

| Threat | L1 realpath | + O_NOFOLLOW fd walk | Docker `:ro` | bubblewrap |
| --- | --- | --- | --- | --- |
| `..`, absolute, NUL | ✅ | ✅ | ~ | ✅ |
| static symlink escape | ✅ | ✅ | ✅ | ✅ |
| symlink-swap TOCTOU | ❌ | ✅ | ✅ | ✅ |
| FIFO/device hang | ❌ | ✅ (S_ISREG, O_NONBLOCK) | ~ | ~ |
| hardlink to outside | ❌ | detectable (nlink) | ✅ if not mounted | ✅ |
| writes | none in code | none | kernel | kernel |
| bare `uv run` | L1 only | ✅ | n/a | ✅ |
| cost | 45 min | +45 min | ~free | +1–1.5 h, Linux only |

## Decision

1. String validation before any syscall (reject absolute, NUL, `~`, drive/UNC, escaping `..`).
2. Component-wise `os.open(..., O_NOFOLLOW, dir_fd=parent)` walk from a root fd; final
   `fstat` must be regular file / directory; size cap; binary sniff; nlink>1 flagged;
   realpath containment as a second check.
3. Docker `type=bind,readonly` mount.
4. bubblewrap — documented gap.

In-repo symlinks are **not followed at all**, even when they stay inside the root
(simpler invariant; reported as "symlink, not followed" in `list_dir`).

## Consequences

- Windows lacks `dir_fd` → falls back to validation + realpath (documented).
- No write-capable call exists in the package; a contract test asserts it.
