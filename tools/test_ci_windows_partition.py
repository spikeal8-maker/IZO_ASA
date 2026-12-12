
from copy import deepcopy

import pytest

from tools.ci_windows_partition import fingerprint, partition, validate_receipts


HEAD = "a" * 40
RUN = "1234"
ATTEMPT = 2
NODES = [f"backend/test_mod{i}.py::test_case[{j}]" for i in range(8) for j in range(3)]


def test_partition_is_deterministic_and_keeps_modules_whole():
    measured = {"backend/test_mod2.py": (10_000, 5)}
    a = partition(NODES, measured)
    assert a == partition(reversed(NODES), measured)
    assert set.union(*(set(v) for v in a.values())) == set(NODES)
    assert sum(map(len, a.values())) == len(NODES)
    for i in range(8):
        assert sum(any(f"test_mod{i}.py::" in node for node in group) for group in a.values()) == 1


def fixture():
    groups = partition(NODES, {})
    return [{
        "partition": i, "head": HEAD, "runId": RUN, "attempt": ATTEMPT,
        "verifyExit": 0, "pytestExit": 0, "processLeak": "PASS", "policy": "PASS", "cleanupCount": 0,
        "windowsFrontendGates": "PASS" if i == 1 else "NOT_ASSIGNED",
        "universeCount": len(NODES), "universeSha256": fingerprint(NODES),
        "planSha256": fingerprint([f"{s}:{node}" for s, group in groups.items() for node in group]),
        "selectedCount": len(nodes), "selectedSha256": fingerprint(nodes),
        "cases": {node: "passed" for node in nodes},
    } for i, nodes in groups.items()]


def gate(rows):
    return validate_receipts(rows, head=HEAD, run_id=RUN, attempt=ATTEMPT)


def test_one_complete_matrix_passes():
    report = gate(reversed(fixture()))
    assert report["selected"] == 24 and report["outcomes"] == {"passed": 24}
    assert report["modules"] == 8 and report["status"] == "PASS"


@pytest.mark.parametrize(("field", "value"), [
    ("head", "b" * 40), ("runId", "4321"), ("attempt", 1), ("verifyExit", 1), ("pytestExit", 1),
    ("processLeak", "UNKNOWN"), ("policy", "FAIL"), ("cleanupCount", 1),
    ("selectedCount", 0), ("selectedSha256", "9" * 64), ("universeCount", 0),
    ("universeSha256", "8" * 64), ("planSha256", "c" * 64),
])
def test_bad_provenance_or_outcome_rejected(field, value):
    rows = fixture()
    rows[0][field] = value
    with pytest.raises(ValueError):
        gate(rows)


def test_lost_or_duplicate_matrix_result_is_blocked():
    for index, wrong in ((0, None), (0, "NOT_ASSIGNED"), (1, "PASS"), (2, "INVALID")):
        corrupted = fixture()
        if wrong is None:
            del corrupted[index]["windowsFrontendGates"]
        else:
            corrupted[index]["windowsFrontendGates"] = wrong
        with pytest.raises(ValueError, match="exactly one passing owner"):
            gate(corrupted)
    rows = fixture()
    with pytest.raises(ValueError):
        gate(rows[1:])
    with pytest.raises(ValueError):
        gate(rows + [deepcopy(rows[0])])
    rows[0]["cases"].pop(next(iter(rows[0]["cases"])))
    rows[0]["selectedCount"] = len(rows[0]["cases"])
    rows[0]["selectedSha256"] = fingerprint(rows[0]["cases"])
    with pytest.raises(ValueError, match="union differs"):
        gate(rows)
