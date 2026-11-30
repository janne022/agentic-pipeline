from __future__ import annotations

import subprocess
import sys

import pytest

from agentic_pipeline.protected_set import detect_weakening, diff_findings
from test_controller import ATTESTING, TEST_REPO, _controller, _init_git_repo, _sample_contract


def _d(path: str, removed=(), added=(), deleted=False) -> str:
    head = f"diff --git a/{path} b/{path}\n"
    if deleted:
        return head + "deleted file mode 100644\n--- a/" + path + "\n+++ /dev/null\n" + "".join(f"-{x}\n" for x in removed)
    return head + f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n" + "".join(f"-{x}\n" for x in removed) + "".join(f"+{x}\n" for x in added)


def _modes(diff: str) -> set[str]:
    return {f.mode for f in detect_weakening(diff)}


@pytest.mark.parametrize("line", ["@pytest.mark." + "skip(reason='x')", "@pytest.mark." + "skipif(True, reason='x')",
                                  "@pytest.mark." + "xfail", "    pytest.skip('later')", "it.skip('a', () => {})",
                                  "xit('a', () => {})"])
def test_added_skip_markers(line):
    assert _modes(_d("tests/test_a.py", added=[line])) == {"skip_marker_added"}


@pytest.mark.parametrize("line", ["it.only('a', () => {})", "describe.only('s', () => {})"])
def test_added_only_markers(line):
    assert _modes(_d("web/a.test.ts", added=[line])) == {"only_marker_added"}


def test_deleted_assertion():
    assert _modes(_d("tests/test_a.py", removed=["    assert x == 1", "    assert y"], added=["    assert x == 1"])) == {"deleted_assertion"}


def test_deleted_test_function_and_file():
    assert _modes(_d("tests/test_a.py", removed=["def test_one():"])) == {"deleted_test"}
    assert _modes(_d("tests/test_a.py", removed=["def test_one():"], deleted=True)) == {"deleted_protected_file"}


def test_narrowed_case_ids():
    d = _d("contracts/m.json", removed=['  "case_ids": ["a;1", "b;2"]'], added=['  "case_ids": ["a;1"]'])
    f = detect_weakening(d)
    assert [(x.mode, x.detail) for x in f] == [("narrowed_case_ids", "b;2")]


def test_changed_threshold():
    d = _d("tests/test_perf.py", removed=["    assert elapsed < 5"], added=["    assert elapsed < 50"])
    assert _modes(d) == {"changed_threshold"}


def test_explicit_protected_path_is_covered():
    d = _d("scripts/verify-p1.py", added=["@pytest.mark." + "skip"])
    assert detect_weakening(d) == []
    assert detect_weakening(d, ["scripts/verify-p1.py"])


def test_benign_changes_allowed():
    new_test = _d("tests/test_new.py", added=["def test_new():", "    assert 1 + 1 == 2"])
    refactor = _d("tests/test_a.py", removed=["    assert a == 1"], added=["    assert a == 1, 'msg'"])
    unprotected = _d("src/app.py", removed=["    assert x", "def test_helper():"], added=["@pytest.mark." + "skip"])
    assert detect_weakening(new_test + refactor + unprotected) == []


def _git(repo, *a):
    subprocess.run(["git", *a], cwd=repo, check=True)


def test_diff_findings_reads_git(tmp_path):
    base = _init_git_repo(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "t")
    mid = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
    (tmp_path / "tests" / "test_a.py").write_text("import pytest\n@pytest.mark." + "skip\ndef test_a():\n    assert 1\n")
    _git(tmp_path, "commit", "-qam", "weaken")
    assert [f.mode for f in diff_findings(tmp_path, mid)] == ["skip_marker_added"]


