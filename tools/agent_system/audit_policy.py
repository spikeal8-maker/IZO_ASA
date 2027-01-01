"""Read-only checks on reviewed contracts, independent of production and live scanners."""

from __future__ import annotations

import ast
from datetime import date
import json
from pathlib import Path

from tools import generate_runtime_health as runtime
from tools import supply_chain_audit as npm
from tools import supply_chain_floor as floor
from tools import test_health_audit as health
from .package import AgentPackageError, normalize_scope, parse_manifest


def _file(root, name):
    path = root / normalize_scope(name, allow_subtree=False)
    if not path.resolve().is_relative_to(root) or not path.is_file():
        raise ValueError(f"missing or unsafe policy reference: {name}")
    return path


def _read(root, name):
    return json.loads(_file(root, name).read_text(encoding="utf-8"))


def _manifest(root, name, *required):
    task = parse_manifest(_file(root, f"tasks/STAB-{name}-001.toml"))
    for source in required:
        if source not in task.declared_files:
            raise ValueError(f"{task.id}: undeclared reference {source}")
        _file(root, source)
    return task


def _security(policy, today):
    if (policy["package"] != "STAB-SUPPLY-CHAIN-001" or policy["version"] != 4
            or policy["npmAudit"]["highCriticalPolicy"] != "deny-unless-exact-tracked-exception"
            or any(policy[k]["requiredStatus"] != "AVAILABLE" for k in ("npmAudit", "pythonAudit", "secretScan"))):
        raise ValueError("security policy floor changed")
    dates, counts = [], {}
    for kind, entries, validate in (
        ("npm", policy["baselineExceptions"], npm._exception_error),
        ("python", policy["pythonAudit"]["baselineExceptions"], floor._validate_python_exception),
        ("licenses", policy["licenses"]["reviews"], floor._validate_license_review),
    ):
        if not isinstance(entries, list):
            raise ValueError(f"invalid {kind} reviews")
        counts[kind] = len(entries)
        for i, entry in enumerate(entries):
            errors = validate(entry, i, as_of=today)
            if errors:
                raise ValueError(errors[0])
            dates.append(date.fromisoformat(entry["reviewBy"]).isoformat())
    return {**counts, "nextReview": min(dates, default=None)}


def _test_health(policy, today):
    if (policy["package"] != "STAB-TEST-HEALTH-001" or policy["slice"] != "observability-non-regression"
            or policy["schemaVersion"] != 3):
        raise ValueError("test health enforcement missing")
    violations = health._validate_debt_reviews(policy, {"startedAt": today.isoformat()})
    if violations:
        raise ValueError(violations[0])
    counts = {kind: policy["acceptedBaseline"][kind]["total"] for kind in ("warnings", "cleanup")}
    if any(type(n) is not int or n != 0 for n in counts.values()):
        raise ValueError("test health zero-debt target changed")
    return counts


def _tests(root, name):
    path = _file(root, name)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=name)
    return {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")}


def _recovery(root):
    task = _manifest(root, "DATA-RECOVERY", "backend/app/storage/backup.py", "backend/app/storage/backup_manifest.py",
                     "tools/backup_production.py", "tools/backup_transport.py", "docs/backup-restore-runbook-20260713.md")
    required = {"backend/test_restore_readiness.py", "tools/test_backup_restore.py",
                "tools/test_backup_transport.py", "tools/test_backup_retention.py"}
    if not required.issubset(task.targeted_tests) or task.risk_class != "high-assurance":
        raise ValueError("recovery evidence missing")
    for name in task.targeted_tests:
        if not _tests(root, name):
            raise ValueError(f"empty recovery tests: {name}")
    return {"package": task.id, "testFiles": len(task.targeted_tests)}


def _runtime(root, today):
    source = "architecture/runtime-health.json"
    _manifest(root, "RUNTIME-HEALTH", source, "tools/generate_runtime_health.py", "tools/test_runtime_health_contract.py")
    reviewed = _read(root, source)
    for row in reviewed["components"]:
        if row["owner"].strip().lower() in {"", "unknown"}:
            raise ValueError(f"runtime ownership missing: {row['id']}")
        if row["kind"] in {"integration", "adapter"}:
            _file(root, row["owner"])
    report = runtime.build(reviewed, _read(root, "docs/generated/architecture-inventory.json"),
                           _read(root, "architecture/contract.json"), today)
    tests, expiries = {}, []
    critical = {"generation-consumer", "feed-video-publication", "polza-video-consumer", "polza-catalog-autorefresh"}
    for row in report["components"]:
        if row["kind"] == "worker" and row["id"] in critical and not row.get("recoveryTests"):
            raise ValueError(f"missing runtime recovery tests: {row['id']}")
        if "waiver" in row:
            expiries.append(row["waiver"]["expires"])
        refs = row.get("recoveryTests", [])
        if not isinstance(refs, list) or len(set(refs)) != len(refs):
            raise ValueError(f"invalid runtime recovery tests: {row['id']}")
        for ref in refs:
            path, case = ref.split("::")
            if path not in tests:
                tests[path] = _tests(root, path)
            if case not in tests[path]:
                raise ValueError(f"stale runtime recovery test: {ref}")
    return {"components": len(report["components"]), "waivers": len(expiries), "nextExpiry": min(expiries, default=None)}


# Versioned workload identities. performance_baseline.validate checks observations when reading run logs.
_WORKLOADS = {
    "backend": (1, 5, "python sqlite", "bootstrap_ns health_ns gallery_ns backlog_ns sqlite_bytes test_phase_ns"),
    "frontend": (0, 1, "node vite", "vite_ns bundle_bytes javascript_bytes css_bytes"),
}


def _performance(root):
    source = "architecture/performance-policy.json"
    _manifest(root, "PERFORMANCE", source, "tools/performance_baseline.py", "tools/test_performance_baseline.py",
              "backend/test_performance_baseline_local.py", "frontend/vite.config.ts")
    policy = _read(root, source)
    suites = policy["suites"]
    threshold = policy["reviewIncreasePercent"]
    if (type(policy["version"]) is not int or policy["version"] != 1 or set(suites) != set(_WORKLOADS)
            or type(threshold) is not int or threshold != 15):
        raise ValueError("unreviewed performance policy")
    for name, (warmup, runs, extra, keys) in _WORKLOADS.items():
        spec = suites[name]
        env = ("os release arch cpus " + extra).split()
        if (type(spec["warmup"]) is not int or type(spec["samples"]) is not int
                or (spec["warmup"], spec["samples"]) != (warmup, runs)
                or not isinstance(spec["environment"], list) or sorted(spec["environment"]) != sorted(env)
                or set(spec["metrics"]) != set(keys.split())
                or any(not isinstance(v, str) or not v.strip() for v in spec["metrics"].values())):
            raise ValueError(f"invalid performance workload: {name}")
    return {"version": policy["version"], "reviewIncreasePercent": threshold, "suites": sorted(suites)}


def audit_policies(root: Path, today: date) -> dict:
    """Return policy metadata only. Never imply that the scanners, benchmarks or restores passed."""
    try:
        root = root.resolve(strict=True)
        return {
            "security": _security(_read(root, "architecture/security-policy.json"), today),
            "testHealth": _test_health(_read(root, "architecture/test-health-policy.json"), today),
            "recovery": _recovery(root),
            "runtime": _runtime(root, today),
            "performance": _performance(root),
        }
    except (OSError, AgentPackageError, KeyError, TypeError, AttributeError, SyntaxError, IndexError, RecursionError) as exc:
        raise ValueError(f"invalid policy or reference: {exc}") from exc
