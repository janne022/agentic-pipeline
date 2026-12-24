"""Release boundary (#277): ``submit_release`` merges through merge-exec only when
``release.enabled`` is on and every exact-head condition holds.

The merge call goes through an injected callable with merge-exec's signature; the
fake records every call, so "no merge call" is an observable result.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "v2"))

from agentic_pipeline import gh_run, mergeauth, mergedecide, mergerepo  # noqa: E402
from agentic_pipeline.controller import Controller, ControllerError  # noqa: E402
from agentic_pipeline.manifest import ManifestError, load_validate  # noqa: E402
from test_p3_controller import (  # noqa: E402
    ATTESTING, AUTH, M1_CASE_IDS, PROJECT_ROOT, TEST_REPO, _init_git_repo, _sample_contract,
    _seed_eligible_qa,
)

FEATURE = "feat-release"
LANDED = "c" * 40


class FakeMerge:
    """Stands in for ``mergedecide.merge_exec``: records calls, pins the head like it."""

    def __init__(self, live_head: str | None = None, result: dict | None = None, raises: Exception | None = None):
        self.calls: list[tuple] = []
        self.merges = 0
        self.live_head = live_head
        self.result = result
        self.raises = raises

    def __call__(self, repo, number, **kwargs):
        self.calls.append((repo, number, kwargs))
        if self.raises is not None:
            raise self.raises
        pinned = kwargs.get("expected_head_sha")
        if self.live_head is not None and pinned != self.live_head:
            return {"ok": False, "refused": f"PR head moved to {self.live_head}", "head_moved": True}
        if self.result is not None:
            return self.result
        self.merges += 1
        return {"ok": True, "decision": "executed", "land_sha": LANDED, "head_sha": pinned, "pr_state": "MERGED"}


def _root(tmp_path: Path, yaml_text: str | None) -> Path:
    root = tmp_path / "root"
    (root / ".apipe").mkdir(parents=True)
    if yaml_text is not None:
        (root / ".apipe" / "pipeline.yaml").write_text(yaml_text, encoding="utf-8")
    return root


def _eligible(tmp_path: Path, yaml_text: str | None = "release:\n  enabled: true\n", *, review: bool = True):
    repo_dir = tmp_path / "repo"
    head = _init_git_repo(repo_dir)
    # Built on the repo root so milestone verification finds its skills; the manifest root is swapped in after.
    ctrl = Controller(tmp_path / "ctrl.db", root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)
    state = ctrl.create_feature(FEATURE, repository=TEST_REPO, worktree_path=str(repo_dir), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract(FEATURE, contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="contract")
    ctrl.run_independent_milestone_verification(
        FEATURE, "M1", command_argv=[sys.executable, "-c", "pass"], case_ids=M1_CASE_IDS,
        layer="unit", environment="python-unit", expected_revision=state["revision"], idempotency_key="verify-m1")
    admitted = {"state": _seed_eligible_qa(ctrl, FEATURE, head)}
    ctrl.root = _root(tmp_path, yaml_text)
    if review:
        ctrl.record_review_verdict(FEATURE, head_sha=head, verdict="APPROVED", reviewer="qa-judge",
                                   reviewer_role="independent_reviewer", author="alice",
                                   expected_revision=admitted["state"]["revision"], idempotency_key="review")
        ev = ctrl.evaluate_release(FEATURE, expected_head_sha=head)
        assert ev["eligible"], ev["reasons"]
    return ctrl, head


def _submit(ctrl, head, fake, key="rel-1", **kw):
    return ctrl.submit_release(FEATURE, expected_head_sha=head, merge_exec_fn=fake, idempotency_key=key, **kw)


def _events(ctrl):
    return [e["event_type"] for e in ctrl.list_events(FEATURE)]


# --- config -----------------------------------------------------------------

def test_manifest_release_defaults_off_and_accepts_bool(tmp_path):
    p = tmp_path / "pipeline.yaml"
    assert load_validate(p).release_enabled is False  # no file
    p.write_text("version: 1\n", encoding="utf-8")
    assert load_validate(p).release_enabled is False
    p.write_text("release:\n  enabled: true\n", encoding="utf-8")
    assert load_validate(p).release_enabled is True
    p.write_text("release:\n  enabled: false\n", encoding="utf-8")
    assert load_validate(p).release_enabled is False


@pytest.mark.parametrize("text", ["release:\n  enabled: 'yes'\n", "release:\n  enabled: 1\n",
                                  "release: true\n", "release:\n  enabled: true\n  extra: 1\n"])
def test_manifest_release_rejects_non_bool_and_unknown(tmp_path, text):
    p = tmp_path / "pipeline.yaml"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(ManifestError):
        load_validate(p)


def test_non_bool_config_is_refused_by_submit_release(tmp_path):
    ctrl, head = _eligible(tmp_path, "release:\n  enabled: 'yes'\n")
    fake = FakeMerge()
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, fake)
    assert exc.value.code == "release_config_invalid"
    assert fake.calls == []


# --- disabled ---------------------------------------------------------------

@pytest.mark.parametrize("yaml_text", [None, "version: 1\n", "release:\n  enabled: false\n"])
def test_disabled_by_default_or_explicitly_refuses_release_disabled(tmp_path, yaml_text):
    ctrl, head = _eligible(tmp_path, yaml_text)
    fake = FakeMerge()
    before = ctrl.get_feature(FEATURE)
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, fake)
    assert (exc.value.code, exc.value.field_path, exc.value.category) == (
        "release_disabled", "$.provider", "ACCEPTANCE_GAP")
    assert fake.calls == []
    assert ctrl.get_feature(FEATURE) == before


def test_repo_manifest_turns_release_on():
    """The owner's decision of 23 December 2026 (#829): this repository has release and auto merge on."""
    manifest = load_validate(PROJECT_ROOT / ".apipe" / "pipeline.yaml")
    assert manifest.release_enabled is True and manifest.release_auto_merge is True