def test_controller_refuses_weakened_worker_output(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n")
    base = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    state = ctrl.create_feature("feat-ps", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=base, idempotency_key="create")
    state = ctrl.approve_contract("feat-ps", contract=_sample_contract(), approver="planner",
                                  expected_revision=state["revision"], idempotency_key="approve")
    leased = ctrl.acquire_lease("feat-ps", "M1", worker_id="w", run_id="r",
                                expected_revision=state["revision"], idempotency_key="lease")
    (repo / "tests" / "test_a.py").write_text("import pytest\n@pytest.mark." + "skip\ndef test_a():\n    assert 1\n")
    _git(repo, "commit", "-qam", "worker")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    before = ctrl.get_feature("feat-ps")
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl.request_milestone_verification("feat-ps", "M1", lease_id=leased["lease"]["lease_id"], head_sha=head,
                                            summary="ready", expected_revision=leased["state"]["revision"],
                                            idempotency_key="request")
    assert exc.value.code == "protected_set_weakened"
    # refused before any write: same revision, lease still active, milestone not VERIFYING
    after = ctrl.get_feature("feat-ps")
    assert after["revision"] == before["revision"]
    assert after["milestones"] == before["milestones"]
    assert after["head_sha"] == before["head_sha"]


def test_controller_still_refuses_weakening_committed_after_request(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n")
    base = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    state = ctrl.create_feature("feat-ps", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=base, idempotency_key="create")
    state = ctrl.approve_contract("feat-ps", contract=_sample_contract(), approver="planner",
                                  expected_revision=state["revision"], idempotency_key="approve")
    leased = ctrl.acquire_lease("feat-ps", "M1", worker_id="w", run_id="r",
                                expected_revision=state["revision"], idempotency_key="lease")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    released = ctrl.request_milestone_verification("feat-ps", "M1", lease_id=leased["lease"]["lease_id"], head_sha=head,
                                                   summary="ready", expected_revision=leased["state"]["revision"],
                                                   idempotency_key="request")
    (repo / "tests" / "test_a.py").write_text("import pytest\n@pytest.mark." + "skip\ndef test_a():\n    assert 1\n")
    _git(repo, "commit", "-qam", "late weaken")
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl.run_independent_milestone_verification(
            "feat-ps", "M1", command_argv=[sys.executable, "-c", "pass"], case_ids=["public-page;renders"],
            layer="unit", environment="python-unit", expected_revision=released["revision"], idempotency_key="v")
    assert exc.value.code in {"protected_set_weakened", "stale_verification_head"}


def test_request_defers_when_the_diff_cannot_be_computed(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    state = ctrl.create_feature("feat-ps", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha="a" * 40, idempotency_key="create")  # placeholder base: git diff fails
    state = ctrl.approve_contract("feat-ps", contract=_sample_contract(), approver="planner",
                                  expected_revision=state["revision"], idempotency_key="approve")
    leased = ctrl.acquire_lease("feat-ps", "M1", worker_id="w", run_id="r",
                                expected_revision=state["revision"], idempotency_key="lease")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    released = ctrl.request_milestone_verification("feat-ps", "M1", lease_id=leased["lease"]["lease_id"], head_sha=head,
                                                   summary="ready", expected_revision=leased["state"]["revision"],
                                                   idempotency_key="request")
    assert released["milestones"]["M1"]["state"] == "VERIFYING"
    with pytest.raises(subprocess.CalledProcessError):  # verification does not defer: the check still runs there
        ctrl.run_independent_milestone_verification(
            "feat-ps", "M1", command_argv=[sys.executable, "-c", "pass"], case_ids=["public-page;renders"],
            layer="unit", environment="python-unit", expected_revision=released["revision"], idempotency_key="v")


MUST_FIRE = [
    ("    assert x == pytest.approx(1.0, rel=0.01)", "    assert x == pytest.approx(1.0, rel=0.5)"),
    ("@pytest.mark.timeout(60)", "@pytest.mark.timeout(600)"),
    ("    assert ratio >= 0.8", "    assert ratio >= 0.5"),
    ("    MAX_RETRIES = 3", "    MAX_RETRIES = 30"),
    ("min_coverage: 80", "min_coverage: 10"),
    ('  "threshold": 0.9', '  "threshold": 0.5'),
    ("    retries(3)", "    retries(30)"),
    ("    assert abs(a - b) < tol(2)", "    assert abs(a - b) < tol(20)"),
]
MUST_NOT_FIRE = [
    ("    # min is 5", "    # min is 6"),
    ("    assert x < 5  # was 3", "    assert x < 5  # was 4"),
    ("    x = make(3)", "    x = make(4)"),
]


@pytest.mark.parametrize("old,new", MUST_FIRE)
def test_threshold_rule_keeps_every_real_change(old, new):
    assert _modes(_d("tests/test_perf.py", removed=[old], added=[new])) == {"changed_threshold"}


@pytest.mark.parametrize("old,new", MUST_NOT_FIRE)
def test_threshold_rule_ignores_comment_and_plain_numbers(old, new):
    assert detect_weakening(_d("tests/test_perf.py", removed=[old], added=[new])) == []


def test_comment_edit_with_number_is_not_a_threshold_change():
    d = _d("tests/test_perf.py", removed=["    # allow 5 retries"], added=["    # allow 6 retries"])
    assert detect_weakening(d) == []
    d = _d("tests/test_perf.py", removed=["    assert elapsed < 5  # was 3"], added=["    assert elapsed < 5  # was 4"])
    assert detect_weakening(d) == []


@pytest.mark.parametrize("old,new", [("    assert cov >= 0.8", "    assert cov >= 0.5"),
                                     ("    MAX_RETRIES = 3", "    MAX_RETRIES = 30"),
                                     ('  "coverage_min": 80', '  "coverage_min": 10')])
def test_real_threshold_changes_still_fire(old, new):
    assert _modes(_d("tests/test_perf.py", removed=[old], added=[new])) == {"changed_threshold"}


def test_unrelated_numeric_edit_is_not_a_threshold_change():
    d = _d("tests/test_a.py", removed=["    x = make(3)"], added=["    x = make(4)"])
    assert detect_weakening(d) == []


def _commit_all(repo, msg):
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", msg)


def test_new_test_file_with_markers_is_allowed(tmp_path):
    base = _init_git_repo(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_new.py").write_text("import pytest\n@pytest.mark." + "skipif(True, reason='win')\n"
                                                    "@pytest.mark." + "xfail\ndef test_n():\n    assert 1\n")
    (tmp_path / "web.test.ts").write_text("it.only('a', () => {})\n")
    _commit_all(tmp_path, "new")
    assert diff_findings(tmp_path, base) == []


def test_existing_protected_file_gets_skipif(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n")
    _init_git_repo(tmp_path)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
    (tmp_path / "tests" / "test_a.py").write_text("import pytest\n@pytest.mark." + "skipif(True, reason='x')\ndef test_a():\n    assert 1\n")
    _commit_all(tmp_path, "weaken")
    assert [f.mode for f in diff_findings(tmp_path, base)] == ["skip_marker_added"]


def test_rename_of_protected_file_is_a_finding(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n")
    _init_git_repo(tmp_path)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
    _git(tmp_path, "mv", "tests/test_a.py", "misc_a.py")
    _commit_all(tmp_path, "rename")
    assert [f.mode for f in diff_findings(tmp_path, base)] == ["deleted_protected_file"]


def test_option_like_base_is_refused(tmp_path):
    with pytest.raises(ValueError):
        diff_findings(tmp_path, "--output=x")


def test_frozen_baseline_path_is_never_exempt_as_added():
    diff = _d("tests/test_x.py", added=["@pytest.mark." + "skip"])
    assert detect_weakening(diff, new_files=["tests/test_x.py"]) == []
    assert _modes_of(detect_weakening(diff, protected=["tests/test_x.py"], new_files=["tests/test_x.py"])) == {"skip_marker_added"}


def _modes_of(findings):
    return {f.mode for f in findings}


@pytest.mark.parametrize("raw", [b"tests/test_nl\nx.py", b"tests/test_\xff.py", b'tests/test_"q".py'])
def test_odd_filenames_are_not_silently_allowed(tmp_path, raw):
    import os
    name = os.fsdecode(raw)
    base_file = tmp_path / name
    try:
        base_file.parent.mkdir()
        base_file.write_bytes(b"def test_a():\n    assert 1\n")
    except (OSError, ValueError):
        pytest.skip("filesystem cannot hold this name")
    _init_git_repo(tmp_path)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
    base_file.write_bytes(b"import pytest\n@pytest.mark." + b"skip\ndef test_a():\n    assert 1\n")
    _commit_all(tmp_path, "weaken")
    assert diff_findings(tmp_path, base), "weakening a protected file with an unusual name must be reported"
