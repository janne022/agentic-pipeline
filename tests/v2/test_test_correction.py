"""Test-correction request and independent approval (#149 PR 2)."""
from __future__ import annotations

import hashlib
import sqlite3
import subprocess
import sys

import pytest
from agentic_pipeline.testing_contracts import contract_hash as _contract_hash

from agentic_pipeline import test_correction as tc
from test_controller import ATTESTING, M1_CASE_IDS, TEST_REPO, _controller, _init_git_repo, _sample_contract

SKIP = "import pytest\n@pytest.mark." + "skip\ndef test_{n}():\n    assert 1\n"


def _git(repo, *a):
    return subprocess.check_output(["git", *a], cwd=repo, text=True).strip()


@pytest.fixture
def env(tmp_path):
    mod = _controller()
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    for n in ("a", "b"):
        (repo / "tests" / f"test_{n}.py").write_text(f"def test_{n}():\n    assert 1\n")
    base = _init_git_repo(repo)
    ctrl = mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    state = ctrl.create_feature("f", repository=TEST_REPO, worktree_path=str(repo), branch="main", base_sha=base,
                                idempotency_key="create")
    contract = _sample_contract()
    state = ctrl.approve_contract("f", contract=contract, approver="planner", expected_revision=state["revision"],
                                  idempotency_key="approve")
    leased = ctrl.acquire_lease("f", "M1", worker_id="w", run_id="r", expected_revision=state["revision"],
                                idempotency_key="lease")
    (repo / "tests" / "test_a.py").write_text(SKIP.format(n="a"))
    (repo / "tests" / "test_b.py").write_text(SKIP.format(n="b"))
    _git(repo, "commit", "-qam", "worker")
    head = _git(repo, "rev-parse", "HEAD")

    class E:
        pass
    e = E()
    e.mod, e.ctrl, e.repo, e.base, e.db = mod, ctrl, repo, base, tmp_path / "c.db"
    e.contract_hash = _contract_hash(contract)
    e.n = 0
    requested = []

    def verify():
        e.n += 1
        if not requested:  # the request itself is refused while weakening is uncovered (#365)
            ctrl.request_milestone_verification(
                "f", "M1", lease_id=leased["lease"]["lease_id"], head_sha=head, summary="ready",
                expected_revision=ctrl.get_feature("f")["revision"], idempotency_key="request")
            requested.append(True)
        return ctrl.run_independent_milestone_verification(
            "f", "M1", command_argv=[sys.executable, "-c", "pass"], case_ids=M1_CASE_IDS, layer="unit",
            environment="python-unit", expected_revision=ctrl.get_feature("f")["revision"], idempotency_key=f"v{e.n}")

    def request(paths, case_ids=None, requester="w"):
        h = tc.correction_diff_hash(repo, base, paths)
        return ctrl.request_test_correction("f", requester=requester, reason="test is wrong", paths=paths,
                                            case_ids=case_ids, diff_hash=h)

    def approve(cid, paths, approver="reviewer"):
        return ctrl.approve_test_correction("f", cid, approver=approver, diff_hash=tc.correction_diff_hash(repo, base, paths),
                                            contract_hash=e.contract_hash)
    e.verify, e.request, e.approve = verify, request, approve
    return e


def _refused(e):
    with pytest.raises(e.mod.ControllerError) as exc:
        e.verify()
    return exc.value


def test_unapproved_findings_still_refused(env):
    assert _refused(env).code == "protected_set_weakened"
    env.request(["tests/test_a.py"])  # requested, not approved
    assert _refused(env).code == "protected_set_weakened"


def test_approval_passes_exactly_the_approved_findings(env):
    cid = env.request(["tests/test_a.py"])["correction_id"]
    env.approve(cid, ["tests/test_a.py"])
    assert _refused(env).code == "protected_set_weakened"  # test_b is not covered
    cid_b = env.request(["tests/test_b.py"])["correction_id"]
    env.approve(cid_b, ["tests/test_b.py"])
    env.verify()
    with sqlite3.connect(env.db) as db:
        assert db.execute("SELECT state FROM milestones WHERE milestone_id = 'M1'").fetchone()[0] == "VERIFIED"


@pytest.mark.parametrize("approver", ["w", "W", "planner", "Planner"])
def test_self_approval_refused(env, approver):
    cid = env.request(["tests/test_a.py"])["correction_id"]
    with pytest.raises(env.mod.ControllerError) as exc:
        env.approve(cid, ["tests/test_a.py"], approver=approver)
    assert exc.value.code == "self_approval_refused"
    assert _refused(env).code == "protected_set_weakened"


def test_requester_cannot_approve_own_request(env):
    cid = env.request(["tests/test_a.py"], requester="other-agent")["correction_id"]
    with pytest.raises(env.mod.ControllerError) as exc:
        env.approve(cid, ["tests/test_a.py"], approver="Other-Agent")
    assert exc.value.code == "self_approval_refused"


