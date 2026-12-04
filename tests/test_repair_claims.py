"""``record_repair`` checks what a repair really changed (#384, item 158.1.2)."""
from __future__ import annotations

import hashlib
import json
import subprocess

import pytest

from agentic_pipeline.ci_admission import CIAdmissionAuthority
from agentic_pipeline.controller import Controller, ControllerError
from repair_repo import commit_change, git, head, init_repo

DEFECT = {"defect_id": "D1", "description": "broken"}


def make(tmp_path, files=None):
    """A feature in QA_DEFECTS whose worktree is a real repository at the feature head."""
    repo = tmp_path / "wt"
    old = init_repo(repo, files or {"a.txt": "a\n", "b.txt": "b\n"})
    ctrl = Controller(tmp_path / "controller.db", ci_admission_authority=CIAdmissionAuthority())
    ctrl.create_feature("feature", repository="example/repo", worktree_path=str(repo), branch="feature",
                        base_sha=old, idempotency_key="create")
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET pr_number = 1, head_sha = ? WHERE feature_id = 'feature'", (old,))
        conn.execute("UPDATE features SET feature_state = 'QA_READY', qa_state = 'ELIGIBLE', "
                     "ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    ctrl.record_review_verdict("feature", head_sha=old, verdict="DEFECTS_FOUND", reviewer="reviewer",
                               defects=[DEFECT], idempotency_key="defect")
    return ctrl, repo, old


def repair(ctrl, old, new, paths, key="repair", **extra):
    return ctrl.record_repair("feature", old_head_sha=old, new_head_sha=new, repair_diff="a description",
                              affected_paths=paths, cited_defects=["D1"], idempotency_key=key, **extra)


def snapshot(ctrl):
    with ctrl._connect() as conn:
        rows = {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2")]
                for t in ("features", "journal_events", "evidence_records", "milestones", "idempotency_keys")
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (t,)).fetchone()}
    return rows


def refused(ctrl, old, new, paths, code, key="repair"):
    before = snapshot(ctrl)
    with pytest.raises(ControllerError) as exc:
        repair(ctrl, old, new, paths, key)
    assert exc.value.code == code
    assert exc.value.category == "ACCEPTANCE_GAP" and exc.value.retryable is False
    assert snapshot(ctrl) == before  # feature row, journal, evidence and milestones are untouched
    return exc.value


def test_repair_that_declares_one_of_two_changed_files_is_refused(tmp_path):
    ctrl, repo, old = make(tmp_path)
    new = commit_change(repo, {"a.txt": "a2\n", "b.txt": "b2\n"})
    err = refused(ctrl, old, new, ["a.txt"], "repair_paths_mismatch")
    assert "b.txt" in str(err.expected_schema)  # names the undeclared path
    # a claim that names an unchanged path is refused too, and the error says which
    err = refused(ctrl, old, new, ["a.txt", "b.txt", "c.txt"], "repair_paths_mismatch")
    assert "declared but not changed: [\"c.txt\"]" in err.expected_schema


def test_mismatch_lists_are_bounded(tmp_path):
    ctrl, repo, old = make(tmp_path)
    new = commit_change(repo, {f"f{i:02d}.txt": "x\n" for i in range(25)})
    err = refused(ctrl, old, new, ["a.txt"], "repair_paths_mismatch")
    assert "and 15 more" in err.expected_schema and "f24.txt" not in err.expected_schema


def test_unknown_commit_is_refused(tmp_path):
    ctrl, repo, old = make(tmp_path)
    refused(ctrl, old, "b" * 40, ["a.txt"], "repair_commits_unreadable")


def test_missing_repository_is_refused_without_fallback(tmp_path):
    ctrl, repo, old = make(tmp_path)
    new = commit_change(repo, {"a.txt": "a2\n"})
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET canonical_worktree = ? WHERE feature_id = 'feature'",
                     (str(tmp_path / "nowhere"),))
    refused(ctrl, old, new, ["a.txt"], "repair_commits_unreadable")


def test_new_head_that_is_not_a_descendant_is_refused(tmp_path):
    ctrl, repo, old = make(tmp_path)
    git(repo, "checkout", "-q", "--orphan", "unrelated")  # a commit that does not descend from the old head
    git(repo, "rm", "-rf", "-q", ".")
    unrelated = commit_change(repo, {"z.txt": "z\n"})
    refused(ctrl, old, unrelated, ["a.txt", "b.txt", "z.txt"], "repair_not_descendant")


def test_empty_change_is_refused(tmp_path):
    ctrl, repo, old = make(tmp_path)
    new = commit_change(repo, {})  # a commit with the same tree
    assert new != old
    refused(ctrl, old, new, ["a.txt"], "repair_change_empty")


@pytest.mark.parametrize("paths", [
    ["a.txt", "a.txt"], ["./a.txt"], ["dir\\a.txt"], ["/a.txt"], ["C:/a.txt"], ["../a.txt"], ["d//a.txt"],
    ["a.txt/"], [""], [3],
])
def test_malformed_claims_are_refused_not_normalised(tmp_path, paths):
    ctrl, repo, old = make(tmp_path)
    new = commit_change(repo, {"a.txt": "a2\n"})
    refused_code = "invalid_affected_paths"
    before = snapshot(ctrl)
    with pytest.raises(ControllerError) as exc:
        repair(ctrl, old, new, paths)
    assert exc.value.code == refused_code
    assert snapshot(ctrl) == before


