"""Spec-verification verdict gate on dispatch (#148 PR 1)."""
from __future__ import annotations

import copy
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
from agentic_pipeline.testing_contracts import contract_hash as _contract_hash

from agentic_pipeline import controller as ctl

pytestmark = pytest.mark.real_spec_verification  # these tests exercise the gate itself

_spec = importlib.util.spec_from_file_location("_sv_controller_helpers", Path(__file__).with_name("test_controller.py"))
_helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_helpers)
ATTESTING, TEST_REPO = _helpers.ATTESTING, _helpers.TEST_REPO
_init_git_repo, _sample_contract = _helpers._init_git_repo, _helpers._sample_contract


def _setup(tmp_path):
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    c = ctl.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    c.create_feature("f1", repository=TEST_REPO, worktree_path=str(repo), branch="b", base_sha=head,
                     idempotency_key="k1")
    contract = _sample_contract()
    c.approve_contract("f1", contract=contract, expected_revision=1, approver="owner", idempotency_key="k2")
    return c, contract


def _verify(c, contract, verdict="ACCEPTED", findings=(), verifier="spec-verifier-1", planner="planner-1"):
    return c.record_spec_verification("f1", verifier=verifier, planner=planner, contract_hash=_contract_hash(contract),
                                      verdict=verdict, findings=list(findings))


def _lease(c, worker="worker-1", key="k3"):
    rev = c.get_feature("f1")["revision"]
    return c.acquire_lease("f1", "M1", worker_id=worker, run_id="r1", expected_revision=rev, idempotency_key=key)


def _code(excinfo):
    return excinfo.value.code


def test_missing_verdict_blocks_dispatch(tmp_path):
    c, _ = _setup(tmp_path)
    with pytest.raises(ctl.ControllerError) as e:
        _lease(c)
    assert _code(e) == "spec_verification_required"


@pytest.mark.parametrize("verdict", ["REJECTED", "INCONCLUSIVE"])
def test_non_accepted_verdict_blocks_dispatch(tmp_path, verdict):
    c, contract = _setup(tmp_path)
    _verify(c, contract, verdict, ["acceptance does not cover REQ-1 failure path"])
    with pytest.raises(ctl.ControllerError) as e:
        _lease(c)
    assert _code(e) == "spec_verification_required"


def test_accepted_verdict_unblocks_and_is_recorded(tmp_path):
    c, contract = _setup(tmp_path)
    rec = _verify(c, contract)
    assert (rec["verdict"], rec["schema_version"], rec["contract_hash"]) == ("ACCEPTED", 2, _contract_hash(contract))
    assert rec["contract_version"] == contract["version"]
    assert _lease(c)["lease"]["milestone_id"] == "M1"


def test_later_rejection_supersedes_acceptance(tmp_path):
    c, contract = _setup(tmp_path)
    _verify(c, contract)
    _verify(c, contract, "REJECTED", ["found a gap"], verifier="spec-verifier-2")
    with pytest.raises(ctl.ControllerError) as e:
        _lease(c)
    assert _code(e) == "spec_verification_required"


def test_contract_change_makes_verdict_stale(tmp_path):
    c, contract = _setup(tmp_path)
    _verify(c, contract)
    changed = copy.deepcopy(contract)
    changed["requirements"][0]["description"] += " (changed)"
    c.approve_contract("f1", contract=changed, expected_revision=c.get_feature("f1")["revision"], approver="owner",
                       idempotency_key="k-reapprove")
    with pytest.raises(ctl.ControllerError) as e:
        _lease(c)
    assert _code(e) == "spec_verification_required"
    with pytest.raises(ctl.ControllerError) as e:  # a verdict naming the old hash cannot be recorded
        _verify(c, contract)
    assert _code(e) == "stale_spec_verification"
    _verify(c, changed)
    assert _lease(c)["lease"]["milestone_id"] == "M1"


