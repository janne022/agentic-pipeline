"""Every git read of the controller's checks sees the real commits (#572)."""
from __future__ import annotations

import subprocess

import pytest

from agentic_pipeline._controller_base import _git_source_is_current, read_repair_change
from agentic_pipeline._controller_git import GIT_PREFIX, git_env, run_git
from agentic_pipeline.protected_set import diff_findings
from agentic_pipeline.test_correction import correction_diff_hash
from repair_repo import commit_change, git, head, init_repo

TEST_FILE = "tests/test_a.py"
STRONG = "def test_a():\n    assert compute() == 1\n    assert other() == 2\n"
WEAK = "def test_a():\n    assert compute() == 1\n"


def weakened(tmp_path):
    repo = tmp_path / "wt"
    base = init_repo(repo, {TEST_FILE: STRONG, "src.py": "x = 1\n"})
    new = commit_change(repo, {TEST_FILE: WEAK})
    return repo, base, new


def side_commit(repo, parent, changes):
    here = head(repo)
    git(repo, "checkout", "-q", "--detach", parent)
    sha = commit_change(repo, changes)
    git(repo, "checkout", "-q", "--detach", here)
    return sha


def modes(findings):
    return {f.mode for f in findings}


# --- the environment of a call -------------------------------------------------------------------------------------

def test_env_drops_redirecting_variables_and_keeps_configuration(monkeypatch):
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_REPLACE_REF_BASE", "GIT_SHALLOW_FILE",  # g0:allow:secrets git variable names, not credentials
                 "GIT_EXTERNAL_DIFF", "GIT_DIFF_OPTS", "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS",
                 "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS", "GIT_CEILING_DIRECTORIES", "GIT_ATTR_SOURCE",  # g0:allow:secrets git variable names, not credentials
                 "GIT_CONFIG_PARAMETERS", "GIT_GRAFT_FILE"):  # g0:allow:secrets git variable names, not credentials
        monkeypatch.setenv(name, "x")
    for name in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_GLOBAL",
                 "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(name, "kept")
    env = git_env()
    assert {k for k in env if k.upper().startswith("GIT_")} == {
        "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
        "GIT_GRAFT_FILE"}
    assert env["GIT_GRAFT_FILE"] != "x" and GIT_PREFIX == ("--no-replace-objects",)


# --- protected tests: weakening is found in the real commits ----------------------------------------------------------

def test_weakening_is_found_without_a_replace_ref(tmp_path):
    repo, base, _new = weakened(tmp_path)
    assert "deleted_assertion" in modes(diff_findings(repo, base, [TEST_FILE]))


def test_replaced_head_does_not_hide_a_weakened_test(tmp_path):
    repo, base, new = weakened(tmp_path)
    git(repo, "replace", new, side_commit(repo, base, {"src.py": "x = 2\n"}))
    assert "deleted_assertion" in modes(diff_findings(repo, base, [TEST_FILE]))


def test_replaced_base_does_not_hide_a_weakened_test(tmp_path):
    repo, base, new = weakened(tmp_path)
    git(repo, "replace", base, new)  # through the ref the base already holds the weak test
    assert "deleted_assertion" in modes(diff_findings(repo, base, [TEST_FILE]))


def test_inherited_git_dir_and_index_do_not_hide_a_weakened_test(tmp_path, monkeypatch):
    repo, base, _new = weakened(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    init_repo(elsewhere, {"x": "x\n"})
    monkeypatch.setenv("GIT_DIR", str(elsewhere / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "no-such-index"))
    assert "deleted_assertion" in modes(diff_findings(repo, base, [TEST_FILE]))


def test_unreadable_git_still_raises_and_is_no_finding(tmp_path):
    repo, _base, _new = weakened(tmp_path)
    with pytest.raises(subprocess.CalledProcessError):
        diff_findings(repo, "0" * 40, [TEST_FILE])


# --- source current ---------------------------------------------------------------------------------------------------

def test_replaced_head_does_not_make_a_changed_source_current(tmp_path):
    repo = tmp_path / "wt"
    base = init_repo(repo, {"a.txt": "committed\n"})
    # The worktree and the index hold "edited"; the real head holds "committed"; a replacement holds "edited".
    (repo / "a.txt").write_text("edited\n", encoding="utf-8", newline="\n")
    git(repo, "add", "a.txt")
    fake = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit-tree",
                           git(repo, "write-tree"), "-m", "fake"], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()
    git(repo, "replace", base, fake)
    assert _git_source_is_current(repo, base) is False


def test_clean_source_is_current(tmp_path):
    repo = tmp_path / "wt"
    base = init_repo(repo, {"a.txt": "committed\n"})
    assert _git_source_is_current(repo, base) is True
    (repo / "a.txt").write_text("edited\n", encoding="utf-8", newline="\n")
    assert _git_source_is_current(repo, base) is False


def test_inherited_git_dir_does_not_make_a_changed_source_current(tmp_path, monkeypatch):
    repo = tmp_path / "wt"
    init_repo(repo, {"a.txt": "committed\n"})
    (repo / "a.txt").write_text("edited\n", encoding="utf-8", newline="\n")
    elsewhere = tmp_path / "elsewhere"
    other_head = init_repo(elsewhere, {"a.txt": "edited\n"})  # clean as seen from a worktree holding "edited"
    monkeypatch.setenv("GIT_DIR", str(elsewhere / ".git"))
    assert _git_source_is_current(repo, other_head) is False


