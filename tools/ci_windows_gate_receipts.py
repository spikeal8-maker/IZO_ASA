"""Bind Windows pytest receipts to test-health policy and the exact hosted run."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from tools.ci_windows_partition import PARTITIONS, fingerprint, validate_receipts


def read_object(path: Path) -> dict[str, Any]:
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError(f"invalid receipt input: {path.name}")
    payload = json.loads(path.read_bytes())
    if not isinstance(payload, dict):
        raise ValueError(f"invalid receipt object: {path.name}")
    return payload


def finalize(raw: Path, health: Path, meta: Path, output: Path, shard: int) -> None:
    row, policy, meta = (read_object(p) for p in (raw, health, meta))
    if type(shard) is not int or row["partition"] != shard or not 1 <= shard <= PARTITIONS:
        raise ValueError("pytest work used the wrong partition")
    if meta["expectedHead"] != meta["exactHead"] or meta["exitCode"] != 0:
        raise ValueError("verifier did not finish on the exact candidate")
    if policy["policy"]["status"] != "PASS" or policy["evidenceStatus"] != "AVAILABLE":
        raise ValueError("test-health policy did not pass")
    if policy["cleanup"]["count"] != 0 or meta["pytestProcessLeakCheck"] != "PASS":
        raise ValueError("test cleanup or process-leak check did not pass")
    if meta.get("windowsFrontendGates") != ("PASS" if shard == 1 else "NOT_ASSIGNED"):
        raise ValueError("required Windows frontend gate proof missing or assigned to the wrong shard")
    row.update(
        windowsFrontendGates=meta["windowsFrontendGates"],
        head=meta["exactHead"], runId=meta["workflowRun"], attempt=meta["workflowAttempt"],
        verifyExit=meta["exitCode"], processLeak=meta["pytestProcessLeakCheck"],
        policy=policy["policy"]["status"], cleanupCount=policy["cleanup"]["count"],
    )
    with output.open("x", encoding="utf-8") as file:
        json.dump(row, file, ensure_ascii=False, sort_keys=True)


def aggregate(root: Path, head: str, run_id: str, attempt: int) -> dict[str, Any]:
    candidates = sorted(root.rglob("partition-*.json"))
    if len(candidates) != PARTITIONS:
        raise ValueError("exactly four same-run partition artifacts are required")
    rows = [read_object(p) for p in candidates]
    for path, row in zip(candidates, rows, strict=True):
        if path.name != f"partition-{row['partition']}.json":
            raise ValueError("partition artifact filename does not match contents")
    result = validate_receipts(rows, head=head, run_id=run_id, attempt=attempt)
    actual_plan = fingerprint(
        f"{row['partition']}\t{case}" for row in rows for case in row["cases"]
    )
    if any(row["planSha256"] != actual_plan for row in rows):
        raise ValueError("test assignments differ from the planned partition")
    return result


def attach_package(raw: Path, output: Path) -> None:
    from tools.agent_system.audit import verify_candidate
    receipt = read_object(raw.with_name("package-health.json"))
    row = read_object(output)
    verify_candidate(Path.cwd(), receipt, row["head"], row["runId"], row["attempt"])
    row["packageHealth"] = receipt
    output.write_text(json.dumps(row, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def require_package(root, result):
    from tools.agent_system.audit import target_base, validate_receipt
    rows = [read_object(path) for path in root.rglob("partition-*.json")]
    owners = [row for row in rows if "packageHealth" in row]
    if len(owners) != 1 or owners[0]["partition"] != 1:
        raise ValueError("missing or duplicate package health owner")
    receipt = owners[0]["packageHealth"]
    validate_receipt(receipt, result["head"], target_base(Path.cwd()), result["runId"], result["attempt"])
    result["packageHealth"] = receipt
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    pack = sub.add_parser("finalize")
    for flag in ("raw", "health", "metadata", "output"):
        pack.add_argument(f"--{flag}", required=True, type=Path)
    pack.add_argument("--shard", required=True, type=int)
    check = sub.add_parser("aggregate")
    check.add_argument("--root", required=True, type=Path)
    check.add_argument("--head", required=True)
    check.add_argument("--run-id", required=True)
    check.add_argument("--attempt", required=True, type=int)
    args = parser.parse_args()
    if args.action == "finalize":
        finalize(args.raw, args.health, args.metadata, args.output, args.shard)
        if args.shard == 1:
            attach_package(args.raw, args.output)
    else:
        result = aggregate(args.root, args.head, args.run_id, args.attempt)
        print(json.dumps(require_package(args.root, result), sort_keys=True))


if __name__ == "__main__":
    main()
