"""Inject realistic bugs into the lines a real commit changed.

Real CI history with test-level failures is rarely public, and most real
commits break nothing, so replaying history alone gives almost no positive
examples. Instead we keep the *shape* of real changes (which files, which
lines, how big) and inject one small fault into the changed lines. That is the
standard approach in the test-selection literature: the location
distribution is real, the fault is synthetic.

Mutations are single-node, single-line, and replace only the node's own
source span, so the rest of the file keeps its formatting and line numbers.
"""

from __future__ import annotations

import ast
import random
from dataclasses import dataclass

_CMP_SWAP = {
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.GtE, ast.GtE: ast.Lt,
    ast.Gt: ast.LtE, ast.LtE: ast.Gt, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
    ast.In: ast.NotIn, ast.NotIn: ast.In,
}
_BIN_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.FloorDiv, ast.FloorDiv: ast.Mult}


@dataclass
class Mutant:
    path: str
    line: int
    kind: str
    before: str
    after: str
    source: str  # full mutated file


def _candidates(tree: ast.AST, lines: set[int]):
    for node in ast.walk(tree):
        ln = getattr(node, "lineno", None)
        if ln is None or ln not in lines or getattr(node, "end_lineno", ln) != ln:
            continue
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _CMP_SWAP:
            yield node, "compare-flip"
        elif isinstance(node, ast.BoolOp):
            yield node, "and-or-swap"
        elif isinstance(node, ast.BinOp) and type(node.op) in _BIN_SWAP:
            yield node, "arith-swap"
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            yield node, "bool-flip"
        elif isinstance(node, ast.Constant) and type(node.value) is int:
            yield node, "int-offset"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value and len(node.value) < 60:
            yield node, "string-change"
        elif isinstance(node, ast.Return) and node.value is not None:
            yield node, "return-none"
        elif isinstance(node, (ast.If, ast.While)) and node.test.end_lineno == ln:
            yield node.test, "negate-condition"
        elif isinstance(node, ast.Call):
            yield node, "drop-call-arg" if (node.args or node.keywords) else None


def _mutate(node: ast.AST, kind: str) -> ast.AST | None:
    import copy

    n = copy.deepcopy(node)
    if kind == "compare-flip":
        n.ops = [_CMP_SWAP[type(n.ops[0])]()]
    elif kind == "and-or-swap":
        n.op = ast.Or() if isinstance(n.op, ast.And) else ast.And()
    elif kind == "arith-swap":
        n.op = _BIN_SWAP[type(n.op)]()
    elif kind == "bool-flip":
        n.value = not n.value
    elif kind == "int-offset":
        n.value = n.value + 1
    elif kind == "string-change":
        n.value = n.value + "_mutated"
    elif kind == "return-none":
        return None  # handled textually
    elif kind == "negate-condition":
        return ast.UnaryOp(op=ast.Not(), operand=n)
    elif kind == "drop-call-arg":
        if n.args:
            n.args = n.args[:-1]
        else:
            n.keywords = n.keywords[:-1]
    else:
        return None
    return n


def mutants(path: str, source: str, lines: set[int], k: int, rng: random.Random) -> list[Mutant]:
    """Up to ``k`` distinct single-fault mutants on ``lines`` of ``source``."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    src_lines = source.splitlines(keepends=True)
    cands = [(n, kind) for n, kind in _candidates(tree, lines) if kind]
    rng.shuffle(cands)
    out: list[Mutant] = []
    seen = set()
    for node, kind in cands:
        if len(out) >= k:
            break
        ln = node.lineno
        text = src_lines[ln - 1]
        start, end = node.col_offset, node.end_col_offset
        # col offsets are UTF-8 byte offsets
        b = text.encode()
        before = b[start:end].decode(errors="replace")
        if kind == "return-none":
            after = "return None"
        else:
            m = _mutate(node, kind)
            if m is None:
                continue
            after = ast.unparse(m)
            if kind == "negate-condition":
                after = f"not ({before})"
        if after == before:
            continue
        new_line = (b[:start] + after.encode() + b[end:]).decode(errors="replace")
        new_src = "".join(src_lines[: ln - 1]) + new_line + "".join(src_lines[ln:])
        try:
            ast.parse(new_src)
        except SyntaxError:
            continue
        key = (ln, new_line)
        if key in seen:
            continue
        seen.add(key)
        out.append(Mutant(path, ln, kind, before, after, new_src))
    return out