# --- one test per missing condition ------------------------------------------

def _refused(ctrl, head, code, **setup):
    fake = FakeMerge()
    before = ctrl.get_feature(FEATURE)
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, fake)
    assert exc.value.code == code, exc.value
    assert fake.calls == []
    assert ctrl.get_feature(FEATURE) == before
    assert "RELEASE_MERGE_REQUESTED" not in _events(ctrl)


def test_missing_review_is_refused(tmp_path):
    ctrl, head = _eligible(tmp_path, review=False)
    with ctrl._connect() as conn:  # approval state without any recorded non-author review
        conn.execute("UPDATE features SET feature_state = 'QA_APPROVED', qa_state = 'APPROVED' WHERE feature_id = ?",
                     (FEATURE,))
    _refused(ctrl, head, "release_review_missing")


def test_review_on_older_head_is_refused(tmp_path):
    ctrl, head = _eligible(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE journal_events SET source_head_sha = ? WHERE feature_id = ? AND event_type = 'REVIEW_APPROVED'",
                     ("b" * 40, FEATURE))
    _refused(ctrl, head, "release_review_missing")


def test_review_by_the_author_is_refused(tmp_path):
    ctrl, head = _eligible(tmp_path)
    with ctrl._connect() as conn:  # qa-judge also held the worker lease: not independent
        conn.execute("INSERT INTO leases VALUES ('l1', ?, 'M1', ?, 'qa-judge', 'r1', 'RELEASED', 0, 1, NULL, 1)",
                     (FEATURE, str(tmp_path / "repo")))
    _refused(ctrl, head, "release_review_missing")


