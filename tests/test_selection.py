"""End-to-end checks on a tiny synthetic package."""

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest

from sift.changes import ChangeSet, FileChange
from sift.coverage_map import CoverageMap
from sift.engine import decide
from sift.graph import ImportGraph
from sift.history import History
from sift.policy import Policy
from sift.ranker import FEATURES, Ranker, featurize
from sift.selectors import Context, CoverageSelector, ImportGraphSelector, expand

PKG = {
    "pkg/__init__.py": "",
    "pkg/math_ops.py": """\
        def add(a, b):
            return a + b


        def sub(a, b):
            return a - b
        """,
    "pkg/text.py": """\
        from .math_ops import add

        GREETING = "hi"


        def shout(s):
            return s.upper()


        def count(s):
            return add(len(s), 0)
        """,
    "tests/test_math.py": """\
        from pkg.math_ops import add, sub

        def test_add():
            assert add(1, 2) == 3

        def test_sub():
            assert sub(3, 2) == 1
        """,
    "tests/test_text.py": """\
        from pkg.text import shout, count

        def test_shout():
            assert shout("a") == "A"

        def test_count():
            assert count("ab") == 2
        """,
}


class RepoPath(type(Path())):
    """A Path that also carries a git() helper."""


@pytest.fixture
def repo(tmp_path):
    for rel, src in PKG.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(src))
    (tmp_path / "pytest.ini").write_text("[pytest]\npythonpath = .\n")
    git = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True, text=True).stdout
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("add", ".")
    git("commit", "-qm", "init")
    rp = RepoPath(tmp_path)
    rp.git = git
    return rp


def record_map(repo) -> CoverageMap:
    pytest.importorskip("coverage")
    out = repo / ".sift" / "map.json"
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", 
                        f"--sift-record={out}", "tests"], cwd=repo, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return CoverageMap.load(out)


def edit(repo, rel, old, new):
    p = repo / rel
    p.write_text(p.read_text().replace(old, new))
    repo.git("commit", "-qam", f"edit {rel}")


def test_import_graph(repo):
    g = ImportGraph.build(repo)
    assert g.module_of["pkg/text.py"] == "pkg.text"
    assert "pkg/math_ops.py" in g.imports["pkg/text.py"]
    # math_ops is reached by test_math directly and by test_text through pkg.text
    assert g.affected_test_files(["pkg/math_ops.py"]) == {"tests/test_math.py": 1, "tests/test_text.py": 2}
    assert g.affected_test_files(["pkg/text.py"]) == {"tests/test_text.py": 1}


def test_map_records_tests_per_line_and_import_time(repo):
    m = record_map(repo)
    assert len(m.tests) == 4
    # line 2 of math_ops is the body of add(): run by test_add and (via count) test_count
    assert m.tests_for_line("pkg/math_ops.py", 2) == {"tests/test_math.py::test_add", "tests/test_text.py::test_count"}
    # "def add" header runs at import time, attributed to no test
    assert 1 in m.import_time["pkg/math_ops.py"]


def test_coverage_selector_is_precise_on_body_change(repo):
    m = record_map(repo)
    base = repo.git("rev-parse", "HEAD").strip()
    edit(repo, "pkg/math_ops.py", "return a - b", "return a - b + 0")
    d = decide(repo, base, "HEAD", cmap=m, strategy="coverage")
    assert d.mode == "select"
    assert set(d.tests) == {"tests/test_math.py::test_sub"}
    # without a map, the import graph runs both test files (all four tests)
    ig = decide(repo, base, "HEAD", cmap=None, strategy="coverage")
    assert set(ig.tests) == {"tests/test_math.py", "tests/test_text.py"}


def test_import_time_change_widens_to_file(repo):
    m = record_map(repo)
    base = repo.git("rev-parse", "HEAD").strip()
    edit(repo, "pkg/text.py", 'GREETING = "hi"', 'GREETING = "hello"')
    d = decide(repo, base, "HEAD", cmap=m, strategy="coverage")
    assert set(d.tests) == {"tests/test_text.py::test_shout", "tests/test_text.py::test_count"}
    assert all("import-time" in r for r in d.tests.values())


def test_stale_map_translates_lines(repo):
    m = record_map(repo)
    # Unrelated commit shifts sub() down by two lines after the map was recorded.
    edit(repo, "pkg/math_ops.py", "def sub(a, b):", "# note\n# note\ndef sub(a, b):")
    base = repo.git("rev-parse", "HEAD").strip()
    edit(repo, "pkg/math_ops.py", "return a - b", "return a - b + 0")
    d = decide(repo, base, "HEAD", cmap=m, strategy="coverage")
    assert d.map_age == 1
    assert set(d.tests) == {"tests/test_math.py::test_sub"}


