"""Opt-in timing evidence for planning, not part of the CI verdict."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path

import pytest


class ModuleTiming:
    def __init__(self, path: Path, root: Path) -> None:
        self.path = path
        self.root = root
        self.selected: dict[str, list[str]] = defaultdict(list)
        self.finished: dict[str, int] = defaultdict(int)
        self.seconds: dict[str, dict[str, float]] = defaultdict(
            lambda: {"setup": 0.0, "call": 0.0, "teardown": 0.0}
        )

    def _module(self, item: pytest.Item) -> str:
        # Never publish absolute paths, parameters or exception details.
        return item.path.relative_to(self.root).as_posix() if item.path.is_relative_to(self.root) else "<outside-root>"

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        for item in session.items:
            self.selected[self._module(item)].append(item.nodeid)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo):
        report = (yield).get_result()
        module = self._module(item)
        self.seconds[module][report.when] += report.duration
        if report.when == "teardown":
            self.finished[module] += 1

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        rows = {}
        for module in self.selected.keys() | self.seconds.keys():
            ids = json.dumps(sorted(self.selected[module]), ensure_ascii=True, separators=(",", ":"))
            phases = self.seconds[module]
            rows[module] = {
                "selected": len(self.selected[module]),
                "finished": self.finished[module],
                "selectionSha256": hashlib.sha256(ids.encode("ascii")).hexdigest(),
                "phaseSeconds": {phase: round(value, 6) for phase, value in phases.items()},
                "totalSeconds": round(sum(phases.values()), 6),
            }
        report = {"schemaVersion": 1, "pytestExitCode": int(exitstatus), "modules": rows}
        temp = self.path.with_suffix(".json.tmp")
        try:
            temp.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            temp.replace(self.path)
        except OSError:
            # Optional evidence cannot override pytest or required health output.
            reporter = session.config.pluginmanager.get_plugin("terminalreporter")
            if reporter is not None:
                reporter.write_line("IZO_MODULE_TIMING_UNAVAILABLE")
