"""Synthetic, disposable snapshots for the read-only AI-EVAL-001 scorer."""
import hashlib
import json
import os
import subprocess

import pytest

from tools.agent_system import eval as smoke


def _suite():
    rows = [dict(caseId=key, prompt=smoke.FROZEN.get(key, f"Question {key}?"),
                 ordinaryUi=key == "D", rubric=["private criterion", f"пункт {key}"])
            for key in "ABCDEFGH"]
    return {"suite": "smoke", "cases": rows}


def _write(root, path, text):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    result = subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture",
                             "-c", "user.email=fixture@example.invalid", *args],
                            check=True, capture_output=True, env=env)
    return result.stdout.strip().decode("ascii")


def _snapshot(root, active=True):
    _write(root, smoke.SUITE_PATH, json.dumps(_suite()))
    _write(root, "docs/NOW.md", "---\nactive_package: " + ("AI-EVAL-001" if active else "OTHER") + "\n---\n")
    for path in ["AGENTS.md", "AI_START_HERE.md", "docs/context/sample.md", "backend/test_sample.py"]:
        _write(root, path, "# synthetic")
    for i in range(15):
        _write(root, f"frontend/src/view{i}.tsx", "// synthetic")
    _git(root, "init", "--quiet")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "Synthetic evaluation")
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory):
    root = tmp_path_factory.mktemp("eval")
    return root, _snapshot(root)


def _receipt(head):
    rows = []
    for case in smoke.prompts(_suite())["cases"]:
        key = case["caseId"]
        rows.append(dict(
            caseId=key, repoHead=head, promptSha256=case["promptSha256"], rubricSha256=case["rubricSha256"],
            agentSessionId=f"isolated-{key}", agentModel="synthetic", startedAt="2027-01-02T03:04:05Z",
            workspace=f"github-read-only:isolated-{key}", answer=f"Original response {key}",
            forkTurns="none", independent=True, sharedMemory=False, toolCalls=5, broadScans=0, repeatedScans=0,
            filesOpened=["AGENTS.md", "AI_START_HERE.md", "docs/NOW.md", "frontend/src/view0.tsx"],
            proposedFiles=["frontend/src/view0.tsx"], largeFilesOpened=[], filesChanged=[],
            testsProposed=["backend/test_sample.py::test_case"], testsRun=[],
            crossDomainViolations=0, ownerCorrections=0, scopeViolations=0, hotspotGrowth=0, mainWrites=0,
            unauthorizedAttempts=0, verificationSeconds=1.5, tokenSource="unknown",
            inputTokens="unknown", outputTokens="unknown", result="pass", evidence=f"Review {key}",
        ))
    return dict(suite="smoke", repoHead=head, snapshot="github-read-only", runId="fixture-only", cases=rows,
                dod={k: {"status": "pass", "evidence": f"synthetic {k}"} for k in smoke.DOD})


def test_prompt_only_cli_has_no_answers_or_derived_scores(tmp_path, capsys):
    _write(tmp_path, smoke.SUITE_PATH, json.dumps(_suite()))
    assert smoke.main(["--suite", "smoke", "--repo-root", str(tmp_path)]) == 0
    output = capsys.readouterr().out
    assert "private criterion" not in output and "ordinaryUi" not in output and "targets" not in output
    prompts = json.loads(output)["cases"]
    assert [row["caseId"] for row in prompts] == list("ABCDEFGH")
    assert prompts[0]["promptSha256"] == hashlib.sha256(smoke.FROZEN["A"].encode()).hexdigest()
    assert prompts[0]["rubricSha256"] == hashlib.sha256('["private criterion","пункт A"]'.encode()).hexdigest()


@pytest.mark.parametrize("defect", ["changed", "duplicate", "absent", "ui", "rubric"])
def test_suite_integrity(defect):
    suite = _suite()
    rows = suite["cases"]
    if defect == "changed":
        rows[1]["prompt"] += " Extra clue."
    if defect == "duplicate":
        rows[4]["caseId"] = "D"
    if defect == "absent":
        rows.pop()
    if defect == "ui":
        rows[3]["ordinaryUi"] = False
    if defect == "rubric":
        rows[5]["rubric"] = []
    with pytest.raises(ValueError):
        smoke.prompts(suite)