@pytest.mark.parametrize("verifier,planner", [
    ("planner-1", "planner-1"),   # verifier is the planner
    ("PLANNER-1", "planner-1"),   # case-insensitive
    ("owner", "planner-1"),       # verifier is the session that approved the contract
])
def test_verifier_must_differ_from_planner_and_contract_approver(tmp_path, verifier, planner):
    c, contract = _setup(tmp_path)
    with pytest.raises(ctl.ControllerError) as e:
        _verify(c, contract, verifier=verifier, planner=planner)
    assert _code(e) == "spec_verifier_not_independent"
    with pytest.raises(ctl.ControllerError):
        _lease(c)


def test_verifier_must_differ_from_implementer_that_leased(tmp_path):
    c, contract = _setup(tmp_path)
    _verify(c, contract)
    _lease(c, worker="worker-1")
    with sqlite3.connect(tmp_path / "c.db") as db:  # worker-1 held a lease on this feature
        assert db.execute("SELECT COUNT(*) FROM leases WHERE worker_id = 'worker-1'").fetchone()[0] == 1
    with pytest.raises(ctl.ControllerError) as e:
        _verify(c, contract, verifier="Worker-1")
    assert _code(e) == "spec_verifier_not_independent"


def test_implementer_cannot_be_the_recorded_verifier(tmp_path):
    c, contract = _setup(tmp_path)
    _verify(c, contract, verifier="same-name")
    with pytest.raises(ctl.ControllerError) as e:
        _lease(c, worker="same-name")
    assert _code(e) == "spec_verifier_not_independent"


@pytest.mark.parametrize("verdict,findings,code", [
    ("MAYBE", [], "invalid_spec_verdict"),
    ("ACCEPTED", "none", "invalid_spec_findings"),
    ("ACCEPTED", [""], "invalid_spec_findings"),
    ("REJECTED", [], "spec_findings_required"),
    ("INCONCLUSIVE", [], "spec_findings_required"),
])
def test_malformed_verdicts_are_refused(tmp_path, verdict, findings, code):
    c, contract = _setup(tmp_path)
    with pytest.raises(ctl.ControllerError) as e:
        c.record_spec_verification("f1", verifier="v", planner="p", contract_hash=_contract_hash(contract),
                                   verdict=verdict, findings=findings)
    assert _code(e) == code


def test_unapproved_contract_cannot_be_verified(tmp_path):
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    c = ctl.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    c.create_feature("f1", repository=TEST_REPO, worktree_path=str(repo), branch="b", base_sha=head, idempotency_key="k1")
    with pytest.raises(ctl.ControllerError) as e:
        c.record_spec_verification("f1", verifier="v", planner="p", contract_hash="a" * 64, verdict="ACCEPTED", findings=[])
    assert _code(e) == "contract_not_approved"


def test_legacy_contract_without_schema_version_is_not_gated(tmp_path):
    c, _ = _setup(tmp_path)
    with sqlite3.connect(tmp_path / "c.db") as db:
        row = db.execute("SELECT contract_json FROM features WHERE feature_id = 'f1'").fetchone()
        legacy = json.loads(row[0])
        legacy.pop("schema_version")
        db.execute("UPDATE features SET contract_json = ? WHERE feature_id = 'f1'", (json.dumps(legacy),))
    assert _lease(c)["lease"]["milestone_id"] == "M1"


@pytest.mark.parametrize("verifier,approver,workers,expected", [
    ("w1", None, {" w1 "}, ["implementer"]),
    (" w1 ", None, {"w1"}, ["implementer"]),
    ("w1", " w1 ", set(), ["contract_approver"]),
    (" w1 ", None, {"w2"}, []),
])
def test_conflicting_roles_strip_before_comparing(verifier, approver, workers, expected):
    from agentic_pipeline import spec_verification as sv
    assert sv.conflicting_roles(verifier, planner="planner", approver=approver, workers=workers) == expected


def test_padded_contract_approver_cannot_verify(tmp_path):
    c, contract = _setup(tmp_path)
    c.approve_contract("f1", contract=contract, expected_revision=c.get_feature("f1")["revision"], approver=" owner ",
                       idempotency_key="k-padded")
    with pytest.raises(ctl.ControllerError) as e:
        _verify(c, contract, verifier="owner")
    assert _code(e) == "spec_verifier_not_independent"


