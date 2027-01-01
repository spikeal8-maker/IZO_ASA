"""Synthetic gate failures, including the independent artifact-consumer check."""
import json
from pathlib import Path
import subprocess

import pytest

from tools.agent_system import audit, audit_structure as checks
from tools.ci_windows_gate_receipts import require_package

ROOT = Path(__file__).resolve().parents[1]
HEAD, BASE = "e" * 40, "d" * 40


def test_source_and_context_are_pinned_to_reviewed_git_blobs():
    reviewed = json.loads((ROOT / "architecture/drift-policy.json").read_bytes())
    blobs = checks.fingerprints(ROOT, checks.build_index(ROOT))
    checks.check_fingerprints(reviewed["contextBlobs"], blobs)
    with pytest.raises(ValueError, match="duplicate context fingerprint"):
        checks.check_fingerprints(reviewed["contextBlobs"] * 2, blobs)
    for name in ("backend/main.py", "docs/context/chat.md"):
        with pytest.raises(ValueError, match="fingerprint"):
            checks.check_fingerprints(reviewed["contextBlobs"], {**blobs, name: "0" * 40})


@pytest.mark.parametrize("stale", ["frontend_map", "backend_map", "architecture_inventory", "contract_graph",
                                   "context_index", "product_flow_map"])
def test_canonical_map_failure_blocks_audit(stale, monkeypatch):
    def run(command, **kwargs):
        assert command[-1] == "--check" and kwargs["cwd"] == ROOT
        return subprocess.CompletedProcess(command, int(f"generate_{stale}." in command[-2]))

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError, match="generated drift"):
        checks.check_maps(ROOT)


@pytest.mark.parametrize("defect", ["worker", "integration", "listener", "route", "duplicate", "owner",
                                    "unknown_worker", "unknown_listener", "unknown_integration", "unknown_route"])
def test_unowned_or_duplicate_observations_are_blocked(defect):
    route = dict(method="GET", path="/api/status", handler="status", line=3)
    source = {"GET /api/status|status|3": ["backend/main.py"]}
    data = {"routes": {"items": [route], "count": 1},
            "tasks": {"items": [dict(id="queue", kind="worker", owner="worker")]},
            "listeners": [dict(id="api", evidence_files=["server"], bind="localhost")],
            "integrations": [dict(id="api", source="client")]}
    baseline = {("GET", "/api/status", "status", "backend/main.py")}
    policy = {"routeOwners": []}
    graph = {"flows": {}}
    assert checks.check_owners(data, baseline, source, graph, policy)["routes"] == 1
    if defect == "worker":
        data["tasks"]["items"][0]["owner"] = ""
    if defect == "integration":
        data["integrations"][0]["source"] = ""
    if defect == "listener":
        data["listeners"][0]["evidence_files"] = []
    if defect == "unknown_worker":
        data["tasks"]["items"][0]["owner"] = " Unknown "
    if defect == "unknown_listener":
        data["listeners"][0]["evidence_files"] = ["unknown"]
    if defect == "unknown_integration":
        data["integrations"][0]["source"] = "unknown"
    if defect == "unknown_route":
        policy["routeOwners"] = [dict(route, source="backend/main.py", owner="unknown")]
    if defect == "route":
        baseline.clear()
    if defect == "duplicate":
        data["routes"]["items"].append(dict(route, handler="shadow"))
        source["GET /api/status|shadow|3"] = ["other.py"]
    if defect == "owner":
        policy["routeOwners"] = [dict(route, source="backend/main.py", owner=owner) for owner in ("a", "b")]
    with pytest.raises(ValueError):
        checks.check_owners(data, baseline, source, graph, policy)


