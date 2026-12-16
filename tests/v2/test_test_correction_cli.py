"""CLI, MCP and journal events for test-correction requests (#366)."""
from __future__ import annotations

import json
import subprocess

import pytest
from agentic_pipeline.testing_contracts import contract_hash as _contract_hash

from agentic_pipeline import local_board, mcp_server
from agentic_pipeline import test_correction as tc
from agentic_pipeline.controller import controller_cli_main
from test_controller import ATTESTING, TEST_REPO, _controller, _init_git_repo, _sample_contract

SKIP = "import pytest\n@pytest.mark." + "skip\ndef test_{n}():\n    assert 1\n"
PATHS = ["tests/test_a.py"]
REQUESTED = "TEST_CORRECTION_REQUESTED"  # g0:allow:secrets #366 public event enum, not a credential
APPROVED = "TEST_CORRECTION_APPROVED"  # g0:allow:secrets #366 public event enum, not a credential
REJECTED = "TEST_CORRECTION_REJECTED"  # g0:allow:secrets #366 public event enum, not a credential


@pytest.fixture
def env(tmp_path):
    mod = _controller()
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n")
    base = _init_git_repo(repo)
    db = tmp_path / ".apipe" / "artifacts" / "pipeline-v2" / "controller.db"
    db.parent.mkdir(parents=True)
    ctrl = mod.Controller(db, supervisor=ATTESTING)
    state = ctrl.create_feature("f", repository=TEST_REPO, worktree_path=str(repo), branch="main", base_sha=base,
                                idempotency_key="create")
    contract = _sample_contract()
    ctrl.approve_contract("f", contract=contract, approver="planner", expected_revision=state["revision"],
                          idempotency_key="approve")
    (repo / "tests" / "test_a.py").write_text(SKIP.format(n="a"))
    subprocess.check_call(["git", "commit", "-qam", "worker"], cwd=repo)

    class E:
        pass
    e = E()
    e.mod, e.ctrl, e.repo, e.base, e.db, e.root = mod, ctrl, repo, base, db, tmp_path
    e.contract_hash = _contract_hash(contract)
    e.diff_hash = tc.correction_diff_hash(repo, base, PATHS)
    return e


def _cli(env, capsys, *argv):
    capsys.readouterr()
    rc = controller_cli_main(["--db", str(env.db), "--repo", str(env.root), *argv])
    out = capsys.readouterr()
    return rc, (json.loads(out.out) if out.out.strip() else None), (json.loads(out.err) if out.err.strip() else None)


def _request(env, capsys, requester="w"):
    return _cli(env, capsys, "request-test-correction", "--feature", "f", "--requester", requester,
                "--reason", "test is wrong", "--path", PATHS[0], "--diff-hash", env.diff_hash)


def _approve(env, capsys, cid, approver):
    return _cli(env, capsys, "approve-test-correction", "--feature", "f", "--correction-id", str(cid),
                "--approver", approver, "--diff-hash", env.diff_hash, "--contract-hash", env.contract_hash)


def _types(env):
    return [e["event_type"] for e in env.ctrl.list_events("f") if e["event_type"].startswith("TEST_CORRECTION_")]


def test_cli_request_then_independent_approve_journals_both(env, capsys):
    rc, out, _ = _request(env, capsys)
    assert rc == 0 and out["status"] == "REQUESTED"
    rc, out, _ = _approve(env, capsys, out["correction_id"], "reviewer")
    assert rc == 0 and out["status"] == "APPROVED" and out["approver"] == "reviewer"
    assert _types(env) == [REQUESTED, APPROVED]
    assert env.ctrl.verify_journal_replay("f")


def test_events_show_in_board_history(env, capsys):
    cid = _request(env, capsys)[1]["correction_id"]
    _approve(env, capsys, cid, "reviewer")
    rows = [local_board.board_event(e) for e in env.ctrl.list_events("f")
            if e["event_type"].startswith("TEST_CORRECTION_")]
    assert [r["event_type"] for r in rows] == [REQUESTED, APPROVED]
    assert [r["actor_role"] for r in rows] == ["w", "reviewer"]


