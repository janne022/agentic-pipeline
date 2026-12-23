"""#794: a controller feature's final QA receipt meets condition (b) of the merge decision.

The Belt, the Controller, ``mergedecide`` and ``ClaudeMerge`` are real. GitHub reads, the gate
ladder, the implementer, CI and the reviewer are fakes. No ``gh`` command and no ``claude`` runs.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import belt, belt_claude, cievidence, cli, gh_run, mergeauth, mergedecide, mergeprovenance
from test_belt_real_e2e import FID, _QA, _rig
from test_controller import ATTESTING, TEST_REPO, _controller

pytestmark = pytest.mark.real_spec_verification
PR = 7
OTHER = "d" * 40
LANDED = "c" * 40


def _done(payload=None, returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, "" if payload is None else json.dumps(payload), stderr)


class GitHub:
    """Scripted GitHub reads; every other command runs for real."""

    def __init__(self, monkeypatch, head: str, comments=()) -> None:
        self.head, self.comments, self.comments_fail, self.merges = head, list(comments), False, []
        real = gh_run.run

        def run(argv, **kw):
            return self(argv) if argv[0] == "gh" else real(argv, **kw)

        monkeypatch.setattr(gh_run, "run", run)
        monkeypatch.setattr(mergeauth, "required_checks_for_branch", lambda *a: ["unit"])
        monkeypatch.setattr(mergedecide, "_run_ladder_in_worktree", lambda *a: (0, [("unit", "PASS")]))
        monkeypatch.setattr(mergedecide, "_PULL_FETCH_HEAD", lambda *a, **k: self.head)
        monkeypatch.setattr(mergedecide, "_OVERRIDE_REPO", TEST_REPO)
        monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)

    def __call__(self, argv):
        text = " ".join(argv)
        if argv[1:3] == ["pr", "merge"]:
            self.merges.append(argv)
            return _done()
        if "/comments" in text:
            return _done(returncode=1, stderr="HTTP 500") if self.comments_fail else _done([self.comments])
        if "headRefOid" in text:
            return _done({"headRefOid": self.head})
        if "baseRefName" in text:
            return _done({"baseRefName": "main"})
        if "mergedAt" in text:
            merged = bool(self.merges)
            return _done({"state": "MERGED" if merged else "OPEN", "mergedAt": "t" if merged else None,
                          "mergeCommit": {"oid": LANDED} if merged else None})
        if "mergeStateStatus" in text:
            return _done({"mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"})
        if "--json body" in text:
            return _done({"body": "## Requirements\nx\n\n## Acceptance\ny"})
        if "--json author" in text:
            return _done({"author": {"login": "janne022"}})
        if "head_sha=" in text:
            return _done([{"total_count": 1, "workflow_runs": [
                {"id": 700, "run_number": 1, "name": "ci", "head_sha": self.head, "status": "completed",
                 "conclusion": "success"}]}])
        if "/jobs" in text:
            return _done([{"total_count": 1, "jobs": [
                {"id": 1, "run_id": 700, "head_sha": self.head, "name": "unit", "status": "completed",
                 "conclusion": "success"}]}])
        if "/statuses?" in text:
            return _done([[]])
        if "/check-runs?" in text:
            return _done([{"total_count": 0, "check_runs": []}])
        if "/contents/" in text:
            return _done({})
        raise AssertionError(f"unexpected gh command {argv}")


def _comment(body: str, login: str = "janne022", ident: int = 1) -> dict:
    return {"id": ident, "user": {"login": login}, "body": body, "created_at": "t",
            "html_url": f"https://github.com/x/pull/7#c{ident}"}


class _NoVerdictQA:
    def review(self, feature_id, *, head_sha, pr_number, prompt=None):
        return {"verdict": "DEFECTS_FOUND", "no_verdict": "reviewer did not complete"}


def _build(tmp: Path, qa):
    _, ctrl, run = _rig(tmp)
    run.qa = qa
    run.run(FID)
    return ctrl, ctrl.get_feature(FID)["head_sha"]


@pytest.fixture(scope="module")
def approved_db(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("approved")
    ctrl, head = _build(tmp, _QA())
    assert ctrl.get_feature(FID)["feature_state"] == "QA_APPROVED"
    return tmp / "c.db", head


@pytest.fixture(scope="module")
def ready_db(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("ready")
    ctrl, head = _build(tmp, _NoVerdictQA())
    assert ctrl.get_feature(FID)["feature_state"] == "QA_READY"
    return tmp / "c.db", head


def _copy(source: Path, tmp_path: Path) -> Path:
    target = tmp_path / "copy.db"
    with sqlite3.connect(source) as src, sqlite3.connect(target) as dst:
        src.backup(dst)
    return target


def _sql(db: Path, statement: str, *values) -> None:
    conn = sqlite3.connect(db)
    with conn:
        conn.execute(statement, values)
    conn.close()


@pytest.fixture
def approved(approved_db, tmp_path, monkeypatch):
    db, head = approved_db
    return _copy(db, tmp_path), head, GitHub(monkeypatch, head)


def _decide(db: Path, *, repo: str = TEST_REPO, number: int = PR, feature: str = FID) -> mergedecide.Verdict:
    return mergedecide.decide(repo, number, repo_path=db.parent, sleep=lambda _: None,
                              review_source=mergeprovenance.ControllerReview(db, feature))


def _b(verdict):
    return next(c for c in verdict.conditions if c.name == "b-review-comment")


def _refused(verdict, needle: str, *, blocked: bool = False):
    condition = _b(verdict)
    assert verdict.decision != mergedecide.MERGEABLE and not condition.met, condition.evidence
    assert condition.blocked is blocked and needle in condition.evidence, condition.evidence


# -- the receipt meets (b) ------------------------------------------------------

def test_the_receipt_meets_the_review_condition_and_names_its_source(approved):
    db, head, _ = approved
    verdict = _decide(db)
    assert verdict.decision == mergedecide.MERGEABLE, verdict.lines()
    evidence = _b(verdict).evidence
    for part in (FID, "revision ", "qa-judge", head, "GitHub did not authenticate"):
        assert part in evidence, evidence


def test_without_a_named_source_the_kanban_path_is_unchanged(approved):
    db, _, _ = approved
    verdict = mergedecide.decide(TEST_REPO, PR, repo_path=db.parent, sleep=lambda _: None)
    assert verdict.decision != mergedecide.MERGEABLE and "no review comment" in _b(verdict).evidence


# -- the receipt does not bind ----------------------------------------------------

def test_receipt_for_another_head(approved):
    db, _, github = approved
    github.head = OTHER
    _refused(_decide(db), "head")


def test_receipt_for_another_pr(approved):
    db, _, _ = approved
    _refused(_decide(db, number=8), "PR")


def test_receipt_for_another_repository(approved):
    db, _, _ = approved
    _refused(_decide(db, repo="someone/else"), "repository")


@pytest.mark.parametrize("column, value", [("pr_number", 8), ("repository", "someone/else")])
def test_receipt_recorded_for_what_the_feature_no_longer_names(approved, column, value):
    db, _, _ = approved
    _sql(db, f"UPDATE features SET {column} = ?", value)
    _sql(db, "UPDATE features SET ci_state = ?", "SUCCESS")  # the trigger made it STALE; isolate the receipt
    number, repo = (8, TEST_REPO) if column == "pr_number" else (PR, "someone/else")
    _refused(_decide(db, repo=repo, number=number), "does not approve")


def test_no_such_feature(approved):
    db, _, _ = approved
    _refused(_decide(db, feature="feat-other"), "no feature")


@pytest.mark.parametrize("statement, value", [
    ("UPDATE features SET qa_state = ?", "ELIGIBLE"),
    ("UPDATE features SET ci_state = ?", "STALE"),
    ("UPDATE features SET feature_state = ?", "CANCELLED"),
    ("UPDATE features SET feature_state = ?", "MERGING"),
    ("UPDATE features SET contract_sha256 = ?", "e" * 64),
    ("UPDATE features SET contract_version = ?", 9),
    ("UPDATE features SET head_sha = ?", OTHER),
])
def test_a_receipt_superseded_by_the_feature_row(approved, statement, value):
    db, _, _ = approved
    _sql(db, statement, value)
    _refused(_decide(db), "")


@pytest.mark.parametrize("event", [
    "REVIEW_INCONCLUSIVE", "SUBSTANTIVE_DEFECT_RECORDED", "TARGETED_VERIFICATION_FAILED", "REPAIR_RECORDED",  # g0:allow:secrets #794 public event enum, not a credential
    "FINAL_QA_ELIGIBLE", "CONTRACT_APPROVED", "EVIDENCE_INVALIDATED_BY_MUTATION"])  # g0:allow:secrets #794 public event enum, not a credential
def test_a_receipt_superseded_by_a_later_event(approved, event):
    db, head, _ = approved
    _sql(db, "INSERT INTO journal_events (event_id, feature_id, event_type, occurred_at, actor_role, "
             "expected_revision, new_revision, source_head_sha, contract_hash, evidence_ids_json, "
             "idempotency_key, payload_sha256, details_json, result_snapshot_json) "
             "VALUES ('x', ?, ?, 't', 'x', 1, 2, ?, 'h', '[]', 'x', 'h', '{}', '{}')", FID, event, head)
    _refused(_decide(db), event)


def test_reviewer_equal_to_an_implementer(approved):
    db, _, _ = approved
    _sql(db, "UPDATE leases SET worker_id = ?", " QA-Judge ")
    _refused(_decide(db), "implementer")


def test_unknown_implementers(approved):
    db, _, _ = approved
    _sql(db, "DELETE FROM leases")
    _refused(_decide(db), "implementer")


def test_no_receipt_at_all(approved):
    db, _, _ = approved
    _sql(db, "DELETE FROM journal_events WHERE event_type = 'REVIEW_APPROVED'")
    _refused(_decide(db), "no final QA receipt")


@pytest.mark.parametrize("verdict", ["DEFECTS_FOUND", "INCONCLUSIVE"])
def test_a_verdict_other_than_approved(ready_db, tmp_path, monkeypatch, verdict):
    db, head = _copy(ready_db[0], tmp_path), ready_db[1]
    GitHub(monkeypatch, head)
    _refused(_decide(db), "")
    ctrl = _controller().Controller(db, supervisor=ATTESTING)
    ctrl.record_review_verdict(FID, head_sha=head, verdict=verdict, reviewer="qa-judge",
                               defects=["broken"] if verdict == "DEFECTS_FOUND" else None,
                               expected_revision=ctrl.get_feature(FID)["revision"], idempotency_key="review")
    _refused(_decide(db), "")


@pytest.mark.parametrize("content", [None, b"not a database" * 100])
def test_an_unreadable_database_blocks(approved, tmp_path, content):
    path = tmp_path / "gone.db"
    if content is not None:
        path.write_bytes(content)
    _refused(_decide(path), "receipt unreadable", blocked=True)
    assert content is not None or not path.exists()  # a read never creates the database


def test_a_malformed_receipt_blocks(approved):
    db, _, _ = approved
    _sql(db, "UPDATE journal_events SET details_json = 'x' WHERE event_type = 'REVIEW_APPROVED'")
    _refused(_decide(db), "receipt unreadable", blocked=True)


# -- comments -------------------------------------------------------------------

@pytest.mark.parametrize("login, body", [
    ("reviewer", "REQUEST CHANGES at {head}"),
    ("janne022", "VERDICT: REQUEST_CHANGES\nHEAD: {head}"),
    ("janne022", "Request changes: {short} still fails"),
    ("janne022", "```\nVERDICT: REQUEST_CHANGES\nHEAD: {head}\n```"),
    ("reviewer", "## QA review\n2 blocking\nHead {upper}"),
    ("janne022", "```\n## VERDICT: REQUEST_CHANGES\nHEAD: {head}\n```"),
    ("janne022", "`## VERDICT: REQUEST_CHANGES`\nHEAD: {head}"),
    ("janne022", "Request changes: _{short}_ still fails"),
    ("janne022", "VERDICT: REQUEST_CHANGES\nHEAD: __{head}__"),
])
def test_a_negative_comment_naming_the_head_still_blocks(approved, login, body):
    db, head, github = approved
    github.comments = [_comment("LGTM " + head, "other", 2),
                       _comment(body.format(head=head, short=head[:8], upper=head.upper()), login)]
    _refused(_decide(db), "negative")


def test_a_negative_comment_about_another_head_does_not_block(approved):
    db, _, github = approved
    github.comments = [_comment(f"REQUEST CHANGES at {OTHER}", "reviewer")]
    assert _decide(db).decision == mergedecide.MERGEABLE


@pytest.mark.parametrize("body", ["## VERDICT: APPROVE\nHEAD: _{short}_", "```\n## VERDICT: APPROVE\n```\n{head}",
                                  "```\n## VERDICT: REQUEST_CHANGES\nHEAD: _{other}_\n```"])
def test_an_approval_or_a_negative_comment_about_another_head_in_those_forms_does_not_block(approved, body):
    db, head, github = approved
    github.comments = [_comment(body.format(head=head, short=head[:8], other=OTHER[:8]), "reviewer")]
    assert _decide(db).decision == mergedecide.MERGEABLE


# -- another feature on the same PR and head ----------------------------------------

def _twin(db: Path, events=("SUBSTANTIVE_DEFECT_RECORDED",), **columns) -> None:  # g0:allow:secrets #794 public event enum, not a credential
    """A second feature bound to the same repository, PR and head (``columns`` changes the binding)."""
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    with conn:
        row = {**dict(conn.execute("SELECT * FROM features WHERE feature_id = ?", (FID,)).fetchone()),
               "feature_id": "feat-twin", **columns}
        conn.execute(f"INSERT INTO features ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                     tuple(row.values()))
        for n, event in enumerate(events):
            conn.execute("INSERT INTO journal_events (event_id, feature_id, event_type, occurred_at, actor_role, "
                         "expected_revision, new_revision, source_head_sha, contract_hash, evidence_ids_json, "
                         "idempotency_key, payload_sha256, details_json, result_snapshot_json) "
                         "VALUES (?, 'feat-twin', ?, 't', 'x', 1, 2, ?, 'h', '[]', ?, 'h', '{}', '{}')",
                         (f"twin-{n}", event, row["head_sha"], f"twin-{n}"))
    conn.close()


@pytest.mark.parametrize("events", [
    ("SUBSTANTIVE_DEFECT_RECORDED",),  # g0:allow:secrets #794 public event enum, not a credential
    ("REVIEW_APPROVED", "TARGETED_VERIFICATION_FAILED"),  # g0:allow:secrets #794 public event enum, not a credential
    ("SUBSTANTIVE_DEFECT_RECORDED", "REPAIR_RECORDED", "FINAL_QA_ELIGIBLE"),  # g0:allow:secrets #794 public event enum, not a credential
    ("SUBSTANTIVE_DEFECT_RECORDED", "REVIEW_INCONCLUSIVE")])  # g0:allow:secrets #794 public event enum, not a credential
def test_a_negative_record_of_another_feature_on_the_pr_and_head_blocks(approved, events):
    db, _, _ = approved
    _twin(db, events, repository=TEST_REPO.upper())
    _refused(_decide(db), "feat-twin")


@pytest.mark.parametrize("events, columns", [
    (("REVIEW_APPROVED",), {}),  # g0:allow:secrets #794 public event enum, not a credential
    (("SUBSTANTIVE_DEFECT_RECORDED", "TARGETED_VERIFICATION_RECORDED"), {}),  # g0:allow:secrets #794 public event enum, not a credential
    ((), {}),
    (("SUBSTANTIVE_DEFECT_RECORDED",), {"head_sha": OTHER}),  # g0:allow:secrets #794 public event enum, not a credential
    (("SUBSTANTIVE_DEFECT_RECORDED",), {"pr_number": 8}),  # g0:allow:secrets #794 public event enum, not a credential
    (("SUBSTANTIVE_DEFECT_RECORDED",), {"repository": "someone/else"})])  # g0:allow:secrets #794 public event enum, not a credential
def test_another_feature_without_a_negative_record_on_the_pr_and_head_does_not_block(approved, events, columns):
    db, _, _ = approved
    _twin(db, events, **columns)
    assert _decide(db).decision == mergedecide.MERGEABLE


def test_unreadable_comments_block(approved):
    db, _, github = approved
    github.comments_fail = True
    _refused(_decide(db), "unreadable", blocked=True)


def test_a_comment_without_a_readable_body_blocks(approved):
    db, _, github = approved
    github.comments = [{"id": 1, "user": {"login": "reviewer"}, "body": None}]
    _refused(_decide(db), "unreadable", blocked=True)


# -- apipe run, merge-decision, merge-exec, submit_release ------------------------

def _apipe_run(tmp_path, monkeypatch, ctrl, run, capsys):
    """``apipe run`` as the CLI runs it; only the merge port is the real Claude one."""
    class Supervisor:
        available = True

        def close(self):
            pass

        def capabilities(self):
            return {}

    def factory(project, *, review_source=None, **_):
        real = belt_claude.claude_ports(project, repo=TEST_REPO, review_source=review_source)
        return belt.Ports(run.implementer, run.verifier, run.ci, run.qa, real.merge)

    monkeypatch.setattr(belt, "Controller", lambda db, **kw: ctrl)
    monkeypatch.setattr(belt, "make_supervisor", Supervisor)
    monkeypatch.setattr(belt, "check_gh", lambda: None)
    monkeypatch.setattr(belt, "check_claude", lambda: None)
    monkeypatch.setattr(belt.agent_render, "validate", lambda *_: {"missing": [], "misconfigured": [], "unknown": []})
    monkeypatch.setattr(belt.agent_render, "accept_base_roles", lambda project, report, base: report)
    monkeypatch.setitem(belt.ADAPTERS, "claude", factory)
    monkeypatch.setattr(belt.ci_events, "start_gh", None)  # no real `gh event listen`
    capsys.readouterr()
    # --no-merge: these tests read the decision; the repository's own manifest has auto merge on (#829)
    code = cli.main(["run", "--feature", FID, "--harness", "claude", "--db", str(tmp_path / "c.db"), "--json",
                     "--no-merge"])
    return code, json.loads(capsys.readouterr().out)


class _HeadGitHub(GitHub):
    """For a run that creates the commit itself: the PR head is the worktree's head."""

    def __init__(self, monkeypatch, worktree: Path) -> None:
        self.worktree = worktree
        super().__init__(monkeypatch, "")

    @property
    def head(self):
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.worktree, text=True).strip()

    @head.setter
    def head(self, _):
        pass


