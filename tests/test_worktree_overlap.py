import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from conftest import same_state

from agentic_pipeline.controller import Controller, ControllerError, _worktree_paths_overlap


CONTRACT = {
    "id": "f", "version": 1, "schema_version": 2, "contract_sha256": "0" * 64,
    "requirements": [{"id": "REQ-1", "description": "x", "assurance": [{"kind": "scenario", "reference": "case;one"}]}],
    "coverage": [{"requirement_id": "REQ-1", "case_ids": ["case;one"], "layer": "unit"}],
    "milestones": [{"id": "M1", "depends_on": [], "requirements": ["REQ-1"], "case_ids": ["case;one"],
                    "risk": "low", "surfaces": ["domain"]}],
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
        assert same_state(ctrl.get_feature(feature), {
            **states[feature],
            "next_safe_action": "WAIT_FOR_WORKTREE_SUPERVISION",  # g0:allow:secrets public state label
            "worktree_hold": "An overlapping worktree has an active lease.",
        })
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


def _ready_feature(ctrl, name, path):
    state = ctrl.create_feature(name, repository="example/repo", worktree_path=str(path), branch="main",
                                base_sha="a" * 40, idempotency_key="create-" + name)
    return ctrl.approve_contract(name, contract=CONTRACT, approver="planner",
                                 expected_revision=state["revision"], idempotency_key="approve-" + name)


def _claim(ctrl, name, state):
    return ctrl.acquire_lease(name, "M1", worker_id="worker", run_id="run-" + name,
                              expected_revision=state["revision"], idempotency_key="lease-" + name)


def test_shared_worktree_across_features(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    shared = tmp_path / "shared"
    shared.mkdir()
    first = _ready_feature(ctrl, "first", shared)
    second = _ready_feature(ctrl, "second", shared)
    _claim(ctrl, "first", first)
    with pytest.raises(ControllerError) as exc:
        _claim(ctrl, "second", second)
    assert exc.value.code == "worktree_lease_busy"


def _alias_of(tmp_path, kind):
    """Return (claimed_dir, alias_path_for_the_same_directory), or skip if the FS cannot make the alias."""
    if kind == "symlink":
        target = tmp_path / "target"
        target.mkdir()
        alias = tmp_path / "alias"
        try:
            alias.symlink_to(target, target_is_directory=True)
        except OSError:
            pytest.skip("directory symlinks are unavailable")
        return target, alias
    target = tmp_path / "Repo"
    target.mkdir()
    alias = tmp_path / "REPO"
    if not alias.exists():
        pytest.skip("case-sensitive filesystem: no case-variant alias of one directory")
    return target, alias


@pytest.mark.parametrize("kind", ["symlink", "case"])
def test_path_alias_claim_refused(tmp_path, kind):
    ctrl = Controller(tmp_path / "controller.db")
    target, alias = _alias_of(tmp_path, kind)
    owner = _ready_feature(ctrl, "owner", target)
    via_alias = _ready_feature(ctrl, "via-alias", alias)
    _claim(ctrl, "owner", owner)
    with pytest.raises(ControllerError) as exc:
        _claim(ctrl, "via-alias", via_alias)
    assert exc.value.code == "worktree_lease_busy"


def test_duplicate_events_idempotent(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    shared = tmp_path / "shared"
    shared.mkdir()
    ready = _ready_feature(ctrl, "first", shared)
    claimed = _claim(ctrl, "first", ready)
    replayed = _claim(ctrl, "first", ready)  # same key and payload: the cached receipt, not a second lease
    assert replayed == claimed

    def counts():
        with ctrl._connect() as conn:
            return (conn.execute("SELECT COUNT(*) FROM leases").fetchone()[0],
                    conn.execute("SELECT COUNT(*) FROM journal_events").fetchone()[0])

    after_claim = counts()
    assert after_claim[0] == 1
    lease_id = claimed["lease"]["lease_id"]
    release = dict(lease_id=lease_id, head_sha="b" * 40, summary="done",
                   expected_revision=claimed["state"]["revision"], idempotency_key="req-first")
    released = ctrl.request_milestone_verification("first", "M1", **release)
    after_release = counts()
    assert after_release[0] == 1 and after_release[1] == after_claim[1] + 1
    replay = ctrl.request_milestone_verification("first", "M1", **release)
    # A replayed release is deliberately annotated as a historical receipt that authorizes no reuse.
    assert replay.pop("receipt_observation") == "historical_unverified"
    assert replay.pop("worktree_reuse_authorized") is False
    assert replay == released
    assert counts() == after_release
    assert ctrl.get_feature("first")["revision"] == released["revision"]


def test_case_variant_claim_refused(tmp_path, monkeypatch):
    # Simulates a case-insensitive filesystem's normcase on every OS; the real-Windows
    # variant is covered by test_active_writer_blocks_overlapping_paths_but_not_siblings.
    ctrl = Controller(tmp_path / "controller.db")
    repo = tmp_path / "Repo"
    variant = tmp_path / "REPO"
    repo.mkdir()
    variant.mkdir()
    if repo.samefile(variant):
        pytest.skip("case-insensitive filesystem cannot hold both spellings")
    monkeypatch.setattr(os.path, "normcase", lambda path: str(path).lower())
    owner = _ready_feature(ctrl, "owner", repo)
    other = _ready_feature(ctrl, "other", variant)
    _claim(ctrl, "owner", owner)
    with pytest.raises(ControllerError) as exc:
        _claim(ctrl, "other", other)
    assert exc.value.code == "worktree_lease_busy"
