"""Product-direction approval checkpoint (#152 PR 1)."""
from __future__ import annotations

import pytest

from agentic_pipeline import controller as ctl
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


def test_read_model_pending_approved_stale_with_hashes_and_approver(tmp_path):
    c, repo = _setup(tmp_path)
    pd = c.get_product_direction("f1")
    assert pd["required"] and pd["state"] == "pending" and pd["approver"] is None
    assert pd["current_artifact_hash"] == ctl.product_direction_hash(repo)
    old = ctl.product_direction_hash(repo)
    c.approve_product_direction("f1", approver="owner-jane", requester="designer-1", artifact_hash=old)
    pd = c.get_product_direction("f1")
    assert pd["state"] == "approved" and pd["approver"] == "owner-jane" and pd["approved_artifact_hash"] == old
    assert pd["approved_at"] and pd["approver_authenticated"] is False
    (repo / "PRODUCT.md").write_text("product v2\n")
    pd = c.get_product_direction("f1")
    assert pd["state"] == "stale" and pd["approved_artifact_hash"] == old != pd["current_artifact_hash"]
    with pytest.raises(ctl.ControllerError):  # stale approval does not authorize dispatch
        _lease(c)


def test_read_model_not_required_and_missing_artifacts(tmp_path):
    c, _ = _setup(tmp_path, flagged=False, artifacts=False)
    assert c.get_product_direction("f1")["state"] == "not_required"
    c2, _ = _setup(tmp_path / "x", artifacts=False)
    pd = c2.get_product_direction("f1")
    assert pd["state"] == "pending" and pd["current_artifact_hash"] is None


@pytest.mark.parametrize("raw", ["[1, 2]", '"x"', "3", "null", "not json"])
def test_non_object_contract_reads_as_unreadable_not_crash(tmp_path, raw):
    c, repo = _setup(tmp_path)
    import sqlite3
    conn = sqlite3.connect(tmp_path / "c.db")
    conn.row_factory = sqlite3.Row
    try:
        pd = ctl.product_direction_projection(conn, "f1", raw, repo)
    finally:
        conn.close()
    assert pd["required"] is False and pd["state"] == "not_required"


def test_product_direction_not_stored_in_journal_snapshots(tmp_path):
    c, _ = _setup(tmp_path)
    assert "product_direction" not in c.list_feature_cards()[0]
    assert c.verify_journal_replay("f1")