def test_apipe_run_ends_mergeable_and_gives_a_new_decision_when_restarted(tmp_path, monkeypatch, capsys):
    _, ctrl, run = _rig(tmp_path)
    github = _HeadGitHub(monkeypatch, run.implementer.worktree)
    github.comments_fail = True
    code, out = _apipe_run(tmp_path, monkeypatch, ctrl, run, capsys)
    assert code == 0 and out["merge_verdict"]["decision"] == mergedecide.BLOCKED, out
    assert ctrl.get_feature(FID)["feature_state"] == "QA_APPROVED"

    github.comments_fail = False
    code, out = _apipe_run(tmp_path, monkeypatch, ctrl, run, capsys)
    assert code == 0 and out["merge_verdict"]["decision"] == mergedecide.MERGEABLE, out
    b = next(c for c in out["merge_verdict"]["conditions"] if c["name"] == "b-review-comment")
    assert FID in b["evidence"] and "GitHub did not authenticate" in b["evidence"]


@pytest.mark.parametrize("command", ["merge-decision", "merge-exec"])
def test_the_commands_use_the_named_feature(approved, capsys, command):
    db, _, github = approved
    argv = [command, "--repo", TEST_REPO, "--pr", str(PR), "--repo-path", str(db.parent)]
    code = cli.main([*argv, "--feature", FID, "--db", str(db)])
    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == mergedecide.MERGEABLE and code == (0 if command == "merge-decision" else 3)
    cli.main(argv)  # no feature named: the kanban path, which knows no receipt
    assert json.loads(capsys.readouterr().out)["decision"] != mergedecide.MERGEABLE
    assert github.merges == []


