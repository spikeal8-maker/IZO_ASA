"""Focused verification on reviewed maps and synthetic, isolated Git trees."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tools.agent_system import verify
from tools.test_agent_enforce import _git, _manifest, _repo, _write_candidate


ROOT = Path(__file__).resolve().parents[1]
SELF = "tools/test_agent_verify.py"
NODE_TEST = "frontend/phoneChat.test.ts"


@pytest.fixture
def router(monkeypatch):
    # The canonical generators run in verify.ps1. Exercise selection on their real outputs.
    monkeypatch.setattr(verify, "check_maps", lambda root: None)
    return lambda *paths, **kw: verify.plan(ROOT, paths, risk_class="standard", **kw)


def _paths(plan):
    return {item["path"] for item in plan["selected"]}


def _receipt(output):
    line, = [line for line in output.splitlines() if line.startswith("AFFECTED_VERIFY ")]
    return json.loads(line.split(" ", 1)[1])


def test_micro_ui_uses_its_own_context_and_keeps_browser_work_visible(router):
    source = "frontend/src/TopBarV3.tsx"
    plan = router(source)
    assert plan["domains"] == ["frontend-studio"]
    assert _paths(plan) == {"frontend/e2e-studio-resilience.mjs"}
    assert plan["selected"][0]["runner"] == "browser-review"
    assert source in plan["selected"][0]["reasons"][0]
    assert plan["requiresReview"] and plan["integrationGatesUnchanged"]
    assert not plan["unknown"]


def test_graph_unions_required_regressions_and_reasons_are_stable(router):
    worker = "backend/app/services/generation_worker.py"
    api = "backend/app/api/routers/polza_video.py"
    hints = {worker: ["process_generation_job"]}
    plan = router(api, worker, api, hints=hints)
    assert plan == router(worker, api, hints=hints)
    assert {"text-to-image-generation", "video-submission-result-history"} <= set(plan["flows"])
    graph = json.loads((ROOT / "docs/generated/contract-graph.json").read_bytes())
    for name in plan["flows"]:
        assert set(graph["flows"][name]["tests"]) <= _paths(plan)
    assert plan["coverageGaps"] and plan["requiresReview"]
    assert "backend/test_polza_video_scheduler.py" in _paths(plan)
    assert "frontend/phoneImage.test.ts" in _paths(plan)
    assert "backend/test_runtime_worker_health.py" in _paths(plan)
    assert all(item["reasons"] for item in plan["selected"])
    assert any(worker + "#process_generation_job" in reason
               for item in plan["selected"] for reason in item["reasons"])


@pytest.mark.parametrize(("path", "risk", "required"), [
    ("backend/app/security/csrf.py", "auth", "backend/test_password_only_registration.py"),
    ("backend/app/billing/yookassa_provider.py", "billing", "backend/test_billing_simulator_checkout_v2.py"),
    ("backend/app/services/polza_video_runtime.py", "worker", "backend/test_runtime_worker_health.py"),
    ("backend/app/database/migrations/next.py", "storage", "backend/test_restore_readiness.py"),
])
def test_assurance_adds_races_replay_restart_or_restore(router, path, risk, required):
    result = router(path)
    assert risk in result["assurance"]
    assert required in _paths(result)


def test_test_only_and_tool_companion_do_not_expand_to_product_flows(router):
    tests = [SELF, NODE_TEST, "backend/test_auth_sessions.py"]
    plan = router(*tests)
    assert not plan["flows"] and not plan["requiresReview"]
    assert _paths(plan) == set(tests)
    assert _paths(router("tools/agent_system/verify.py")) == {SELF}


def test_unmapped_file_preserves_known_routes_but_cannot_claim_sufficiency(router):
    missing = "backend/app/services/not_in_any_map.py"
    result = router(SELF, missing)
    assert _paths(result) == {SELF}
    assert missing in result["unknown"] and result["requiresReview"]


def test_stale_evidence_prevents_any_selection(monkeypatch):
    def stale(_):
        raise ValueError("generated drift")

    monkeypatch.setattr(verify, "check_maps", stale)
    monkeypatch.setattr(verify, "_load", lambda *_: pytest.fail("trusted stale routing evidence"))
    with pytest.raises(ValueError, match="generated drift"):
        verify.plan(ROOT, [SELF], risk_class="standard")


def test_ci_uses_full_pr_range_and_enforces_scope_before_maps(tmp_path, monkeypatch, capsys, router):
    repo, base = _repo(tmp_path)
    test = "tools/test_example.py"
    _write_candidate(repo, _manifest(base=base, declared=(test,)), test)
    (repo / test).write_text("pass\n", encoding="utf-8")
    _git(repo, "commit", "-am", "second commit")
    head = _git(repo, "rev-parse", "HEAD")
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"base": {"sha": base}}}), encoding="utf-8")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("IZO_EXPECTED_HEAD_SHA", head)
    load = verify._load
    monkeypatch.setattr(verify, "_load", lambda _, path: load(ROOT, path))
    args = ["--repo-root", str(repo)]
    assert verify.main([*args, "--ci"]) == 0
    output = capsys.readouterr().out
    assert "ENFORCE_OK " in output
    report = _receipt(output)
    assert report["status"] == "PLANNED" and not report["results"]
    assert (report["baseSha"], report["headSha"]) == (base, head)
    assert _paths(report) == {test}
    assert verify.main([*args, "--base", base]) == 0
    capsys.readouterr()
    monkeypatch.setenv("IZO_EXPECTED_HEAD_SHA", base)
    assert verify.main([*args, "--ci"]) == 2
    assert "checkout mismatch" in _receipt(capsys.readouterr().out)["error"]
    monkeypatch.setenv("IZO_EXPECTED_HEAD_SHA", head)
    extra = repo / "untracked.py"
    extra.write_text("pass\n", encoding="utf-8")
    assert verify.main([*args, "--ci"]) == 2
    assert "commit changes" in capsys.readouterr().err
    extra.unlink()
    (repo / "src/a.txt").write_text("forbidden\n", encoding="utf-8")
    assert verify.main([*args, "--base", base]) == 2
    assert "commit changes" in capsys.readouterr().err
    _git(repo, "commit", "-am", "scope violation")
    monkeypatch.setattr(verify, "check_maps", lambda _: pytest.fail("must reject before maps"))
    assert verify.main([*args, "--base", base]) == 2
    assert "UNDECLARED_PATH" in capsys.readouterr().err


def test_default_command_keeps_registry_ownership_and_ci_never_runs(monkeypatch, capsys):
    def denied(_):
        raise verify.enforce.EnforcementError("OWNER_MISMATCH")

    monkeypatch.setattr(verify.enforce, "_local_manifest", denied)
    assert verify.main(["--repo-root", str(ROOT)]) == 2
    assert "OWNER_MISMATCH" in capsys.readouterr().err
    for args in (["--base", "a" * 40], ["--ci"]):
        assert verify.main([*args, "--run"]) == 2
        assert "active local package" in capsys.readouterr().err


@pytest.mark.parametrize("exit_code", [0, 5])
def test_local_run_uses_only_fixed_argv_with_isolated_environment(router, monkeypatch, capsys, exit_code):
    manifest = replace(_manifest(), targeted_tests=("python -c 'unexpected command'", "npm run dev"))
    scope = {"headSha": "a" * 40, "changedPaths": [SELF, NODE_TEST]}
    monkeypatch.setattr(verify, "_enforced", lambda *_: (manifest, scope))
    monkeypatch.setattr(verify.shutil, "which", lambda _: "node")
    monkeypatch.setenv("POLZA_API_KEY", "synthetic-omitted")
    monkeypatch.setenv("DATABASE_URL", "must-not-use")
    monkeypatch.setenv("NODE_OPTIONS", "must-not-inherit")
    calls = []

    def run(command, *, cwd, env, shell, timeout):
        assert not shell and timeout > 0
        assert env["APP_ENV"] == "test" and env["BOT_UPDATES_MODE"] == "disabled"
        assert not {"POLZA_API_KEY", "NODE_OPTIONS"} & env.keys()
        assert env["DATABASE_URL"] != "must-not-use"
        assert Path(env["DATABASE_URL"]).parent == Path(env["MEDIA_DIR"]).parent
        calls.append((cwd, command))
        return subprocess.CompletedProcess(command, exit_code)

    monkeypatch.setattr(verify, "subprocess", SimpleNamespace(run=run, SubprocessError=subprocess.SubprocessError))
    assert verify.main(["--repo-root", str(ROOT), "--run"]) == exit_code
    report = _receipt(capsys.readouterr().out)
    expected = [(ROOT, [sys.executable, "-m", "pytest", "-q", SELF])]
    if not exit_code:
        expected.append((ROOT / "frontend", ["node", "--test", "phoneChat.test.ts"]))
    assert calls == expected
    assert report["results"][0]["exitCode"] == report["exitCode"] == exit_code
    assert report["status"] == ("FAILED" if exit_code else "FOCUSED_PASSED")


@pytest.mark.parametrize("path", [
    "tools/test_ok.py; echo unsafe", "tools/../tools/test_agent_verify.py",
    "frontend/--help.test.ts", "frontend/e2e-real-generations-25.mjs", "tools/verify.ps1",
])
def test_runner_rechecks_type_and_rejects_command_like_or_browser_paths(path, monkeypatch):
    monkeypatch.setattr(verify.subprocess, "run", lambda *_a, **_kw: pytest.fail("unexpected child"))
    with pytest.raises(ValueError, match="invalid test"):
        verify.run_selected(ROOT, {"selected": [{"runner": "pytest", "path": path}]})


def test_browser_and_unknown_require_review_without_spawning(router, monkeypatch):
    monkeypatch.setattr(verify.subprocess, "run", lambda *_a, **_kw: pytest.fail("unexpected child"))
    for source in ("frontend/src/TopBarV3.tsx", "tools/no_mapping.py"):
        assert verify.run_selected(ROOT, router(source)) == 3


def test_backend_dotenv_blocks_local_run_before_child(tmp_path, monkeypatch):
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend/.env").write_text("", encoding="utf-8")
    (tmp_path / "backend/test_isolated.py").write_text("pass\n", encoding="utf-8")
    monkeypatch.setattr(verify.subprocess, "run", lambda *_a, **_kw: pytest.fail("unexpected child"))
    with pytest.raises(ValueError, match="backend/.env"):
        verify.run_selected(tmp_path, {"selected": [{"runner": "pytest", "path": "backend/test_isolated.py"}]})
