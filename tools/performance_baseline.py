"""Read the JSON lines emitted by the isolated backend test and production build.

python -m tools.performance_baseline candidate.log [--baseline reference.log]
A log contains the two IZO_PERFORMANCE lines from one CI run and attempt.
Invalid evidence fails closed. Performance changes are advisory until reviewed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import re
import sqlite3
from statistics import median

MARKER = "IZO_PERFORMANCE "
POLICY_PATH = Path(__file__).resolve().parents[1] / "architecture" / "performance-policy.json"
POLICY = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
IDENTITY = ("head", "run", "attempt")


def backend_receipt(samples: dict[str, list[int]]) -> dict:
    receipt = {
        "version": 1,
        "suite": "backend",
        "head": os.getenv("IZO_EXPECTED_HEAD_SHA") or "local",
        "run": os.getenv("GITHUB_RUN_ID") or "local",
        "attempt": os.getenv("GITHUB_RUN_ATTEMPT") or "1",
        "environment": {
            "os": platform.system(),
            "release": platform.release(),
            "arch": platform.machine(),
            "cpus": os.cpu_count() or 1,
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
        },
        "samples": samples,
    }
    validate(receipt)
    return receipt


def validate(row: dict) -> None:
    if not isinstance(row, dict) or set(row) != {"version", "suite", *IDENTITY, "environment", "samples"}:
        raise ValueError("invalid performance receipt")
    if type(row["version"]) is not int or row["version"] != POLICY["version"]:
        raise ValueError("incompatible workload version")
    if not isinstance(row["suite"], str) or row["suite"] not in POLICY["suites"]:
        raise ValueError("unknown workload suite")
    if not all(isinstance(row[k], str) for k in IDENTITY):
        raise ValueError("invalid run identity")
    if not re.fullmatch(r"[a-f0-9]{40}|local", row["head"]):
        raise ValueError("invalid source identity")
    if not re.fullmatch(r"[1-9][0-9]*|local", row["run"]) or not re.fullmatch(r"[1-9][0-9]*", row["attempt"]):
        raise ValueError("invalid run identity")
    if row["run"] != "local" and row["head"] == "local":
        raise ValueError("missing CI source identity")
    spec = POLICY["suites"][row["suite"]]
    env = row["environment"]
    if not isinstance(env, dict) or set(env) != set(spec["environment"]):
        raise ValueError("incomplete environment")
    if type(env["cpus"]) is not int or env["cpus"] < 1:
        raise ValueError("invalid CPU count")
    if any(not isinstance(value, str) or not value.strip() for key, value in env.items() if key != "cpus"):
        raise ValueError("invalid environment")
    samples = row["samples"]
    if not isinstance(samples, dict) or set(samples) != set(spec["metrics"]):
        raise ValueError("missing or unexpected performance metric")
    for key, values in samples.items():
        if not isinstance(values, list) or len(values) != spec["samples"]:
            raise ValueError(f"wrong sample count for {key}")
        if any(type(n) is not int or n <= 0 for n in values):
            raise ValueError(f"invalid sample for {key}")
    if row["suite"] == "frontend":
        if samples["javascript_bytes"][0] + samples["css_bytes"][0] > samples["bundle_bytes"][0]:
            raise ValueError("inconsistent bundle size")


def parse_log(log: str) -> dict:
    """Accept prefixed GitHub log lines, including timestamps and shard names."""
    suites = {}
    identity = None
    for line in log.splitlines():
        _, marker, payload = line.partition(MARKER)
        if not marker:
            continue
        row = json.loads(payload)
        validate(row)
        current = {key: row[key] for key in IDENTITY}
        if identity is not None and current != identity:
            raise ValueError("mixed source, run or attempt")
        identity = current
        suite = row["suite"]
        if suite in suites:
            raise ValueError(f"duplicate {suite} receipt")
        suites[suite] = row
    if set(suites) != set(POLICY["suites"]):
        raise ValueError("incomplete candidate")
    return {"identity": identity, "suites": suites}


def report(log: str, baseline: str | None = None) -> dict:
    candidate = parse_log(log)
    reference = parse_log(baseline) if baseline is not None else None
    threshold = POLICY["reviewIncreasePercent"]
    result = {
        "version": POLICY["version"],
        "candidate": candidate["identity"],
        "reference": reference["identity"] if reference else None,
        "reviewIncreasePercent": threshold,
        "review": [],
        "suites": {},
    }
    for suite, row in candidate["suites"].items():
        old = reference["suites"][suite] if reference else None
        if old and row["environment"] != old["environment"]:
            raise ValueError(f"incompatible {suite} environment")
        metrics = {}
        for key, values in row["samples"].items():
            current = median(values)
            stats = {"min": min(values), "median": current, "max": max(values), "samples": values}
            if old:
                previous = median(old["samples"][key])
                stats.update(referenceMedian=previous, changePercent=round(100 * (current - previous) / previous, 3))
                if 100 * (current - previous) > threshold * previous:
                    result["review"].append(f"{suite}.{key}")
            metrics[key] = stats
        result["suites"][suite] = {"environment": row["environment"], "metrics": metrics}
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    try:
        log = args.candidate.read_text(encoding="utf-8-sig")
        baseline = args.baseline.read_text(encoding="utf-8-sig") if args.baseline else None
        print(json.dumps(report(log, baseline), sort_keys=True))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
