"""Windows timing is optional, separate from the exact required receipt."""
import json
from types import SimpleNamespace

import pytest

from tools.ci_windows_gate_plugin import GateEvidence


FIRST = "backend/test_one.py::test_pass"
SECOND = "backend/test_one.py::test_skip"
LAST = "tools/test_two.py::test_pass"


def sample(tmp_path, duration=0.25):
    profile = tmp_path / "profile.json"
    profile.write_text('{"modules":{}}', encoding="utf-8")
    gate = GateEvidence(tmp_path / "receipt.json", profile, 2)
    gate.universe = (FIRST, SECOND, LAST)
    gate.assignments = {2: gate.universe}
    for node in gate.universe:
        phases = [("setup", "passed", 0.125), ("call", "passed", duration), ("teardown", "passed", 0.125)]
        if node == SECOND:
            phases = [("setup", "skipped", 0.125), ("teardown", "passed", 0.125)]
        windows = node.replace("/", "\\")
        for when, outcome, seconds in phases:
            gate.pytest_runtest_logreport(SimpleNamespace(
                nodeid=windows, when=when, outcome=outcome, skipped=outcome == "skipped", duration=seconds,
            ))
        gate.pytest_runtest_logfinish(windows, None)
    gate.pytest_sessionfinish(None, pytest.ExitCode.OK)
    receipt = json.loads(gate.path.read_text(encoding="utf-8"))
    assert receipt["cases"] == {FIRST: "passed", SECOND: "skipped", LAST: "passed"}
    assert receipt["selectedCount"] == 3 and "timing" not in receipt and "modules" not in receipt
    return gate


def test_reports_only_canonical_module_totals(tmp_path):
    gate = sample(tmp_path)
    output = []
    gate.pytest_terminal_summary(SimpleNamespace(write_line=output.append), pytest.ExitCode.OK, None)
    assert len(output) == 1
    marker, payload = output[0].split(" ", 1)
    assert marker == "IZO_WINDOWS_MODULE_TIMING"
    assert json.loads(payload) == {
        "schema": 1, "shard": 2, "modules": {"backend/test_one.py": [750, 2], "tools/test_two.py": [500, 1]},
    }
    assert "::" not in payload and str(tmp_path) not in payload


@pytest.mark.parametrize("duration", [float("nan"), float("inf"), -0.5, None])
def test_bad_duration_does_not_change_gate_receipt(tmp_path, duration):
    gate = sample(tmp_path, duration)
    output = []
    gate.pytest_terminal_summary(SimpleNamespace(write_line=output.append), pytest.ExitCode.OK, None)
    assert output == []


def test_partial_or_failed_run_does_not_emit_calibration(tmp_path):
    gate = sample(tmp_path)
    output = []
    gate.pytest_terminal_summary(SimpleNamespace(write_line=output.append), pytest.ExitCode.TESTS_FAILED, None)
    del gate.phase_ms[FIRST]
    gate.pytest_terminal_summary(SimpleNamespace(write_line=output.append), pytest.ExitCode.OK, None)
    assert output == []