def test_policy_rules():
    p = Policy()
    cs = lambda *paths: ChangeSet("a", "b", [FileChange(path=x, old_path=x, status="M") for x in paths])
    assert p.classify(cs("pyproject.toml"), 0)[0] == "full"
    assert p.classify(cs("README.md", "docs/x.rst"), 0)[0] == "none"
    assert p.classify(cs("pkg/templates/page.html"), 0)[0] == "full"
    assert p.classify(cs("pkg/a.py"), None)[0] == "graph"
    assert p.classify(cs("pkg/a.py"), 999)[0] == "graph"
    assert p.classify(cs("pkg/a.py"), 3)[0] == "select"
    assert p.classify(cs(*[f"pkg/m{i}.py" for i in range(50)]), 0)[0] == "full"
    assert p.always_run(cs("tests/test_new.py"), {"tests/test_x.py::t"}) == {
        "tests/test_new.py": "changed test file", "tests/test_x.py::t": "failed on the last run"}


def test_history_counts():
    h = History()
    h.record("c1", ["pkg/a.py"], {"t1"})
    h.record("c2", ["pkg/a.py"], set())
    h.record("c3", ["pkg/b.py"], {"t2"})
    assert h.cofail("pkg/a.py", "t1") == pytest.approx(1 / 4)
    assert h.cofail("pkg/b.py", "t1") == 0
    assert h.tests_that_cofailed(["pkg/a.py"]) == {"t1"}


def test_history_persists(tmp_path):
    db = tmp_path / "h.db"
    History(db).record("c1", ["a.py"], {"t1"})
    assert History(db).tests_that_cofailed(["a.py"]) == {"t1"}


def test_ranker_learns_and_calibrates():
    rng = np.random.default_rng(0)
    groups = []
    for _ in range(40):
        X = rng.random((50, len(FEATURES)))
        y = (X[:, 0] > 0.9).astype(float)  # failures driven by feature 0
        groups.append((X, y))
    X = np.vstack([g[0] for g in groups])
    y = np.concatenate([g[1] for g in groups])
    r = Ranker().fit(X, y)
    assert r.weights[0] == max(r.weights)
    thr = r.calibrate_threshold(groups, target_recall=0.9)
    caught = sum(1 for Xg, yg in groups if yg.sum() and (r.predict(Xg)[yg > 0] >= thr).any())
    assert caught / sum(1 for _, yg in groups if yg.sum()) >= 0.9


def test_ranker_roundtrip(tmp_path):
    r = Ranker()
    r.threshold = 0.3
    r.save(tmp_path / "m.json")
    assert Ranker.load(tmp_path / "m.json").threshold == 0.3


def test_featurize_shape(repo):
    m = record_map(repo)
    cs = ChangeSet("a", "b", [FileChange(path="pkg/math_ops.py", old_path="pkg/math_ops.py", status="M",
                                         old_lines={6}, new_lines={6})])
    ctx = Context(change=cs, graph=ImportGraph.build(repo), cmap=m)
    tests, X = featurize(ctx)
    assert X.shape == (4, len(FEATURES))
    i = tests.index("tests/test_math.py::test_sub")
    assert X[i, FEATURES.index("cov_line_hit")] == 1.0
    assert X[tests.index("tests/test_text.py::test_shout"), FEATURES.index("cov_line_hit")] == 0.0


def test_pytest_plugin_runs_only_selection(repo):
    sel = repo / "sel.json"
    sel.write_text(json.dumps({"mode": "select", "tests": ["tests/test_math.py::test_add"]}))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", 
                        f"--sift-select={sel}", "tests"], cwd=repo, capture_output=True, text=True)
    assert "1 passed, 3 deselected" in r.stdout, r.stdout


def test_new_test_in_changed_file_is_not_deselected(repo):
    """Regression: the map predates the new test, so expansion must keep the file entry."""
    m = record_map(repo)
    base = repo.git("rev-parse", "HEAD").strip()
    p = repo / "tests" / "test_math.py"
    p.write_text(p.read_text() + "\n\ndef test_add_negative():\n    from pkg.math_ops import add\n    assert add(-1, -1) == -2\n")
    repo.git("commit", "-qam", "new test")
    d = decide(repo, base, "HEAD", cmap=m, strategy="coverage")
    d.save(repo / "sel.json")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        f"--sift-select={repo / 'sel.json'}", "tests"], cwd=repo, capture_output=True, text=True)
    assert "3 passed, 2 deselected" in r.stdout, r.stdout
