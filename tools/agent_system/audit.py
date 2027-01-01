"""Static package audit. No application imports, production data or network requests."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from . import enforce
from .audit_domains import audit_domains
from .audit_history import build_history, verify_history
from .audit_policy import audit_policies
from .audit_structure import check_maps, structure


def target_base(root: Path) -> str:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if os.environ.get("GITHUB_ACTIONS") == "true" and event_path:
        event = json.loads(Path(event_path).read_bytes())
        if "pull_request" in event:
            return event["pull_request"]["base"]["sha"]
        if event.get("before") and event["before"] != "0" * 40:
            return event["before"]
    # For a local branch use the active contract, not the parent of the last fixup.
    status = (root / "docs/NOW.md").read_text(encoding="utf-8")
    match = re.search(r"^active_task_contract: (tasks/[A-Z0-9-]+\.toml)$", status, re.M)
    if not match:
        raise ValueError("supply the reviewed base SHA")
    return enforce.parse_manifest(root / match[1]).base_sha


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_receipt(receipt, head, base, run, attempt):
    """Check a downloaded checkpoint even on the shallow aggregation checkout."""
    if not isinstance(receipt, dict) or receipt.get("version") != 1:
        raise ValueError("missing package health")
    content = {key: value for key, value in receipt.items() if key != "contentSha256"}
    if receipt.get("contentSha256") != _digest(content):
        raise ValueError("inconsistent package health")
    if (receipt["headSha"], receipt["baseSha"], receipt["run"], receipt["attempt"]) != (head, base, run, attempt):
        raise ValueError("mixed package health identity")
    history = receipt["history"]
    candidate = history["candidate"]
    if (candidate["headSha"], candidate["baseSha"], candidate["packageId"]) != (head, base, receipt["packageId"]):
        raise ValueError("wrong package history")
    checkpoint = history.get("checkpoint") or {}
    packages = checkpoint.get("packages", [])
    if (checkpoint.get("required") is not True or checkpoint.get("headSha") != base or len(packages) != 3
            or len({p["headSha"] for p in packages}) != 3 or len({p["packageId"] for p in packages}) != 3
            or any(not enforce.SHA_RE.fullmatch(p["headSha"]) for p in packages)):
        raise ValueError("missing three-package architecture checkpoint")
    if (not {"dependencies", "delta", "checksAsOf", "coldContext"} <= receipt.keys()
            or not {"added", "removed"} <= receipt["dependencies"].get("delta", {}).keys()
            or not {"testHealth", "security"} <= receipt["delta"].keys()
            or not history.get("nextAction")
            or any(not {"inventory", "inventoryDelta", "protectedDelta", "growth",
                        "newAboveNormal", "newAboveSoft"} <= p.keys() for p in (candidate, checkpoint, *packages))):
        raise ValueError("incomplete checkpoint metrics")
    date.fromisoformat(receipt["checksAsOf"])
    if (receipt["structure"]["generated"] != "checked" or not receipt["structure"]["reviewedBlobs"]
            or receipt["structure"]["ownership"]["ownerless"] or receipt["structure"]["ownership"]["duplicates"]
            or not all(receipt["policies"].get(k) for k in ("security", "testHealth", "runtime",
                                                            "recovery", "performance"))):
        raise ValueError("incomplete or failed package checks")


def review_scope(root, base, head):
    if not enforce.SHA_RE.fullmatch(base) or base == head:
        raise ValueError("expected an exact, distinct base")
    # Require the local history. Do not fetch a missing ancestor during an audit.
    enforce._ensure_commit(root, base)
    manifest, changes = enforce._ci_manifest(root, base)
    findings = enforce.validate(manifest, changes, root) + enforce._size_policy_findings(root, manifest, changes)
    if findings:
        raise ValueError(f"package health: {findings[0]['code']}")
    return manifest.id


def audit(root, base):
    head = enforce._git_text(root, "rev-parse", "HEAD")
    if (os.getenv("IZO_EXPECTED_HEAD_SHA") or head) != head:
        raise ValueError("wrong checkout")
    if enforce._git_bytes(root, "diff", "--name-only", "HEAD", "--"):
        raise ValueError("commit tracked changes before auditing an exact revision")
    package = review_scope(root, base, head)
    check_maps(root)
    policy = json.loads((root / "architecture/drift-policy.json").read_bytes())
    now = datetime.now(timezone.utc).date()
    report = {
        "version": 1, "packageId": package, "baseSha": base, "headSha": head,
        "run": os.getenv("GITHUB_RUN_ID", "local"), "attempt": int(os.getenv("GITHUB_RUN_ATTEMPT", "1")),
        "structure": structure(root, policy, base), "policies": audit_policies(root, now),
        "dependencies": audit_domains(root, base), "history": build_history(root, base, head),
        "coldContext": "unknown", "checksAsOf": now.isoformat(),
        "delta": {"testHealth": "unknown", "security": "unknown"},
    }
    # Only compare recorded evidence. Actual test outcomes belong to the aggregate.
    for name in ("test-health", "security"):
        path = f"architecture/{name}-policy.json"
        old = json.loads(enforce._git_bytes(root, "show", f"{base}:{path}"))
        new = json.loads((root / path).read_bytes())
        if name == "test-health":
            def counts(doc):
                return {k: doc["acceptedBaseline"][k]["total"] for k in ("warnings", "cleanup")}
            label = "testHealth"
        else:
            def counts(doc):
                return {"npm": len(doc["baselineExceptions"]),
                        "python": len(doc["pythonAudit"]["baselineExceptions"]),
                        "licenses": len(doc["licenses"]["reviews"])}
            label = "security"
        previous, current = counts(old), counts(new)
        report["delta"][label] = {
            "policyChanged": old != new, "previousOutcome": "unknown",
            "reviewedCountDelta": {k: current[k] - previous[k] for k in current},
        }
    report["contentSha256"] = _digest(report)
    validate_receipt(report, head, base, report["run"], report["attempt"])
    return report


def verify_candidate(root, receipt, head, run, attempt):
    base = target_base(root)
    validate_receipt(receipt, head, base, run, attempt)
    verify_history(root, base, head, receipt["history"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--base")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    root = args.repo_root.resolve()
    try:
        report = audit(root, args.base or target_base(root))
        data = json.dumps(report, sort_keys=True, separators=(",", ":"))
        if args.output:
            with args.output.open("x", encoding="utf-8") as file:
                file.write(data + "\n")
        print(data)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
        print(f"AUDIT_FAILED {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
