import hashlib
import json
from pathlib import Path

import pytest

from tools.ci_windows_shadow import HEAD, compare, prepare, reference


def test_reference_covers_all_control_modules():
    groups = reference(Path(__file__).with_name("ci-windows-shadow-reference.json"))
    assert [len(g) for g in groups.values()] == [86, 82, 82]
    assert sum(sum(row[2] for row in g.values()) for g in groups.values()) == 4041


@pytest.mark.parametrize("shard", [1, 2, 3])
def test_prepares_only_expected_local_invocations(tmp_path, shard):
    original = Path(__file__).with_name("verify.ps1").read_text(encoding="utf-8-sig")
    (tmp_path / "tools").mkdir()
    script = tmp_path / "tools/verify.ps1"
    script.write_text(original, encoding="utf-8")
    (tmp_path / "tools/test_example.py").touch()
    target = tmp_path / "copy.ps1"
    prepare(tmp_path, target, {"tools/test_example.py": ()}, shard)
    text = target.read_text(encoding="utf-8-sig")
    assert '"pytest", "-q", "tools/test_example.py"' in text
    assert ('if ($false) {\n    $previousFrontendBuildLabel' in text) == (shard != 1)
    assert 'VERIFY_PYTEST_PROCESS_LEAK_CHECK status=PASS' in text
    assert script.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("fault", [None, "pass-identity", "selection", "cleanup", "subtests", "main-head"])
def test_coverage_and_outcome_parity(tmp_path, fault):
    module = "tools/test_example.py"
    passed = module + "::test_passing"
    digest = hashlib.sha256(passed.encode()).hexdigest()
    group = {module: (2, "f" * 64, 1, digest)}
    evidence = {
        "metadata.json": {
            "exactHead": HEAD if fault != "main-head" else "0" * 40,
            "expectedHead": HEAD, "exitCode": 0, "pytestProcessLeakCheck": "PASS",
        },
        "test-health-receipt.json": {
            "exactHead": HEAD, "policy": {"status": "PASS"},
            "cleanup": {"count": int(fault == "cleanup")},
            "tests": {"passed": 1, "skipped": 1, "failed": 0, "xfailed": 0, "xpassed": 0},
        },
        "pytest-module-timing.json": {"pytestExitCode": 0, "modules": {module: {
            "selected": 2, "finished": 2, "selectionSha256": ("e" if fault == "selection" else "f") * 64,
        }}},
    }
    for name, value in evidence.items():
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    if fault == "pass-identity":
        passed = module + "::test_originally_skipped"
    subtests = "passed" if fault != "subtests" else "skipped"
    (tmp_path / "pytest-raw.log").write_text(
        f"PASSED {passed}\n1 passed, 1 skipped, 2 subtests {subtests} in 2.01s\n",
        encoding="utf-8",
    )
    if fault:
        with pytest.raises(ValueError):
            compare(group, tmp_path)
    else:
        assert compare(group, tmp_path)["subtestsPassed"] == 2