def test_old_approval_table_gains_feature_column(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE product_direction_approvals (artifact_hash TEXT NOT NULL, approver TEXT NOT NULL, "
                     "requester TEXT NOT NULL, approved_at TEXT NOT NULL, PRIMARY KEY (artifact_hash, approver))")
        conn.execute("INSERT INTO product_direction_approvals VALUES ('old', 'a', 'b', 't')")
    ctl.Controller(db, supervisor=ATTESTING)
    with sqlite3.connect(db) as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(product_direction_approvals)")]
        assert "feature_id" in cols
        assert conn.execute("SELECT feature_id FROM product_direction_approvals").fetchone() == (None,)


def _cli(tmp_path, *argv):
    return ctl.controller_cli_main(["--db", str(tmp_path / "c.db"), *argv])


def test_cli_status_text_and_json_and_approve(tmp_path, capsys):
    import json
    c, repo = _setup(tmp_path)
    assert _cli(tmp_path, "product-direction-status", "--feature", "f1") == 0
    text = capsys.readouterr().out
    assert "state: pending" in text and "approver (name only, not authenticated): -" in text
    h = ctl.product_direction_hash(repo)
    assert _cli(tmp_path, "approve-product-direction", "--feature", "f1", "--approver", "owner-jane",
                "--requester", "designer-1", "--artifact-hash", h) == 0
    capsys.readouterr()
    assert _cli(tmp_path, "product-direction-status", "--feature", "f1", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["state"] == "approved" and data["approver"] == "owner-jane" and data["approved_artifact_hash"] == h
    assert _cli(tmp_path, "product-direction-status", "--feature", "f1") == 0
    assert f"approved artifact hash: {h}" in capsys.readouterr().out


def test_cli_approve_refuses_self_approval_and_stale_hash(tmp_path, capsys):
    c, repo = _setup(tmp_path)
    h = ctl.product_direction_hash(repo)
    assert _cli(tmp_path, "approve-product-direction", "--feature", "f1", "--approver", "Designer-1",
                "--requester", "designer-1", "--artifact-hash", h) == 1
    assert "self_approval_refused" in capsys.readouterr().err
    assert _cli(tmp_path, "approve-product-direction", "--feature", "f1", "--approver", "owner",
                "--requester", "designer-1", "--artifact-hash", "0" * 64) == 1
    assert "product_direction_hash_mismatch" in capsys.readouterr().err
    assert c.get_product_direction("f1")["state"] == "pending"


# --- #369: journal, approve-then-lease, shared hash, flag precedence ---------


def _approve(c, repo, approver="owner-jane", requester="designer-1", feature="f1"):
    return c.approve_product_direction(feature, approver=approver, requester=requester,
                                       artifact_hash=ctl.product_direction_hash(repo))


def test_approval_is_journaled_and_visible_in_history(tmp_path):
    c, repo = _setup(tmp_path)
    h = ctl.product_direction_hash(repo)
    before = len(c.list_events("f1"))
    _approve(c, repo)
    events = c.list_events("f1")
    assert len(events) == before + 1
    ev = events[-1]
    assert ev["event_type"] == "PRODUCT_DIRECTION_APPROVED"  # g0:allow:secrets #369 public event enum, not a credential
    assert ev["actor_role"] == "owner-jane"
    assert ev["details"]["artifact_hash"] == h and ev["details"]["requester"] == "designer-1"
    assert ev["new_revision"] == ev["expected_revision"]  # no revision bump
    assert c.verify_journal_replay("f1")


def test_refused_approval_writes_no_journal_event(tmp_path):
    c, repo = _setup(tmp_path)
    before = len(c.list_events("f1"))
    with pytest.raises(ctl.ControllerError):
        c.approve_product_direction("f1", approver="owner-jane", requester="designer-1", artifact_hash="0" * 64)
    assert len(c.list_events("f1")) == before


def test_repeat_approval_does_not_fail_and_journals_once(tmp_path):
    c, repo = _setup(tmp_path)
    _approve(c, repo)
    _approve(c, repo)
    kinds = [e["event_type"] for e in c.list_events("f1")]
    assert kinds.count("PRODUCT_DIRECTION_APPROVED") == 1  # g0:allow:secrets #369 public event enum, not a credential


def test_approver_cannot_then_lease_as_worker(tmp_path):
    c, repo = _setup(tmp_path)
    _approve(c, repo, approver="Owner-Jane")
    rev = c.get_feature("f1")["revision"]
    leases_before = len(c.get_feature("f1")["active_leases"])
    events_before = len(c.list_events("f1"))
    with pytest.raises(ctl.ControllerError) as e:
        c.acquire_lease("f1", "M1", worker_id="  owner-JANE ", run_id="r1", expected_revision=rev,
                        idempotency_key="k-self")
    assert e.value.code == "self_approval_refused"
    assert len(c.get_feature("f1")["active_leases"]) == leases_before
    assert len(c.list_events("f1")) == events_before
    assert c.get_feature("f1")["revision"] == rev
    assert _lease(c, "k-ok")["lease"]["status"] == "ACTIVE"  # an independent worker still leases


def _second_feature(c, tmp_path, *, same_artifacts=True, contract_flag=True):
    repo2 = tmp_path / "repo2"
    head = _init_git_repo(repo2)
    (repo2 / "design").mkdir()
    for name, body in (("PRODUCT.md", "product\n"), ("DESIGN.md", "design\n"), ("design/APPROVED.md", "approved\n")):
        (repo2 / name).write_text(body if same_artifacts else "other " + body)
    c.create_feature("f2", repository=TEST_REPO, worktree_path=str(repo2), branch="b2", base_sha=head,
                     idempotency_key="k21")
    contract = _sample_contract()
    contract["requires_product_direction"] = contract_flag
    c.approve_contract("f2", contract=contract, expected_revision=1, approver="owner", idempotency_key="k22")
    return repo2


def test_shared_hash_is_approved_per_hash_and_names_the_recording_feature(tmp_path):
    """Chosen semantics: approval is per artifact hash (dispatch gate is too), so B shows approved
    but the view says which feature the approval was recorded for."""
    c, repo = _setup(tmp_path)
    repo2 = _second_feature(c, tmp_path)
    assert ctl.product_direction_hash(repo) == ctl.product_direction_hash(repo2)
    assert c.get_product_direction("f2")["state"] == "pending"
    _approve(c, repo)
    a, b = c.get_product_direction("f1"), c.get_product_direction("f2")
    assert a["state"] == "approved" and a["approved_for_feature"] == "f1"
    assert b["state"] == "approved" and b["approved_for_feature"] == "f1"
    # dispatch agrees with the display
    rev = c.get_feature("f2")["revision"]
    assert c.acquire_lease("f2", "M1", worker_id="worker-2", run_id="r2", expected_revision=rev,
                           idempotency_key="k-b")["lease"]["status"] == "ACTIVE"


def test_shared_hash_prefers_own_approval_row(tmp_path):
    c, repo = _setup(tmp_path)
    repo2 = _second_feature(c, tmp_path)
    _approve(c, repo, approver="alice")
    _approve(c, repo2, approver="bob", feature="f2")
    assert c.get_product_direction("f2")["approver"] == "bob"
    assert c.get_product_direction("f1")["approver"] == "alice"


def test_other_features_old_approval_is_not_stale_for_this_feature(tmp_path):
    c, repo = _setup(tmp_path)
    repo2 = _second_feature(c, tmp_path, same_artifacts=False)
    _approve(c, repo)
    b = c.get_product_direction("f2")
    assert b["state"] == "pending" and b["approved_for_feature"] is None
    (repo / "PRODUCT.md").write_text("changed\n")
    assert c.get_product_direction("f1")["state"] == "stale"
    assert c.get_product_direction("f2")["state"] == "pending"


def test_legacy_null_feature_rows_show_pending_or_per_hash_approved(tmp_path):
    import sqlite3
    c, repo = _setup(tmp_path)
    h = ctl.product_direction_hash(repo)
    db = sqlite3.connect(tmp_path / "c.db")
    db.execute("INSERT INTO product_direction_approvals (artifact_hash, approver, requester, approved_at, feature_id) "
               "VALUES (?, 'legacy-owner', 'designer-9', '2020-01-01T00:00:00+00:00', NULL)", ("e" * 64,))
    db.commit()
    # legacy row for an unrelated old hash cannot be attributed: pending, not stale, not approved
    pd = c.get_product_direction("f1")
    assert pd["state"] == "pending" and pd["approver"] is None
    db.execute("INSERT INTO product_direction_approvals (artifact_hash, approver, requester, approved_at, feature_id) "
               "VALUES (?, 'legacy-owner', 'designer-9', '2020-01-01T00:00:00+00:00', NULL)", (h,))
    db.commit()
    db.close()
    pd = c.get_product_direction("f1")
    assert pd["state"] == "approved" and pd["approver"] == "legacy-owner" and pd["approved_for_feature"] is None
    # legacy approver is also barred from leasing
    rev = c.get_feature("f1")["revision"]
    with pytest.raises(ctl.ControllerError) as e:
        c.acquire_lease("f1", "M1", worker_id="Legacy-Owner", run_id="r1", expected_revision=rev, idempotency_key="k-l")
    assert e.value.code == "self_approval_refused"


def _flag_contract(c, tmp_path, contract_flag, milestone_flag):
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    (repo / "design").mkdir()
    for name in ("PRODUCT.md", "DESIGN.md", "design/APPROVED.md"):
        (repo / name).write_text(name + "\n")
    c.create_feature("f1", repository=TEST_REPO, worktree_path=str(repo), branch="b", base_sha=head, idempotency_key="k1")
    contract = _sample_contract()
    if contract_flag is not None:
        contract["requires_product_direction"] = contract_flag
    contract["milestones"][0]["requires_product_direction"] = milestone_flag
    c.approve_contract("f1", contract=contract, expected_revision=1, approver="owner", idempotency_key="k2")


def test_contract_level_true_wins_over_milestone_level_false(tmp_path):
    c = ctl.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    _flag_contract(c, tmp_path, True, False)
    assert c.get_product_direction("f1")["required"] is True
    with pytest.raises(ctl.ControllerError) as e:
        _lease(c)
    assert e.value.code == "product_direction_unapproved"


def test_milestone_level_true_gates_when_contract_level_false(tmp_path):
    c = ctl.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    _flag_contract(c, tmp_path, False, True)
    with pytest.raises(ctl.ControllerError) as e:
        _lease(c)
    assert e.value.code == "product_direction_unapproved"
