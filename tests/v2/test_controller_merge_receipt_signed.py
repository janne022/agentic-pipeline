"""#794: with ``approvals.require_signature: [review_verdict]`` both QA verdict writes need a signature, and
the receipt accepts only an approval whose signature it can verify again.

The Belt, the Controller and ``mergedecide`` are real; ``ssh-keygen`` is real or the fake of
``test_signed_approvals``. GitHub reads, the implementer, CI and the reviewer are fakes.
"""
from __future__ import annotations

import functools
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import test_controller_merge_receipt as receipt  # noqa: E402
import test_signed_approvals as signing  # noqa: E402
from agentic_pipeline import mergedecide  # noqa: E402
from agentic_pipeline._controller_approvals import demanding_roots, payload_for  # noqa: E402
from agentic_pipeline.controller import ControllerError, controller_cli_main  # noqa: E402
from test_belt_repair import FID as REPAIR_FID, _QA as _VerdictQA, _repair_rig  # noqa: E402
from test_controller import ATTESTING, TEST_REPO, _controller  # noqa: E402
from test_controller_merge_receipt import (  # noqa: E402
    FID, GitHub, _b, _copy, _decide, _refused, _sql)

pytestmark = pytest.mark.real_spec_verification
approved_db = receipt.approved_db  # the module-scoped fixture: a feature in QA_APPROVED


@pytest.fixture(params=["fake", "real"])
def keys(request, tmp_path, monkeypatch):
    if request.param == "real":
        if shutil.which("ssh-keygen") is None:
            pytest.skip("ssh-keygen is not installed in this environment")
        return signing.RealKeys(tmp_path)
    return signing.FakeKeys(tmp_path, monkeypatch)


def _demand(tmp_path: Path, keys, *pairs, ctrl=None) -> Path:
    """A pipeline root that demands signed verdicts; with ``ctrl`` it is that controller's root (``--repo``)."""
    root = tmp_path / "station"
    signing._configure(root, keys, "review_verdict", *pairs)
    if ctrl is not None:
        ctrl.root = root
    return root


@pytest.fixture(scope="module")
def targeted_db(tmp_path_factory):
    """A repaired head that waits for its targeted review: recorded defects, repair, verification and CI."""
    tmp = tmp_path_factory.mktemp("targeted")
    ctrl, run, _ = _repair_rig(tmp, "DEFECTS_FOUND", {"no_verdict": "reviewer did not complete"})
    run.run(REPAIR_FID)
    f = ctrl.get_feature(REPAIR_FID)
    assert (f["feature_state"], f["qa_state"]) == ("QA_READY", "TARGETED_REVIEW")
    return Path(ctrl.db_path), f["head_sha"]


def _open(db: Path):
    return _controller().Controller(db, supervisor=ATTESTING)


@pytest.fixture
def targeted(targeted_db, tmp_path):
    db = _copy(targeted_db[0], tmp_path)
    return db, _open(db), targeted_db[1]


def _payload(root, ctrl, head, *, kind="targeted_verification", signer="qa-judge", **override):
    f = ctrl.get_feature(REPAIR_FID)
    fields = {"feature_id": REPAIR_FID, "head_sha": head, "verdict": "APPROVED", "signer": signer}
    if kind == "targeted_verification":
        fields["contract_sha256"] = f["contract_sha256"]
    else:
        fields["findings"] = []
    return payload_for(root, kind, **{**fields, **override})


def _verify(ctrl, head, signature=None, *, passed=True, reviewer="qa-judge", key="tar"):
    return ctrl.record_targeted_verification(REPAIR_FID, head_sha=head, reviewer=reviewer, passed=passed,
                                             signature=signature, idempotency_key=key)


def _refusal(code, fn, *a, **kw):
    with pytest.raises(ControllerError) as refused:
        fn(*a, **kw)
    assert refused.value.code == code, refused.value
    return refused.value


def _judge(db: Path, ctrl, feature=REPAIR_FID, *, root=None):
    """The decision as ``submit_release`` and the belt take it: with the controller's root."""
    pr = ctrl.get_feature(feature)["pr_number"]
    source = mergedecide.mergeprovenance.ControllerReview(db, feature, root=root or ctrl.root)
    return mergedecide.decide(TEST_REPO, pr, repo_path=db.parent, sleep=lambda _: None, review_source=source)


