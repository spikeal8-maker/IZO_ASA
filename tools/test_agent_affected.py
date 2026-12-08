"""Contract tests for the opt-in local developer feedback loop."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from tools.agent_system import affected


def receipt(*paths: str):
    return {"mode": "local", "findings": [], "packageId": "AI-TEST-001",
            "changedPaths": ["tasks/AI-TEST-001.toml", *paths],
            "baseSha": "a" * 40, "headSha": "b" * 40}


def test_only_exact_known_paths_are_routed():
    tests, unmapped = affected.plan(receipt(
        "tools/file_hygiene.py", "tools/test_file_hygiene.py", "tools/supply_chain_audit.py",
        "frontend/package-lock.json", "backend/app/security/key.py", "docs/AGENTS.md",
    ))
    assert tests == ["tools/test_file_hygiene.py", "tools/test_supply_chain_audit.py"]
    assert unmapped == ["backend/app/security/key.py", "docs/AGENTS.md", "frontend/package-lock.json"]


@pytest.mark.parametrize("changes", [
    {"mode": "ci"}, {"findings": [{"code": "UNDECLARED_PATH"}]},
    {"packageId": "../escape"}, {"changedPaths": "tools/file_hygiene.py"},
    {"changedPaths": [None]},
])
def test_bad_scope_receipt_rejected(changes):
    with pytest.raises(ValueError):
        affected.plan(receipt() | changes)


@pytest.mark.parametrize(("paths", "execute", "scope_code", "test_code", "exists", "last", "count"), [
    (["tools/file_hygiene.py"], False, 0, 0, True, "PLAN", 1),
    (["tools/file_hygiene.py"], True, 0, 0, True, "TARGETED_PASS", 2),
    (["tools/file_hygiene.py"], True, 0, 1, True, "TARGETED_FAIL", 2),
    (["tools/file_hygiene.py"], True, 2, 0, True, "SCOPE_BLOCKED", 1),
    (["tools/file_hygiene.py"], True, 0, 0, False, "TEST_FILE_UNAVAILABLE", 1),
    (["tools/file_hygiene.py", ".github/workflows/ci.yml"], True, 0, 0, True, "FULL_REQUIRED", 1),
    ([], True, 0, 0, True, "NO_TARGETS", 1),
])
def test_local_status_never_substitutes_for_ci(
    tmp_path: Path, monkeypatch, capsys, paths, execute, scope_code, test_code, exists, last, count,
):
    test_path = "tools/test_file_hygiene.py"
    if exists:
        (tmp_path / "tools").mkdir()
        (tmp_path / test_path).touch()
    commands = []

    def native(args, **kw):
        assert kw["cwd"] == tmp_path
        commands.append(args)
        if len(commands) == 1:
            assert args[1:3] == ["-m", "tools.agent_system.enforce"]
            return subprocess.CompletedProcess(args, scope_code, "ENFORCE_OK " + json.dumps(receipt(*paths)), "")
        assert args[1:] == ["-m", "pytest", "-q", "--", test_path]
        return subprocess.CompletedProcess(args, test_code)

    monkeypatch.setattr(affected.subprocess, "run", native)
    assert affected.run(tmp_path, execute=execute) == (0 if last in {"PLAN", "TARGETED_PASS"}
                                                        else 1 if last == "TARGETED_FAIL" else 2)
    result = json.loads(capsys.readouterr().out.splitlines()[-1].removeprefix("AFFECTED "))
    assert result["status"] == last
    assert result["fullCiRequired"] is True
    assert len(commands) == count