def test_ci_not_green_is_refused(tmp_path):
    ctrl, head = _eligible(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET ci_state = 'PENDING' WHERE feature_id = ?", (FEATURE,))
    _refused(ctrl, head, "release_ci_not_green")


def test_incomplete_traceability_is_refused(tmp_path):
    ctrl, head = _eligible(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("DELETE FROM evidence_records WHERE feature_id = ?", (FEATURE,))
    _refused(ctrl, head, "release_traceability_incomplete")


def test_open_failure_decision_is_refused(tmp_path):
    ctrl, head = _eligible(tmp_path)
    with ctrl._connect() as conn:
        conn.execute(
            "INSERT INTO failure_attempts (feature_id, milestone_id, attempt_no, classification, decision, "
            "consumed_budget, product_streak, head_sha, contract_hash, failing_ids_json, handoff_json, recorded_by, "
            "idempotency_key, created_at) VALUES (?, 'M1', 1, 'product', 'decision_required', 1, 1, ?, 'h', '[]', "
            "'{}', 'x', 'fa-1', 't')", (FEATURE, head))
    _refused(ctrl, head, "failure_decision_open")


def test_expected_head_that_is_not_the_reviewed_head_is_refused(tmp_path):
    ctrl, head = _eligible(tmp_path)
    _refused_other = FakeMerge()
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, "b" * 40, _refused_other)
    assert exc.value.code == "release_head_moved"
    assert _refused_other.calls == []


# --- the merge --------------------------------------------------------------

def test_all_conditions_hold_merges_once_pinned_and_journals(tmp_path):
    ctrl, head = _eligible(tmp_path)
    fake = FakeMerge(live_head=head)
    res = _submit(ctrl, head, fake)
    assert fake.merges == 1 and len(fake.calls) == 1
    repo, number, kwargs = fake.calls[0]
    assert (repo, number) == (TEST_REPO, 40)
    assert kwargs["expected_head_sha"] == head and kwargs["confirm"] is True
    assert res["merged"] is True and res["land_sha"] == LANDED
    assert ctrl.get_feature(FEATURE)["feature_state"] == "MERGING"
    events = _events(ctrl)
    assert events[-2:] == ["RELEASE_MERGE_REQUESTED", "RELEASE_MERGED"]
    assert ctrl.verify_journal_replay(FEATURE) is True


def test_moved_head_is_refused_without_merging_and_state_is_restored(tmp_path):
    ctrl, head = _eligible(tmp_path)
    before = ctrl.get_feature(FEATURE)["feature_state"]
    fake = FakeMerge(live_head="d" * 40)
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, fake)
    assert exc.value.code == "release_head_moved"
    assert fake.merges == 0
    assert ctrl.get_feature(FEATURE)["feature_state"] == before
    assert _events(ctrl)[-2:] == ["RELEASE_MERGE_REQUESTED", "RELEASE_MERGE_REFUSED"]
    assert ctrl.verify_journal_replay(FEATURE) is True
    # the same key replays the same refusal; a fresh key may try again
    with pytest.raises(ControllerError) as again:
        _submit(ctrl, head, fake)
    assert again.value.code == "release_head_moved" and len(fake.calls) == 1
    ok = FakeMerge(live_head=head)
    assert _submit(ctrl, head, ok, key="rel-2")["merged"] is True and ok.merges == 1


def test_merge_exec_refusal_is_typed_and_does_not_merge(tmp_path):
    ctrl, head = _eligible(tmp_path)
    fake = FakeMerge(result={"ok": False, "refused": "not yet", "decision": "not yet"})
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, fake)
    assert exc.value.code == "release_merge_refused"
    assert fake.merges == 0 and ctrl.get_feature(FEATURE)["feature_state"] == "QA_APPROVED"


def test_idempotent_retry_does_not_merge_twice(tmp_path):
    ctrl, head = _eligible(tmp_path)
    fake = FakeMerge(live_head=head)
    first = _submit(ctrl, head, fake)
    second = _submit(ctrl, head, fake)
    assert second == first
    assert len(fake.calls) == 1 and fake.merges == 1
    # a different key for the same feature is not eligible any more (already MERGING)
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, fake, key="rel-other")
    assert exc.value.code == "release_not_eligible" and len(fake.calls) == 1


def test_merge_call_that_raises_is_unresolved_and_never_retried(tmp_path):
    ctrl, head = _eligible(tmp_path)
    fake = FakeMerge(raises=RuntimeError("network"))
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, fake)
    assert exc.value.code == "release_merge_unresolved"
    with pytest.raises(ControllerError) as again:
        _submit(ctrl, head, FakeMerge(live_head=head))
    assert again.value.code == "release_merge_unresolved"
    assert ctrl.get_feature(FEATURE)["feature_state"] == "MERGING"
    assert ctrl.verify_journal_replay(FEATURE) is True


