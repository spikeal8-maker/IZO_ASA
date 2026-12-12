"""Pytest-side evidence for isolated Windows CI partitions."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tools.ci_windows_partition import PARTITIONS, fingerprint, node_id, partition


class GateEvidence:
    def __init__(self, path: Path, profile: Path, shard: int) -> None:
        self.path = path
        self.shard = shard
        raw = json.loads(profile.read_text(encoding="utf-8"))
        self.measured = {k: tuple(v) for k, v in raw["modules"].items()}
        self.universe: tuple[str, ...] = ()
        self.assignments: dict[int, tuple[str, ...]] = {}
        self.phases: dict[str, dict[str, str]] = {}
        self.finished: set[str] = set()
        self.invalid = False
        self.phase_ms: dict[str, int] = {}
        self.timing_valid = True

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        identities = [node_id(item.nodeid) for item in items]
        self.assignments = partition(identities, self.measured)
        self.universe = tuple(identities)
        selected = set(self.assignments[self.shard])
        kept = []
        rejected = []
        for item, identity in zip(items, identities):
            (kept if identity in selected else rejected).append(item)
        config.hook.pytest_deselected(items=rejected)
        items[:] = kept

    def pytest_runtest_logreport(self, report):
        if type(report).__name__.lower().startswith("subtest"):
            return
        identity = node_id(report.nodeid)
        phases = self.phases.setdefault(identity, {})
        if report.when in phases or report.when not in ("setup", "call", "teardown"):
            self.invalid = True
        else:
            seconds = getattr(report, "duration", None)
            if type(seconds) in (float, int) and 0 <= seconds < 86400:
                self.phase_ms[identity] = self.phase_ms.get(identity, 0) + round(1000 * seconds)
            else:
                self.timing_valid = False
        outcome = "xfailed" if report.skipped and hasattr(report, "wasxfail") else report.outcome
        phases[report.when] = outcome

    def pytest_runtest_logfinish(self, nodeid, location):
        item = node_id(nodeid)
        if item in self.finished:
            self.invalid = True
        self.finished.add(item)

    @pytest.hookimpl(trylast=True)
    def pytest_terminal_summary(self, terminalreporter, exitstatus, config):
        if exitstatus != pytest.ExitCode.OK or self.invalid or not self.timing_valid:
            return
        selected = set(self.assignments[self.shard])
        if selected != self.finished or selected != self.phase_ms.keys():
            return
        modules: dict[str, list[int]] = {}
        for case, elapsed in self.phase_ms.items():
            module = case.partition("::")[0]
            counters = modules.setdefault(module, [0, 0])
            counters[0] += elapsed
            counters[1] += 1
        data = {"schema": 1, "shard": self.shard, "modules": modules}
        terminalreporter.write_line("IZO_WINDOWS_MODULE_TIMING " + json.dumps(data, sort_keys=True, separators=(",", ":")))

    def pytest_sessionfinish(self, session, exitstatus):
        if exitstatus != pytest.ExitCode.OK:
            return
        selected = set(self.assignments[self.shard])
        if self.invalid or selected != self.finished or selected != set(self.phases):
            raise pytest.UsageError("Windows partition did not finish its exact test selection")
        cases = {}
        for case, phases in self.phases.items():
            setup, call, teardown = (phases.get(k) for k in ("setup", "call", "teardown"))
            if teardown != "passed":
                raise pytest.UsageError("Windows test teardown did not pass")
            if setup == "passed" and call in ("passed", "skipped", "xfailed"):
                cases[case] = call
            elif setup in ("skipped", "xfailed") and call is None:
                cases[case] = setup
            else:
                raise pytest.UsageError("Windows test result was not terminal")
        row = {
            "partition": self.shard,
            "universeCount": len(self.universe),
            "universeSha256": fingerprint(self.universe),
            "planSha256": fingerprint(f"{i}\t{case}" for i, nodes in self.assignments.items() for case in nodes),
            "selectedCount": len(selected),
            "selectedSha256": fingerprint(selected),
            "pytestExit": int(exitstatus),
            "cases": cases,
        }
        temp = self.path.with_suffix(".tmp")
        with temp.open("x", encoding="utf-8") as file:
            json.dump(row, file, ensure_ascii=False, sort_keys=True)
        temp.replace(self.path)


def pytest_configure(config):
    path = Path(os.environ["IZO_WINDOWS_GATE_PYTEST_RECEIPT"])
    profile = Path(os.environ["IZO_WINDOWS_GATE_PROFILE"])
    shard = int(os.environ["IZO_WINDOWS_GATE_SHARD"])
    if not path.is_absolute() or path.exists() or not profile.is_absolute() or shard not in range(1, PARTITIONS + 1):
        raise pytest.UsageError("invalid isolated Windows partition configuration")
    config.pluginmanager.register(GateEvidence(path, profile, shard), "izo-windows-gate-evidence")
