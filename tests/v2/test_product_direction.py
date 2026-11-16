"""Product-direction approval checkpoint (#152 PR 1)."""
from __future__ import annotations

import pytest

from hermes_pipeline import controller as ctl
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("_pd_controller_helpers", Path(__file__).with_name("test_controller.py"))
_helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_helpers)
ATTESTING, TEST_REPO = _helpers.ATTESTING, _helpers.TEST_REPO
_init_git_repo, _sample_contract = _helpers._init_git_repo, _helpers._sample_contract


def _setup(tmp_path, *, flagged=True, artifacts=True):
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    if artifacts:
        (repo / "design").mkdir()
        (repo / "PRODUCT.md").write_text("product\n")
        (repo / "DESIGN.md").write_text("design\n")
        (repo / "design" / "APPROVED.md").write_text("approved\n")
    c = ctl.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    c.create_feature("f1", repository=TEST_REPO, worktree_path=str(repo), branch="b", base_sha=head,
                     idempotency_key="k1")
    contract = _sample_contract()
    if flagged:
        contract["requires_product_direction"] = True
    c.approve_contract("f1", contract=contract, expected_revision=1, approver="owner", idempotency_key="k2")
    return c, repo


def _lease(c, key="k3"):
    rev = c.get_feature("f1")["revision"]
    return c.acquire_lease("f1", "M1", worker_id="worker-1", run_id="r1", expected_revision=rev,
                           idempotency_key=key)


def test_hash_is_stable_and_crlf_insensitive(tmp_path):
    c, repo = _setup(tmp_path)
    h = ctl.product_direction_hash(repo)
    assert h == ctl.product_direction_hash(repo)
    (repo / "DESIGN.md").write_bytes(b"design\r\n")
    assert ctl.product_direction_hash(repo) == h
    (repo / "DESIGN.md").write_text("design changed\n")
    assert ctl.product_direction_hash(repo) != h


def test_dispatch_blocked_without_approval_no_silence_inference(tmp_path):
    c, _ = _setup(tmp_path)
    with pytest.raises(ctl.ControllerError) as e:
        _lease(c)
    assert e.value.code == "product_direction_unapproved"
    with pytest.raises(ctl.ControllerError) as e:  # still blocked on retry
        _lease(c, "k4")
    assert e.value.code == "product_direction_unapproved"


def test_approval_unblocks_dispatch(tmp_path):
    c, repo = _setup(tmp_path)
    rec = c.approve_product_direction("f1", approver="owner-jane", requester="designer-1",
                                      artifact_hash=ctl.product_direction_hash(repo))
    assert rec["approver"] == "owner-jane" and rec["approved_at"]
    assert _lease(c)["lease"]["milestone_id"] == "M1"


def test_changed_artifact_needs_reapproval(tmp_path):
    c, repo = _setup(tmp_path)
    old = ctl.product_direction_hash(repo)
    c.approve_product_direction("f1", approver="owner-jane", requester="designer-1", artifact_hash=old)
    (repo / "PRODUCT.md").write_text("product v2\n")
    with pytest.raises(ctl.ControllerError) as e:
        _lease(c)
    assert e.value.code == "product_direction_unapproved"
    with pytest.raises(ctl.ControllerError) as e:  # stale hash cannot be approved
        c.approve_product_direction("f1", approver="owner-jane", requester="designer-1", artifact_hash=old)
    assert e.value.code == "product_direction_hash_mismatch"
    c.approve_product_direction("f1", approver="owner-jane", requester="designer-1",
                                artifact_hash=ctl.product_direction_hash(repo))
    assert _lease(c)["lease"]["status"] == "ACTIVE"


def test_self_approval_refused(tmp_path):
    c, repo = _setup(tmp_path)
    h = ctl.product_direction_hash(repo)
    with pytest.raises(ctl.ControllerError) as e:
        c.approve_product_direction("f1", approver=" Designer-1 ", requester="designer-1", artifact_hash=h)
    assert e.value.code == "self_approval_refused"


def test_lease_holding_worker_cannot_approve(tmp_path):
    c, repo = _setup(tmp_path, flagged=False)
    _lease(c)
    with pytest.raises(ctl.ControllerError) as e:
        c.approve_product_direction("f1", approver="worker-1", requester="designer-1",
                                    artifact_hash=ctl.product_direction_hash(repo))
    assert e.value.code == "self_approval_refused"


def test_unflagged_contract_not_gated(tmp_path):
    c, _ = _setup(tmp_path, flagged=False, artifacts=False)
    assert _lease(c)["lease"]["status"] == "ACTIVE"


def test_missing_artifacts_block_flagged_dispatch(tmp_path):
    c, _ = _setup(tmp_path, artifacts=False)
    with pytest.raises(ctl.ControllerError) as e:
        _lease(c)
    assert e.value.code == "product_direction_artifacts_missing"


def test_non_boolean_flag_rejected():
    contract = _sample_contract()
    contract["requires_product_direction"] = "yes"
    with pytest.raises(ctl.ControllerError) as e:
        ctl.validate_milestone_dag(contract)
    assert e.value.code == "invalid_requires_product_direction"


@pytest.mark.parametrize("bad", ["true", 1, "yes"])
def test_non_boolean_milestone_flag_rejected(bad):
    contract = _sample_contract()
    contract["milestones"][0]["requires_product_direction"] = bad
    with pytest.raises(ctl.ControllerError) as e:
        ctl.validate_milestone_dag(contract)
    assert e.value.code == "invalid_requires_product_direction"


@pytest.mark.parametrize("bad", ["true", 1, "yes"])
def test_gate_fails_closed_on_truthy_non_bool(bad):
    import json
    milestone = json.dumps({"milestones": [{"id": "M1", "requires_product_direction": bad}]})
    assert ctl._contract_requires_product_direction(milestone, "M1") is True
    assert ctl._contract_requires_product_direction(json.dumps({"requires_product_direction": bad}), "M1") is True
