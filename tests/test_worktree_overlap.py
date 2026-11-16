import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from hermes_pipeline.controller import Controller, ControllerError, _worktree_paths_overlap


CONTRACT = {
    "id": "f", "version": 1, "schema_version": 2, "contract_sha256": "c" * 64,
    "requirements": [{"id": "REQ-1", "description": "x", "assurance": [{"kind": "scenario", "reference": "case;one"}]}],
    "coverage": [{"requirement_id": "REQ-1", "case_ids": ["case;one"], "layer": "unit"}],
    "milestones": [{"id": "M1", "depends_on": [], "requirements": ["REQ-1"], "case_ids": ["case;one"]}],
}


def test_symlink_alias_is_compared_by_resolved_path(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    assert _worktree_paths_overlap(str(alias), str(target))


def test_case_variant_paths_overlap_with_case_folding_normcase(tmp_path, monkeypatch):
    # Runs on every OS: simulates the Windows ``normcase`` (#169) so Linux CI exercises the
    # case-insensitive branch that the real-Windows test below only covers on nt.
    monkeypatch.setattr(os.path, "normcase", lambda path: str(path).lower())
    repo = str(tmp_path / "Repo")
    assert _worktree_paths_overlap(repo, repo.upper())
    assert _worktree_paths_overlap(repo.upper(), repo + "/Nested")
    assert not _worktree_paths_overlap(repo, str(tmp_path / "Repo-other"))


@pytest.mark.parametrize("owner,other", [("parent", "child"), ("child", "parent")])
def test_active_writer_blocks_overlapping_paths_but_not_siblings(tmp_path, owner, other):
    ctrl = Controller(tmp_path / "controller.db")
    parent = tmp_path / "repo"
    child = parent / "nested"
    sibling = tmp_path / "repo-other"
    child.mkdir(parents=True)
    sibling.mkdir()
    states = {}
    paths = {"parent": parent, "child": child, "sibling": sibling}
    if os.name == "nt":
        paths["case-alias"] = str(paths[owner]).upper()
    for feature, path in paths.items():
        state = ctrl.create_feature(feature, repository="example/repo", worktree_path=str(path), branch="main",
                                    base_sha="a" * 40, idempotency_key="create-" + feature)
        states[feature] = ctrl.approve_contract(feature, contract=CONTRACT, approver="planner",
                                                expected_revision=state["revision"], idempotency_key="approve-" + feature)
    lease = ctrl.acquire_lease(owner, "M1", worker_id="worker", run_id="run-owner",
                               expected_revision=states[owner]["revision"], idempotency_key="lease-owner")
    if os.name == "nt":
        with ctrl._connect() as conn:
            conn.execute("UPDATE leases SET canonical_worktree = ? WHERE lease_id = ?",
                         (str(paths[owner]).upper(), lease["lease"]["lease_id"]))
    for feature in (other, "case-alias") if os.name == "nt" else (other,):
        with pytest.raises(ControllerError) as exc:
            ctrl.acquire_lease(feature, "M1", worker_id="worker", run_id="run-" + feature,
                               expected_revision=states[feature]["revision"], idempotency_key="lease-" + feature)
        assert exc.value.code == "worktree_lease_busy"
        assert ctrl.get_feature(feature) == {
            **states[feature],
            "next_safe_action": "WAIT_FOR_WORKTREE_SUPERVISION",  # g0:allow:secrets public state label
            "worktree_hold": "An overlapping worktree has an active lease.",
        }
    ctrl.acquire_lease("sibling", "M1", worker_id="worker", run_id="run-sibling",
                       expected_revision=states["sibling"]["revision"], idempotency_key="lease-sibling")


def test_concurrent_overlapping_claims_have_only_one_winner(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    parent = tmp_path / "repo"
    child = parent / "nested"
    child.mkdir(parents=True)
    states = {}
    for feature, path in (("parent", parent), ("child", child)):
        state = ctrl.create_feature(feature, repository="example/repo", worktree_path=str(path), branch="main",
                                    base_sha="a" * 40, idempotency_key="create-" + feature)
        states[feature] = ctrl.approve_contract(feature, contract=CONTRACT, approver="planner",
                                                expected_revision=state["revision"], idempotency_key="approve-" + feature)
    barrier = Barrier(2)

    def claim(feature):
        barrier.wait(timeout=5)
        try:
            ctrl.acquire_lease(feature, "M1", worker_id="worker", run_id="run-" + feature,
                               expected_revision=states[feature]["revision"], idempotency_key="lease-" + feature)
            return "accepted"
        except ControllerError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(claim, ("parent", "child")))
    assert sorted(outcomes) == ["accepted", "worktree_lease_busy"]
