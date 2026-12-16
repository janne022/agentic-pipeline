"""Pinned ASVS 5.0.0 list and in-scope category mapping (#148 part 2). Coverage intent, not certification."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from agentic_pipeline.testing_contracts import contract_hash as _contract_hash

from agentic_pipeline import asvs
from agentic_pipeline import controller as ctl
from agentic_pipeline import spec_verification
from agentic_pipeline.testing_contracts import ContractError, validate_planning_outputs

pytestmark = pytest.mark.real_spec_verification


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_helpers = _load("_asvs_helpers", "test_controller.py")
_trace = _load("_asvs_trace", "test_traceability.py")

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


def _plain(**milestone_over):
    """Sample contract without asvs and without any auth surface; M2 overrides applied."""
    c = _helpers._sample_contract()
    del c["asvs"]
    c["milestones"][1]["surfaces"] = ["db", "api", "ui"]
    c["milestones"][1].update(milestone_over)
    return c


def test_contract_without_asvs_is_unaffected():
    validate_planning_outputs(_plain())


def test_auth_surface_without_mapping_is_refused():
    c = _plain(surfaces=["db", "auth", "ui"])
    with pytest.raises(ContractError) as e:
        validate_planning_outputs(c)
    assert (e.value.code, e.value.field_path) == ("ASVS_MAPPING_REQUIRED", "$.asvs")  # g0:allow:secrets #364 public refusal code, not a credential
    validate_planning_outputs(_helpers._sample_contract())  # the fixture carries a true mapping


def test_security_invariant_without_mapping_is_refused():
    c = _plain()
    c["invariants"][0]["verification"] = "security"
    assert _code(c) == "ASVS_MAPPING_REQUIRED"  # g0:allow:secrets #364 public refusal code, not a credential
    c["asvs"] = copy.deepcopy(SCOPE)
    validate_planning_outputs(c)


def test_api_db_controller_and_default_surface_do_not_require_mapping():
    for surfaces in (["api"], ["db"], ["controller"], ["db", "api", "controller"]):
        validate_planning_outputs(_plain(surfaces=surfaces))
    c = _plain()
    del c["milestones"][1]["surfaces"]  # omitted: the effective default is controller
    validate_planning_outputs(c)


def test_mapping_to_requirement_without_case_is_refused_by_name():
    c = _contract()
    c["coverage"] = [row for row in c["coverage"] if row["requirement_id"] != "REQ-THEME-1"]
    with pytest.raises(ContractError) as e:
        validate_planning_outputs(c)
    assert e.value.code == "ASVS_MAPPING_NO_CASE"  # g0:allow:secrets #364 public refusal code, not a credential
    assert "REQ-THEME-1" in e.value.expected_schema


def test_legacy_auth_contract_without_mapping_still_loads_and_runs(tmp_path):
    # Approved before #364: the stored contract has an auth surface and no asvs. Nothing re-checks it.
    legacy = _plain(surfaces=["db", "auth", "ui"])
    db, work = _trace._seed(tmp_path, {"R1": "c1"})
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE features SET contract_json = ?", (json.dumps(legacy),))
    ctrl, res = _trace._final_qa(db)
    assert not [r for r in res["reasons"] if "ASVS" in r]
    assert spec_verification.asvs_evidence(json.dumps(legacy)) is None
    assert not [r for r in ctrl.evaluate_release(_trace.FEATURE, expected_head_sha=_trace.HEAD)["reasons"] if "ASVS" in r]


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
    out = c.record_spec_verification("f1", verifier="v1", planner="p1", contract_hash=_contract_hash(contract),
                                     verdict="ACCEPTED", findings=[])
    assert out["asvs"]["in_scope"] == ["V8.2"]
    assert out["asvs"]["case_ids"] == ["themes;tenant-isolated", "themes;tenant-isolated;fails"]
    assert "coverage intent, not certification" in out["findings"][0]
    assert "themes;tenant-isolated;fails" in out["findings"][0]


# --- final QA: mapped cases need current-head evidence ---
# No ASVS_EVIDENCE_MISSING refusal exists: every mapped requirement/invariant case is a coverage case
# (CASE_GAP ties milestone cases to coverage cases, INVARIANT_UNCOVERED ties invariant cases to milestone
# cases), so final QA's traceability ledger already refuses an unproven mapped case at the current head.

def _mapped_trace(tmp_path):
    db, work = _trace._seed(tmp_path, {"R1": "c1"})
    contract = _trace._contract({"R1": "c1"})
    contract["asvs"] = {**copy.deepcopy(SCOPE), "mappings": [
        {"category": "V8.2", "requirement_ids": ["R1"], "invariant_ids": [], "asvs_ids": ["V8.2.1"]}]}
    assert spec_verification.asvs_evidence(json.dumps(contract))["case_ids"] == ["c1"]
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE features SET contract_json = ?", (json.dumps(contract),))
    return db, work


def _blocked(res):
    return [r for r in res["reasons"] if r.startswith("TRACEABILITY_INCOMPLETE")]  # g0:allow:secrets #150 public refusal reason, not a credential


def test_mapped_case_without_evidence_blocks_final_qa(tmp_path):
    db, _ = _mapped_trace(tmp_path)
    _, res = _trace._final_qa(db)
    assert res["admitted"] is False and _blocked(res) == ["TRACEABILITY_INCOMPLETE:R1:missing"]


def test_mapped_case_with_older_head_evidence_blocks_final_qa(tmp_path):
    db, work = _mapped_trace(tmp_path)
    _trace._evidence(db, work, "ev-1", "c1", head="2" * 40)
    _, res = _trace._final_qa(db)
    assert _blocked(res) == ["TRACEABILITY_INCOMPLETE:R1:stale"]


def test_mapped_case_with_current_evidence_passes_traceability(tmp_path):
    db, work = _mapped_trace(tmp_path)
    _trace._evidence(db, work, "ev-1", "c1")
    _, res = _trace._final_qa(db)
    assert _blocked(res) == []
