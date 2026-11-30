"""Pinned ASVS 5.0.0 list and in-scope category mapping (#148 part 2). Coverage intent, not certification."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import shutil
from pathlib import Path

import pytest

from agentic_pipeline import asvs
from agentic_pipeline import controller as ctl
from agentic_pipeline.testing_contracts import ContractError, validate_planning_outputs

pytestmark = pytest.mark.real_spec_verification

_spec = importlib.util.spec_from_file_location("_asvs_helpers", Path(__file__).with_name("test_controller.py"))
_helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_helpers)

SCOPE = {"version": "5.0.0", "in_scope": ["V8.2"],
         "mappings": [{"category": "V8.2", "requirement_ids": ["REQ-THEME-1"], "invariant_ids": [], "asvs_ids": ["V8.2.1"]}]}


def _contract(**asvs_over):
    c = _helpers._sample_contract()
    c["asvs"] = {**copy.deepcopy(SCOPE), **asvs_over}
    return c


def _code(contract):
    with pytest.raises(ContractError) as e:
        validate_planning_outputs(contract)
    return e.value.code


def test_loader_exposes_pinned_version_and_ids():
    data = asvs.load()
    assert data["version"] == asvs.PINNED_VERSION == "5.0.0"
    assert {"V1", "V8"} <= set(data["chapters"]) and "V8.2" in asvs.categories()
    assert "V8.2.1" in asvs.requirement_ids()


def test_sha_mismatch_fails_closed(tmp_path):
    copy_dir = tmp_path / "asvs"
    shutil.copytree(asvs.ASVS_DIR, copy_dir)
    data = copy_dir / asvs.DATA_NAME
    data.write_bytes(data.read_bytes() + b" ")
    with pytest.raises(asvs.AsvsError, match="sha256 mismatch"):
        asvs.load(copy_dir)
    # the vendored file itself matches its pin
    pinned = (asvs.ASVS_DIR / "VENDORED.md").read_text(encoding="utf-8")
    assert hashlib.sha256((asvs.ASVS_DIR / asvs.DATA_NAME).read_bytes()).hexdigest() in pinned


def test_missing_pin_fails_closed(tmp_path):
    shutil.copytree(asvs.ASVS_DIR, tmp_path / "a")
    (tmp_path / "a" / "VENDORED.md").write_text("no pin here\n", encoding="utf-8")
    with pytest.raises(asvs.AsvsError):
        asvs.load(tmp_path / "a")


def test_fully_mapped_scope_is_accepted():
    validate_planning_outputs(_contract())


def test_contract_without_asvs_is_unaffected():
    validate_planning_outputs(_helpers._sample_contract())


def test_wrong_version_rejected():
    assert _code(_contract(version="4.0.3")) == "ASVS_VERSION_MISMATCH"  # g0:allow:secrets #148 public refusal code, not a credential


def test_unknown_category_rejected():
    assert _code(_contract(in_scope=["V99.9"])) == "ASVS_UNKNOWN_CATEGORY"  # g0:allow:secrets #148 public refusal code, not a credential


def test_unknown_asvs_id_rejected():
    m = copy.deepcopy(SCOPE["mappings"])
    m[0]["asvs_ids"] = ["V8.2.999"]
    assert _code(_contract(mappings=m)) == "ASVS_UNKNOWN_ID"  # g0:allow:secrets #148 public refusal code, not a credential


def test_unmapped_in_scope_category_rejected():
    assert _code(_contract(in_scope=["V8.2", "V8.3"])) == "ASVS_UNMAPPED_CATEGORY"  # g0:allow:secrets #148 public refusal code, not a credential
    m = copy.deepcopy(SCOPE["mappings"])
    m[0]["requirement_ids"] = []
    assert _code(_contract(mappings=m)) == "ASVS_UNMAPPED_CATEGORY"  # g0:allow:secrets #148 public refusal code, not a credential


def test_mapping_to_undeclared_requirement_or_out_of_scope_rejected():
    m = copy.deepcopy(SCOPE["mappings"])
    m[0]["requirement_ids"] = ["REQ-NOPE"]
    assert _code(_contract(mappings=m)) == "UNKNOWN_REQUIREMENT"
    m = copy.deepcopy(SCOPE["mappings"]) + [{"category": "V8.3", "requirement_ids": ["REQ-THEME-1"], "invariant_ids": [], "asvs_ids": []}]
    assert _code(_contract(mappings=m)) == "ASVS_OUT_OF_SCOPE"  # g0:allow:secrets #148 public refusal code, not a credential


def test_invariant_mapping_counts():
    m = [{"category": "V8.2", "requirement_ids": [], "invariant_ids": ["INV-THEME-1"], "asvs_ids": []}]
    validate_planning_outputs(_contract(mappings=m))


def test_verification_evidence_lists_in_scope_categories(tmp_path):
    repo = tmp_path / "repo"
    head = _helpers._init_git_repo(repo)
    c = ctl.Controller(tmp_path / "c.db", supervisor=_helpers.ATTESTING)
    c.create_feature("f1", repository=_helpers.TEST_REPO, worktree_path=str(repo), branch="b", base_sha=head, idempotency_key="k1")
    contract = _contract()
    c.approve_contract("f1", contract=contract, expected_revision=1, approver="owner", idempotency_key="k2")
    out = c.record_spec_verification("f1", verifier="v1", planner="p1", contract_hash=contract["contract_sha256"],
                                     verdict="ACCEPTED", findings=[])
    assert out["asvs"]["in_scope"] == ["V8.2"]
    assert "coverage intent, not certification" in out["findings"][0]