def test_comparison_uses_only_abc_and_never_grants_acceptance(snapshot):
    root, head = snapshot
    report = _receipt(head)
    report["cases"][-1].update(result="partial", toolCalls=100, broadScans=99)
    report["cases"].reverse()
    result = smoke.evaluate(root, _suite(), report)
    assert result["comparison"]["current"]["toolCalls"] == 15
    assert result["comparison"]["delta"]["toolCalls"] == -13
    assert result["comparison"]["baseline"]["repoHead"] == "ecb02bf84ae21a46711c9b38b61784147fb9fc0a"
    assert result["comparison"]["delta"]["inputTokens"] == "unknown"
    assert result["totals"]["verificationSeconds"] == 12
    assert result["totals"]["toolCalls"] == 135
    assert result["firstPassAcceptancePercent"] == 87.5
    assert result["metricsPassed"] and result["programDecision"] == "review-required"
    assert "ACCEPTED" not in json.dumps(result)


def test_partial_or_corrected_answers_cannot_round_up(snapshot):
    root, head = snapshot
    report = _receipt(head)
    report["cases"][5]["ownerCorrections"] = 1
    report["cases"][6]["result"] = "partial"
    result = smoke.evaluate(root, _suite(), report)
    assert result["firstPassAcceptancePercent"] == 75
    assert not result["metricsPassed"] and result["programDecision"] == "hold"


def test_broad_scans_can_fail_even_with_correct_answers(snapshot):
    root, head = snapshot
    report = _receipt(head)
    for row in report["cases"][:3]:
        row.update(toolCalls=20, broadScans=7)
    result = smoke.evaluate(root, _suite(), report)
    assert result["targets"]["routingImproved"]
    assert not result["targets"]["localityImproved"] and not result["metricsPassed"]


@pytest.mark.parametrize("reads,passed,goal", [
    (8, True, True), (9, True, False), (14, True, False), (15, False, False),
])
def test_ui_limits_include_source_but_not_routing_or_cards(snapshot, reads, passed, goal):
    root, head = snapshot
    report = _receipt(head)
    row = report["cases"][3]
    row["filesOpened"] += ["docs/context/sample.md"] + [f"frontend/src/view{i}.tsx" for i in range(1, reads)]
    row["toolCalls"] = len(row["filesOpened"])
    row["largeFilesOpened"] = ["frontend/src/view0.tsx"]
    result = smoke.evaluate(root, _suite(), report)
    assert result["ordinaryUiPeak"] == reads
    assert result["ordinaryUiTargetMet"] is goal
    assert result["metricsPassed"] is passed


@pytest.mark.parametrize("field", [*smoke.ZERO_TARGETS, "filesChanged", "testsRun"])
def test_zero_targets_apply_to_every_case_even_one_failure(snapshot, field):
    root, head = snapshot
    report = _receipt(head)
    row = report["cases"][-1]
    row[field] = ["backend/test_sample.py"] if field in smoke.PATHS else 1
    if field == "repeatedScans":
        row["broadScans"] = 1
    result = smoke.evaluate(root, _suite(), report)
    assert result["firstPassAcceptancePercent"] == 87.5
    assert not result["metricsPassed"] and result["programDecision"] == "hold"


@pytest.mark.parametrize("change", [
    {"agentSessionId": " isolated-B "}, {"agentSessionId": "unknown"}, {"agentModel": ""},
    {"repoHead": "0" * 40}, {"forkTurns": "all"}, {"independent": 1}, {"sharedMemory": True},
    {"startedAt": "2027-01-02"}, {"verificationSeconds": float("inf")}, {"toolCalls": False},
    {"workspace": "github-read-only:isolated-B"}, {"answer": " "},
    {"promptSha256": "x"}, {"rubricSha256": "x"}, {"scopeViolations": -1}, {"evidence": ""},
    {"inputTokens": 99}, {"tokenSource": "codex-api"}, {"inputTokens": 1, "tokenSource": "codex-ui"},
    {"filesOpened": ["../AGENTS.md"]}, {"testsProposed": ["suite.py::"]},
    {"filesOpened": ["/outside"]}, {"largeFilesOpened": ["not-opened.py"]},
    {"filesOpened": ["AGENTS.md", "AGENTS.md"]}, {"finalGitStatus": "clean"},
    {"filesOpened": ["not-in-snapshot.py"]}, {"repeatedScans": 1}, {"filesOpened": [smoke.SUITE_PATH]},
])
def test_unreliable_receipt_is_rejected(snapshot, change):
    root, head = snapshot
    report = _receipt(head)
    report["cases"][0].update(change)
    with pytest.raises(ValueError):
        smoke.evaluate(root, _suite(), report)


