import json
from dataclasses import replace
from pathlib import Path

import pytest

from tools.agent_system.audit_history import build_history, verify_history
from tools.agent_system.audit_structure import check_anchor
from tools.agent_system.package import SizeReview, render_manifest
from tools.test_agent_enforce import _git, _manifest


def _write(root, path, text):
    target = root / path
    target.parent.mkdir(exist_ok=True, parents=True)
    target.write_text(text, encoding="utf-8")


def _commit(root, message):
    _git(root, "add", ".")
    _git(root, "commit", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def _hotspot(root, lines):
    _write(root, "backend/hot.py", "pass\n" * lines)
    data = {
        "validation": {"status": "ok"}, "routes": {"count": 2}, "tasks": {"worker_count": 1},
        "schema": {"tables": ["jobs"]}, "listeners": [], "integrations": [],
        "file_limits": [{"path": "backend/hot.py", "protected": True, "lines": lines}],
        "symbol_limits": [],
    }
    _write(root, "docs/generated/architecture-inventory.json", json.dumps(data))


@pytest.fixture
def repo(tmp_path: Path):
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.email", "checkpoint@example.invalid")
    _git(tmp_path, "config", "user.name", "Checkpoint Test")
    policy = {
        "source_size_policy": {
            "roots": ["backend"], "extensions": [".py"], "normal_max_lines": 500,
            "soft_max_lines": 750, "trend_window_packages": 3, "trend_growth_percent": 15,
        },
        "file_limits": [{
            "path": "backend/hot.py", "protected": True, "non_growth": True, "max_lines": 10,
            "owner": "example", "category": "hotspot",
        }],
    }
    _write(tmp_path, "architecture/contract.json", json.dumps(policy))
    _hotspot(tmp_path, 10)
    _write(tmp_path, "backend/task.py", "pass\n" * 100)
    _commit(tmp_path, "bootstrap")
    return tmp_path


def _add(root, name, lines, *, base=None, review=False):
    item = _manifest(package_id=name, base=base or _git(root, "rev-parse", "HEAD"))
    if review:
        item = replace(item, size_reviews=(SizeReview("backend/new.py", "reviewed fixture"),))
    _write(root, f"tasks/{name}.toml", render_manifest(item))
    _write(root, "backend/task.py", "pass\n" * lines)
    return _commit(root, name)


def test_checkpoint_uses_first_parent_and_whole_candidate(repo):
    first = _add(repo, "PKG-ONE", 105)
    _write(repo, "docs/note.md", "documentation only\n")
    _commit(repo, "docs")
    _git(repo, "checkout", "-b", "work")
    _add(repo, "PKG-TWO", 110)
    _hotspot(repo, 9)
    _commit(repo, "follow-up")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "work", "-m", "merge")
    second = _git(repo, "rev-parse", "HEAD")
    base = _add(repo, "PKG-THREE", 116)
    _write(repo, "backend/new.py", "pass\n" * 501)
    _add(repo, "PKG-FOUR", 117, review=True)
    _write(repo, "backend/task.py", "pass\n" * 118)
    head = _commit(repo, "fixup")
    _write(repo, "backend/new.py", "dirty checkout must not replace committed evidence")
    result = build_history(repo, base, head)
    checkpoint = result["checkpoint"]
    assert [row["headSha"] for row in checkpoint["packages"]] == [first, second, base]
    assert checkpoint["growth"] == {"backend/task.py": {"before": 100, "after": 116, "delta": 16}}
    assert checkpoint["protectedDelta"] == {"backend/hot.py": {"lines": -1}}
    assert checkpoint["inventory"]["tables"] == 1
    assert result["candidate"]["newAboveNormal"] == {"backend/new.py": 501}
    assert result["candidate"]["packageId"] == "PKG-FOUR"
    verify_history(repo, base, head, json.loads(json.dumps(result)))
    with pytest.raises(ValueError, match="checkpoint"):
        verify_history(repo, base, head, {"candidate": result["candidate"]})
    checkpoint["required"] = 1
    with pytest.raises(ValueError, match="checkpoint"):
        verify_history(repo, base, head, result)


def test_missing_manifest_is_not_skipped_in_candidate_or_history(repo):
    _add(repo, "PKG-ONE", 101)
    _add(repo, "PKG-TWO", 102)
    start = _add(repo, "PKG-THREE", 103)
    _write(repo, "tools/change.py", "pass\n")
    base = _commit(repo, "unmanifested implementation")
    head = _add(repo, "PKG-NEXT", 104)
    with pytest.raises(ValueError, match="expected exactly one package manifest"):
        build_history(repo, base, head)
    _write(repo, "tools/change.py", "pass\npass\n")
    missing = _commit(repo, "missing")
    with pytest.raises(ValueError, match="expected exactly one package manifest"):
        build_history(repo, head, missing)
    wrong = _add(repo, "PKG-WRONG", 105, base=start)
    with pytest.raises(ValueError, match="incompatible manifest"):
        build_history(repo, missing, wrong)


def test_missing_history_and_size_bypasses_fail(repo):
    initial = _git(repo, "rev-parse", "HEAD")
    first = _add(repo, "PKG-ONE", 101)
    with pytest.raises(ValueError, match="incomplete three-package"):
        build_history(repo, initial, first)
    _hotspot(repo, 11)
    second = _add(repo, "PKG-TWO", 102)
    with pytest.raises(ValueError, match="PROTECTED_FILE_GROWTH"):
        build_history(repo, first, second)
    _write(repo, "backend/new.py", "pass\n" * 751)
    head = _add(repo, "PKG-THREE", 103, review=True)
    with pytest.raises(ValueError, match="NEW_SOURCE_HARD_LIMIT_EXCEEDED"):
        build_history(repo, second, head)


def test_candidate_commit_cannot_approve_its_own_route_inventory(repo):
    base = _git(repo, "rev-parse", "HEAD")
    first = _add(repo, "PKG-ONE", 112)
    _write(repo, "docs/note.md", "claim the previous commit as reviewed")
    _commit(repo, "follow-up")
    check_anchor(repo, base, base)
    check_anchor(repo, base, first)
    with pytest.raises(ValueError, match="review anchor"):
        check_anchor(repo, first, base)
