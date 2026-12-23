"""#747: the reviewer of ``apipe run`` gets the controller's evidence and git's diff for the exact head.

Real Belt, Controller, ClaudeVerifier and git; the reviewer's prompt is recorded. Fakes: the model, CI and merge.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from agentic_pipeline import belt
from agentic_pipeline.controller import ControllerError
from test_belt_repair import APPROVE, DEFECT, _claude_rig, _head, _QA, _repair_rig, _Stop
from test_belt_reverify import FID, _rig
from test_belt_review_prompt import _blocks, _outside

pytestmark = pytest.mark.real_spec_verification


class _Recorder(_QA):
    def __init__(self, *verdicts: str) -> None:
        super().__init__(*(verdicts or ("APPROVED",)))
        self.prompts: list[str] = []

    def review(self, feature_id, *, head_sha, pr_number, prompt=None):
        self.prompts.append(prompt)
        return super().review(feature_id, head_sha=head_sha, pr_number=pr_number)


class _ChecksCI:
    """A passing receipt that names its check runs, as ``ci_verdict`` does."""

    def __init__(self, inner) -> None:
        self.inner = inner

    def observe(self, repo, number):
        return self.inner.observe(repo, number) | {"checks": [
            {"id": 1, "name": f"unit-{len(self.seen)}", "status": "completed", "conclusion": "success",
             "html_url": "https://ci/1"}]}

    seen: list = []


def _recording(tmp_path):
    ctrl, run, repo = _rig(tmp_path)
    run.qa, run.ci = _Recorder(), _ChecksCI(run.ci)
    return ctrl, run, repo


def _stop_at_review(run, monkeypatch) -> None:
    def stop(self, f):
        raise _Stop

    with monkeypatch.context() as patch:
        patch.setattr(belt.Belt, "_review", stop)
        with pytest.raises(_Stop):
            run.run(FID)


def test_every_part_reaches_the_reviewer_for_the_exact_head(tmp_path):
    ctrl, run, repo = _recording(tmp_path)
    assert run.run(FID).outcome == "merge_decision"
    head, (prompt,) = _head(repo), run.qa.prompts
    f = ctrl.get_feature(FID)
    blocks = _blocks(prompt)
    with ctrl._connect() as conn:
        stored = json.loads(conn.execute("SELECT contract_json FROM features WHERE feature_id = ?",
                                         (FID,)).fetchone()[0])
    assert json.loads(blocks["CONTRACT"]) == stored
    for row in stored["requirements"]:
        assert row["id"] in blocks["CONTRACT"]
    for key in ("coverage", "case_ids", "failure_case_ids", "invariants"):
        assert key in blocks["CONTRACT"]
    evidence = json.loads(blocks["VERIFICATION"])
    assert [m["milestone_id"] for m in evidence] == ["M1", "M2"]
    for m in evidence:
        e = m["evidence"]
        assert e["head_sha"] == head and e["exit_code"] == 0 and e["case_ids"] and e["layer"] and e["environment"]
    ci = json.loads(blocks["CI"])
    assert ci["state"] == "SUCCESS" and ci["head_sha"] == head
    assert ci["checks"] == [{"name": "unit-0", "status": "completed", "conclusion": "success"}]
    names = subprocess.check_output(["git", "diff", "--name-only", f"{f['base_sha']}...{head}"], cwd=repo,
                                    text=True).split()
    assert names and all(name in blocks["CHANGED FILES"] and name in blocks["DIFF"] for name in names)
    assert "Missing:" not in _outside(prompt)


def test_the_prompt_reaches_the_reviewer_process_unchanged(tmp_path):
    ctrl, run, reviewers = _claude_rig(tmp_path, APPROVE)
    seen: list[str] = []
    start = run.qa.adapter.start
    run.qa.adapter.start = lambda task, role, prompt, own: (seen.append(prompt), start(task, role, prompt, own))[1]
    assert run.run(FID).outcome == "merge_decision" and reviewers.started == 1
    (prompt,) = seen
    assert {"CONTRACT", "VERIFICATION", "CI", "CHANGED FILES", "DIFF"} <= set(_blocks(prompt))


def test_evidence_of_another_head_or_contract_is_not_shown(tmp_path, monkeypatch):
    ctrl, run, repo = _recording(tmp_path)
    _stop_at_review(run, monkeypatch)
    head = _head(repo)
    other = ctrl.review_evidence(FID, head_sha="e" * 40)
    assert [m["evidence"] for m in other["milestones"]] == [None, None] and other["ci"] is None
    now = ctrl.review_evidence(FID, head_sha=head)
    assert all(m["evidence"] for m in now["milestones"]) and now["ci"]["state"] == "SUCCESS"
    for column, value in (("head_sha", "e" * 40), ("contract_sha256", "f" * 64), ("valid", 0), ("exit_code", 1)):
        with ctrl._connect() as conn:
            before = conn.execute(f"SELECT evidence_id, {column} FROM evidence_records WHERE feature_id = ?",
                                  (FID,)).fetchall()
            conn.execute(f"UPDATE evidence_records SET {column} = ? WHERE feature_id = ?", (value, FID))
        assert [m["evidence"] for m in ctrl.review_evidence(FID, head_sha=head)["milestones"]] == [None, None], column
        with ctrl._connect() as conn:
            conn.executemany(f"UPDATE evidence_records SET {column} = ? WHERE evidence_id = ?",
                             [(r[column], r["evidence_id"]) for r in before])
    with ctrl._connect() as conn:  # a CI result recorded under another contract
        conn.execute("UPDATE journal_events SET contract_hash = ? WHERE feature_id = ? "
                     "AND event_type = 'CI_NOTIFICATION_PROCESSED'", ("f" * 64, FID))  # g0:allow:secrets journal event name, not a credential
    assert ctrl.review_evidence(FID, head_sha=head)["ci"] is None


def test_a_missing_ci_receipt_and_stale_evidence_are_named_to_the_reviewer(tmp_path, monkeypatch):
    ctrl, run, repo = _recording(tmp_path)
    _stop_at_review(run, monkeypatch)
    with ctrl._connect() as conn:
        conn.execute("DELETE FROM journal_events WHERE feature_id = ? AND event_type = 'CI_NOTIFICATION_PROCESSED'",  # g0:allow:secrets journal event name, not a credential
                     (FID,))
        conn.execute("UPDATE evidence_records SET head_sha = ? WHERE feature_id = ? AND milestone_id = 'M1'",
                     ("e" * 40, FID))
    run.run(FID)
    said = _outside(run.qa.prompts[0])
    assert "Missing: no CI result is recorded for this head" in said
    assert "Missing: no current verification evidence for 1 of 2" in said
    by_id = {m["milestone_id"]: m["evidence"] for m in json.loads(_blocks(run.qa.prompts[0])["VERIFICATION"])}
    assert by_id["M1"] is None and by_id["M2"] is not None


def test_checks_are_recorded_only_for_the_features_head(tmp_path, monkeypatch):
    ctrl, run, _ = _recording(tmp_path)
    _stop_at_review(run, monkeypatch)
    for conclusion in ("failure", "cancelled"):  # the same stale head twice, with different checks: no conflict
        ctrl.observe_ci(FID, pr_number=7, observer=lambda *_, c=conclusion: {
            "state": "failed", "head": "e" * 40, "checks": [{"name": "unit", "conclusion": c}]})


def test_the_targeted_review_shows_the_defects_and_the_new_head(tmp_path):
    ctrl, run, repo = _repair_rig(tmp_path, "DEFECTS_FOUND", "APPROVED")
    run.qa = _Recorder("DEFECTS_FOUND", "APPROVED")
    assert run.run(FID).outcome == "merge_decision"
    first, second = run.qa.prompts
    old, new = run.qa.heads
    assert "DEFECT" not in _blocks(first) and old != new == _head(repo)
    blocks = _blocks(second)
    assert json.dumps(DEFECT["description"], ensure_ascii=False)[1:-1] in blocks["DEFECT"] and old in blocks["DEFECT"]
    assert f"exact head {new}" in second and json.loads(blocks["CI"])["head_sha"] == new
    assert all(m["evidence"]["head_sha"] == new for m in json.loads(blocks["VERIFICATION"]))
    assert "repair.txt" in blocks["DIFF"]


def test_a_diff_that_cannot_be_read_is_said_to_the_reviewer(tmp_path, monkeypatch):
    ctrl, run, _ = _recording(tmp_path)
    monkeypatch.setattr(belt, "git_review_diff", lambda *_: None)
    assert run.run(FID).outcome == "merge_decision"
    (prompt,) = run.qa.prompts
    assert "Missing: the diff against the base" in _outside(prompt) and "BEGIN DIFF DATA" not in prompt


def test_a_prompt_that_cannot_fit_stops_without_a_reviewer_or_a_try(tmp_path, monkeypatch):
    ctrl, run, _ = _recording(tmp_path)
    _stop_at_review(run, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(belt, "PROMPT_LIMIT_BYTES", 1000)
        result = run.run(FID)
    assert result.decision.reason == "owner_decision", result.render()
    assert result.decision.evidence["stop"] == "prompt_too_large" and result.decision.evidence["limit"] == 1000
    assert not run.qa.prompts and not run.st.get("no_verdict")
    assert ctrl.get_feature(FID)["qa_state"] == "ELIGIBLE"
    assert run.run(FID).outcome == "merge_decision"  # no try was used


def test_an_unknown_feature_has_no_evidence(tmp_path):
    ctrl, _, _ = _recording(tmp_path)
    with pytest.raises(ControllerError):
        ctrl.review_evidence("nope", head_sha="e" * 40)


def _merged_base_branch(tmp_path, monkeypatch):
    """A feature at review whose head has merged the base branch; returns the branch's tip as GitHub would."""
    ctrl, run, repo = _recording(tmp_path)
    _stop_at_review(run, monkeypatch)

    def git(*args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=repo,
                              capture_output=True, text=True, check=True).stdout.strip()

    base = ctrl.get_feature(FID)["base_sha"]
    git("checkout", "-q", "-B", "upstream", base)
    (repo / "theirs.txt").write_text("from the base branch\n")
    git("add", "theirs.txt")
    git("commit", "-q", "-m", "theirs")
    tip = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "merge the base branch", "upstream")
    return ctrl, run, git, base, tip, git("rev-parse", "HEAD")


