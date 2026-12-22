import subprocess

from sift.changes import diff, line_translator, parse_diff, statement_starts

DIFF = """\
diff --git a/pkg/a.py b/pkg/a.py
index 1..2 100644
--- a/pkg/a.py
+++ b/pkg/a.py
@@ -3,2 +3,3 @@ def f():
-    x = 1
-    y = 2
+    x = 10
+    y = 20
+    z = 30
@@ -10,0 +12,2 @@ def g():
+    log()
+    log()
diff --git a/pkg/new.py b/pkg/new.py
new file mode 100644
--- /dev/null
+++ b/pkg/new.py
@@ -0,0 +1,2 @@
+A = 1
+B = 2
diff --git a/old.py b/old.py
deleted file mode 100644
--- a/old.py
+++ /dev/null
@@ -1 +0,0 @@
-gone = True
"""


def test_parse_diff_lines_and_status():
    a, new, old = parse_diff(DIFF)
    assert (a.path, a.status) == ("pkg/a.py", "M")
    assert a.old_lines == {3, 4}
    assert a.insert_after == {10}
    assert a.new_lines == {3, 4, 5, 12, 13}
    assert (new.status, new.old_path, new.path) == ("A", "", "pkg/new.py")
    assert (old.status, old.path, old.old_path) == ("D", "", "old.py")
    assert old.old_lines == {1}


def test_insertion_widens_to_neighbours():
    (a, *_) = parse_diff(DIFF)
    assert a.touched_old_lines(context=1) == {3, 4, 10, 11}


def _repo(tmp_path):
    def run(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    run("init", "-q", "-b", "main")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    return run


def test_line_translator_shifts_and_blanks(tmp_path):
    run = _repo(tmp_path)
    f = tmp_path / "m.py"
    f.write_text("".join(f"l{i}\n" for i in range(1, 11)))
    run("add", ".")
    run("commit", "-qm", "one")
    old = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True).stdout.strip()
    lines = f.read_text().splitlines()
    lines.insert(1, "inserted")  # after l1
    lines[5] = "changed"  # was l5
    f.write_text("\n".join(lines) + "\n")
    run("commit", "-qam", "two")
    tr = line_translator(tmp_path, old, "HEAD", "m.py")
    assert tr(1) == 1
    assert tr(2) == 3  # shifted by the insertion
    assert tr(5) is None  # changed in between: no trustworthy mapping
    assert tr(9) == 10
    cs = diff(tmp_path, old, "HEAD")
    assert cs.paths == ["m.py"]


def test_statement_starts_multiline_and_decorators():
    src = "x = f(\n    1,\n    2,\n)\n\n@dec\ndef g():\n    return 1\n"
    assert statement_starts(src, {3}) == {1, 3}
    assert statement_starts(src, {6}) == {6, 7}  # decorator -> def line
    assert statement_starts(src, {8}) == {8}