def test_stale_diff_at_approval_refused(env):
    paths = ["tests/test_a.py"]
    cid = env.request(paths)["correction_id"]
    old = tc.correction_diff_hash(env.repo, env.base, paths)
    (env.repo / "tests" / "test_a.py").write_text(SKIP.format(n="a") + "# more\n")
    _git(env.repo, "commit", "-qam", "more")
    with pytest.raises(env.mod.ControllerError) as exc:
        env.ctrl.approve_test_correction("f", cid, approver="reviewer", diff_hash=old, contract_hash=env.contract_hash)
    assert exc.value.code == "stale_test_correction"
    with pytest.raises(env.mod.ControllerError) as exc:
        env.ctrl.request_test_correction("f", requester="w", reason="r", paths=paths, diff_hash=old)
    assert exc.value.code == "stale_test_correction"


def test_stale_contract_at_approval_refused(env):
    cid = env.request(["tests/test_a.py"])["correction_id"]
    with pytest.raises(env.mod.ControllerError) as exc:
        env.ctrl.approve_test_correction("f", cid, approver="reviewer", contract_hash="b" * 64,
                                         diff_hash=tc.correction_diff_hash(env.repo, env.base, ["tests/test_a.py"]))
    assert exc.value.code == "stale_test_correction"


@pytest.mark.parametrize("column,value", [("diff_hash", "c" * 64), ("contract_hash", "d" * 64)])
def test_approval_that_goes_stale_no_longer_applies(env, column, value):
    paths = ["tests/test_a.py", "tests/test_b.py"]
    env.approve(env.request(paths)["correction_id"], paths)
    with sqlite3.connect(env.db) as db:
        db.execute(f"UPDATE test_corrections SET {column} = ?", (value,))
    assert _refused(env).code == "protected_set_weakened"


def test_case_id_scope_is_exact(env):
    row = {"paths_json": '["tests/t.py"]', "case_ids_json": '["a"]'}
    assert tc.uncovered([tc.Finding("narrowed_case_ids", "tests/t.py", "a")], [row]) == []
    f = tc.Finding("narrowed_case_ids", "tests/t.py", "a, b")
    assert tc.uncovered([f], [row]) == [f]
    other = tc.Finding("skip_marker_added", "tests/other.py", "x")
    assert tc.uncovered([other], [row]) == [other]


def test_approval_invalidates_evidence(env):
    paths = ["tests/test_a.py", "tests/test_b.py"]
    env.approve(env.request(paths)["correction_id"], paths)
    env.verify()
    with sqlite3.connect(env.db) as db:
        assert db.execute("SELECT valid FROM evidence_records").fetchone()[0] == 1
    out = env.approve(env.request(["tests/test_a.py"], ["public-page;renders"])["correction_id"], ["tests/test_a.py"],
                      approver="reviewer-2")
    assert out["invalidated_milestones"] == ["M1"]
    with sqlite3.connect(env.db) as db:
        assert db.execute("SELECT valid FROM evidence_records").fetchone()[0] == 0
        assert db.execute("SELECT state, verified_evidence_id FROM milestones WHERE milestone_id = 'M1'").fetchone() == ("QUEUED", None)


def test_a_request_open_before_the_binary_marked_hash_is_refused_and_can_be_requested_again(env):
    """A request filed before #568 for a file git marks binary holds the old hash (the text of
    `git diff`, with abbreviated ids only). It is refused as stale, with the hashes to
    review, and a new request for the same paths carries the new hash and can be approved."""
    paths = ["tests/test_a.py"]
    (env.repo / ".gitattributes").write_text("tests/test_a.py binary\n")
    _git(env.repo, "add", ".gitattributes")
    _git(env.repo, "commit", "-qm", "mark binary")
    legacy = hashlib.sha256(subprocess.check_output(
        ["git", "diff", "--no-renames", "--no-ext-diff", "-U0", env.base, "HEAD", "--", *paths],
        cwd=env.repo)).hexdigest()
    new = tc.correction_diff_hash(env.repo, env.base, paths)
    assert legacy != new
    # the row as the old code wrote it
    cid = env.request(paths)["correction_id"]
    with sqlite3.connect(env.db) as db:
        db.execute("UPDATE test_corrections SET diff_hash = ? WHERE correction_id = ?", (legacy, cid))
    for presented in (new, legacy):
        with pytest.raises(env.mod.ControllerError) as exc:
            env.ctrl.approve_test_correction("f", cid, approver="reviewer", diff_hash=presented,
                                             contract_hash=env.contract_hash)
        assert exc.value.code == "stale_test_correction"
        assert "review the current diff" in exc.value.required_action
    with pytest.raises(env.mod.ControllerError) as exc:  # the old hash cannot file a new request
        env.ctrl.request_test_correction("f", requester="w", reason="r", paths=paths, diff_hash=legacy)
    assert exc.value.code == "stale_test_correction"
    again = env.request(paths)
    assert again["diff_hash"] == new and again["correction_id"] != cid
    env.approve(again["correction_id"], paths)
