"""apipe analytics on a feature the real Controller ran (#831)."""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

from agentic_pipeline.analytics.command import analytics_main
from agentic_pipeline.controller import Controller, ControllerError
from test_analytics_commands import counts
from test_controller import M1_CASE_IDS
from test_p3_controller import ATTESTING, AUTH, PROJECT_ROOT, TEST_REPO, _init_git_repo, _sample_contract

FID = "feat-analytics"
PYTEST = [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "test_m1.py", "-q"]


def _commit(repo: Path, name: str, text: str) -> str:
    (repo / name).write_text(text)
    subprocess.run(["git", "add", name], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", f"change {name}"], cwd=repo, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def _finding(name: str, klass: str) -> dict:
    return {"id": name, "severity": "blocking", "class": klass, "escaped_from": "worker", "found_at": "qa-review",
            "disposition": "sent-back", "summary": f"{name}: controls are stale", "evidence": ["app.txt:1"]}


def build_feature(tmp_path: Path, second: bool = False) -> tuple[Path, str, str]:
    """Attempt, failed verification, repair of the attempt, review with findings, repair, targeted approval.

    With ``second``, the targeted review first fails with a defect of its own (the reviewer reuses the id F1),
    a second repair answers it, and the targeted review then passes (#823)."""
    repo = tmp_path / "repo"
    base = _init_git_repo(repo)
    db = tmp_path / "controller.db"
    ctrl = Controller(db, root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)
    revision = lambda: ctrl.get_feature(FID)["revision"]  # noqa: E731
    state = ctrl.create_feature(FID, repository=TEST_REPO, worktree_path=str(repo), branch="main", base_sha=base,
                                idempotency_key="create")
    ctrl.approve_contract(FID, contract=_sample_contract(), expected_revision=state["revision"], approver="planner",
                          idempotency_key="approve")

    def attempt(n: int, head_text: str) -> str:
        leased = ctrl.acquire_lease(FID, "M1", worker_id="w1", run_id=f"r{n}", expected_revision=revision(),
                                    idempotency_key=f"lease-{n}")
        head = _commit(repo, "test_m1.py", head_text)
        ctrl.request_milestone_verification(
            FID, "M1", lease_id=leased["lease"]["lease_id"], head_sha=head, summary="done",
            expected_revision=leased["state"]["revision"], idempotency_key=f"request-{n}")
        return head

    def verify(key: str) -> None:
        ctrl.run_independent_milestone_verification(
            FID, "M1", command_argv=PYTEST, case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
            expected_revision=revision(), idempotency_key=key)

    attempt(1, "def test_no(): assert False\n")
    try:
        verify("verify-1")
    except ControllerError:
        pass
    else:  # pragma: no cover - the scenario needs this to fail
        raise AssertionError("the failing verification passed")
    ctrl.record_failed_attempt(FID, "M1", recorder="belt", idempotency_key="fail-1", failing_ids=M1_CASE_IDS[:1],
                               output="assert False")
    head = attempt(2, "def test_ok(): pass\n")
    verify("verify-2")
    ctrl.request_final_qa(FID, head_sha=head, pr_number=40, ci_state="PENDING", expected_revision=revision(),
                          idempotency_key="qa-pending")
    ctrl.process_ci_notification(FID, head_sha=head, ci_state="SUCCESS", idempotency_key="ci-1",
                                 **AUTH.simulated_admission(head))
    ctrl.record_review_verdict(
        FID, head_sha=head, verdict="DEFECTS_FOUND", reviewer="qa-judge", reviewer_role="independent_reviewer",
        author="janne022", defects=[_finding("F1", "fail-open"), _finding("F2", "logic-bug")],
        review_url="https://github.com/janne022/agentic-pipeline/pull/40#issuecomment-1",
        expected_revision=revision(), idempotency_key="review-1")
    fixed = _commit(repo, "app.txt", "fixed\n")
    ctrl.record_repair(FID, old_head_sha=head, new_head_sha=fixed, affected_paths=["app.txt"], cited_defects=["F1"],
                       repair_diff="--- a/app.txt\n+++ b/app.txt\n@@ -1 +1 @@\n-initial\n+fixed\n",
                       expected_revision=revision(), idempotency_key="repair-1")
    ctrl.process_ci_notification(FID, head_sha=fixed, ci_state="SUCCESS", idempotency_key="ci-2",
                                 **AUTH.simulated_admission(fixed))
    verify("verify-3")
    ctrl.process_ci_notification(FID, head_sha=fixed, ci_state="SUCCESS", idempotency_key="ci-3",
                                 **AUTH.simulated_admission(fixed))
    def targeted(passed: bool, sha: str, key: str, **extra) -> None:
        ctrl.record_targeted_verification(FID, head_sha=sha, reviewer="qa-judge", original_reviewer="qa-judge",
                                          passed=passed, expected_revision=revision(), idempotency_key=key, **extra)

    if second:
        targeted(False, fixed, "targeted-fail", defects=[_finding("F1", "docs-drift")])
        again = _commit(repo, "app.txt", "fixed again\n")
        ctrl.record_repair(FID, old_head_sha=fixed, new_head_sha=again, affected_paths=["app.txt"],
                           cited_defects=["F1"], repair_diff="--- a/app.txt\n+++ b/app.txt\n@@ -1 +1 @@\n-fixed\n+fixed again\n",
                           expected_revision=revision(), idempotency_key="repair-2")
        ctrl.process_ci_notification(FID, head_sha=again, ci_state="SUCCESS", idempotency_key="ci-4",
                                     **AUTH.simulated_admission(again))
        verify("verify-4")
        ctrl.process_ci_notification(FID, head_sha=again, ci_state="SUCCESS", idempotency_key="ci-5",
                                     **AUTH.simulated_admission(again))
        fixed = again
    targeted(True, fixed, "targeted")
    return db, head, fixed


def test_stations_and_trace_of_a_real_feature(tmp_path, capsys):
    db, head, _fixed = build_feature(tmp_path)
    before = db.read_bytes()
    where = ["--repo", str(tmp_path), "--db", str(db)]

    def run(*args: str) -> dict:
        assert analytics_main([*args, *where, "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    stations = {s["station"]: s for s in run("stations")["stations"]}
    worker, qa, verification = stations["worker"], stations["qa-review"], stations["milestone-verification"]
    assert (worker["entered"]["count"], worker["passed"]["count"], worker["sent_back"]["count"]) == (1, 1, 1)
    assert worker["escaped"]["count"] == 2 and worker["escaped_found_at"]["qa-review"]["count"] == 2
    assert worker["repairs"]["count"] == 1
    assert qa["found_here"]["count"] == 2 and (qa["sent_back"]["count"], qa["passed"]["count"]) == (1, 1)
    assert qa["sent_back_rate"] == {"share": 1.0, "n": qa["entered"]}
    assert (verification["entered"]["count"], verification["passed"]["count"]) == (1, 1)
    assert verification["stops"]["count"] == 1, "the failed verification is the controller's refusal"
    assert worker["time"]["n"]["count"] == 2 and worker["time"]["median_s"] >= 0

    finding = next(e for e in run("list", "--kind", "finding")["cases"] if e["key"] == "fail-open")
    trace = run("trace", finding["id"])
    back = [(n["event"]["kind"], n["event"]["key"]) for n in trace["came_from"]]
    for step in [("review", "defects_found"), ("verification", "verified"), ("verification-request", "requested"),
                 ("attempt", "lease"), ("approval", "contract"), ("feature", "created")]:
        assert step in back, f"{step} missing from {back}"
    after = [(n["event"]["kind"], n["event"]["key"]) for n in trace["after"]]
    assert after == [("repair", "repair"), ("ci", "success"), ("review", "targeted_passed")] or \
        {("repair", "repair"), ("review", "targeted_passed")} <= set(after)

    links = {(n["link"], n["event"]["kind"]) for n in trace["came_from"]}
    assert ("found-in", "review") in links and ("follows", "verification") in links, "a link reads from the case above"

    for anchor in ("40", FID, head[:12], "app.txt"):
        kinds = {n["event"]["kind"] for n in run("trace", anchor)["nodes"]}
        assert {"finding", "repair"} <= kinds, anchor
    assert analytics_main(["trace", finding["id"], *where]) == 0
    text = capsys.readouterr().out
    assert "came from" in text and "happened after" in text and "repaired-by" in text
    assert db.read_bytes() == before


def test_a_second_repair_is_linked_to_the_defects_of_the_failed_targeted_review(tmp_path, capsys):
    db, _head, _fixed = build_feature(tmp_path, second=True)
    where = ["--repo", str(tmp_path), "--db", str(db)]

    def run(*args: str) -> dict:
        assert analytics_main([*args, *where, "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    findings = {e["key"]: e for e in run("list", "--kind", "finding")["cases"]}
    assert set(findings) == {"fail-open", "logic-bug", "docs-drift"}
    assert findings["docs-drift"]["attribution"] == "reviewer"
    repairs = [e["id"] for e in run("list", "--kind", "repair")["cases"]]
    assert len(repairs) == 2

    def answered(finding: str) -> list[str]:
        return [x["id"] for x in run("show", findings[finding]["id"])["links"] if x["type"] == "repaired-by"]

    assert answered("fail-open") == [repairs[0]], "the second repair cites F1 of the targeted review, not this F1"
    assert answered("docs-drift") == [repairs[1]]
    assert answered("logic-bug") == [], "no repair cited it"

    back = [(n["event"]["kind"], n["event"]["key"]) for n in run("trace", findings["docs-drift"]["id"])["came_from"]]
    for step in [("review", "targeted_failed"), ("repair", "repair"), ("review", "defects_found"),
                 ("approval", "contract")]:
        assert step in back, f"{step} missing from {back}"
    after = [n["event"]["id"] for n in run("trace", findings["docs-drift"]["id"])["after"]]
    assert repairs[1] in after and repairs[0] not in after
    seen = 0
    for command in (["stations"], ["patterns", "--threshold", "1"]):
        for count in counts(run(*command)):
            assert analytics_main([*shlex.split(count["list"])[2:], "--json"]) == 0
            assert json.loads(capsys.readouterr().out)["total"] == count["count"], count["list"]
            seen += count["count"] > 0
    assert seen > 20
    stations = {s["station"]: s for s in run("stations")["stations"]}
    assert stations["worker"]["repairs"]["count"] == 2 and stations["qa-review"]["found_here"]["count"] == 3
