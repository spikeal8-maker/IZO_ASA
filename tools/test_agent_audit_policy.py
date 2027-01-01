"""Offline contract drift checks on the real references and isolated corrupt projections."""

from dataclasses import replace
from datetime import date
import json
from pathlib import Path

import pytest

from tools.agent_system import audit_policy as audit

ROOT = Path(__file__).resolve().parents[1]
AS_OF = date(2027, 1, 1)


def test_current_policy_references_are_resolvable_and_compact():
    report = audit.audit_policies(ROOT, AS_OF)
    assert report["recovery"]["testFiles"] >= 4
    assert report["runtime"]["components"] > 0
    assert report["performance"]["suites"] == ["backend", "frontend"]
    assert report["testHealth"] == {"warnings": 0, "cleanup": 0}
    assert json.loads(json.dumps(report)) == report


@pytest.mark.parametrize("kind", ["npm", "python", "licenses"])
def test_security_exceptions_expire_even_without_scanner_findings(kind):
    policy = audit._read(ROOT, "architecture/security-policy.json")
    entry = dict(package="fixture", owner="test", reason="fixture", issue="#1", reviewBy="2027-01-01",
                 severity="high", remediation="upgrade", classification="production")
    if kind == "npm":
        policy["baselineExceptions"] = [dict(entry, affectedRange="1", advisories=["sample"])]
    elif kind == "python":
        policy["pythonAudit"]["baselineExceptions"] = [dict(entry, installedVersion="1", advisoryIds=["sample"])]
    else:
        policy["licenses"]["reviews"] = [dict(entry, ecosystem="frontend", resolvedVersion="1", license="MIT")]
    assert audit._security(policy, AS_OF)[kind] == 1
    with pytest.raises(ValueError, match="EXPIRED"):
        audit._security(policy, date(2027, 1, 2))


@pytest.mark.parametrize("defect", ["schema", "test", "waiver", "owner", "listener", "metric", "sample", "review"])
def test_corrupt_contract_fails_closed(monkeypatch, defect):
    read = audit._read

    def corrupt(root, name):
        doc = read(root, name)
        if name == "architecture/runtime-health.json":
            worker = next(row for row in doc["components"] if row["id"] == "generation-consumer")
            if defect == "test":
                worker["recoveryTests"] = ["backend/test_application_lifespan.py::test_deleted"]
            elif defect == "waiver":
                worker["waiver"]["expires"] = AS_OF.isoformat()
            elif defect == "owner":
                worker["owner"] = ""
            elif defect == "listener":
                next(row for row in doc["components"] if row["kind"] == "listener")["owner"] = "unknown"
        elif name == "architecture/security-policy.json" and defect == "review":
            doc["licenses"]["reviews"] = {}
        elif name == "architecture/performance-policy.json":
            if defect == "metric":
                del doc["suites"]["frontend"]["metrics"]["vite_ns"]
            elif defect == "sample":
                doc["suites"]["frontend"]["samples"] = True
        elif name == "architecture/test-health-policy.json" and defect == "schema":
            del doc["acceptedBaseline"]
        return doc

    monkeypatch.setattr(audit, "_read", corrupt)
    with pytest.raises(ValueError):
        audit.audit_policies(ROOT, AS_OF)


@pytest.mark.parametrize("missing", [True, False])
def test_recovery_manifest_must_link_real_tests(monkeypatch, missing):
    task = audit.parse_manifest(ROOT / "tasks/STAB-DATA-RECOVERY-001.toml")
    tests = task.targeted_tests[:-1] if missing else (*task.targeted_tests, "tools/test_deleted_recovery.py")
    monkeypatch.setattr(audit, "_manifest", lambda *_: replace(task, targeted_tests=tests))
    with pytest.raises(ValueError):
        audit._recovery(ROOT)