def test_a_timed_out_merge_is_unresolved_and_not_recorded_as_refused(tmp_path):
    ctrl, head = _eligible(tmp_path)
    fake = FakeMerge(result={"ok": False, "refused": "gh timed out; the result is unknown", "result_unknown": True})
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, fake)
    assert exc.value.code == "release_merge_unresolved"
    assert ctrl.get_feature(FEATURE)["feature_state"] == "MERGING"
    assert "RELEASE_MERGE_REFUSED" not in _events(ctrl)
    ok = FakeMerge(live_head=head)  # a retry of the same request must not merge
    with pytest.raises(ControllerError) as again:
        _submit(ctrl, head, ok)
    assert again.value.code == "release_merge_unresolved" and ok.merges == 0


# --- what a merge command that was started may be recorded as (#771) -----------

def _done(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def _state(state, merged=False):
    return _done(stdout=json.dumps({"state": state, "mergedAt": "t" if merged else None,
                                    "mergeCommit": {"oid": LANDED} if merged else None}))


TIMEOUT = subprocess.TimeoutExpired("gh", 60)
OPEN, MERGED, CLOSED = _state("OPEN"), _state("MERGED", merged=True), _state("CLOSED")
NETWORK = _done(1, stderr="error connecting to api.github.com")


def _real_merge(monkeypatch, head, merge, reads, contents=None):
    """The real ``merge_exec`` behind its gates, with ``gh`` scripted. ``reads`` answers the re-reads in
    order and its last entry repeats; an exception is raised instead of returned."""
    merges: list[list[str]] = []
    left = list(reads)

    def gh(argv, **_kw):
        if argv[1:3] == ["pr", "merge"]:
            merges.append(argv)
            answer = merge
        elif argv[1:3] == ["pr", "view"]:
            answer = left.pop(0) if len(left) > 1 else left[0]
        else:
            answer = contents if contents is not None else _done(stdout="{}")
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(gh_run, "run", gh)
    verdict = mergedecide.Verdict(pr=40, repo=TEST_REPO, head_sha=head, decision=mergedecide.MERGEABLE)
    monkeypatch.setattr(mergedecide, "decide", lambda *a, **k: verdict)
    monkeypatch.setattr(mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(mergerepo, "pr_oid", lambda *a: head)
    monkeypatch.setattr(mergedecide, "check_conflicts", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(mergedecide, "enforcement_diff_paths", lambda *a, **k: {
        "readable": True, "enforcement_paths": [], "workflow_or_gates": False})
    monkeypatch.setattr(mergedecide, "_pr_changed_paths", lambda *a, **k: ["a.py"])

    def merge_exec(*args, **kwargs):
        return mergedecide.merge_exec(*args, sleep=lambda _: None, **kwargs)

    merge_exec.merges = merges
    return merge_exec


UNKNOWN_OUTCOMES = {
    "exit0-all-reads-time-out": (_done(), [TIMEOUT]),
    "exit0-open-then-timeouts": (_done(), [OPEN, TIMEOUT]),
    "exit0-network-errors": (_done(), [NETWORK]),
    "exit0-unreadable-answer": (_done(), [_done(stdout="<html>")]),
    "exit0-answer-is-not-an-object": (_done(), [_done(stdout="[]")]),
    "exit0-answer-without-a-state": (_done(), [_done(stdout="{}")]),
    "exit0-gh-cannot-start-for-the-read": (_done(), [OSError("no gh")]),
    "exit0-merged-without-a-commit": (_done(), [_state("MERGED")]),
    "nonzero-reads-time-out": (_done(1, stderr="HTTP 502"), [TIMEOUT]),
    "nonzero-network-errors": (_done(1, stderr="HTTP 502"), [NETWORK]),
    "nonzero-but-merged": (_done(1, stderr="HTTP 502"), [MERGED]),
    "timeout-reads-say-open": (TIMEOUT, [OPEN]),
    "timeout-reads-time-out": (TIMEOUT, [TIMEOUT]),
    "merge-output-undecodable": (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), [OPEN]),
    "merge-raises-oserror": (OSError("boom"), [OPEN]),
    # #829: the PR reads as not merged, but GitHub did not turn the merge down and may still perform it
    "exit0-open": (_done(), [OPEN]),
    "exit0-last-read-open": (_done(), [TIMEOUT, NETWORK, OPEN]),
    "exit0-closed": (_done(), [CLOSED]),
    "nonzero-unlisted-open": (_done(1, stderr="head commit does not match"), [OPEN]),
    "nonzero-unlisted-late-open": (_done(1, stderr="HTTP 502"), [TIMEOUT, OPEN]),
}


@pytest.mark.parametrize("case", UNKNOWN_OUTCOMES)
def test_a_started_merge_without_a_read_of_the_state_is_unresolved(tmp_path, monkeypatch, case):
    ctrl, head = _eligible(tmp_path)
    merge_exec = _real_merge(monkeypatch, head, *UNKNOWN_OUTCOMES[case])
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, merge_exec)
    assert exc.value.code == "release_merge_unresolved", exc.value
    assert "resolve-unmerged" in str(exc.value.required_action)
    assert ctrl.get_feature(FEATURE)["feature_state"] == "MERGING"
    assert _events(ctrl)[-1] == "RELEASE_MERGE_REQUESTED"
    for key, code in (("rel-1", "release_merge_unresolved"), ("rel-2", "release_not_eligible")):
        with pytest.raises(ControllerError) as again:
            _submit(ctrl, head, merge_exec, key=key)
        assert again.value.code == code
    assert len(merge_exec.merges) == 1
    assert ctrl.verify_journal_replay(FEATURE) is True


@pytest.mark.parametrize("merge, reads", [
    (_done(1, stderr="Pull request #40 is not mergeable"), [OPEN]),
    (_done(1, stderr="Head branch was modified"), [TIMEOUT, OPEN]),
    (_done(1, stderr="Repository rule violations found"), [CLOSED]),
], ids=["open", "late-open", "closed"])
def test_a_merge_is_refused_only_when_a_read_shows_it_did_not_happen(tmp_path, monkeypatch, merge, reads):
    ctrl, head = _eligible(tmp_path)
    merge_exec = _real_merge(monkeypatch, head, merge, reads)
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, merge_exec)
    assert exc.value.code == "release_merge_refused", exc.value
    assert ctrl.get_feature(FEATURE)["feature_state"] == "QA_APPROVED"
    assert _events(ctrl)[-1] == "RELEASE_MERGE_REFUSED"


