from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
A = """import time
import pytest

@pytest.fixture
def phases():
    time.sleep(.007)
    yield
    time.sleep(.007)

@pytest.mark.parametrize('param', ['PRIVATE_MARKER', 'second'])
def test_timed(phases, param, subtests):
    time.sleep(.007)
    with subtests.test(msg=param):
        assert param

def test_skip():
    pytest.skip("PRIVATE_MARKER")

def test_fail():
    assert False, "PRIVATE_MARKER"
"""
B = """import pytest

@pytest.fixture
def broken():
    raise ValueError("PRIVATE_MARKER")

def test_setup_error(broken):
    pass
"""


def run(root, label, *selected, enabled=True, blocked=False):
    out = root / label
    out.mkdir()
    report = out / "pytest-module-timing.json"
    if blocked:
        report.mkdir()
    pythonpath = os.pathsep.join(filter(None, (str(ROOT), os.environ.get("PYTHONPATH"))))
    env = dict(os.environ, IZO_TEST_HEALTH_TELEMETRY=str(out / "health.json"),
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONPATH=pythonpath)
    env.pop("PYTEST_ADDOPTS", None)
    if enabled:
        env["IZO_PYTEST_MODULE_TIMING"] = "1"
    else:
        env.pop("IZO_PYTEST_MODULE_TIMING", None)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tools.test_health_pytest_plugin", *selected],
        cwd=root, env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    health = out / "health.json"
    assert health.is_file(), result.stdout + result.stderr
    return result, health.read_bytes(), report


def suite(root):
    (root / "test_a.py").write_text(A, encoding="utf-8")
    (root / "test_b.py").write_text(B, encoding="utf-8")


def test_timing_keeps_health_exit_and_data_minimal(tmp_path):
    suite(tmp_path)
    old, old_health, absent = run(tmp_path, "old", "test_a.py", "test_b.py", enabled=False)
    new, new_health, path = run(tmp_path, "new", "test_a.py", "test_b.py")
    blocked, blocked_health, unavailable = run(tmp_path, "blocked", "test_a.py", "test_b.py", blocked=True)

    assert old.returncode == new.returncode == blocked.returncode == 1
    assert old_health == new_health == blocked_health
    summary = "1 failed, 2 passed, 1 skipped, 1 error, 2 subtests passed"
    assert all(summary in r.stdout for r in (old, new, blocked))
    assert not absent.exists() and unavailable.is_dir()
    assert "IZO_MODULE_TIMING_UNAVAILABLE" in blocked.stdout
    raw = path.read_text(encoding="utf-8")
    assert "PRIVATE_MARKER" not in raw and str(tmp_path) not in raw
    report = json.loads(raw)
    assert report["pytestExitCode"] == 1
    a, b = [report["modules"][f"test_{name}.py"] for name in "ab"]
    assert (a["selected"], a["finished"], b["selected"], b["finished"]) == (4, 4, 1, 1)
    assert all(a["phaseSeconds"][phase] > 0 for phase in ("setup", "call", "teardown"))
    assert b["phaseSeconds"]["call"] == 0


def test_shards_preserve_collection_fingerprints_not_just_counts(tmp_path):
    suite(tmp_path)
    serial = run(tmp_path, "serial", "test_a.py", "test_b.py")[2]
    first = run(tmp_path, "first", "test_a.py")[2]
    second = run(tmp_path, "second", "test_b.py")[2]
    old = run(tmp_path, "one", "test_a.py::test_timed[PRIVATE_MARKER]")[2]
    new = run(tmp_path, "two", "test_a.py::test_timed[second]")[2]

    def fingerprint(path):
        report = json.loads(path.read_text(encoding="utf-8"))
        return {key: (row["selected"], row["finished"], row["selectionSha256"])
                for key, row in report["modules"].items()}

    assert fingerprint(serial) == fingerprint(first) | fingerprint(second)
    a, b = [fingerprint(p)["test_a.py"] for p in (old, new)]
    assert a[:2] == b[:2] == (1, 1)
    assert a[2] != b[2]