def test_existing_refusals_keep_their_precedence_over_the_git_check(tmp_path):
    ctrl, repo, old = make(tmp_path)
    new = commit_change(repo, {"a.txt": "a2\n"})
    with pytest.raises(ControllerError) as exc:  # unknown defect, unreadable commit: the defect is reported
        ctrl.record_repair("feature", old_head_sha=old, new_head_sha="c" * 40, repair_diff="d",
                           affected_paths=["zzz"], cited_defects=["invented"], idempotency_key="k")
    assert exc.value.code == "unknown_repair_defect"
    with pytest.raises(ControllerError) as exc:
        repair(ctrl, new, new, ["a.txt"])
    assert exc.value.code == "invalid_repair_heads"


def test_accepted_repair_records_real_paths_and_diff_hash(tmp_path):
    ctrl, repo, old = make(tmp_path)
    new = commit_change(repo, {"a.txt": "a2\n", "b.txt": "b2\n"})
    real = subprocess.run(["git", "diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color",
                           "--src-prefix=a/", "--dst-prefix=b/", "--binary", "--full-index", old, new, "--"],
                          cwd=repo, check=True, capture_output=True).stdout
    out = repair(ctrl, old, new, ["b.txt", "a.txt"])
    assert out["affected_paths"] == ["a.txt", "b.txt"]
    assert out["diff_sha256"] == hashlib.sha256(real).hexdigest()
    assert out["old_head_sha"] == old and out["new_head_sha"] == new and out["cited_defects"] == ["D1"]
    event = [e for e in ctrl.list_events("feature") if e["event_type"] == "REPAIR_RECORDED"][-1]
    assert event["details"]["affected_paths"] == ["a.txt", "b.txt"]
    assert event["details"]["diff_sha256"] == out["diff_sha256"]
    assert json.loads(json.dumps(event["details"]))["diff_sha256"] == out["diff_sha256"]


def test_description_is_free_text_but_still_required(tmp_path):
    ctrl, repo, old = make(tmp_path)
    new = commit_change(repo, {"a.txt": "a2\n"})
    with pytest.raises(ControllerError) as exc:
        ctrl.record_repair("feature", old_head_sha=old, new_head_sha=new, repair_diff="  ",
                           affected_paths=["a.txt"], cited_defects=["D1"], idempotency_key="k")
    assert exc.value.code == "invalid_repair_diff"


@pytest.mark.parametrize("name,before,change", [
    ("rename", {"old name.txt": "same\n" * 20}, {"old name.txt": None, "new name.txt": "same\n" * 20}),
    ("deletion", {"gone.txt": "x\n", "stay.txt": "y\n"}, {"gone.txt": None}),
    ("non-ascii", {"keep.txt": "k\n"}, {"d\u00e4r/\u00e5\u00e4\u00f6 \u2603.txt": "hej\n"}),
    ("space", {"keep.txt": "k\n"}, {"with space.txt": "x\n"}),
    ("binary", {"img.bin": b"\x00\x01\x02"}, {"img.bin": b"\x00\x01\x03\xff"}),
])
def test_special_changes_are_read_as_paths(tmp_path, name, before, change):
    ctrl, repo, old = make(tmp_path, before)
    new = commit_change(repo, change)
    paths = sorted(change)  # a rename is a deletion plus an addition: --no-renames lists both paths
    out = repair(ctrl, old, new, paths)
    assert out["affected_paths"] == paths
    assert len(out["diff_sha256"]) == 64


def test_binary_change_changes_the_diff_hash(tmp_path):
    ctrl, repo, old = make(tmp_path, {"img.bin": b"\x00\x01\x02"})
    first = commit_change(repo, {"img.bin": b"\x00\x01\x03"})
    second_ctrl, repo2, old2 = make(tmp_path / "two", {"img.bin": b"\x00\x01\x02"})
    other = commit_change(repo2, {"img.bin": b"\x00\x01\x04"})
    one = repair(ctrl, old, first, ["img.bin"])["diff_sha256"]
    two = repair(second_ctrl, old2, other, ["img.bin"])["diff_sha256"]
    assert one != two


def test_replay_after_the_worktree_moved_on_returns_the_cached_result(tmp_path):
    ctrl, repo, old = make(tmp_path)
    new = commit_change(repo, {"a.txt": "a2\n"})
    first = repair(ctrl, old, new, ["a.txt"])
    commit_change(repo, {"b.txt": "later\n"})  # the worktree moved on
    assert repair(ctrl, old, new, ["a.txt"]) == first
    git(repo, "reset", "-q", "--hard", old)  # and moved the branch back before the repair commit
    assert repair(ctrl, old, new, ["a.txt"]) == first


def test_protected_change_is_still_seen_by_the_later_weakening_check(tmp_path):
    """After a repair the feature head is the new commit; the weakening check diffs base_sha..HEAD of the
    worktree, so a protected file a repair changed is part of what it reads (requirement 6)."""
    from agentic_pipeline.protected_set import diff_findings
    ctrl, repo, old = make(tmp_path, {"test_x.py": "def test_x():\n    assert 1\n    assert 2\n"})
    new = commit_change(repo, {"test_x.py": "def test_x():\n    assert 1\n"})
    out = repair(ctrl, old, new, ["test_x.py"])
    assert out["affected_paths"] == ["test_x.py"]
    assert diff_findings(repo, old, ["test_x.py"])
    assert head(repo) == new
