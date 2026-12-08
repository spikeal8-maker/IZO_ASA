"""Plan module-level pytest shards; verify collection parity before any gate changes."""

from __future__ import annotations

import argparse
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path


MODULE = re.compile(r"(?:backend|tools)/(?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*test_[A-Za-z0-9_]+\.py")
HEAD = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
PORT_AND_PROCESS = frozenset({
    "tools/test_agent_env.py",
    "tools/test_agent_env_lifecycle.py",
    "tools/test_agent_env_port_fixtures.py",
    "tools/test_agent_env_ready.py",
    "tools/test_agent_env_ready_handoff.py",
    "tools/test_agent_env_runtime.py",
})


@dataclass(frozen=True)
class Module:
    seconds: float
    tests: int
    signature: str


def unique_object(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_object(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
    if not isinstance(data, dict):
        raise ValueError(f"invalid JSON object: {path.name}")
    return data


def load_evidence(directory: Path, head: str) -> dict[str, Module]:
    metadata = read_object(directory / "metadata.json")
    if not HEAD.fullmatch(head) or metadata.get("exactHead") != head or metadata.get("expectedHead") != head:
        raise ValueError("evidence does not match the requested exact head")
    if metadata.get("exitCode") != 0 or metadata.get("pytestProcessLeakCheck") != "PASS":
        raise ValueError("verification not successful or cleanup not proven")
    artifact = read_object(directory / "pytest-module-timing.json")
    if artifact.get("schemaVersion") != 1 or artifact.get("pytestExitCode") != 0:
        raise ValueError("timing artifact is not a successful schema-v1 run")
    rows = artifact.get("modules")
    if not isinstance(rows, dict) or not rows:
        raise ValueError("timing artifact has no collected modules")
    observed = {}
    for name, row in rows.items():
        if not MODULE.fullmatch(name) or not isinstance(row, dict):
            raise ValueError("invalid test module entry")
        duration = row.get("totalSeconds")
        selected, finished = row.get("selected"), row.get("finished")
        signature = row.get("selectionSha256")
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0:
            raise ValueError(f"invalid duration: {name}")
        if type(selected) is not int or type(finished) is not int or not (selected > 0 and selected == finished):
            raise ValueError(f"incomplete collection or execution: {name}")
        if not isinstance(signature, str) or not DIGEST.fullmatch(signature):
            raise ValueError(f"invalid selection signature: {name}")
        observed[name] = Module(duration, selected, signature)
    return observed


def make_plan(modules: dict[str, Module], count: int, affinity: list[tuple[str, ...]]) -> list[dict]:
    selected = set(modules)
    groups = []
    grouped: set[str] = set()
    fixed = tuple(sorted(selected & PORT_AND_PROCESS))
    if fixed:
        groups.append(fixed)
        grouped.update(fixed)
    for group in affinity:
        members = set(group)
        if not members or len(members) != len(group) or members - selected or members & grouped:
            raise ValueError("unknown or overlapping affinity group")
        groups.append(tuple(sorted(members)))
        grouped.update(members)
    groups.extend((name,) for name in sorted(selected - grouped))
    if not 2 <= count <= min(8, len(groups)):
        raise ValueError("not enough independent groups or unsupported shard count")

    jobs = [{"shard": i + 1, "seconds": 0.0, "tests": 0, "modules": []} for i in range(count)]
    weights = [(sum(modules[name].seconds for name in group), group) for group in groups]
    for seconds, group in sorted(weights, key=lambda x: (-x[0], x[1])):
        job = min(jobs, key=lambda x: (x["seconds"], x["tests"], x["shard"]))
        job["seconds"] += seconds
        job["tests"] += sum(modules[name].tests for name in group)
        job["modules"].extend(group)
    for job in jobs:
        job["seconds"] = round(job["seconds"], 6)
        job["modules"].sort()
    return jobs


def require_coverage(serial: dict[str, Module], plan: list[dict], shards: list[dict[str, Module]]) -> None:
    if len(plan) != len(shards):
        raise ValueError("missing or extra shard")
    seen = set()
    for expected, shard in zip(plan, shards):
        if seen.intersection(shard):
            raise ValueError("module was exercised in multiple shards")
        if set(shard) != set(expected["modules"]):
            raise ValueError(f"missing, unexpected or misassigned module in shard {expected['shard']}")
        for name, row in shard.items():
            baseline = serial[name]
            if (row.tests, row.signature) != (baseline.tests, baseline.signature):
                raise ValueError(f"selection mismatch: {name}")
        seen.update(shard)
    if seen != set(serial):
        raise ValueError("incomplete serial coverage")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--head", required=True, help="exact source SHA from the CI run")
    parser.add_argument("--serial", type=Path, required=True, help="directory with metadata and timing files")
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument("--keep-together", action="append", default=[], metavar="MODULE,MODULE")
    parser.add_argument("--verify-shard", type=Path, action="append", default=[], help="evidence directory in shard order")
    args = parser.parse_args(argv)
    try:
        serial = load_evidence(args.serial, args.head)
        plan = make_plan(serial, args.count, [tuple(g.split(",")) for g in args.keep_together])
        status = "PLAN_ONLY"
        if args.verify_shard:
            require_coverage(serial, plan, [load_evidence(path, args.head) for path in args.verify_shard])
            status = "COLLECTION_PARITY_OK"
    except (OSError, ValueError, OverflowError) as error:
        parser.exit(2, f"SHARD_EVIDENCE_REJECTED: {error}\n")
    print(json.dumps({"status": status, "exactHead": args.head, "shards": plan}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