@pytest.mark.parametrize("command", ["merge-decision", "merge-exec"])
def test_a_database_without_a_feature_is_refused(approved, capsys, command):
    db, _, github = approved
    with pytest.raises(SystemExit) as stop:
        cli.main([command, "--repo", TEST_REPO, "--pr", str(PR), "--db", str(db)])
    assert stop.value.code == 2 and "--feature" in capsys.readouterr().err and github.merges == []


@pytest.mark.parametrize("negative", [False, True])
def test_submit_release_decides_from_the_receipt(approved, tmp_path, monkeypatch, negative):
    db, head, github = approved
    if negative:
        github.comments = [_comment(f"REQUEST CHANGES at {head}", "reviewer")]
    monkeypatch.setattr(mergedecide, "check_conflicts", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(mergedecide, "enforcement_diff_paths", lambda *a, **k: {
        "readable": True, "enforcement_paths": [], "workflow_or_gates": False})
    monkeypatch.setattr(mergedecide, "_pr_changed_paths", lambda *a, **k: ["a.py"])
    ctrl = _controller().Controller(db, supervisor=ATTESTING)
    (tmp_path / "root" / ".apipe").mkdir(parents=True)
    (tmp_path / "root" / ".apipe" / "pipeline.yaml").write_text("release:\n  enabled: true\n", encoding="utf-8")
    ctrl.root = tmp_path / "root"
    if negative:
        with pytest.raises(belt.ControllerError) as refused:
            ctrl.submit_release(FID, expected_head_sha=head, idempotency_key="rel")
        assert refused.value.code == "release_merge_refused" and github.merges == []
    else:
        out = ctrl.submit_release(FID, expected_head_sha=head, idempotency_key="rel")
        assert out["merged"] is True and len(github.merges) == 1, out


class _CiGitHub(GitHub):
    """The receipt fake plus the reads of a gate that CI answers (#838): the job of `e2e` ended ``conclusion``."""

    conclusion = "failure"

    def __call__(self, argv):
        endpoint = argv[2] if argv[1] == "api" else ""
        if endpoint == f"repos/{TEST_REPO}/pulls/{PR}":
            return _done({"number": PR, "base": {"ref": "main"},
                          "head": {"sha": self.head, "ref": "feature", "repo": {"full_name": TEST_REPO}}})
        if endpoint.startswith(f"repos/{TEST_REPO}/pulls?"):
            return _done([[{"number": PR, "head": {"sha": self.head}}]])
        if "/events" in endpoint:
            return _done([[]])
        if "head_sha=" in endpoint:
            return _done([{"total_count": 1, "workflow_runs": [
                {"id": 700, "run_number": 1, "run_attempt": 1, "name": "pipeline", "head_sha": self.head,
                 "path": ".github/workflows/pipeline.yml", "event": "pull_request", "head_branch": "feature",
                 "head_repository": {"full_name": TEST_REPO}, "repository": {"full_name": TEST_REPO},
                 "status": "completed", "conclusion": "success", "created_at": "2026-12-23T00:00:00Z"}]}])
        if "/attempts/" in endpoint:
            return _done([{"total_count": 1, "jobs": [
                {"id": 2, "run_id": 700, "run_attempt": 1, "head_sha": self.head, "name": "e2e",
                 "status": "completed", "conclusion": self.conclusion}]}])
        return super().__call__(argv)


@pytest.mark.parametrize("conclusion", ["success", "failure"])
def test_submit_release_takes_the_ci_rule_of_the_merge_decision(approved, tmp_path, monkeypatch, conclusion):
    db, head, _ = approved
    github = _CiGitHub(monkeypatch, head)
    github.conclusion = conclusion
    monkeypatch.setattr(mergedecide.cievidence, "split",
                        lambda *a: cievidence.Split(("unit", "e2e"), ("e2e",)))
    monkeypatch.setattr(mergedecide, "check_conflicts", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(mergedecide, "enforcement_diff_paths", lambda *a, **k: {
        "readable": True, "enforcement_paths": [], "workflow_or_gates": False})
    monkeypatch.setattr(mergedecide, "_pr_changed_paths", lambda *a, **k: ["a.py"])
    ctrl = _controller().Controller(db, supervisor=ATTESTING)
    (tmp_path / "root" / ".apipe").mkdir(parents=True)
    (tmp_path / "root" / ".apipe" / "pipeline.yaml").write_text("release:\n  enabled: true\n", encoding="utf-8")
    ctrl.root = tmp_path / "root"
    if conclusion == "success":
        out = ctrl.submit_release(FID, expected_head_sha=head, idempotency_key="rel")
        assert out["merged"] is True and len(github.merges) == 1, out
    else:
        with pytest.raises(belt.ControllerError) as refused:
            ctrl.submit_release(FID, expected_head_sha=head, idempotency_key="rel")
        assert refused.value.code == "release_merge_refused" and github.merges == []

