"""An approval that a new head replaced can be followed by a new review (#763), and a plain lease cannot strand
a feature whose recorded defects wait for ``record_repair``.

Real Controller, independent verification, git and ``mergedecide``; the Belt only builds the starting state.
GitHub reads, the implementer, CI and the reviewer are fakes.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import test_controller_merge_receipt as receipt  # noqa: E402
import test_signed_approvals as signing  # noqa: E402
from agentic_pipeline import mergedecide, mergeprovenance  # noqa: E402
from agentic_pipeline._controller_approvals import payload_for  # noqa: E402
from agentic_pipeline.ci_admission import CIAdmissionAuthority  # noqa: E402
from agentic_pipeline.controller import ControllerError  # noqa: E402
from repair_repo import git, head as git_head  # noqa: E402
from test_belt_repair import DEFECT, _repair_rig, _to_qa_defects  # noqa: E402
from test_belt_reverify import FID, _rig  # noqa: E402
from test_belt_supervised_run import _two_milestones  # noqa: E402

pytestmark = pytest.mark.real_spec_verification

AUTH = CIAdmissionAuthority()


def commit_change(repo, changes):
    """Commit only the named files: the verification receipts in the worktree stay untracked."""
    for name, text in changes.items():
        (repo / name).write_text(text, encoding="utf-8", newline="\n")
    git(repo, "add", "--", *changes)
    git(repo, "commit", "-q", "-m", "change")
    return git_head(repo)


def _approved(tmp_path):
    """A feature the belt took to QA_APPROVED."""
    ctrl, run, repo = _rig(tmp_path)
    run.run(FID)
    assert ctrl.get_feature(FID)["feature_state"] == "QA_APPROVED"
    ctrl.ci_admission_authority = AUTH
    return ctrl, run, repo


def _approved_after_repair(tmp_path, *verdicts):
    ctrl, run, repo = _repair_rig(tmp_path, *(verdicts or ("DEFECTS_FOUND", "APPROVED")))
    run.run(FID)
    ctrl.ci_admission_authority = AUTH
    return ctrl, run, repo


def _verify_all(ctrl, run, key):
    """Independent verification of every milestone that is not verified on the current head."""
    for mid in sorted(ctrl.get_feature(FID)["milestones"]):
        f = ctrl.get_feature(FID)
        m = next({**v, "id": k} for k, v in f["milestones"].items() if k == mid)
        if m["state"] == "VERIFIED" and m["verified_head_sha"] == f["head_sha"]:
            continue
        m = next(x for x in f["milestones"].values() if x["id"] == mid)
        plan = run.verifier.plan(f, m, run._strategy(f, m))
        ctrl.run_independent_milestone_verification(
            FID, mid, **plan, expected_revision=f["revision"], idempotency_key=f"{key}-verify-{mid}")


def _green(ctrl, key):
    """CI passes on the current head and the feature is admitted to final QA."""
    head = ctrl.get_feature(FID)["head_sha"]
    ctrl.process_ci_notification(FID, head_sha=head, ci_state="SUCCESS", idempotency_key=f"{key}-ci",
                                 **AUTH.simulated_admission(head))
    f = ctrl.get_feature(FID)
    if f["feature_state"] != "QA_READY" or f["qa_state"] != "ELIGIBLE":
        res = ctrl.request_final_qa(FID, head_sha=head, pr_number=receipt.PR, expected_revision=f["revision"],
                                    idempotency_key=f"{key}-qa")
        assert res["admitted"], res
    return head


def _new_head(ctrl, run, repo, key):
    """A hand commit after the approval, taken into the controller, verified and green."""
    new = commit_change(repo, {f"{key}.txt": "merge of the base branch\n"})
    ctrl.detect_source_or_contract_mutation(FID, current_head_sha=new, expected_revision=ctrl.get_feature(FID)["revision"],
                                            idempotency_key=f"{key}-mutation")
    _verify_all(ctrl, run, key)
    assert _green(ctrl, key) == new
    return new


def _review(ctrl, head, key, verdict="APPROVED", **extra):
    defects = None if verdict in ("APPROVED", "INCONCLUSIVE") else [DEFECT]
    extra.setdefault("defects", defects)
    return ctrl.record_review_verdict(FID, head_sha=head, verdict=verdict, reviewer="qa-judge",
                                      idempotency_key=key, **extra)


def _refused(code, fn, *a, **kw):
    with pytest.raises(ControllerError) as refused:
        fn(*a, **kw)
    assert refused.value.code == code, refused.value
    return refused.value


def _decision(ctrl, monkeypatch, head, root=None):
    receipt.GitHub(monkeypatch, head)
    source = mergeprovenance.ControllerReview(Path(ctrl.db_path), FID, root=root)
    return mergedecide.decide(receipt.TEST_REPO, receipt.PR, repo_path=Path(ctrl.db_path).parent,
                              sleep=lambda _: None, review_source=source)


def _counters(ctrl):
    return ctrl.get_feature(FID)["counters"]


def test_a_new_head_after_an_approval_is_reviewed_again_and_reaches_mergeable(tmp_path, monkeypatch):
    ctrl, run, repo = _approved(tmp_path)
    old = ctrl.get_feature(FID)["head_sha"]
    assert _decision(ctrl, monkeypatch, old).decision == mergedecide.MERGEABLE
    moved = commit_change(repo, {"late.txt": "late CI fix\n"})
    assert _decision(ctrl, monkeypatch, moved).decision != mergedecide.MERGEABLE  # the approval is of another head
    ctrl.detect_source_or_contract_mutation(FID, current_head_sha=moved,
                                            expected_revision=ctrl.get_feature(FID)["revision"], idempotency_key="m")
    _verify_all(ctrl, run, "late")
    _green(ctrl, "late")
    assert _decision(ctrl, monkeypatch, moved).decision != mergedecide.MERGEABLE  # nothing of the old one counts

    out = _review(ctrl, moved, "second")
    assert out["state"]["feature_state"] == "QA_APPROVED"
    assert _counters(ctrl)["substantive_qa_reviews"] == 2 and _counters(ctrl)["source_repair_rounds"] == 0
    verdict = _decision(ctrl, monkeypatch, moved)
    assert verdict.decision == mergedecide.MERGEABLE, verdict.lines()


def test_at_most_two_new_reviews_and_then_the_owner_is_told_what_to_do(tmp_path):
    ctrl, run, repo = _approved(tmp_path)
    for n in (1, 2):
        _review(ctrl, _new_head(ctrl, run, repo, f"h{n}"), f"review-{n}")
    third = _new_head(ctrl, run, repo, "h3")
    before = ctrl.get_feature(FID)
    refused = _refused("qa_budget_exhausted", _review, ctrl, third, "review-3")
    assert "merge" in refused.required_action and "outside the controller receipt" in refused.required_action
    assert ctrl.get_feature(FID) == before


def test_the_same_head_is_not_reviewed_again(tmp_path):
    ctrl, run, _ = _approved(tmp_path)
    head = ctrl.get_feature(FID)["head_sha"]
    _refused("qa_budget_exhausted", _review, ctrl, head, "again")
    ctrl.detect_source_or_contract_mutation(FID, current_head_sha=head,
                                            expected_revision=ctrl.get_feature(FID)["revision"], idempotency_key="m")
    _verify_all(ctrl, run, "same")
    _green(ctrl, "same")
    _refused("qa_budget_exhausted", _review, ctrl, head, "again-2")


def test_defects_in_the_new_review_get_a_repair_and_a_later_review_the_second(tmp_path, monkeypatch):
    ctrl, run, repo = _approved(tmp_path)
    head = _new_head(ctrl, run, repo, "h1")
    out = _review(ctrl, head, "defects", "DEFECTS_FOUND")
    assert out["state"]["feature_state"] == "QA_DEFECTS" and _counters(ctrl)["source_repair_rounds"] == 1

    fixed = commit_change(repo, {"fix.txt": "fixed\n"})
    ctrl.record_repair(FID, old_head_sha=head, new_head_sha=fixed, repair_diff="fix", affected_paths=["fix.txt"],
                       cited_defects=["D1"], idempotency_key="repair")
    _verify_all(ctrl, run, "fix")
    _green_targeted(ctrl, fixed)
    ctrl.record_targeted_verification(FID, head_sha=fixed, reviewer="qa-judge", passed=True, idempotency_key="tar")
    assert _decision(ctrl, monkeypatch, fixed).decision == mergedecide.MERGEABLE

    # a targeted approval can be replaced too; defects there get the second repair (#823, the bound was one)
    later = _new_head(ctrl, run, repo, "h2")
    _review(ctrl, later, "defects-2", "DEFECTS_FOUND")
    assert _counters(ctrl)["source_repair_rounds"] == 2
    newer = commit_change(repo, {"fix2.txt": "fixed\n"})
    ctrl.record_repair(FID, old_head_sha=later, new_head_sha=newer, repair_diff="fix", affected_paths=["fix2.txt"],
                       cited_defects=["D1"], idempotency_key="repair-2")
    _verify_all(ctrl, run, "fix2")
    _green_targeted(ctrl, newer)
    ctrl.record_targeted_verification(FID, head_sha=newer, reviewer="qa-judge", passed=True, idempotency_key="tar-2")
    assert _counters(ctrl)["source_repair_rounds"] == 2

    # both further reviews of #763 are used too: no third review and so no third repair
    last = _new_head(ctrl, run, repo, "h3")
    _refused("qa_budget_exhausted", _review, ctrl, last, "defects-3", "DEFECTS_FOUND")


def _green_targeted(ctrl, head):
    ctrl.process_ci_notification(FID, head_sha=head, ci_state="SUCCESS", idempotency_key=f"ci-{head[:8]}",
                                 **AUTH.simulated_admission(head))
    f = ctrl.get_feature(FID)
    assert (f["feature_state"], f["qa_state"]) == ("QA_READY", "TARGETED_REVIEW")


def test_two_used_repair_rounds_stay_used_on_a_new_head(tmp_path):
    ctrl, run, repo = _approved_after_repair(tmp_path, "DEFECTS_FOUND", "DEFECTS_FOUND", "APPROVED")
    assert ctrl.get_feature(FID)["feature_state"] == "QA_APPROVED"
    head = _new_head(ctrl, run, repo, "h1")
    _review(ctrl, head, "defects", "DEFECTS_FOUND")
    f = ctrl.get_feature(FID)
    fixed = commit_change(repo, {"fix3.txt": "fixed\n"})
    _refused("repair_budget_exhausted", ctrl.record_repair, FID, old_head_sha=head, new_head_sha=fixed,
             repair_diff="fix", affected_paths=["fix3.txt"], cited_defects=["D1"], idempotency_key="repair-2")
    mid = sorted(f["milestones"])[-1]
    _refused("repair_budget_exhausted", ctrl.acquire_lease, FID, mid, worker_id="w", run_id="r",
             expected_revision=f["revision"], idempotency_key="repair-lease", repair=True)


@pytest.mark.parametrize("how", ["defects", "failed_targeted_verification"])
def test_a_negative_review_does_not_open_a_new_one_on_a_new_head(tmp_path, monkeypatch, how):
    if how == "defects":
        ctrl, run, repo = _repair_rig(tmp_path, "DEFECTS_FOUND")
        _to_qa_defects(tmp_path, monkeypatch, run)
        ctrl.ci_admission_authority = AUTH
    else:
        ctrl, run, repo = _approved_after_repair(tmp_path, "DEFECTS_FOUND", "DEFECTS_FOUND")
    assert ctrl.get_feature(FID)["feature_state"] == "QA_DEFECTS"
    head = _new_head(ctrl, run, repo, "h1")
    _refused("qa_budget_exhausted", _review, ctrl, head, "again")


def test_an_inconclusive_review_opens_nothing_and_spends_nothing(tmp_path):
    ctrl, run, repo = _approved(tmp_path)
    head = _new_head(ctrl, run, repo, "h1")
    _review(ctrl, head, "unsure", "INCONCLUSIVE")
    assert _counters(ctrl)["substantive_qa_reviews"] == 1
    _refused("review_not_eligible", _review, ctrl, head, "too-early")
    _green(ctrl, "again")
    _review(ctrl, head, "sure")  # the approval of the old head is still the one the new head replaces
    _refused("qa_budget_exhausted", _review, ctrl, head, "more")


def test_a_contract_change_does_not_open_a_new_review(tmp_path):
    ctrl, run, repo = _approved(tmp_path)
    new = commit_change(repo, {"late.txt": "x\n"})
    ctrl.detect_source_or_contract_mutation(FID, current_head_sha=new,
                                            expected_revision=ctrl.get_feature(FID)["revision"], idempotency_key="m")
    contract = {**_two_milestones(), "version": 2}
    ctrl.approve_contract(FID, contract=contract, approver="planner",
                          expected_revision=ctrl.get_feature(FID)["revision"], idempotency_key="approve-2")
    _verify_all(ctrl, run, "c2")
    _green(ctrl, "c2")
    _refused("qa_budget_exhausted", _review, ctrl, new, "other-contract")


def test_a_replayed_key_neither_revives_the_old_approval_nor_counts_twice(tmp_path):
    ctrl, run, repo = _approved(tmp_path)
    old = ctrl.get_feature(FID)["head_sha"]
    first = next(e for e in ctrl.list_events(FID) if e["event_type"] == "REVIEW_APPROVED")  # g0:allow:secrets public event name
    head = _new_head(ctrl, run, repo, "h1")
    one = _review(ctrl, head, "second")
    assert _review(ctrl, head, "second") == one
    assert _counters(ctrl)["substantive_qa_reviews"] == 2
    _refused("stale_review_receipt", ctrl.record_review_verdict, FID, head_sha=old, verdict="APPROVED",
             reviewer="qa-judge", idempotency_key=first["idempotency_key"])
    _refused("idempotency_payload_conflict", _review, ctrl, old, "second")


@pytest.mark.parametrize("statement", ["UPDATE evidence_records SET valid = 0",
                                       "UPDATE features SET landing_verified = 1"])
def test_a_new_review_needs_verified_milestones_and_a_feature_that_has_not_landed(tmp_path, statement):
    ctrl, run, repo = _approved(tmp_path)
    head = _new_head(ctrl, run, repo, "h1")
    receipt._sql(Path(ctrl.db_path), statement)
    code = "review_evidence_not_current" if "evidence" in statement else "qa_budget_exhausted"
    _refused(code, _review, ctrl, head, "second")


@pytest.mark.parametrize("kind", ["fake", "real"])
def test_in_signed_mode_the_new_review_needs_its_own_signature(tmp_path, monkeypatch, kind):
    ctrl, run, repo = _approved(tmp_path)
    if kind == "real":
        import shutil
        if shutil.which("ssh-keygen") is None:
            pytest.skip("ssh-keygen is not installed in this environment")
        keys = signing.RealKeys(tmp_path)
    else:
        keys = signing.FakeKeys(tmp_path, monkeypatch)
    root = tmp_path / "station"
    signing._configure(root, keys, "review_verdict", ("qa-judge", "judge-key"))
    ctrl.root = root
    old = ctrl.get_feature(FID)["head_sha"]
    head = _new_head(ctrl, run, repo, "h1")

    def signature(sha):
        return keys.sign(payload_for(root, "review_verdict", feature_id=FID, head_sha=sha, verdict="APPROVED",
                                     signer="qa-judge", findings=[]), "judge-key")

    _refused("approval_signature_required", _review, ctrl, head, "unsigned")
    _refused("approval_signature_invalid", _review, ctrl, head, "old", signature=signature(old))
    _review(ctrl, head, "signed", signature=signature(head))
    verdict = _decision(ctrl, monkeypatch, head, root=root)
    assert verdict.decision == mergedecide.MERGEABLE, verdict.lines()


# -- signed mode: a stored signature approves once (#763) -------------------------

def _signed_mode(tmp_path, monkeypatch, kind, ctrl):
    """Demand signed verdicts from here on; returns the station root and a signer of verdict payloads."""
    if kind == "real":
        import shutil
        if shutil.which("ssh-keygen") is None:
            pytest.skip("ssh-keygen is not installed in this environment")
        keys = signing.RealKeys(tmp_path)
    else:
        keys = signing.FakeKeys(tmp_path, monkeypatch)
    root = tmp_path / "station"
    signing._configure(root, keys, "review_verdict", ("qa-judge", "judge-key"))
    ctrl.root = root

    def sign(sha, verdict="APPROVED", *, payload="review_verdict", feature=FID):
        fields = {"feature_id": feature, "head_sha": sha, "verdict": verdict, "signer": "qa-judge"}
        if payload == "review_verdict":
            fields["findings"] = [] if verdict == "APPROVED" else [DEFECT]
        else:
            fields["contract_sha256"] = ctrl.get_feature(FID)["contract_sha256"]
        return keys.sign(payload_for(root, payload, **fields), "judge-key")

    return root, sign


def _move_back(ctrl, run, repo, head, key):
    """The head returns to an earlier commit, taken into the controller, verified and green."""
    git(repo, "reset", "-q", "--hard", head)
    ctrl.detect_source_or_contract_mutation(FID, current_head_sha=head,
                                            expected_revision=ctrl.get_feature(FID)["revision"],
                                            idempotency_key=f"{key}-mutation")
    _verify_all(ctrl, run, key)
    assert _green(ctrl, key) == head


@pytest.mark.parametrize("kind", ["fake", "real"])
def test_a_stored_signature_does_not_approve_again_when_the_head_moves_back(tmp_path, monkeypatch, kind):
    ctrl, run, repo = _rig(tmp_path)
    run.qa = receipt._NoVerdictQA()
    run.run(FID)
    ctrl.ci_admission_authority = AUTH
    root, sign = _signed_mode(tmp_path, monkeypatch, kind, ctrl)
    a = ctrl.get_feature(FID)["head_sha"]
    stored = sign(a)
    _review(ctrl, a, "a", signature=stored)
    b = _new_head(ctrl, run, repo, "b")
    _review(ctrl, b, "b", signature=sign(b))
    _move_back(ctrl, run, repo, a, "back")

    before = ctrl.get_feature(FID)
    refused = _refused("review_head_already_reviewed", _review, ctrl, a, "replay", signature=stored)
    assert "new commit" in refused.required_action
    assert ctrl.get_feature(FID) == before
    assert _decision(ctrl, monkeypatch, a, root=root).decision != mergedecide.MERGEABLE

    c = _new_head(ctrl, run, repo, "c")  # the way out the refusal names
    _review(ctrl, c, "c", signature=sign(c))
    verdict = _decision(ctrl, monkeypatch, c, root=root)
    assert verdict.decision == mergedecide.MERGEABLE, verdict.lines()


def test_a_head_with_defects_gets_no_later_signed_approval(tmp_path, monkeypatch):
    """Whatever the verdict on the head was; and a stored targeted signature does not approve a second time."""
    ctrl, run, repo = _repair_rig(tmp_path, "DEFECTS_FOUND")
    _to_qa_defects(tmp_path, monkeypatch, run)
    ctrl.ci_admission_authority = AUTH
    root, sign = _signed_mode(tmp_path, monkeypatch, "fake", ctrl)
    defective = ctrl.get_feature(FID)["head_sha"]
    fixed = commit_change(repo, {"fix.txt": "fixed\n"})
    ctrl.record_repair(FID, old_head_sha=defective, new_head_sha=fixed, repair_diff="fix", affected_paths=["fix.txt"],
                       cited_defects=["D1"], idempotency_key="repair")
    _verify_all(ctrl, run, "fix")
    _green_targeted(ctrl, fixed)
    stored = sign(fixed, payload="targeted_verification")
    ctrl.record_targeted_verification(FID, head_sha=fixed, reviewer="qa-judge", passed=True, signature=stored,
                                      idempotency_key="tar")

    _move_back(ctrl, run, repo, defective, "to-defective")
    _refused("review_head_already_reviewed", _review, ctrl, defective, "defective", signature=sign(defective))

    later = _new_head(ctrl, run, repo, "later")
    _review(ctrl, later, "later", signature=sign(later))
    _move_back(ctrl, run, repo, fixed, "to-fixed")
    before = ctrl.get_feature(FID)
    _refused("review_not_eligible", ctrl.record_targeted_verification, FID, head_sha=fixed, reviewer="qa-judge",
             passed=True, signature=stored, idempotency_key="tar-replay")
    _refused("approval_signature_invalid", _review, ctrl, fixed, "other-kind", signature=stored)
    _refused("review_head_already_reviewed", _review, ctrl, fixed, "fixed", signature=sign(fixed))
    assert ctrl.get_feature(FID) == before
    assert _decision(ctrl, monkeypatch, fixed, root=root).decision != mergedecide.MERGEABLE


def test_a_signature_for_another_feature_does_not_approve(tmp_path, monkeypatch):
    ctrl, run, repo = _approved(tmp_path)
    _, sign = _signed_mode(tmp_path, monkeypatch, "fake", ctrl)
    head = _new_head(ctrl, run, repo, "h1")
    _refused("approval_signature_invalid", _review, ctrl, head, "other", signature=sign(head, feature="other"))


def test_request_verification_under_a_repair_lease_leaves_the_defects_without_a_repair(tmp_path, monkeypatch):
    """Pins the way out of QA_DEFECTS that the lifecycle contract names."""
    ctrl, run, repo = _repair_rig(tmp_path, "DEFECTS_FOUND")
    _to_qa_defects(tmp_path, monkeypatch, run)
    f = ctrl.get_feature(FID)
    old, mid = f["head_sha"], sorted(f["milestones"])[0]
    lease = ctrl.acquire_lease(FID, mid, worker_id="w", run_id="r", expected_revision=f["revision"],
                               idempotency_key="lease", repair=True)["lease"]
    fixed = commit_change(repo, {"fix.txt": "fixed\n"})
    state = ctrl.request_milestone_verification(FID, mid, lease_id=lease["lease_id"], head_sha=fixed, summary="done",
                                                expected_revision=ctrl.get_feature(FID)["revision"],
                                                idempotency_key="request")
    assert state["head_sha"] == fixed
    for head in (old, fixed):
        with pytest.raises(ControllerError):
            ctrl.record_repair(FID, old_head_sha=head, new_head_sha=fixed, repair_diff="fix",
                               affected_paths=["fix.txt"], cited_defects=["D1"], idempotency_key=f"repair-{head[:8]}")
    _verify_all(ctrl, run, "after")
    assert ctrl.get_feature(FID)["feature_state"] != "QA_DEFECTS"


# -- a plain lease in QA_DEFECTS --------------------------------------------------

def test_after_a_repair_run_without_a_commit_a_plain_lease_is_refused_and_the_repair_still_records(tmp_path):
    ctrl, run, repo = _repair_rig(tmp_path, "DEFECTS_FOUND", commit_repair=False)
    run.run(FID)
    f = ctrl.get_feature(FID)
    mid = next(k for k, m in f["milestones"].items() if m["state"] == "CHECKPOINTED")
    assert f["feature_state"] == "QA_DEFECTS"

    lease = _refused("repair_lease_required", ctrl.acquire_lease, FID, mid, worker_id="w", run_id="r",
                     expected_revision=f["revision"], idempotency_key="plain")
    assert "repair=True" in lease.required_action
    scheduled = _refused("repair_lease_required", ctrl.schedule_next_milestone, FID,
                         expected_revision=f["revision"], idempotency_key="schedule")
    assert "repair=True" in scheduled.required_action
    assert ctrl.get_feature(FID) == f

    fixed = commit_change(repo, {"fix.txt": "fixed\n"})
    out = ctrl.record_repair(FID, old_head_sha=f["head_sha"], new_head_sha=fixed, repair_diff="fix",
                             affected_paths=["fix.txt"], cited_defects=["D1"], idempotency_key="repair")
    assert out["state"]["qa_state"] == "TARGETED_REVIEW"


def test_defects_that_no_repair_can_answer_do_not_refuse_the_schedule(tmp_path):
    ctrl, run, _ = _rig(tmp_path)
    run.qa = receipt._NoVerdictQA()
    run.run(FID)
    head = ctrl.get_feature(FID)["head_sha"]
    _review(ctrl, head, "no-findings", "DEFECTS_FOUND", defects=[])
    f = ctrl.get_feature(FID)
    out = ctrl.schedule_next_milestone(FID, expected_revision=f["revision"], idempotency_key="schedule")
    assert out["scheduled_milestone_id"] is None and out["state"]["feature_state"] == "QA_DEFECTS"