def test_a_merged_base_branch_is_left_out_of_the_diff(tmp_path, monkeypatch):
    ctrl, run, git, base, tip, head = _merged_base_branch(tmp_path, monkeypatch)
    asked: list[tuple] = []
    run.review_base = lambda repository, sha: (asked.append((repository, sha)), tip)[1]
    prompt = run._review_prompt(ctrl.get_feature(FID), head, 7)
    assert asked == [(ctrl.get_feature(FID)["repository"], head)]
    changed = _blocks(prompt)["CHANGED FILES"]
    assert "theirs.txt" not in changed and changed and f"git diff {tip}...{head}" in _outside(prompt)


@pytest.mark.parametrize("answer", ["none", "head", "before_base", "unknown"])
def test_without_a_usable_merge_base_the_diff_is_from_the_feature_base(tmp_path, monkeypatch, answer):
    ctrl, run, git, base, tip, head = _merged_base_branch(tmp_path, monkeypatch)
    git("update-ref", "refs/remotes/origin/main", head)  # a local ref a worker moved changes nothing
    given = {"none": None, "head": head, "before_base": git("rev-parse", f"{base}^"), "unknown": "d" * 40}[answer]
    run.review_base = lambda *_: given
    prompt = run._review_prompt(ctrl.get_feature(FID), head, 7)
    assert "theirs.txt" in _blocks(prompt)["CHANGED FILES"]
    assert f"git diff {base}...{head}" in _outside(prompt) and "are included" in _outside(prompt)