@pytest.mark.parametrize("merge, reads", [(_done(), [TIMEOUT, OPEN, MERGED]), (TIMEOUT, [MERGED])],
                         ids=["exit0", "timeout"])
def test_a_later_read_that_shows_the_merge_records_it(tmp_path, monkeypatch, merge, reads):
    ctrl, head = _eligible(tmp_path)
    merge_exec = _real_merge(monkeypatch, head, merge, reads)
    assert _submit(ctrl, head, merge_exec)["land_sha"] == LANDED
    assert _events(ctrl)[-1] == "RELEASE_MERGED"


@pytest.mark.parametrize("broken", ["contents", "paths"])
def test_an_error_while_asserting_the_landing_is_unresolved_with_the_sha(tmp_path, monkeypatch, broken):
    ctrl, head = _eligible(tmp_path)
    merge_exec = _real_merge(monkeypatch, head, _done(), [MERGED],
                             contents=OSError("boom") if broken == "contents" else None)
    if broken == "paths":
        def paths(*_a, **_k):
            raise OSError("boom")
        monkeypatch.setattr(mergedecide, "_pr_changed_paths", paths)
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, merge_exec)
    assert (exc.value.code, exc.value.expected_schema) == ("release_merge_unresolved", "asserted landing")
    assert LANDED in exc.value.required_action and "resolve-unmerged" in exc.value.required_action
    assert ctrl.get_feature(FEATURE)["feature_state"] == "MERGING"


def test_landed_but_unasserted_merge_is_unresolved(tmp_path):
    ctrl, head = _eligible(tmp_path)
    fake = FakeMerge(result={"ok": False, "refused": "merged in name; unasserted", "land_sha": LANDED})
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, fake)
    assert exc.value.code == "release_merge_unresolved"
    assert ctrl.get_feature(FEATURE)["feature_state"] == "MERGING"


def test_cli_submit_release_reports_release_disabled(tmp_path, capsys):
    from agentic_pipeline.cli import main
    ctrl, head = _eligible(tmp_path, None)
    rc = main(["controller", "--db", str(ctrl.db_path), "--repo", str(ctrl.root), "submit-release", "--feature", FEATURE,
               "--expected-head-sha", head, "--idempotency-key", "cli-1"])
    assert rc == 1
    assert "release_disabled" in capsys.readouterr().err