# -- the writes -------------------------------------------------------------------

def test_an_unsigned_targeted_verification_is_refused(targeted, tmp_path, keys):
    _, ctrl, head = targeted
    _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    _refusal("approval_signature_required", _verify, ctrl, head)
    assert ctrl.get_feature(REPAIR_FID)["qa_state"] == "TARGETED_REVIEW"


def test_without_the_setting_an_unsigned_targeted_verification_is_unchanged(targeted, monkeypatch):
    db, ctrl, head = targeted
    GitHub(monkeypatch, head)
    assert "signed_by" not in _verify(ctrl, head)
    assert _judge(db, ctrl).decision == mergedecide.MERGEABLE


def test_a_signed_targeted_verification_is_accepted_and_meets_the_receipt(targeted, tmp_path, monkeypatch, keys):
    db, ctrl, head = targeted
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    signature = keys.sign(_payload(root, ctrl, head), "judge-key")
    out = _verify(ctrl, head, signature)
    assert out["signed_by"]["signer"] == "qa-judge"
    assert _verify(ctrl, head, signature)["signed_by"] == out["signed_by"]  # idempotent replay
    GitHub(monkeypatch, head)
    verdict = _judge(db, ctrl)
    assert verdict.decision == mergedecide.MERGEABLE, verdict.lines()


@pytest.mark.parametrize("override", [
    {"head_sha": "d" * 40}, {"contract_sha256": "e" * 64}, {"verdict": "DEFECTS_FOUND"},
    {"feature_id": "another"}, {"signer": "someone"}])
def test_a_signature_over_something_else_is_refused(targeted, tmp_path, keys, override):
    _, ctrl, head = targeted
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    signature = keys.sign(_payload(root, ctrl, head, **override), "judge-key")
    _refusal("approval_signature_invalid", _verify, ctrl, head, signature)


def test_a_failed_verification_needs_its_own_signature(targeted, tmp_path, keys):
    _, ctrl, head = targeted
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    approved = keys.sign(_payload(root, ctrl, head), "judge-key")
    _refusal("approval_signature_invalid", _verify, ctrl, head, approved, passed=False)
    failed = keys.sign(_payload(root, ctrl, head, verdict="DEFECTS_FOUND"), "judge-key")
    assert _verify(ctrl, head, failed, passed=False)["signed_by"]["signer"] == "qa-judge"


def test_a_signature_by_another_key_is_refused(targeted, tmp_path, keys):
    _, ctrl, head = targeted
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    signature = keys.sign(_payload(root, ctrl, head), "agent-key")
    _refusal("approval_signature_invalid", _verify, ctrl, head, signature)


def test_a_review_signature_is_not_a_targeted_verification(targeted, tmp_path, keys):
    _, ctrl, head = targeted
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    signature = keys.sign(_payload(root, ctrl, head, kind="review_verdict"), "judge-key")
    _refusal("approval_signature_invalid", _verify, ctrl, head, signature)


def test_a_targeted_signature_is_not_a_review(tmp_path, keys):
    ctrl, run, _ = _repair_rig(tmp_path, {"no_verdict": "reviewer did not complete"})
    run.run(REPAIR_FID)
    head = ctrl.get_feature(REPAIR_FID)["head_sha"]
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    signature = keys.sign(_payload(root, ctrl, head), "judge-key")
    _refusal("approval_signature_invalid", ctrl.record_review_verdict, REPAIR_FID, head_sha=head,
             verdict="APPROVED", reviewer="qa-judge", signature=signature, idempotency_key="rev")


