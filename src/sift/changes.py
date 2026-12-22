"""Turn a git diff into the facts selectors need.

A change is described on the *old* side of the diff (the base commit), because
that is the side the coverage map was recorded against. Pure insertions have no
old lines, so we record the old line they were inserted after as an
"insertion point" and let selectors treat its neighbours as touched.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class FileChange:
    path: str  # path on the new side ("" if deleted)
    old_path: str  # path on the old side ("" if added)
    status: str  # "A", "M", "D" or "R"
    old_lines: set[int] = field(default_factory=set)  # old lines modified or deleted
    insert_after: set[int] = field(default_factory=set)  # old line after which code was inserted
    new_lines: set[int] = field(default_factory=set)  # new lines added or modified

    @property
    def any_path(self) -> str:
        return self.path or self.old_path

    def touched_old_lines(self, context: int = 1) -> set[int]:
        """Old-side lines a selector should look up in a coverage map.

        Insertions are widened by ``context`` lines on both sides: the code
        around an insertion point is the best proxy we have for what will run
        the new code.
        """
        out = set(self.old_lines)
        for ln in self.insert_after:
            for d in range(-context + 1, context + 1):
                if ln + d >= 1:
                    out.add(ln + d)
        return out


@dataclass
class ChangeSet:
    base: str
    head: str
    files: list[FileChange]

    @property
    def paths(self) -> list[str]:
        return [f.any_path for f in self.files]

    def size(self) -> int:
        return sum(len(f.old_lines) + len(f.new_lines) for f in self.files)


def parse_diff(text: str) -> list[FileChange]:
    """Parse ``git diff --unified=0`` output."""
    files: list[FileChange] = []
    cur: FileChange | None = None
    for line in text.splitlines():
        if line.startswith("diff --git "):
            cur = FileChange(path="", old_path="", status="M")
            files.append(cur)
            m = re.match(r"diff --git a/(.*) b/(.*)$", line)
            if m:
                cur.old_path, cur.path = m.group(1), m.group(2)
            continue
        if cur is None:
            continue
        if line.startswith("new file mode"):
            cur.status, cur.old_path = "A", ""
        elif line.startswith("deleted file mode"):
            cur.status, cur.path = "D", ""
        elif line.startswith("rename from "):
            cur.status, cur.old_path = "R", line[len("rename from "):]
        elif line.startswith("rename to "):
            cur.path = line[len("rename to "):]
        elif line.startswith("--- ") or line.startswith("+++ "):
            continue
        else:
            m = _HUNK.match(line)
            if not m:
                continue
            o_start, o_len = int(m.group(1)), int(m.group(2) or "1")
            n_start, n_len = int(m.group(3)), int(m.group(4) or "1")
            if o_len == 0:
                cur.insert_after.add(o_start)  # git reports the line *before* the insertion
            else:
                cur.old_lines.update(range(o_start, o_start + o_len))
            if n_len:
                cur.new_lines.update(range(n_start, n_start + n_len))
    return files


def git(repo: str | Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def diff(repo: str | Path, base: str, head: str = "HEAD") -> ChangeSet:
    """Diff ``base``..``head``. ``head`` may be "WORKTREE" for uncommitted changes."""
    args = ["diff", "--unified=0", "--find-renames", "--no-color", "--no-ext-diff", base]
    if head != "WORKTREE":
        args.append(head)
    return ChangeSet(base=base, head=head, files=parse_diff(git(repo, *args)))


def line_translator(repo: str | Path, old: str, new: str, path: str):
    """Return a function mapping a line number in ``old`` to ``new`` for one file.

    Used when the coverage map was recorded at an older commit than the diff
    base. Lines inside a hunk that changed between the two commits map to
    ``None``: the map has no trustworthy data for them.
    """
    if old == new:
        return lambda ln: ln
    text = git(repo, "diff", "--unified=0", "--no-color", old, new, "--", path)
    hunks = [
        (int(m.group(1)), int(m.group(2) or "1"), int(m.group(3)), int(m.group(4) or "1"))
        for m in map(_HUNK.match, text.splitlines())
        if m
    ]

    def translate(ln: int) -> int | None:
        shift = 0
        for o_start, o_len, n_start, n_len in hunks:
            o_end = o_start + o_len  # exclusive
            if o_len == 0:
                if ln > o_start:
                    shift += n_len
                continue
            if ln < o_start:
                break
            if ln < o_end:
                return None
            shift += n_len - o_len
        return ln + shift

    return translate


def show(repo: str | Path, rev: str, path: str) -> str | None:
    """File contents at a revision, or None if it does not exist there."""
    try:
        return git(repo, "show", f"{rev}:{path}")
    except subprocess.CalledProcessError:
        return None


def statement_starts(source: str, lines: set[int]) -> set[int]:
    """Map each line to the first line of the innermost statement containing it.

    coverage.py records a multi-line statement only on its first line, so a
    change to line 3 of a 5-line call would otherwise match no test at all.
    Decorators count as part of the function they decorate.
    """
    import ast

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set(lines)
    spans = []
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt):
            start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
            spans.append((start, node.end_lineno or node.lineno, node.lineno))
    out = set(lines)
    for ln in lines:
        best = None
        for start, end, first in spans:
            if start <= ln <= end and (best is None or end - start < best[1] - best[0]):
                best = (start, end, first)
        if best:
            out.add(best[2])
    return out
