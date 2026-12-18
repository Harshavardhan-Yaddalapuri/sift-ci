"""Static import graph for a Python repository.

Cheap, always fresh (it is computed from the code being tested, not from an
old run), and blind to dynamic imports, plugins loaded by entry point, and
data files. That makes it a good *recall* signal and a poor *precision* one:
in most packages almost every test imports the package ``__init__``, which
re-exports everything.
"""

from __future__ import annotations

import ast
import fnmatch
import os
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "build", "dist", ".tox", ".nox", "__pycache__", ".eggs"}
TEST_PATTERNS = ("test_*.py", "*_test.py")


def is_test_file(path: str) -> bool:
    name = os.path.basename(path)
    return any(fnmatch.fnmatch(name, p) for p in TEST_PATTERNS)


@dataclass
class ImportGraph:
    root: Path
    module_of: dict[str, str] = field(default_factory=dict)  # file -> dotted module
    file_of: dict[str, str] = field(default_factory=dict)  # dotted module -> file
    imports: dict[str, set[str]] = field(default_factory=dict)  # file -> files it imports
    importers: dict[str, set[str]] = field(default_factory=dict)  # file -> files importing it

    @classmethod
    def build(cls, root: str | Path) -> "ImportGraph":
        g = cls(root=Path(root).resolve())
        files = list(g._python_files())
        for rel in files:
            mod = g._module_name(rel)
            g.module_of[rel] = mod
            # A test directory without __init__.py yields bare names like
            # "test_foo"; first one wins, which matches pytest's rootdir rules
            # closely enough for dependency purposes.
            g.file_of.setdefault(mod, rel)
        for rel in files:
            deps = g._resolve_imports(rel)
            g.imports[rel] = deps
            for d in deps:
                g.importers.setdefault(d, set()).add(rel)
        return g

    # -- discovery ---------------------------------------------------------
    def _python_files(self):
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            for fn in filenames:
                if fn.endswith(".py"):
                    yield os.path.relpath(os.path.join(dirpath, fn), self.root)

    def _module_name(self, rel: str) -> str:
        parts = Path(rel).with_suffix("").parts
        # Walk up while the directory is a package (has __init__.py).
        i = len(parts) - 1
        while i > 0 and (self.root.joinpath(*parts[:i], "__init__.py")).exists():
            i -= 1
        mod_parts = list(parts[i:])
        if mod_parts and mod_parts[-1] == "__init__":
            mod_parts.pop()
        return ".".join(mod_parts)

    def _is_package(self, rel: str) -> bool:
        return rel.endswith("__init__.py")

    # -- import resolution -------------------------------------------------
    def _resolve_imports(self, rel: str) -> set[str]:
        try:
            tree = ast.parse((self.root / rel).read_text(encoding="utf-8", errors="replace"), filename=rel)
        except SyntaxError:
            return set()
        mod = self.module_of[rel]
        package = mod if self._is_package(rel) else mod.rpartition(".")[0]
        names: set[str] = set()
        for node in ast.walk(tree):  # includes imports inside functions: they run when tests call them
            if isinstance(node, ast.Import):
                for a in node.names:
                    names.add(a.name)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    pkg_parts = package.split(".") if package else []
                    keep = len(pkg_parts) - (node.level - 1)
                    if keep < 0:
                        continue
                    base = ".".join(pkg_parts[:keep] + ([base] if base else []))
                for a in node.names:
                    # "from pkg import sub" may name a submodule or an attribute.
                    names.add(f"{base}.{a.name}" if base else a.name)
                names.add(base)
        deps: set[str] = set()
        for name in names:
            f = self._lookup(name)
            if f and f != rel:
                deps.add(f)
            # Importing a.b.c executes a/__init__ and a/b/__init__ as well.
            parts = name.split(".")
            for k in range(1, len(parts)):
                p = self.file_of.get(".".join(parts[:k]))
                if p and p != rel:
                    deps.add(p)
        return deps

    def _lookup(self, dotted: str) -> str | None:
        while dotted:
            if dotted in self.file_of:
                return self.file_of[dotted]
            # "from a.b import attr": fall back to the module a.b
            dotted = dotted.rpartition(".")[0]
        return None

    # -- queries -----------------------------------------------------------
    def test_files(self) -> list[str]:
        return sorted(f for f in self.module_of if is_test_file(f))

    def conftests_for(self, test_file: str) -> list[str]:
        """conftest.py files that pytest loads for a test file."""
        out = []
        d = Path(test_file).parent
        while True:
            c = (d / "conftest.py").as_posix()
            if c in self.module_of:
                out.append(c)
            if d == Path(".") or d == Path(""):
                break
            d = d.parent
        return out

    def distances_from(self, changed: list[str]) -> dict[str, int]:
        """BFS over reverse import edges: file -> hops from nearest changed file.

        conftest.py is treated as imported by every test file below it.
        """
        dist: dict[str, int] = {}
        q: deque[str] = deque()
        for c in changed:
            if c in self.module_of:
                dist[c] = 0
                q.append(c)
        conftest_users: dict[str, list[str]] = {}
        for t in self.test_files():
            for c in self.conftests_for(t):
                conftest_users.setdefault(c, []).append(t)
        while q:
            cur = q.popleft()
            nxt = set(self.importers.get(cur, ())) | set(conftest_users.get(cur, ()))
            for n in nxt:
                if n not in dist:
                    dist[n] = dist[cur] + 1
                    q.append(n)
        return dist

    def affected_test_files(self, changed: list[str]) -> dict[str, int]:
        d = self.distances_from(changed)
        return {f: v for f, v in d.items() if is_test_file(f)}