def test_the_cli_prints_the_payload_and_takes_the_signature(targeted, tmp_path, monkeypatch, keys, capsys):
    db, ctrl, head = targeted
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"))
    monkeypatch.chdir(root)  # the CLI's default --repo
    module = _controller()
    monkeypatch.setattr(module, "Controller", functools.partial(module.Controller, supervisor=ATTESTING))
    argv = ["--db", str(db), "verify-targeted", "--feature", REPAIR_FID, "--head-sha", head, "--reviewer",
            "qa-judge", "--passed", "--idempotency-key", "cli-tar"]
    capsys.readouterr()
    assert controller_cli_main([*argv, "--print-payload"]) == 0
    printed = capsys.readouterr().out.encode()
    assert printed == _payload(root, ctrl, head)
    assert ctrl.get_feature(REPAIR_FID)["qa_state"] == "TARGETED_REVIEW"  # printing records nothing
    sigfile = tmp_path / "payload.sig"
    sigfile.write_text(keys.sign(printed, "judge-key"), encoding="utf-8")
    assert controller_cli_main([*argv, "--signature-file", str(sigfile)]) == 0
    assert json.loads(capsys.readouterr().out)["signed_by"]["signer"] == "qa-judge"


# -- the receipt ------------------------------------------------------------------

def test_an_unsigned_targeted_verification_from_before_the_setting_is_refused(targeted, tmp_path, monkeypatch, keys):
    db, ctrl, head = targeted
    _verify(ctrl, head)
    GitHub(monkeypatch, head)
    _demand(tmp_path, keys, ctrl=ctrl)
    verdict = _judge(db, ctrl)
    condition = _b(verdict)
    assert verdict.decision != mergedecide.MERGEABLE and "without a signature" in condition.evidence


def test_an_unsigned_review_from_before_the_setting_is_refused(approved_db, tmp_path, monkeypatch, keys):
    db = _copy(approved_db[0], tmp_path)
    GitHub(monkeypatch, approved_db[1])
    root = _demand(tmp_path, keys)
    _refused(_judge(db, _open(db), FID, root=root), "without a signature")


@pytest.mark.parametrize("statement", [
    "UPDATE journal_events SET details_json = json_remove(details_json, '$.approval_signature')",
    "UPDATE journal_events SET details_json = json_set(details_json, '$.reviewer', 'owner')"])
def test_a_signature_the_receipt_cannot_verify_again_is_refused(targeted, tmp_path, monkeypatch, keys, statement):
    db, ctrl, head = targeted
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"), ("owner", "owner-key"), ctrl=ctrl)
    _verify(ctrl, head, keys.sign(_payload(root, ctrl, head), "judge-key"))
    _sql(db, statement + " WHERE event_type = 'TARGETED_VERIFICATION_RECORDED'")  # g0:allow:secrets #794 public event enum, not a credential
    GitHub(monkeypatch, head)
    condition = _b(_judge(db, ctrl))
    assert not condition.met and "signature" in condition.evidence, condition.evidence


def test_a_signature_by_a_key_the_demanding_root_does_not_allow_is_refused(targeted, tmp_path, monkeypatch, keys):
    """Recorded through a controller root of the agent's own making, with the agent's own key."""
    db, ctrl, head = targeted
    own = tmp_path / "own"
    signing._configure(own, keys, "review_verdict", ("qa-judge", "agent-key"))
    ctrl.root = own
    _verify(ctrl, head, keys.sign(_payload(own, ctrl, head), "agent-key"))
    GitHub(monkeypatch, head)
    _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    condition = _b(_judge(db, ctrl))
    assert not condition.met and "does not verify" in condition.evidence, condition.evidence


