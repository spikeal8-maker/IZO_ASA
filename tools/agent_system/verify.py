"""Route the enforced package diff to focused checks. Full/release gates stay independent."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from tools.generate_contract_graph import impact
from . import enforce, env_runtime
from .audit import target_base
from .audit_structure import check_maps

# Never parse a manifest command, expand a glob, or execute npm scripts.
PYTEST = re.compile(r"(?:backend|tools)/test_[A-Za-z0-9_]+\.py")
NODE = re.compile(r"frontend/[A-Za-z0-9][A-Za-z0-9_-]*\.test\.ts")
BROWSER = re.compile(r"frontend/(?:e2e|smoke|visual)-[A-Za-z0-9_-]+\.mjs")
ASSURANCE = {
    "auth": ("backend/test_password_only_registration.py", "backend/test_bot_login_flow.py",
             "backend/test_auth_sessions.py", "backend/test_csrf_origin.py"),
    "billing": ("backend/test_billing_v2.py", "backend/test_billing_simulator_checkout_v2.py",
                "backend/test_chat_billing.py", "backend/test_phone_chat_idempotency.py"),
    "worker": ("backend/test_runtime_worker_health.py", "backend/test_application_lifespan.py",
               "backend/test_generation_recovery_wiring.py", "tools/test_runtime_health_contract.py"),
    "storage": ("backend/test_restore_readiness.py", "tools/test_backup_restore.py",
                "tools/test_backup_transport.py"),
}
# Naming hints only widen the plan. They never substitute for reviewed evidence.
RISK = {
    "auth": r"auth|session|password|register|signup|permission|csrf|bot[_-]login|/security/",
    "billing": r"billing|payment|checkout|yookassa|token[_-]ledger|refund",
    "worker": r"worker|scheduler|queue|recovery|lifespan|consumer|autorefresh|job[_-]|/jobs",
    "storage": r"migrat|/database/|schema|/storage/|backup|restore",
}
TOOL_CHECKS = {
    "tools/agent.ps1": ("tools/test_agent_package.py", "tools/test_agent_enforce.py", "tools/test_agent_verify.py"),
    "tools/verify.ps1": ("tools/test_verify_script.py", "tools/test_ci_workflow.py"),
    "tools/generate_contract_graph.py": ("tools/test_contract_graph.py",),
    "tools/contract_graph.mjs": ("tools/test_contract_graph.py",),
    "tools/generate_product_flow_map.py": ("tools/test_product_flows.py",),
    "tools/generate_context_index.py": ("tools/test_agent_context.py",),
    ".github/workflows/ci.yml": ("tools/test_ci_workflow.py",),
}


def _runner(path):
    if PYTEST.fullmatch(path):
        return "pytest"
    if NODE.fullmatch(path):
        reviewed = {"phoneCore", "phoneAudio", "phoneContracts", "phoneChat", "phoneImage", "phoneVideo"}
        return "node-test" if Path(path).name.split(".")[0] in reviewed else "node-review"
    if BROWSER.fullmatch(path):
        return "browser-review"
    return None


def _safe_file(root, path):
    file = root / path
    return file.resolve() == file and file.is_file()


def _companion(path):
    source = PurePosixPath(path)
    name = source.stem
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        return None
    if path.startswith("tools/agent_system/") and path.endswith(".py"):
        return f"tools/test_agent_{name}.py"
    if path.startswith(("backend/", "tools/")) and path.endswith(".py"):
        return f"{source.parts[0]}/test_{name}.py"
    if path.startswith("frontend/src/"):
        return f"frontend/{name}.test.ts"
    return None


def _symbol_hints(root, base, paths):
    """Only keep declaration names from zero-context diff hunks, never source text."""
    result = {}
    selected = sorted(p for p in paths if p.endswith((".py", ".ts", ".tsx")) and
                      p.startswith(("backend/app/", "frontend/src/", "tools/agent_system/")))
    for path in selected[:24]:
        patch = enforce._git_bytes(root, "diff", "--no-ext-diff", "--no-textconv", "--no-color",
                                   "-U0", base, "--", path).decode("utf-8", "replace")
        names = set()
        for line in patch.splitlines():
            if line.startswith("@@"):
                line = line.partition("@@ ")[2].partition("@@ ")[2]
            elif line.startswith(("+", "-")):
                line = line[1:]
            else:
                continue
            match = re.match(r"\s*(?:export\s+)?(?:async\s+)?(?:def|class|function|const)\s+(\w+)", line)
            if match:
                names.add(match[1])
        if names:
            result[path] = sorted(names)[:16]
    return result


def _load(root, path):
    if not _safe_file(root, path):
        raise ValueError(f"missing or unsafe routing evidence: {path}")
    return json.loads((root / path).read_bytes())


def plan(root: Path, paths, *, risk_class: str, hints=None) -> dict:
    """Return deterministic file-level coverage. Symbols can explain, never prune, a flow."""
    check_maps(root)
    graph = _load(root, "docs/generated/contract-graph.json")
    cards = _load(root, "docs/generated/context-index.json")["cards"]
    product = _load(root, "docs/generated/product-flow-map.json")["flows"]
    frontend = _load(root, "docs/generated/frontend-map.json")["routes"]
    runtime = _load(root, "architecture/runtime-health.json")["components"]
    changed = sorted(set(paths))
    reasons, unknown = defaultdict(set), defaultdict(set)
    risks, domains, flows = set(), set(), set()
    hints = hints or {}

    def add(test, reason):
        runner = _runner(test)
        if not runner or not _safe_file(root, test):
            unknown[test].add("missing or unsupported test reference")
            return False
        reasons[test].add(reason)
        return True

    def add_many(tests, reason):
        for test in tests:
            add(test, reason)

    for path in changed:
        if _runner(path):
            add(path, "changed test")
            continue
        if enforce.MANIFEST_RE.fullmatch(path) or enforce._is_generated(path):
            continue
        if path.startswith("docs/") and path.endswith(".md") and not path.startswith("docs/context/"):
            continue
        if path in TOOL_CHECKS:
            add_many(TOOL_CHECKS[path], f"tool: {path}")
            continue

        matched = False
        direct_ui = False
        labels = {path.lower()}
        companion = _companion(path)
        if companion and _safe_file(root, companion):
            add(companion, f"same module name: {path}")
            matched = path.startswith("tools/")
            direct_ui = companion.startswith("frontend/")
        for card in cards:
            if path != card["path"] and path not in card["source_paths"]:
                continue
            domain = card["domain"]
            domains.add(domain)
            labels.add(domain)
            add_many(card["test_paths"], f"context {domain} ({card['owner']}): {path}")
            direct_ui |= any(t.startswith("frontend/") for t in card["test_paths"])
            matched = True
        for key in impact(graph, [path])["flows"]:
            flow = graph["flows"][key]
            flows.add(key)
            domains.add(flow["owner"])
            labels.update((flow["owner"], key))
            operations = sorted({
                edge["to"].split("#", 1)[1] for edge in flow["edges"]
                if edge["to"].startswith(f"operation:{path}#")
                and edge["to"].split("#", 1)[1] in hints.get(path, ())
            })
            symbol = "#" + ",".join(operations) if operations else ""
            add_many(flow["tests"], f"flow {key} ({flow['owner']}): {path}{symbol}")
            direct_ui |= any(t.startswith("frontend/") for t in flow["tests"])
            matched = True
        for component in runtime:
            if component["kind"] != "worker":
                continue
            owner = component["owner"].replace(".", "/")
            if not path.endswith(".py") or not (owner + "/").startswith(path[:-3] + "/"):
                continue
            risks.add("worker")
            refs = component.get("recoveryTests", [])
            add_many((ref.split("::")[0] for ref in refs), f"worker {component['id']}: {path}")
            if not refs:
                unknown[path].add(f"no dedicated recovery test for {component['id']}")
            matched = True

        # Do not expand a precise feature binding to every test for the legacy shell.
        if path.startswith("frontend/") and not direct_ui:
            for route in frontend:
                if path in (route["entry"], *route["components"], *route["css"]) and route["tests"]:
                    add_many(route["tests"], f"frontend {route['entry']}: {path}")
                    direct_ui = True
            if not direct_ui:
                unknown[path].add("no UI regression binding")
        if not matched:
            unknown[path].add("incomplete ownership or dependency evidence")
        if not (root / path).is_file():
            unknown[path].add("removed or missing source")
        if enforce._is_high_impact(path) and not path.startswith("architecture/"):
            unknown[path].add("review dependency, workflow or migration impact")
        for kind, pattern in RISK.items():
            if any(re.search(pattern, label) for label in labels):
                risks.add(kind)
                add_many(ASSURANCE[kind], f"{kind} assurance: {path}")

    if "worker" in risks:
        add_many(ASSURANCE["worker"], "worker lifecycle and retry safety")
    if not reasons:
        unknown["package"].add("no focused test selected")
    selected = [{"path": p, "runner": _runner(p), "reasons": sorted(reasons[p])} for p in sorted(reasons)]
    gaps = {f["id"]: f["coverageGap"] for f in product if f["id"] in flows and f.get("coverageGap")}
    return {
        "changedPaths": changed, "domains": sorted(domains), "flows": sorted(flows),
        "symbolHints": hints, "riskClass": risk_class, "assurance": sorted(risks), "selected": selected,
        "unknown": {p: sorted(unknown[p]) for p in sorted(unknown)},
        "coverageGaps": gaps,
        "requiresReview": bool(unknown or gaps) or any(t["runner"].endswith("-review") for t in selected),
        "integrationGatesUnchanged": True, "maps": "checked",
    }


def _child_environment(temp):
    env = env_runtime.build_exact_child_environment(
        database_path=temp / "tests.sqlite3", media_root=temp / "media", secret_dir=temp / "secrets",
        local_provider_endpoints={k: env_runtime.DISABLED_LOOPBACK_URL for k in env_runtime.LOCAL_PROVIDER_KEYS},
    )
    for name in ("PATH", "SystemRoot", "WINDIR", "PATHEXT", "COMSPEC"):
        if name in os.environ:
            env[name] = os.environ[name]
    env.update(TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp), PYTHONUTF8="1")
    return env


def run_selected(root, report):
    """Run only focused repository tests. No browser, providers, releases or Full."""
    targets = defaultdict(list)
    for check in report["selected"]:
        path = check["path"]
        kind = _runner(path)
        if not kind or kind != check["runner"] or not _safe_file(root, path):
            raise ValueError("invalid test selection")
        targets[kind].append(path)
    if not (targets["pytest"] or targets["node-test"]):
        return 3
    # backend/app/config.py can load extra values after process startup.
    dotenv = root / "backend/.env"
    if targets["pytest"] and (dotenv.exists() or dotenv.is_symlink()):
        raise ValueError("use a test checkout without backend/.env")
    with TemporaryDirectory(prefix="izo-verify-") as directory:
        env = _child_environment(Path(directory))
        for kind in ("pytest", "node-test"):
            tests = targets[kind]
            if not tests:
                continue
            if kind == "pytest":
                command = [sys.executable, "-m", "pytest", "-q", *tests]
                cwd = root
            else:
                node = shutil.which("node")
                if not node:
                    raise ValueError("Node is unavailable")
                command = [node, "--test", *(Path(p).name for p in tests)]
                cwd = root / "frontend"
            started = time.monotonic()
            result = subprocess.run(command, cwd=cwd, env=env, shell=False, timeout=600)
            report["results"].append({
                "runner": kind, "tests": tests, "exitCode": result.returncode,
                "durationMs": round((time.monotonic() - started) * 1000),
            })
            if result.returncode:
                return result.returncode
    return 3 if report["requiresReview"] else 0


def _enforced(root, base):
    if base is None:
        manifest, evidence = enforce._local_manifest(root)
    else:
        enforce._ensure_commit(root, base)
        if enforce._git_bytes(root, "diff", "--name-only", "HEAD", "--") or enforce._untracked(root):
            raise ValueError("commit changes before verifying an exact revision")
        manifest, evidence = enforce._ci_manifest(root, base)
    findings = enforce.validate(manifest, evidence, root)
    if not any(item["code"] == "PATH_ESCAPE" for item in findings):
        findings.extend(enforce._size_policy_findings(root, manifest, evidence))
    receipt = enforce._receipt("local" if base is None else "ci", root, manifest, evidence, findings)
    if findings:
        print("ENFORCE_FAIL " + json.dumps(receipt, sort_keys=True), file=sys.stderr)
        return None
    print("ENFORCE_OK " + json.dumps(receipt, sort_keys=True))
    return manifest, receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--base")
    source.add_argument("--ci", action="store_true")
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args(argv)
    root = args.repo_root.resolve()
    try:
        if args.run and (args.ci or args.base is not None):
            raise ValueError("--run requires the active local package")
        base = target_base(root) if args.ci else args.base
        result = _enforced(root, base)
        if result is None:
            return 2
        manifest, receipt = result
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        code = getattr(exc, "code", str(exc).split(" ")[0])
        error = {"code": code, "detail": str(exc)}
        if getattr(exc, "path", ""):
            error["path"] = exc.path
        print("ENFORCE_FAIL " + json.dumps(error, sort_keys=True), file=sys.stderr)
        return 2

    report = {
        "version": 1, "packageId": manifest.id, "baseSha": manifest.base_sha,
        "headSha": receipt["headSha"], "environment": {
            "os": platform.system(), "arch": platform.machine(), "python": platform.python_version(),
            "ci": args.ci, "mode": "local" if base is None else "exact",
        },
        "status": "BLOCKED", "exitCode": 2, "results": [],
    }
    try:
        if args.ci and (os.getenv("IZO_EXPECTED_HEAD_SHA") or receipt["headSha"]) != receipt["headSha"]:
            raise ValueError("CI checkout mismatch")
        paths = receipt["changedPaths"]
        report.update(plan(root, paths, risk_class=manifest.risk_class,
                           hints=_symbol_hints(root, manifest.base_sha, paths)))
        code = run_selected(root, report) if args.run else 0
        report["exitCode"] = code
        if not args.run:
            report["status"] = "PLANNED"
        elif any(item["exitCode"] for item in report["results"]):
            report["status"] = "FAILED"
        else:
            report["status"] = "REVIEW" if code else "FOCUSED_PASSED"
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError,
            SyntaxError, subprocess.SubprocessError) as exc:
        report["error"] = str(exc)
    print("AFFECTED_VERIFY " + json.dumps(report, sort_keys=True))
    return report["exitCode"]


if __name__ == "__main__":
    raise SystemExit(main())