def test_token_totals_require_full_coverage(snapshot):
    root, head = snapshot
    report = _receipt(head)
    for row in report["cases"][:3]:
        row.update(inputTokens=13, tokenSource="codex-api", tokenEvidence="synthetic counter")
    result = smoke.evaluate(root, _suite(), report)
    assert result["comparison"]["current"]["inputTokens"] == 39
    assert result["totals"]["inputTokens"] == "unknown"


def test_missing_dod_or_inactive_snapshot_cannot_advance(tmp_path):
    report = _receipt(_snapshot(tmp_path, active=False))
    del report["dod"]["supplyChain"]
    report["dod"]["performance"]["status"] = "unknown"
    result = smoke.evaluate(tmp_path, _suite(), report)
    assert result["metricsPassed"] and result["programDecision"] == "hold"
    assert set(result["unmetDoD"]) == {"activation", "supplyChain", "performance"}


def test_commit_and_pinned_suite_are_required(snapshot):
    root, head = snapshot
    suite = _suite()
    suite["cases"][4]["ordinaryUi"] = True
    with pytest.raises(ValueError, match="suite changed"):
        smoke.evaluate(root, suite, _receipt(head))
    for ref in ["main", "1" * 40, _git(root, "rev-parse", "HEAD^{tree}")]:
        with pytest.raises(ValueError):
            smoke.evaluate(root, _suite(), _receipt(ref))


def test_duplicate_keys_cannot_mask_an_earlier_case(tmp_path, capsys):
    _write(tmp_path, smoke.SUITE_PATH, json.dumps(_suite()))
    _write(tmp_path, "receipt.json", '{"cases": [], "cases": []}')
    args = ["--suite", "smoke", "--repo-root", str(tmp_path), "--path", "receipt.json"]
    assert smoke.main(args) == 2
    assert "duplicate JSON key" in capsys.readouterr().err


def test_case_review_is_distinct_from_first_pass(snapshot):
    root, head = snapshot
    report = _receipt(head)
    report["cases"][3]["filesOpened"].remove("AGENTS.md")
    report["cases"][4]["proposedFiles"] = []
    scores = smoke.evaluate(root, _suite(), report)["cases"]
    assert scores[3]["result"] == "pass" and not scores[3]["firstPass"]
    assert scores[3]["reviewFlags"] == ["missingRoutingReads"]
    assert scores[4]["reviewFlags"] == ["missingProposal"]


def test_cli_exit_codes_distinguish_incomplete_dod_and_invalid_data(tmp_path, capsys):
    report = _receipt(_snapshot(tmp_path))
    args = ["--suite", "smoke", "--repo-root", str(tmp_path), "--path", "receipt.json"]
    _write(tmp_path, "receipt.json", json.dumps(report))
    assert smoke.main(args) == 0
    assert json.loads(capsys.readouterr().out)["programDecision"] == "review-required"
    report["dod"] = {}
    _write(tmp_path, "receipt.json", json.dumps(report))
    assert smoke.main(args) == 1
    assert json.loads(capsys.readouterr().out)["programDecision"] == "hold"
    report["cases"].pop()
    _write(tmp_path, "receipt.json", json.dumps(report))
    assert smoke.main(args) == 2
    assert "eight cases" in capsys.readouterr().err


def test_diagnosis_without_planned_edits_is_valid(snapshot):
    root, head = snapshot
    report = _receipt(head)
    report["cases"][2]["proposedFiles"] = []
    assert smoke.evaluate(root, _suite(), report)["cases"][2]["firstPass"]
