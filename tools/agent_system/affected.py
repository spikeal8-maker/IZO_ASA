"""Small opt-in local pytest planner. Never grants CI or release approval."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

GROUPS = (
    ("tools/file_hygiene.py", "tools/test_file_hygiene.py"),
    ("tools/supply_chain_audit.py", "tools/test_supply_chain_audit.py"),
    ("tools/test_health_audit.py", "tools/test_test_health_audit.py"),
)
ROUTES = {path: test for module, test in GROUPS for path in (module, test)}
PACKAGE = re.compile(r"[A-Z0-9][A-Z0-9-]{2,95}", re.ASCII)


def plan(receipt: dict[str, object]) -> tuple[list[str], list[str]]:
    package = receipt.get("packageId")
    paths = receipt.get("changedPaths")
    if (receipt.get("mode") != "local" or receipt.get("findings") != []
            or not isinstance(package, str) or not PACKAGE.fullmatch(package)
            or not isinstance(paths, list) or not all(isinstance(p, str) for p in paths)):
        raise ValueError("Invalid local scope receipt")
    payload = sorted(set(paths) - {f"tasks/{package}.toml"})
    return sorted({ROUTES[p] for p in payload if p in ROUTES}), [p for p in payload if p not in ROUTES]


def _emit(status: str, **fields: object) -> None:
    print("AFFECTED " + json.dumps({"status": status, "fullCiRequired": True, **fields},
                                  ensure_ascii=False, sort_keys=True), flush=True)


def run(repo: Path, *, execute: bool) -> int:
    scope = subprocess.run(
        [sys.executable, "-m", "tools.agent_system.enforce", "--repo-root", str(repo), "local"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if scope.returncode != 0:
        if scope.stderr:
            print(scope.stderr.strip(), file=sys.stderr)
        _emit("SCOPE_BLOCKED")
        return 2
    lines = [line.removeprefix("ENFORCE_OK ") for line in scope.stdout.splitlines()
             if line.startswith("ENFORCE_OK ")]
    try:
        if len(lines) != 1:
            raise ValueError("Missing or repeated scope receipt")
        receipt = json.loads(lines[0])
        if not isinstance(receipt, dict):
            raise ValueError("Invalid scope receipt")
        tests, unmapped = plan(receipt)
    except ValueError:
        _emit("SCOPE_RECEIPT_INVALID")
        return 2
    details = {"baseSha": receipt.get("baseSha"), "headSha": receipt.get("headSha"),
               "packageId": receipt["packageId"], "tests": tests, "unmapped": unmapped,
               "resultScope": "local_worktree"}
    if unmapped:
        _emit("FULL_REQUIRED", **details)
        return 2
    if not tests:
        _emit("NO_TARGETS", **details)
        return 2
    if any(not (repo / p).is_file() or (repo / p).is_symlink() for p in tests):
        _emit("TEST_FILE_UNAVAILABLE", **details)
        return 2
    _emit("PLAN", **details)
    if not execute:
        return 0
    check = subprocess.run([sys.executable, "-m", "pytest", "-q", "--", *tests],
                           cwd=repo, check=False)
    _emit("TARGETED_PASS" if check.returncode == 0 else "TARGETED_FAIL", **details)
    return 0 if check.returncode == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    return run(args.repo_root.resolve(), execute=args.run)


if __name__ == "__main__":
    raise SystemExit(main())