def test_the_main_checkout_of_the_worktree_demands_it(targeted_db, tmp_path, monkeypatch, keys):
    db = _copy(targeted_db[0], tmp_path)
    ctrl, head = _open(db), targeted_db[1]
    _verify(ctrl, head)
    main = tmp_path / "main"
    signing._configure(main, keys, "review_verdict")
    signing._git(main, "init", "-q")
    signing._git(main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i")
    signing._git(main, "worktree", "add", "-q", "--detach", str(tmp_path / "linked"))
    (tmp_path / "linked" / ".apipe").mkdir(exist_ok=True)  # the candidate's own manifest demands nothing
    _sql(db, "UPDATE features SET canonical_worktree = ?", str(tmp_path / "linked"))
    GitHub(monkeypatch, head)
    condition = _b(_judge(db, ctrl))
    assert not condition.met and "without a signature" in condition.evidence, condition.evidence


@pytest.mark.parametrize("broken", ["worktree", "config"])
def test_a_demand_that_cannot_be_read_blocks(approved_db, tmp_path, monkeypatch, broken):
    db = _copy(approved_db[0], tmp_path)
    GitHub(monkeypatch, approved_db[1])
    target = tmp_path / "target"
    if broken == "config":
        (target / ".apipe").mkdir(parents=True)
        (target / ".apipe" / "pipeline.yaml").write_text("approvals: 3\n", encoding="utf-8")
        signing._git(target, "init", "-q")
    _sql(db, "UPDATE features SET canonical_worktree = ?", str(target))
    _refused(_decide(db), "signature", blocked=True)


# -- apipe run --------------------------------------------------------------------

def test_a_process_without_the_belts_supervisor_cannot_record_after_its_workers(targeted, monkeypatch):
    """What the belt's stop says about the hold: the signature does not lift it."""
    db, _, head = targeted
    other = _controller().Controller(db)
    _refusal("worktree_writer_unverified", _verify, other, head)


def test_apipe_run_stops_for_both_kinds_and_goes_on_after_each_signed_record(tmp_path, keys):
    """The setting is the target's alone: the controller of ``apipe run`` has no ``--repo``, so its root is the
    installation, which does not demand a signature. Only the main checkout of the worktree does."""
    ctrl, run, root = _repair_rig(tmp_path, "APPROVED", prepare=lambda repo: signing._configure(
        repo, keys, "review_verdict", ("owner", "owner-key")))
    qa = run.qa = _VerdictQA("APPROVED")
    assert demanding_roots("review_verdict", root=ctrl.root, worktree=None) == []
    assert demanding_roots("review_verdict", root=ctrl.root, worktree=str(root)) == [root.resolve()]

    def stops(command: str):
        for _ in range(3):  # a restart gives the same stop: no reviewer run and no try is used up
            result = run.run(REPAIR_FID)
            assert result.decision is not None, result.render()
            text = "\n".join(result.render())
            assert result.decision.reason == "owner_decision"
            assert "require_signature" in text and command in text and "--print-payload" in text, text
            assert "worktree_writer_unverified" in text, text  # it does not promise what a worker hold refuses
        assert qa.heads == []

    stops("record-review")
    head = ctrl.get_feature(REPAIR_FID)["head_sha"]
    defects = [{"defect_id": "D1", "description": "lost title"}]
    payload = _payload(root, ctrl, head, kind="review_verdict", signer="owner", verdict="DEFECTS_FOUND",
                       findings=defects)
    ctrl.record_review_verdict(REPAIR_FID, head_sha=head, verdict="DEFECTS_FOUND", reviewer="owner",
                               defects=defects, signature=keys.sign(payload, "owner-key"), idempotency_key="rev")

    stops("verify-targeted")  # after the repair worker, verification and CI
    head = ctrl.get_feature(REPAIR_FID)["head_sha"]
    assert ctrl.get_feature(REPAIR_FID)["qa_state"] == "TARGETED_REVIEW"
    signature = keys.sign(_payload(root, ctrl, head, signer="owner"), "owner-key")
    _verify(ctrl, head, signature, reviewer="owner")

    result = run.run(REPAIR_FID)
    assert result.outcome == "merge_decision" and qa.heads == [], result.render()


# -- two repairs (#823): a stored signature never approves again --------------------------------------------------

D2 = {"defect_id": "D2", "description": "the second save drops the author"}


def _sign(keys, root, ctrl, head, *, passed, defects=None):
    """The owner's signature over a targeted verdict of ``head``, with its findings when it has any."""
    extra = {"verdict": "APPROVED" if passed else "DEFECTS_FOUND", **({"findings": defects} if defects else {})}
    return keys.sign(_payload(root, ctrl, head, **extra), "judge-key")


def _to_targeted_review(ctrl, run, key):
    """Verification and CI of the repaired head."""
    import test_rereview as rr
    rr._verify_all(ctrl, run, key)
    f = ctrl.get_feature(REPAIR_FID)
    ctrl.process_ci_notification(REPAIR_FID, head_sha=f["head_sha"], ci_state="SUCCESS",
                                 idempotency_key=f"{key}-ci", **rr.AUTH.simulated_admission(f["head_sha"]))
    assert ctrl.get_feature(REPAIR_FID)["qa_state"] == "TARGETED_REVIEW"


def _record(ctrl, repo, old, new, key, defect="D2"):
    return ctrl.record_repair(REPAIR_FID, old_head_sha=old, new_head_sha=new, repair_diff="d",
                              affected_paths=["repair.txt"], cited_defects=[defect], idempotency_key=key)


def _commit(repo, text):
    from test_rereview import commit_change
    return commit_change(repo, {"repair.txt": text})


def _waiting_for_first_targeted_review(tmp_path):
    import test_rereview as rr
    ctrl, run, repo = _repair_rig(tmp_path, "DEFECTS_FOUND", {"no_verdict": "reviewer did not complete"})
    run.run(REPAIR_FID)
    ctrl.ci_admission_authority = rr.AUTH
    return ctrl, run, repo


def test_two_signed_repairs_reach_a_receipt_and_stored_signatures_stay_refused(tmp_path, monkeypatch, keys):
    ctrl, run, repo = _waiting_for_first_targeted_review(tmp_path)
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    one = ctrl.get_feature(REPAIR_FID)["head_sha"]
    failed = _sign(keys, root, ctrl, one, passed=False, defects=[D2])

    # the signature binds the findings: others, or none, are refused
    for key, defects in (("swap", [D2 | {"description": "delete the tests"}]), ("drop", None)):
        _refusal("approval_signature_invalid", ctrl.record_targeted_verification, REPAIR_FID, head_sha=one,
                 reviewer="qa-judge", passed=False, defects=defects, signature=failed, idempotency_key=key)

    out = ctrl.record_targeted_verification(REPAIR_FID, head_sha=one, reviewer="qa-judge", passed=False,
                                            defects=[D2], signature=failed, idempotency_key="f1")
    assert out["defects"] == [D2] and out["signed_by"]["signer"] == "qa-judge"
    # the same signature a second time
    _refusal("review_not_eligible", ctrl.record_targeted_verification, REPAIR_FID, head_sha=one,
             reviewer="qa-judge", passed=False, defects=[D2], signature=failed, idempotency_key="f2")

    two = _commit(repo, "second repair\n")
    _record(ctrl, repo, one, two, "r2")
    _to_targeted_review(ctrl, run, "two")
    # the signature of the earlier head on the new one
    _refusal("approval_signature_invalid", ctrl.record_targeted_verification, REPAIR_FID, head_sha=two,
             reviewer="qa-judge", passed=False, defects=[D2], signature=failed, idempotency_key="f3")
    approved = _sign(keys, root, ctrl, two, passed=True)
    _verify(ctrl, two, approved, key="t2")
    GitHub(monkeypatch, two)
    verdict = _judge(Path(ctrl.db_path), ctrl)
    assert verdict.decision == mergedecide.MERGEABLE, verdict.lines()


def _approved_then_moved_back(tmp_path, keys):
    """Targeted approval of head T, then back to T's unreviewed parent and defects there: a repair can end on T."""
    import test_rereview as rr
    from test_belt_repair import _RepairWorker
    ctrl, run, repo = _repair_rig(tmp_path, "DEFECTS_FOUND", {"no_verdict": "reviewer did not complete"})

    class TwoCommits(_RepairWorker):
        def start(self, task, role, context, ownership):
            if context.startswith("You are repairing"):
                _commit(repo, "halfway\n")
            return super().start(task, role, context, ownership)

    run.implementer = TwoCommits(repo)
    run.run(REPAIR_FID)
    ctrl.ci_admission_authority = rr.AUTH
    plain = ctrl.root
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    t = ctrl.get_feature(REPAIR_FID)["head_sha"]
    middle = subprocess.check_output(["git", "rev-parse", f"{t}~1"], cwd=repo, text=True).strip()
    approved = _sign(keys, root, ctrl, t, passed=True)
    _verify(ctrl, t, approved, key="t1")

    subprocess.run(["git", "reset", "-q", "--keep", middle], cwd=repo, check=True)
    ctrl.detect_source_or_contract_mutation(REPAIR_FID, current_head_sha=middle,
                                            expected_revision=ctrl.get_feature(REPAIR_FID)["revision"],
                                            idempotency_key="back")
    rr._verify_all(ctrl, run, "back")
    rr._green(ctrl, "back")
    signed = keys.sign(_payload(root, ctrl, middle, kind="review_verdict", verdict="DEFECTS_FOUND",
                                findings=[D2]), "judge-key")
    ctrl.record_review_verdict(REPAIR_FID, head_sha=middle, verdict="DEFECTS_FOUND", reviewer="qa-judge",
                               defects=[D2], signature=signed, idempotency_key="full-2")
    subprocess.run(["git", "reset", "-q", "--keep", t], cwd=repo, check=True)
    return ctrl, run, repo, plain, root, middle, t, approved


def test_a_repair_that_ends_on_a_reviewed_head_is_refused_with_a_way_out(tmp_path, keys):
    ctrl, run, repo, _, root, middle, t, _ = _approved_then_moved_back(tmp_path, keys)
    refused = _refusal("review_head_already_reviewed", _record, ctrl, repo, middle, t, "back-to-t")
    assert "record-repair" in refused.required_action and "on top" in refused.required_action
    assert ctrl.get_feature(REPAIR_FID)["qa_state"] == "DEFECTS_FOUND"  # the repair is not used up
    on_top = _commit(repo, "on top\n")
    _record(ctrl, repo, middle, on_top, "on-top")
    _to_targeted_review(ctrl, run, "top")
    _verify(ctrl, on_top, _sign(keys, root, ctrl, on_top, passed=True), key="t3")
    assert ctrl.get_feature(REPAIR_FID)["qa_state"] == "APPROVED"


def test_a_stored_targeted_approval_is_not_recorded_again(tmp_path, keys):
    """The repair back to T was recorded while no signature was demanded (or by the earlier version)."""
    ctrl, run, repo, plain, root, middle, t, approved = _approved_then_moved_back(tmp_path, keys)
    ctrl.root = plain
    _record(ctrl, repo, middle, t, "back-to-t")
    ctrl.root = root
    _to_targeted_review(ctrl, run, "again")
    for passed, signature in ((True, approved), (False, _sign(keys, root, ctrl, t, passed=False))):
        refused = _refusal("review_head_already_reviewed", _verify, ctrl, t, signature, passed=passed,
                           key=f"replay-{passed}")
        assert "merge the pull request by hand" in refused.required_action
    assert ctrl.get_feature(REPAIR_FID)["qa_state"] == "TARGETED_REVIEW"


def test_the_cli_takes_the_findings_of_a_failed_targeted_verification(targeted, tmp_path, monkeypatch, keys, capsys):
    db, ctrl, head = targeted
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"))
    monkeypatch.chdir(root)
    module = _controller()
    monkeypatch.setattr(module, "Controller", functools.partial(module.Controller, supervisor=ATTESTING))
    argv = ["--db", str(db), "verify-targeted", "--feature", REPAIR_FID, "--head-sha", head, "--reviewer",
            "qa-judge", "--defects-json", json.dumps([D2]), "--idempotency-key", "cli-tar"]
    capsys.readouterr()
    assert controller_cli_main([*argv, "--print-payload"]) == 0
    printed = capsys.readouterr().out.encode()
    assert printed == _payload(root, ctrl, head, verdict="DEFECTS_FOUND", findings=[D2])
    sigfile = tmp_path / "payload.sig"
    sigfile.write_text(keys.sign(printed, "judge-key"), encoding="utf-8")
    assert controller_cli_main([*argv, "--signature-file", str(sigfile)]) == 0
    assert json.loads(capsys.readouterr().out)["defects"] == [D2]


def test_an_older_signed_failure_takes_no_unsigned_defects(tmp_path, keys):
    from test_belt_repair import _as_main_wrote_it
    ctrl, run, repo = _waiting_for_first_targeted_review(tmp_path)
    root = _demand(tmp_path, keys, ("qa-judge", "judge-key"), ctrl=ctrl)
    one = ctrl.get_feature(REPAIR_FID)["head_sha"]
    _verify(ctrl, one, _sign(keys, root, ctrl, one, passed=False), passed=False)
    two = _commit(repo, "second repair\n")
    _as_main_wrote_it(ctrl)
    _refusal("unknown_repair_defect", ctrl.record_repair, REPAIR_FID, old_head_sha=one, new_head_sha=two,
             repair_diff="d", affected_paths=["repair.txt"], cited_defects=["D2"], defects=[D2],
             idempotency_key="r2")