def test_router_owner_is_bound_to_source_and_resolved_mount():
    rows = [dict(method="POST", path="/generate", handler="generate", line=i) for i in [76, 140]]
    sources = {"POST /generate|generate|76": ["video.py"], "POST /generate|generate|140": ["studio.py"]}
    data = {"routes": {"items": rows, "count": 2},
            "tasks": {"items": [dict(id="queue", kind="worker", owner="worker")]},
            "listeners": [dict(id="api", evidence_files=["server"], bind="localhost")],
            "integrations": [dict(id="api", source="client")]}
    known = {("POST", "/generate", "generate", path) for path in ["video.py", "studio.py"]}
    edges = [{"from": "flow:video", "to": "api:POST /api/video/polza/generate"},
             {"from": "api:POST /api/video/polza/generate", "to": "location:video.py#76"}]
    graph = {"flows": {"video": {"edges": edges, "owner": "video"}}}
    empty = {"routeOwners": []}
    assert checks.check_owners(data, known, sources, graph, empty)["routes"] == 2
    with pytest.raises(ValueError, match="conflicting route owner"):
        checks.check_owners(data, known, sources, graph, {
            "routeOwners": [dict(rows[0], source="video.py", owner="chat")]})
    sources["POST /generate|generate|140"] = ["moved.py"]
    with pytest.raises(ValueError, match="ownerless route"):
        checks.check_owners(data, known, sources, graph, empty)
    sources["POST /generate|generate|140"] = ["studio.py"]
    sources["POST /generate|generate|200"] = ["third.py"]
    rows.append(dict(rows[0], line=200))
    data["routes"]["count"] = 3
    with pytest.raises(ValueError, match="ownerless route"):
        checks.check_owners(data, known, sources, graph, empty)
    policy = {"routeOwners": [dict(rows[2], source="third.py", owner="another")]}
    assert checks.check_owners(data, known, sources, graph, policy)["routes"] == 3


def receipt():
    metrics = {k: {} for k in ("inventory", "inventoryDelta", "protectedDelta", "growth",
                                 "newAboveNormal", "newAboveSoft")}
    report = {
        "dependencies": {"delta": {"added": [], "removed": []}}, "checksAsOf": "2027-01-01",
        "coldContext": "unknown", "delta": {"security": {}, "testHealth": {}},
        "version": 1, "headSha": HEAD, "baseSha": BASE, "packageId": "audit", "run": "56", "attempt": 2,
        "history": {
            "nextAction": "continue package checks",
            "candidate": {**metrics, "packageId": "audit", "headSha": HEAD, "baseSha": BASE},
            "checkpoint": {**metrics, "required": True, "headSha": BASE, "packages": [
                {**metrics, "headSha": c * 40, "packageId": c} for c in "bcd"
            ]},
        },
        "structure": {"generated": "checked", "reviewedBlobs": 1, "ownership": {"ownerless": [], "duplicates": []}},
        "policies": {name: {"checked": True} for name in ("testHealth", "security", "performance", "recovery", "runtime")},
    }
    report["contentSha256"] = audit._digest(report)
    return report


def test_aggregate_requires_a_bound_package_and_complete_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "target_base", lambda _: BASE)
    result = {"head": HEAD, "runId": "56", "attempt": 2}
    path = tmp_path / "partition-1.json"

    def write(report):
        path.write_text(json.dumps({"partition": 1, "packageHealth": report}), encoding="utf-8")

    with pytest.raises(ValueError, match="missing"):
        require_package(tmp_path, dict(result))
    write(receipt())
    assert require_package(tmp_path, dict(result))["packageHealth"] == receipt()
    with pytest.raises(ValueError, match="mixed"):
        require_package(tmp_path, dict(result, attempt=3))
    broken = receipt()
    del broken["history"]["checkpoint"]
    write(broken)
    with pytest.raises(ValueError, match="inconsistent"):
        require_package(tmp_path, dict(result))
    del broken["contentSha256"]
    broken["contentSha256"] = audit._digest(broken)
    write(broken)
    with pytest.raises(ValueError, match="three-package"):
        require_package(tmp_path, dict(result))


@pytest.mark.parametrize("key", ["dependencies", "delta", "checksAsOf", "coldContext"])
def test_digest_alone_cannot_replace_checkpoint_metrics(key):
    broken = receipt()
    del broken[key], broken["contentSha256"]
    broken["contentSha256"] = audit._digest(broken)
    with pytest.raises(ValueError, match="incomplete checkpoint metrics"):
        audit.validate_receipt(broken, HEAD, BASE, "56", 2)