def test_cli_self_approval_refused_and_not_journaled(env, capsys):
    cid = _request(env, capsys)[1]["correction_id"]
    rc, out, err = _approve(env, capsys, cid, "W")
    assert rc == 1 and out is None and err["error"]["code"] == "self_approval_refused"
    assert _types(env) == [REQUESTED]


def test_cli_request_without_diff_hash_uses_current_diff(env, capsys):
    rc, out, _ = _cli(env, capsys, "request-test-correction", "--feature", "f", "--requester", "w",
                      "--reason", "r", "--path", PATHS[0])
    assert rc == 0 and out["diff_hash"] == env.diff_hash


def test_cli_stale_request_refused_and_not_journaled(env, capsys):
    rc, _, err = _cli(env, capsys, "request-test-correction", "--feature", "f", "--requester", "w", "--reason", "r",
                      "--path", PATHS[0], "--diff-hash", "0" * 64)
    assert rc == 1 and err["error"]["code"] == "stale_test_correction"
    assert _types(env) == []


def test_cli_reject_is_journaled_and_correction_is_no_longer_open(env, capsys):
    cid = _request(env, capsys)[1]["correction_id"]
    rc, out, _ = _cli(env, capsys, "reject-test-correction", "--feature", "f", "--correction-id", str(cid),
                      "--decider", "reviewer", "--reason", "the test is right")
    assert rc == 0 and out["status"] == "REJECTED"
    assert _types(env) == [REQUESTED, REJECTED]
    rc, out, _ = _cli(env, capsys, "list-test-corrections", "--feature", "f", "--open")
    assert rc == 0 and out["corrections"] == []
    rc, _, err = _approve(env, capsys, cid, "reviewer-2")  # a rejected request cannot be approved
    assert rc == 1 and err["error"]["code"] == "correction_not_pending"


def test_cli_reject_unknown_correction_refused(env, capsys):
    rc, _, err = _cli(env, capsys, "reject-test-correction", "--feature", "f", "--correction-id", "99",
                      "--decider", "reviewer", "--reason", "x")
    assert rc == 1 and err["error"]["code"] == "correction_not_pending"
    assert _types(env) == []


def test_cli_list_is_read_only_and_filters_by_feature(env, capsys):
    cid = _request(env, capsys)[1]["correction_id"]
    before = env.ctrl.list_events("f")
    rc, out, _ = _cli(env, capsys, "list-test-corrections", "--feature", "f")
    assert rc == 0
    assert [(c["correction_id"], c["status"], c["requester"]) for c in out["corrections"]] == [(cid, "REQUESTED", "w")]
    assert out["corrections"][0]["paths"] == PATHS
    assert env.ctrl.list_events("f") == before
    rc, out, _ = _cli(env, capsys, "list-test-corrections", "--feature", "other")
    assert rc == 1  # unknown feature is refused, not an empty list


def test_mcp_lists_open_corrections(env, capsys):
    cid = _request(env, capsys)[1]["correction_id"]
    envelope = mcp_server.call_tool("test_corrections_list", {"repo": str(env.root), "feature": "f"})
    assert [(c["correction_id"], c["status"]) for c in envelope["results"]] == [(cid, "REQUESTED")]
    _approve(env, capsys, cid, "reviewer")
    envelope = mcp_server.call_tool("test_corrections_list", {"repo": str(env.root), "feature": "f"})
    assert envelope["results"] == []


def test_mcp_refuses_missing_database_and_outside_paths(env, tmp_path):
    other = tmp_path / "empty"
    other.mkdir()
    with pytest.raises(mcp_server.ToolError):
        mcp_server.call_tool("test_corrections_list", {"repo": str(other), "feature": "f"})
    with pytest.raises(mcp_server.ToolError):
        mcp_server.call_tool("test_corrections_list", {"repo": str(env.root), "feature": "f", "db": "/etc/passwd"})
    with pytest.raises(mcp_server.ToolError):
        mcp_server.call_tool("test_corrections_list", {"repo": str(env.root)})