# --- the stored hash is computed from the contract text (#674) ---

ZERO = "0" * 64


def _approve(tmp_path, feature, contract, key):
    repo = tmp_path / f"repo-{feature}"
    head = _init_git_repo(repo)
    c = ctl.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    c.create_feature(feature, repository=TEST_REPO, worktree_path=str(repo), branch="b", base_sha=head,
                     idempotency_key=f"create-{key}")
    return c, c.approve_contract(feature, contract=contract, expected_revision=1, approver="owner",
                                 idempotency_key=f"approve-{key}")


def test_contract_hash_pins_the_canonical_form():
    doc = {"id": "x", "version": 1, "requirements": [{"id": "R", "description": "é"}], "contract_sha256": "f" * 64}
    assert _contract_hash(doc) == "b0e94c4c6afa0eaf687e67e87635f294d11f924af01be1d38d3be9c31a8f403a"  # g0:allow:secrets #674 pinned sha256 of a fixture dict, not a credential


def test_zero_placeholder_is_replaced_by_the_computed_hash_everywhere(tmp_path):
    contract = _sample_contract()
    contract["contract_sha256"] = ZERO
    c, state = _approve(tmp_path, "f1", contract, "a")
    computed = _contract_hash(contract)
    assert computed != ZERO and state["contract_sha256"] == computed
    assert c.get_feature("f1")["contract_sha256"] == computed
    with sqlite3.connect(tmp_path / "c.db") as db:
        rows = db.execute("SELECT contract_hash FROM journal_events WHERE event_type = 'CONTRACT_APPROVED'").fetchall()
    assert rows == [(computed,)]


def test_absent_hash_is_also_computed(tmp_path):
    contract = _sample_contract()
    del contract["contract_sha256"]
    _, state = _approve(tmp_path, "f1", contract, "a")
    assert state["contract_sha256"] == _contract_hash(contract)


def test_wrong_nonzero_hash_is_refused_naming_both_values(tmp_path):
    contract = _sample_contract()
    contract["contract_sha256"] = "b" * 64
    with pytest.raises(ctl.ControllerError) as e:
        _approve(tmp_path, "f1", contract, "a")
    assert _code(e) == "contract_hash_mismatch"
    assert "b" * 64 in e.value.required_action and _contract_hash(contract) in e.value.required_action


def test_correct_stated_hash_is_accepted(tmp_path):
    contract = _sample_contract()
    contract["contract_sha256"] = _contract_hash(contract)
    _, state = _approve(tmp_path, "f1", contract, "a")
    assert state["contract_sha256"] == contract["contract_sha256"]


def test_contracts_differing_in_one_requirement_get_different_hashes_and_verdicts_do_not_cross(tmp_path):
    one, two = _sample_contract(), _sample_contract()
    one["contract_sha256"] = two["contract_sha256"] = ZERO
    two["requirements"][0]["description"] += " and more"
    c, s1 = _approve(tmp_path, "f1", one, "a")
    repo2 = tmp_path / "repo-f2"
    head = _init_git_repo(repo2)
    c.create_feature("f2", repository=TEST_REPO, worktree_path=str(repo2), branch="b2", base_sha=head,
                     idempotency_key="create-b")
    s2 = c.approve_contract("f2", contract=two, expected_revision=1, approver="owner", idempotency_key="approve-b")
    assert s1["contract_sha256"] != s2["contract_sha256"]
    with pytest.raises(ctl.ControllerError) as e:
        c.record_spec_verification("f2", verifier="v", planner="p", contract_hash=s1["contract_sha256"],
                                  verdict="ACCEPTED", findings=[])
    assert _code(e) == "stale_spec_verification"
    with pytest.raises(ctl.ControllerError) as e:
        c.record_spec_verification("f2", verifier="v", planner="p", contract_hash=ZERO, verdict="ACCEPTED", findings=[])
    assert _code(e) == "stale_spec_verification"
