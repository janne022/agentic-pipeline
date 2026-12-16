"""Tag pushes and ref deletions in the hook's push gates (#430).

The hook runs before the command does, so a tag created in the same command
does not exist yet; and a deletion sends no commits, so there is nothing to
diff. Real git runs only through ``subprocess.run([...])`` in tmp dirs.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import guard_adapter, guard_hook

PUSH = "git pu" + "sh"

# Fails when the diff the hook asks for cannot be obtained, like a real gate.
RUNNER = (
    "import os, subprocess, sys\n"
    "sys.exit(subprocess.run(['git', 'diff', '--quiet', os.environ['APIPE_DIFF_SOURCE']]).returncode"
    " and 1)\n"
)


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    top = tmp_path / "work"
    top.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(top)], check=True)
    gate = top / ".apipe" / "pipeline" / "run_gate.py"
    gate.parent.mkdir(parents=True)
    gate.write_text(RUNNER, encoding="utf-8")
    _git("add", "-A", cwd=top)
    _git("commit", "-q", "-m", "base", cwd=top)
    _git("remote", "add", "origin", str(origin), cwd=top)
    _git("push", "-q", "origin", "main", cwd=top)
    _git("fetch", "-q", "origin", cwd=top)
    return top


def _hook(command: str, cwd: Path, monkeypatch, capsys) -> tuple[int, str]:
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #146 env var name, not a credential
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(cwd))
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    code = guard_hook.main()
    return code, capsys.readouterr().err


def _no_gates(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("push_gate_failures must not run for a deletion")

    monkeypatch.setattr(guard_adapter, "push_gate_failures", boom)


def test_tag_at_an_ancestor_of_main_is_allowed(repo, monkeypatch, capsys):
    _git("commit", "-q", "--allow-empty", "-m", "next", cwd=repo)
    _git("push", "-q", "origin", "main", cwd=repo)
    _git("fetch", "-q", "origin", cwd=repo)
    _git("tag", "v1", "HEAD~1", cwd=repo)
    code, err = _hook(f"{PUSH} origin refs/tags/v1", repo, monkeypatch, capsys)
    assert (code, err) == (0, "")


def test_tag_that_does_not_exist_yet_is_one_clear_failure(repo, monkeypatch, capsys):
    code, err = _hook(f"{PUSH} origin refs/tags/v1", repo, monkeypatch, capsys)
    assert code == 2
    assert err.count("does not exist yet") == 1
    assert "'refs/tags/v1'" in err
    assert "no gate ran" not in err and "[secrets]" not in err


def test_unresolvable_source_returns_a_single_failure(repo):
    failures = guard_adapter.push_gate_failures(str(repo), "refs/tags/nope")
    assert failures == [
        "[push-gates] the pushed ref 'refs/tags/nope' does not exist yet; create it in a "
        "separate command first (the guard checks before the command runs), then push"]


@pytest.mark.parametrize("command", [
    f"{PUSH} origin nosuch:refs/heads/claude/$b",
    f"{PUSH} origin nosuch:refs/heads/claude/${{b}}",
    f"{PUSH} origin nosuch:refs/heads/claude/$(date)",
    f"{PUSH} origin nosuch:refs/heads/claude/`date`",
])
def test_a_variable_refspec_is_refused_before_the_source_is_checked(command, repo, monkeypatch, capsys):
    """Since #591 a non-literal refspec is refused up front, so the missing-source
    sentence for it (still in push_gate_failures) is no longer reached via the hook."""
    code, err = _hook(command, repo, monkeypatch, capsys)
    assert code == 2
    assert "not literal text" in err


# #591: a remote or refspec that is a substitution or variable can expand to
# main, HEAD:main or --all, so the push is refused whatever the text around it is.
NON_LITERAL = [
    f"{PUSH} origin `echo main`",
    f"{PUSH} origin HEAD:refs/heads/`echo main`",
    f"{PUSH} origin $(echo main)",
    f"{PUSH} origin \"$(echo HEAD:main)\"",
    f"{PUSH} origin <(echo main)",
    f"{PUSH} origin $B",
    f"{PUSH} origin \"$B\"",
    f"{PUSH} origin ${{B}}",
    f"{PUSH} origin HEAD:refs/heads/claude/$B",
    f"{PUSH} $R HEAD:refs/heads/x",
    f"{PUSH} \"$R\" HEAD:refs/heads/x",
    f"{PUSH} --repo=$R HEAD:refs/heads/x",
    f"{PUSH} -u origin $(git branch --show-current)",
    f"{PUSH} origin $b",
    f"{PUSH} origin $env:B",
    f"{PUSH} origin HEAD:refs/heads/$env:B",
    f"git -C . {PUSH[4:]} origin $B",
    f"echo hi; {PUSH} origin $B",
    f"bash -c '{PUSH} origin $B'",
    f"pwsh -Command \"{PUSH} origin $b\"",
]


@pytest.mark.parametrize("command", NON_LITERAL)
def test_a_non_literal_remote_or_refspec_is_refused(command, repo, monkeypatch, capsys):
    _no_gates(monkeypatch)
    code, err = _hook(command, repo, monkeypatch, capsys)
    assert code == 2
    assert "not literal text" in err
    assert "HEAD:refs/heads/<branch>" in err


# #691: expansions the shell does before git sees the words: brace expansion,
# PowerShell `@(...)`, globs and a leading `~`. None is valid in a literal ref
# name or used by any literal push in the repo's docs, so all are refused.
SHELL_EXPANSIONS = [
    f"{PUSH} origin {{main,x}}",
    f"{PUSH} origin HEAD:refs/heads/{{main,x}}",
    f"{PUSH} origin {{a..b}}",
    f"{PUSH} {{origin,x}} HEAD:refs/heads/x",
    f"{PUSH} origin @(Get-X)",
    f"{PUSH} origin HEAD:refs/heads/@(Get-X)",
    f"{PUSH} origin ma*",
    f"{PUSH} origin HEAD:refs/heads/ma?n",
    f"{PUSH} origin [m]ain",
    f"{PUSH} origin ~/x",
    f"{PUSH} ~/r HEAD:refs/heads/x",
    f"echo hi; {PUSH} origin {{main,x}}",
    f"bash -c '{PUSH} origin {{main,x}}'",
]


@pytest.mark.parametrize("command", SHELL_EXPANSIONS)
def test_a_shell_expansion_in_a_push_is_refused(command, repo, monkeypatch, capsys):
    _no_gates(monkeypatch)
    code, err = _hook(command, repo, monkeypatch, capsys)
    assert code == 2
    assert "not literal text" in err
    assert "HEAD:refs/heads/<branch>" in err


@pytest.mark.parametrize("command", [
    f"{PUSH} origin HEAD~1:refs/heads/claude/x",
    f"{PUSH} origin HEAD@{{upstream}}:refs/heads/claude/x",
    f"{PUSH} origin HEAD:refs/heads/claude/a-b_c.d",
])
def test_literal_refs_with_tilde_or_braces_are_not_widened(command, repo, monkeypatch, capsys):
    monkeypatch.setattr(guard_adapter, "push_gate_failures", lambda *a, **k: [])
    assert _hook(command, repo, monkeypatch, capsys) == (0, "")


@pytest.mark.parametrize("command", [
    f"{PUSH} origin HEAD:refs/heads/claude/x",
    f"{PUSH} -u origin HEAD:refs/heads/claude/x",
    f"{PUSH} --force-with-lease origin HEAD:refs/heads/claude/x",
    f"{PUSH} --force-with-lease=claude/x origin HEAD:refs/heads/claude/x",
    f"{PUSH} origin HEAD:refs/heads/claude/x 2>&1",
    "git commit -m 'note: run " + PUSH + " origin $B later'",
    "git commit -m \"run " + PUSH + " origin $B later\"",
])
def test_literal_pushes_and_messages_are_not_widened(command, repo, monkeypatch, capsys):
    monkeypatch.setattr(guard_adapter, "push_gate_failures", lambda *a, **k: [])
    code, err = _hook(command, repo, monkeypatch, capsys)
    assert (code, err) == (0, "")


def test_missing_literal_source_has_no_variable_sentence(repo, monkeypatch, capsys):
    code, err = _hook(f"{PUSH} origin nosuch:refs/heads/x", repo, monkeypatch, capsys)
    assert code == 2
    assert "does not exist yet" in err
    assert "shell variable or substitution" not in err


@pytest.mark.parametrize("command", [
    f"{PUSH} origin :refs/tags/old",
    f"{PUSH} --delete origin old",
    f"{PUSH} -d origin old",
    f"{PUSH} origin --delete refs/tags/old",
    f"{PUSH} origin :refs/tags/a :refs/tags/b",
    f"{PUSH} -q --delete origin old",
    f"{PUSH} --verbose -d origin old",
])
def test_deletions_skip_the_gates(command, repo, monkeypatch, capsys):
    assert guard_adapter.pushed_source(command) is None
    _no_gates(monkeypatch)
    assert _hook(command, repo, monkeypatch, capsys) == (0, "")


@pytest.mark.parametrize("command", [
    f"{PUSH} origin :main",
    f"{PUSH} --delete origin main",
    f"{PUSH} -d origin main",
    f"{PUSH} origin --delete main",
])
def test_deleting_the_default_branch_is_still_blocked(command, repo, monkeypatch, capsys):
    _no_gates(monkeypatch)
    code, err = _hook(command, repo, monkeypatch, capsys)
    assert code == 2 and "origin/main" in err


@pytest.mark.parametrize("command, source", [
    (f"{PUSH} origin HEAD:refs/heads/f :refs/tags/old", "HEAD"),
    (f"{PUSH} origin feature :old", "feature"),
    (f"{PUSH} origin :old feature", "feature"),
    (f"{PUSH} origin :old && {PUSH} origin feature", "feature"),
    (f"{PUSH} origin feature", "feature"),
    (f"{PUSH} -u origin HEAD:refs/heads/f", "HEAD"),
    (f"{PUSH} origin", "HEAD"),
])
def test_mixed_and_ordinary_pushes_still_gate_a_source(command, source):
    assert guard_adapter.pushed_source(command) == source


@pytest.mark.parametrize("command", [
    f"{PUSH} --tags origin :x",
    f"{PUSH} origin --tags :x",
    f"{PUSH} --follow-tags origin :x",
    f"{PUSH} --tag origin :x",
    f"{PUSH} --follow origin :x",
    f"{PUSH} --force origin :x",
    f"{PUSH} -f origin :x",
    f"{PUSH} --atomic origin :x",
    f"{PUSH} --delete --tags origin x",
])
def test_flags_that_send_refs_still_reach_the_gates(command, repo, monkeypatch, capsys):
    assert guard_adapter.pushed_source(command) == "HEAD"
    seen: list[str] = []
    monkeypatch.setattr(guard_adapter, "push_gate_failures",
                        lambda cwd, source="HEAD", variable_refspec=False: seen.append(source) or [])
    _hook(command, repo, monkeypatch, capsys)
    assert seen == ["HEAD"]


@pytest.mark.parametrize("command, source", [
    (f"{PUSH} -o :x origin", "HEAD"),
    (f"{PUSH} --push-option=:x origin", "HEAD"),
    (f"{PUSH} --repo=r :x", "HEAD"),
    (f"{PUSH} -dn origin x", "x"),
    (f"{PUSH} --tags origin feature", "feature"),
    (f"{PUSH} --follow-tags origin feature :old", "feature"),
    (f"{PUSH} --force origin :x", "HEAD"),
    (f"{PUSH} --mirror origin", "HEAD"),  # the default-branch rule blocks it before the gates
    (f"{PUSH} --all origin :x", "HEAD"),
    (f"{PUSH} --mir origin :x", "HEAD"),  # abbreviated --mirror: blocked by the rule (#437)
])
def test_odd_option_shapes_stay_gated_not_none(command, source):
    assert guard_adapter.pushed_source(command) == source


def _only(*names: str):
    return lambda name: name in names


@pytest.mark.parametrize("command, source", [
    (f"{PUSH} origin HEAD:refs/heads/x 2>&1", "HEAD"),
    (f"{PUSH} -q origin HEAD:refs/heads/x 2>&1 | grep -v hint | tail -3", "HEAD"),
    (f"{PUSH} origin feat 2>/dev/null", "feat"),
    (f"{PUSH} origin feat > log.txt", "feat"),
    (f"{PUSH} origin feat >log.txt", "feat"),
    (f"{PUSH} origin feat &>log", "feat"),
    (f"{PUSH} origin feat 2> err.txt", "feat"),
    (f"{PUSH} origin --delete old 2>&1", None),
    (f"{PUSH} origin --delete old 2>/dev/null", None),
])
def test_unresolvable_redirections_are_not_the_pushed_ref(command, source):
    assert guard_adapter.pushed_source(command, _only("feat", "HEAD")) == source


def test_without_a_resolver_the_result_is_unchanged():
    assert guard_adapter.pushed_source(f"{PUSH} origin 2>&1") == "2"


@pytest.mark.parametrize("command, source", [
    (f"{PUSH} origin :old '>' evil", ">"),
    (f"{PUSH} origin :old '>evil'", ">evil"),
    (f"{PUSH} origin -q '>' evil", ">"),
    (f"{PUSH} origin 2 >log", "2"),
])
def test_a_resolving_redirect_like_name_is_still_a_ref(command, source):
    assert guard_adapter.pushed_source(command, _only(">", ">evil", "evil", "2")) == source


def test_a_skipped_redirect_word_does_not_make_the_push_a_deletion():
    command = f"{PUSH} origin :old '>evil'"
    assert guard_adapter.pushed_source(command, _only()) == "HEAD"


@pytest.mark.parametrize("command", [
    f"{PUSH} origin main 2>&1",
    f"{PUSH} 2>&1",
])
def test_default_branch_rule_still_refuses_with_a_redirect(command, repo, monkeypatch, capsys):
    _no_gates(monkeypatch)
    code, _err = _hook(command, repo, monkeypatch, capsys)
    assert code == 2


def test_local_resolver_against_a_real_repo(repo):
    _git("branch", "feature", cwd=repo)
    resolves = guard_adapter._local_resolver(str(repo))
    assert resolves("HEAD") is True
    assert resolves("feature") is True
    assert resolves("2") is False
    assert resolves(">log") is False


def test_pushed_source_with_the_real_resolver(repo):
    resolves = guard_adapter._local_resolver(str(repo))
    assert guard_adapter.pushed_source(
        f"{PUSH} -q origin HEAD:refs/heads/x 2>&1", resolves) == "HEAD"
    _git("branch", "2", cwd=repo)
    assert guard_adapter.pushed_source(f"{PUSH} origin :old 2 >log", resolves) == "2"


def test_a_redirect_like_tag_on_a_tree_is_still_a_ref(repo):
    _git("tag", "2", "HEAD^{tree}", cwd=repo)
    resolves = guard_adapter._local_resolver(str(repo))
    assert resolves("2") is True
    assert guard_adapter.pushed_source(f"{PUSH} origin :old 2 >log", resolves) == "2"


def test_hook_with_a_redirect_does_not_report_a_missing_ref(repo, monkeypatch, capsys):
    seen: list[str] = []
    monkeypatch.setattr(guard_adapter, "push_gate_failures",
                        lambda cwd, source="HEAD", variable_refspec=False: seen.append(source) or [])
    code, err = _hook(f"{PUSH} -q origin HEAD:refs/heads/x 2>&1", repo, monkeypatch, capsys)
    assert "does not exist yet" not in err
    assert (code, seen) == (0, ["HEAD"])


def test_mixed_push_runs_the_gates_on_head(repo, monkeypatch, capsys):
    seen: list[str] = []
    monkeypatch.setattr(guard_adapter, "push_gate_failures",
                        lambda cwd, source="HEAD", variable_refspec=False: seen.append(source) or [])
    command = f"{PUSH} origin HEAD:refs/heads/f :refs/tags/old"
    assert _hook(command, repo, monkeypatch, capsys) == (0, "")
    assert seen == ["HEAD"]