def test_inherited_index_file_does_not_make_a_clean_source_not_current(tmp_path, monkeypatch):
    repo = tmp_path / "wt"
    base = init_repo(repo, {"a.txt": "committed\n"})
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "no-such-index"))
    assert _git_source_is_current(repo, base) is True


# --- correction hash ----------------------------------------------------------------------------------------------------

def test_correction_hash_of_an_ordinary_change_is_the_recorded_value(tmp_path):
    repo = tmp_path / "wt"
    base = init_repo(repo, {TEST_FILE: STRONG})
    commit_change(repo, {TEST_FILE: WEAK})
    # The value recorded by the code before #572 for this change (blob ids depend only on the content).
    assert correction_diff_hash(repo, base, [TEST_FILE]) == FIXED_CORRECTION_HASH


FIXED_CORRECTION_HASH = "4984871a20561dc1ed79c7a170151986637296724e7f28c4b93a35f410c619e3"  # g0:allow:secrets sha256 of a diff, not a credential


def test_correction_hash_reads_the_real_commits(tmp_path, monkeypatch):
    repo, base, new = weakened(tmp_path)
    plain = correction_diff_hash(repo, base, [TEST_FILE])
    git(repo, "replace", new, side_commit(repo, base, {"src.py": "x = 2\n"}))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "no-such-index"))
    assert correction_diff_hash(repo, base, [TEST_FILE]) == plain


# --- the hash of a repair does not depend on attributes or settings ---------------------------------------------------------

BODY = "def foo():\n" + "".join(f"    line {i}\n" for i in range(30))


def repair_scenario(root, attributes="", settings=(), monkeypatch=None, env=None):
    repo = root / "wt"
    old = init_repo(repo, {"a.txt": BODY, "c.bin": b"\x00\x01\x02\n"})
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text(attributes, encoding="utf-8")
    for key, value in settings:
        git(repo, "config", key, value)
    new = commit_change(repo, {"a.txt": BODY.replace("line 20\n", "changed\n"), "c.bin": b"\x00\x09\x02\n"})
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    return read_repair_change(repo, old, new, ["a.txt", "c.bin"])


VARIANTS = {
    "minus-diff": ("* -diff\n", ()),
    "binary": ("* binary\n", ()),
    "driver": ("*.txt diff=custom\n", (("diff.custom.xfuncname", "^    (line 1.*)$"),)),
    "text-eol": ("* text eol=crlf\n", ()),
    "driver-binary": ("* diff=custom\n", (("diff.custom.binary", "true"), ("diff.custom.textconv", "false"))),
}


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_repair_hash_does_not_depend_on_attributes(tmp_path, name):
    attributes, settings = VARIANTS[name]
    plain = repair_scenario(tmp_path / "plain")
    odd = repair_scenario(tmp_path / "odd", attributes, settings)
    assert plain == odd


def test_repair_hash_does_not_depend_on_configuration_from_the_environment(tmp_path, monkeypatch):
    plain = repair_scenario(tmp_path / "plain")
    attributes_file = tmp_path / "global-attributes"
    attributes_file.write_text("* -diff\n", encoding="utf-8")
    odd = repair_scenario(tmp_path / "odd", monkeypatch=monkeypatch, env={
        "GIT_CONFIG_COUNT": "3", "GIT_CONFIG_KEY_0": "core.attributesFile",
        "GIT_CONFIG_VALUE_0": attributes_file.as_posix(), "GIT_CONFIG_KEY_1": "diff.algorithm",
        "GIT_CONFIG_VALUE_1": "patience", "GIT_CONFIG_KEY_2": "diff.noprefix", "GIT_CONFIG_VALUE_2": "true"})
    assert plain == odd


# --- supported setups ---------------------------------------------------------------------------------------------------

def nested(tmp_path):
    repo = tmp_path / "root"
    old = init_repo(repo, {"sub/a.txt": "a\n", "b.txt": "b\n"})
    new = commit_change(repo, {"sub/a.txt": "a2\n", "b.txt": "b2\n"})
    return repo, repo / "sub", old, new


def test_worktree_in_a_sub_directory_of_a_repository_is_accepted(tmp_path):
    repo, sub, old, new = nested(tmp_path)
    paths, _digest = read_repair_change(sub, old, new, ["b.txt", "sub/a.txt"])  # relative to the repository root
    assert paths == ["b.txt", "sub/a.txt"]
    assert _git_source_is_current(sub, new) is True


def test_safe_directory_from_the_environment_keeps_working(tmp_path, monkeypatch):
    repo, _sub, old, new = nested(tmp_path)
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")  # g0:allow:secrets git test variable, not a credential
    if run_git(repo, ["rev-parse", "HEAD"]).returncode == 0:
        pytest.skip("this git does not refuse a repository of another owner")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "safe.directory")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "*")
    assert read_repair_change(repo, old, new, ["b.txt", "sub/a.txt"])[0] == ["b.txt", "sub/a.txt"]
    assert _git_source_is_current(repo, new) is True
