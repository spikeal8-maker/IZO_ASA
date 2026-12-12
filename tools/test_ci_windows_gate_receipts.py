import json

import pytest

from tools.ci_windows_gate_receipts import aggregate, finalize
from tools.ci_windows_partition import fingerprint


HEAD = "a" * 40


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")
    return path


def test_receipts_require_exact_policy_and_complete_assignment(tmp_path):
    nodes = [f"backend/test_part{i}.py::test_result" for i in range(1, 5)]
    plan = fingerprint(f"{i}\t{node}" for i, node in enumerate(nodes, 1))
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    out = tmp_path / "receipts"
    out.mkdir()
    meta = write(inputs / "meta.json", {
        "expectedHead": HEAD, "exactHead": HEAD, "exitCode": 0,
        "workflowRun": "37", "workflowAttempt": 1, "pytestProcessLeakCheck": "PASS",
    })
    health_obj = {"policy": {"status": "PASS"}, "evidenceStatus": "AVAILABLE", "cleanup": {"count": 0}}
    health = write(inputs / "health.json", health_obj)
    for i, node in enumerate(nodes, 1):
        raw = write(inputs / "raw.json", {
            "partition": i, "universeCount": 4, "universeSha256": fingerprint(nodes),
            "planSha256": plan, "selectedCount": 1, "selectedSha256": fingerprint([node]),
            "pytestExit": 0, "cases": {node: "passed"},
        })
        metadata = json.loads(meta.read_bytes())
        metadata.pop("windowsFrontendGates", None)
        write(meta, metadata)
        with pytest.raises(ValueError, match="frontend gate proof missing"):
            finalize(raw, health, meta, out / "rejected.json", i)
        metadata["windowsFrontendGates"] = "NOT_ASSIGNED" if i == 1 else "PASS"
        write(meta, metadata)
        with pytest.raises(ValueError, match="wrong shard"):
            finalize(raw, health, meta, out / "rejected.json", i)
        metadata["windowsFrontendGates"] = "PASS" if i == 1 else "NOT_ASSIGNED"
        write(meta, metadata)
        finalize(raw, health, meta, out / f"partition-{i}.json", i)
    assert aggregate(out, HEAD, "37", 1)["selected"] == 4
    with pytest.raises(ValueError, match="another commit or CI run"):
        aggregate(out, HEAD, "37", 2)
    health_obj["cleanup"]["count"] = 1
    write(health, health_obj)
    with pytest.raises(ValueError, match="cleanup"):
        finalize(raw, health, meta, out / "rejected.json", 4)
    for p in out.glob("partition-*.json"):
        row = json.loads(p.read_bytes())
        row["planSha256"] = "0" * 64
        write(p, row)
    with pytest.raises(ValueError, match="planned partition"):
        aggregate(out, HEAD, "37", 1)
    (out / "partition-4.json").unlink()
    with pytest.raises(ValueError, match="four same-run"):
        aggregate(out, HEAD, "37", 1)
