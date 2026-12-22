"""pytest integration.

    pytest -p sift.pytest_plugin --sift-record=.sift/map.json   # full run, writes the map
    pytest -p sift.pytest_plugin --sift-select=.sift/selection.json  # run only the selection

Recording switches the coverage context to each test's node id, so every
executed line is attributed to the test that ran it. Lines that run during
collection get the empty context: those are the import-time lines.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest


def pytest_addoption(parser):
    g = parser.getgroup("sift", "predictive test selection")
    g.addoption("--sift-record", metavar="PATH", help="record a per-test coverage map to PATH")
    g.addoption("--sift-select", metavar="PATH", help="run only the tests in this selection file")
    g.addoption("--sift-results", metavar="PATH", help="write per-test outcomes and durations to PATH")


class _Recorder:
    def __init__(self, root: Path, path: str):
        import coverage  # imported lazily: only recording needs it

        self.path = path
        self.root = Path(root).resolve()
        self.cov = coverage.Coverage(
            data_file=None,
            config_file=False,  # the project's own [tool.coverage] settings must not change what we record
            source=[str(self.root)],
            omit=["*/site-packages/*", "*/.venv/*", "*/venv/*"],
        )
        self.cov.start()

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item, nextitem):
        self.cov.switch_context(item.nodeid)
        yield
        self.cov.switch_context("")

    def finish(self, durations, outcomes):
        from .coverage_map import from_coverage_data

        self.cov.stop()
        data = self.cov.get_data()
        try:
            commit = subprocess.run(
                ["git", "-C", str(self.root), "rev-parse", "HEAD"], capture_output=True, text=True
            ).stdout.strip()
        except OSError:
            commit = ""
        cmap = from_coverage_data(data, self.root, commit, durations, outcomes)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        cmap.save(self.path)


class _Results:
    """Collects outcome and duration per test across setup/call/teardown."""

    def __init__(self):
        self.durations: dict[str, float] = {}
        self.outcomes: dict[str, str] = {}

    def pytest_runtest_logreport(self, report):
        self.durations[report.nodeid] = self.durations.get(report.nodeid, 0.0) + report.duration
        prev = self.outcomes.get(report.nodeid)
        if report.failed:
            self.outcomes[report.nodeid] = "failed"
        elif report.when == "call" or prev is None:
            if prev != "failed":
                self.outcomes[report.nodeid] = "skipped" if report.skipped else "passed"


@pytest.hookimpl(hookwrapper=True)
def pytest_load_initial_conftests(early_config, parser, args):
    # Start measuring before conftest.py files load: a root conftest often
    # imports the package under test, and lines it runs must count as
    # import-time lines rather than vanish from the map.
    rec = getattr(early_config.known_args_namespace, "sift_record", None)
    if rec:
        early_config._sift_recorder = _Recorder(Path.cwd(), rec)
    yield


def pytest_configure(config):
    results = _Results()
    config.pluginmanager.register(results, "sift-results")
    config._sift_results = results
    rec = getattr(config, "_sift_recorder", None)
    if rec is None and config.getoption("sift_record"):
        rec = config._sift_recorder = _Recorder(config.rootpath, config.getoption("sift_record"))
    if rec is not None:
        rec.root = Path(str(config.rootpath)).resolve()
        config.pluginmanager.register(rec, "sift-recorder")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(session, config, items):
    sel_path = config.getoption("sift_select")
    if not sel_path:
        return
    sel = json.loads(Path(sel_path).read_text())
    if sel.get("mode") == "full":
        return
    wanted = set(sel.get("tests", []))
    keep, drop = [], []
    for it in items:
        # Match the exact node id or its parametrize-free form / file.
        base = it.nodeid.split("[", 1)[0]
        f = it.nodeid.split("::", 1)[0]
        (keep if (it.nodeid in wanted or base in wanted or f in wanted) else drop).append(it)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep


def pytest_sessionfinish(session, exitstatus):
    session.config._sift_exitstatus = int(exitstatus)


def pytest_unconfigure(config):
    results = getattr(config, "_sift_results", None)
    rec = getattr(config, "_sift_recorder", None)
    # Only a run that executed the suite (all passed, or some failed) produces
    # a usable map. A collection error or usage error would write an empty
    # map that later reads as "no test covers anything".
    complete = getattr(config, "_sift_exitstatus", None) in (0, 1)
    if rec is not None and not complete:
        rec.cov.stop()
        rec = None
    if rec is not None and results is not None:
        rec.finish(results.durations, results.outcomes)
    out = config.getoption("sift_results", None)
    if out and results is not None:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps({
            "time": time.time(), "durations": results.durations, "outcomes": results.outcomes,
        }))
