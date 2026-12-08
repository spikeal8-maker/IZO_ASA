from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

HEAD = "a" * 40
SCRIPT = Path(__file__).with_name("plan_pytest_shards.py")
A, B, C = ("backend/test_alpha.py", "backend/test_beta.py", "backend/test_gamma.py")
D, E = ("tools/test_agent_env_ready.py", "tools/test_agent_env_runtime.py")
ROWS = {name: {"totalSeconds": seconds, "selected": 4, "finished": 4, "selectionSha256": hex(i)[2:] * 64}
        for i, (name, seconds) in enumerate(((A, 100), (B, 75), (C, 33), (D, 40), (E, 42)), 1)}


def evidence(directory, rows, **metadata):
    directory.mkdir(exist_ok=True)
    (directory / "metadata.json").write_text(json.dumps({
        "exactHead": HEAD, "expectedHead": HEAD, "exitCode": 0, "pytestProcessLeakCheck": "PASS", **metadata,
    }), encoding="utf-8")
    (directory / "pytest-module-timing.json").write_text(
        json.dumps({"schemaVersion": 1, "pytestExitCode": 0, "modules": rows}), encoding="utf-8",
    )
    return directory


def invoke(serial, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--head", HEAD, "--serial", str(serial), *map(str, args)],
        capture_output=True, check=False, text=True, timeout=15,
    )


def test_deterministic_balancing_keeps_port_group_and_skips_no_file(tmp_path):
    serial = evidence(tmp_path / "serial", ROWS)
    first = invoke(serial)
    assert first.returncode == 0, first.stderr
    plan = json.loads(first.stdout)
    assert plan["status"] == "PLAN_ONLY" and plan["exactHead"] == HEAD
    jobs = plan["shards"]
    assert sorted(row for job in jobs for row in job["modules"]) == sorted(ROWS)
    assert sum(job["tests"] for job in jobs) == 20
    assert any({D, E} <= set(job["modules"]) for job in jobs)
    assert sorted(job["seconds"] for job in jobs) == [82, 100, 108]
    reverse = evidence(tmp_path / "reverse", dict(reversed(list(ROWS.items()))))
    assert invoke(reverse).stdout == first.stdout


@pytest.mark.parametrize("problem", [None, "missing-shard", "duplicate-file", "wrong-shard", "wrong-head",
                                         "failed-cleanup", "different-tests", "incomplete-run", "invalid-path"])
def test_verify_rejects_bad_shard_evidence(tmp_path, problem):
    serial = evidence(tmp_path / "serial", ROWS)
    jobs = json.loads(invoke(serial).stdout)["shards"]
    args = []
    matrix = [{name: dict(ROWS[name]) for name in j["modules"]} for j in jobs]
    if problem == "missing-shard":
        matrix.pop()
    elif problem == "duplicate-file":
        matrix[1].update(matrix[0])
    elif problem == "wrong-shard":
        matrix[0], matrix[1] = matrix[1], matrix[0]
    elif problem == "different-tests":
        next(iter(matrix[0].values()))["selectionSha256"] = "0" * 64
    elif problem == "incomplete-run":
        next(iter(matrix[0].values()))["finished"] = 3
    elif problem == "invalid-path":
        matrix[0]["backend/../test_escape.py"] = ROWS[A]
    for idx, rows in enumerate(matrix):
        meta = {}
        if idx == 0 and problem == "wrong-head":
            meta["exactHead"] = "b" * 40
        elif idx == 0 and problem == "failed-cleanup":
            meta["pytestProcessLeakCheck"] = "UNKNOWN"
        args += ["--verify-shard", evidence(tmp_path / f"shard-{idx}", rows, **meta)]
    result = invoke(serial, *args)
    if problem is None:
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["status"] == "COLLECTION_PARITY_OK"
    else:
        assert result.returncode == 2 and "SHARD_EVIDENCE_REJECTED" in result.stderr


def test_rejects_affinity_overlap_and_unknown_inputs(tmp_path):
    serial = evidence(tmp_path / "serial", ROWS)
    assert invoke(serial, "--keep-together", f"{D},{C}").returncode == 2
    assert invoke(serial, "--keep-together", f"{C},backend/test_missing.py").returncode == 2
    assert invoke(serial, "--keep-together", f"{A},{B}", "--count", 2).returncode == 0
