"""Synthetic comparisons only. Actual samples are produced by pytest and Vite."""
import json
import sys

import pytest

from tools import performance_baseline as perf


def receipts(monkeypatch, head="a", run="11"):
    monkeypatch.setenv("IZO_EXPECTED_HEAD_SHA", head * 40)
    monkeypatch.setenv("GITHUB_SHA", "f" * 40)  # GitHub's PR merge commit differs from the checkout.
    monkeypatch.setenv("GITHUB_RUN_ID", run)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    backend = perf.backend_receipt({
        name: [100] * 5 for name in perf.POLICY["suites"]["backend"]["metrics"]
    })
    frontend = {
        "version": 1, "suite": "frontend", "head": head * 40, "run": run, "attempt": "1",
        "environment": {
            "os": "win32", "release": "test", "arch": "x64", "cpus": 4,
            "node": "v24", "vite": "8",
        },
        "samples": {
            "vite_ns": [100], "bundle_bytes": [1000], "javascript_bytes": [600], "css_bytes": [300],
        },
    }
    return backend, frontend


def log(*records):
    return "\n".join(["unrelated CI output", *(
        "2026-01-01T00:00:00Z shard " + perf.MARKER + json.dumps(row) for row in records
    )])


def test_sustained_regression_survives_noise_and_keeps_raw_samples(monkeypatch):
    reference = log(*receipts(monkeypatch))
    backend, frontend = receipts(monkeypatch, "b", "12")
    assert backend["head"] == "b" * 40
    backend["samples"]["bootstrap_ns"] = [91, 93, 116, 117, 118]
    backend["samples"]["backlog_ns"] = [100, 103, 99, 98, 100000]
    backend["samples"]["health_ns"] = [115] * 5
    frontend["samples"]["bundle_bytes"] = [1151]
    result = perf.report(log(backend, frontend), reference)
    assert result["review"] == ["backend.bootstrap_ns", "frontend.bundle_bytes"]
    stats = result["suites"]["backend"]["metrics"]["bootstrap_ns"]
    assert stats["median"] == 116 and stats["referenceMedian"] == 100
    assert stats["changePercent"] == 16 and stats["samples"] == backend["samples"]["bootstrap_ns"]
    assert result["suites"]["frontend"]["metrics"]["bundle_bytes"]["changePercent"] == 15.1


@pytest.mark.parametrize("field", ["head", "run", "attempt"])
def test_mixed_candidate_rejected(monkeypatch, field):
    backend, frontend = receipts(monkeypatch)
    frontend[field] = "c" * 40 if field == "head" else "2"
    with pytest.raises(ValueError, match="mixed"):
        perf.report(log(backend, frontend))


@pytest.mark.parametrize("value", [True, -1, 0, "10", None, 1.5])
def test_bad_samples_rejected(monkeypatch, value):
    backend, frontend = receipts(monkeypatch)
    backend["samples"]["gallery_ns"][1] = value
    with pytest.raises(ValueError, match="invalid sample"):
        perf.report(log(backend, frontend))


def test_incompatible_or_incomplete_evidence_rejected(monkeypatch):
    backend, frontend = receipts(monkeypatch)
    reference = log(backend, frontend)
    with pytest.raises(ValueError, match="missing CI source identity"):
        perf.report(log(dict(backend, head="local"), dict(frontend, head="local")))
    with pytest.raises(ValueError, match="incomplete candidate"):
        perf.report(log(backend))
    with pytest.raises(ValueError, match="duplicate"):
        perf.report(log(backend, frontend, frontend))
    with pytest.raises(ValueError, match="version"):
        perf.report(log(backend, dict(frontend, version=0)))
    frontend["environment"]["node"] = "v26"
    with pytest.raises(ValueError, match="incompatible frontend"):
        perf.report(log(backend, frontend), reference)
    frontend["samples"]["bundle_bytes"] = [200]
    with pytest.raises(ValueError, match="inconsistent bundle"):
        perf.report(log(backend, frontend))
    backend["samples"]["health_ns"].pop()
    with pytest.raises(ValueError, match="sample count"):
        perf.report(log(backend, frontend))
    del backend["samples"]["health_ns"]
    with pytest.raises(ValueError, match="performance metric"):
        perf.report(log(backend, frontend))


def test_single_candidate_cli(monkeypatch, tmp_path, capsys):
    candidate = tmp_path / "candidate.log"
    candidate.write_text(log(*receipts(monkeypatch)), encoding="utf-8-sig")
    monkeypatch.setattr(sys, "argv", ["performance_baseline", str(candidate)])
    perf.main()
    result = json.loads(capsys.readouterr().out)
    assert result["candidate"] == {"head": "a" * 40, "run": "11", "attempt": "1"}
    assert result["reference"] is None and not result["review"]
