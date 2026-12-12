
"""Pure, deterministic Windows test partitioning and fail-closed aggregation."""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import re
from typing import Any, Iterable, Mapping


PARTITIONS = 4
FIXED_OVERHEAD_MS = (225_000, 110_000, 110_000, 110_000)
SOURCE_MODULE = re.compile(r"(backend|tools)/(?:[A-Za-z0-9_.-]+/)*test_[A-Za-z0-9_.-]+\.py")
FULL_SHA = re.compile(r"[a-f0-9]{40}")
HASH = re.compile(r"[a-f0-9]{64}")


def node_id(raw: str) -> str:
    file, sep, test = raw.partition("::")
    file = file.replace("\\", "/")
    if not sep or not test or any(c in test for c in "\x00\r\n") or not SOURCE_MODULE.fullmatch(file):
        raise ValueError("unrecognized pytest node identity")
    return file + sep + test


def fingerprint(nodes: Iterable[str]) -> str:
    return sha256("\n".join(sorted(nodes)).encode("utf-8")).hexdigest()


def partition(
    identities: Iterable[str], measured: Mapping[str, tuple[int, int]],
) -> dict[int, tuple[str, ...]]:
    """Use prior per-module measured milliseconds and adjust for new test counts."""
    files: dict[str, list[str]] = defaultdict(list)
    unique: set[str] = set()
    for raw in identities:
        node = node_id(raw)
        if node in unique:
            raise ValueError("duplicate collected test")
        unique.add(node)
        files[node.split("::", 1)[0]].append(node)
    if len(files) < PARTITIONS:
        raise ValueError("not enough test files for this matrix")
    estimated = {}
    for module, nodes in files.items():
        stats = measured.get(module)
        if stats is not None:
            measured_ms, previous_count = stats
            if type(measured_ms) is not int or measured_ms <= 0 or type(previous_count) is not int or previous_count <= 0:
                raise ValueError("invalid test timing profile")
            estimated[module] = max(100, measured_ms * len(nodes) // previous_count)
        else:
            estimated[module] = 350 + 500 * len(nodes)
    loads = list(FIXED_OVERHEAD_MS)
    result: dict[int, list[str]] = {i: [] for i in range(1, PARTITIONS + 1)}
    for module in sorted(files, key=lambda m: (-estimated[m], m)):
        runner = min(range(PARTITIONS), key=lambda i: (loads[i], i))
        if any(not values for values in result.values()):
            runner = min((i for i in range(PARTITIONS) if not result[i + 1]), key=lambda i: (loads[i], i))
        result[runner + 1].extend(files[module])
        loads[runner] += estimated[module]
    return {i: tuple(sorted(nodes)) for i, nodes in result.items()}


def validate_receipts(
    receipts: Iterable[Mapping[str, Any]], *, head: str, run_id: str, attempt: int,
) -> dict[str, Any]:
    """Used by the final required job, never by any matrix worker to issue approval."""
    if not FULL_SHA.fullmatch(head) or not re.fullmatch(r"[1-9][0-9]*", run_id) or type(attempt) is not int or attempt < 1:
        raise ValueError("invalid candidate identity")
    shards: set[int] = set()
    union: set[str] = set()
    files: set[str] = set()
    universes: set[tuple[int, str]] = set()
    outcomes: Counter[str] = Counter()
    plans: set[str] = set()
    for row in receipts:
        shard = row["partition"]
        if type(shard) is not int or shard not in range(1, PARTITIONS + 1) or shard in shards:
            raise ValueError("missing, duplicate or invalid partition")
        shards.add(shard)
        if (row["head"], row["runId"], row["attempt"]) != (head, run_id, attempt):
            raise ValueError("receipt is from another commit or CI run")
        if (row["verifyExit"], row["pytestExit"], row["processLeak"], row["policy"]) != (0, 0, "PASS", "PASS"):
            raise ValueError("isolated verification failed or is incomplete")
        if row.get("windowsFrontendGates") != ("PASS" if shard == 1 else "NOT_ASSIGNED"):
            raise ValueError("required Windows frontend gate does not have exactly one passing owner")
        if row["cleanupCount"] != 0:
            raise ValueError("pytest resources not cleaned")
        count, digest = row["universeCount"], row["universeSha256"]
        if type(count) is not int or count < PARTITIONS or not isinstance(digest, str) or not HASH.fullmatch(digest):
            raise ValueError("invalid collection evidence")
        universes.add((count, digest))
        plan = row["planSha256"]
        if not isinstance(plan, str) or not HASH.fullmatch(plan):
            raise ValueError("invalid assignment evidence")
        plans.add(plan)
        cases = row["cases"]
        if not isinstance(cases, dict) or not cases:
            raise ValueError("no finished tests in partition")
        selected: set[str] = set()
        modules: set[str] = set()
        for raw, outcome in cases.items():
            node = node_id(raw)
            if raw != node or node in selected or node in union:
                raise ValueError("repeated or noncanonical test")
            if outcome not in ("passed", "skipped", "xfailed"):
                raise ValueError("test missing successful terminal result")
            selected.add(node)
            modules.add(node.split("::", 1)[0])
            outcomes[outcome] += 1
        if modules & files:
            raise ValueError("pytest module split across runners")
        if row["selectedCount"] != len(selected) or row["selectedSha256"] != fingerprint(selected):
            raise ValueError("recorded selection and finished tests differ")
        files.update(modules)
        union.update(selected)
    if shards != set(range(1, PARTITIONS + 1)) or len(universes) != 1 or len(plans) != 1:
        raise ValueError("matrix incomplete or inconsistent")
    if universes.pop() != (len(union), fingerprint(union)):
        raise ValueError("union differs from the original full test suite")
    return {"head": head, "runId": run_id, "attempt": attempt, "selected": len(union),
            "modules": len(files), "outcomes": dict(outcomes), "status": "PASS"}
