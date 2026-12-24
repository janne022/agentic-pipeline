"""#326: the push gates check the repository that is pushed; the boundary stays a checkout.

``push_directory`` locates the repository a push runs in from the command text.
A target it cannot read (variable, substitution) or a cd it cannot follow is
refused (rule G-A), never replaced by the session cwd. ``_widen_to_project``
never grows the workspace to a directory that is no checkout.
"""

from __future__ import annotations

import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from agentic_pipeline import guard_adapter, guard_plugin

ROOT = Path(__file__).resolve().parents[1]
PUSH = "git push origin HEAD:refs/heads/x"


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Two checkouts a and b, a directory ``$x`` and an elsewhere (the session cwd)."""
    made = {}
    for name in ("a", "b", "elsewhere", "home"):
        path = tmp_path / name
        path.mkdir()
        made[name] = path
    (made["a"] / "sub").mkdir()
    made["$lit"] = made["elsewhere"] / "$lit"  # a directory whose name is a literal `$lit`
    made["$lit"].mkdir()
    monkeypatch.setenv("HOME", str(made["home"]))
    monkeypatch.setenv("USERPROFILE", str(made["home"]))
    monkeypatch.delenv("W", raising=False)
    return made


def _same(left: str, right: Path) -> bool:
    return Path(left).resolve() == right.resolve()


def _forms(d: dict[str, Path]) -> list[tuple[str, Path]]:
    a, b = d["a"].as_posix(), d["b"].as_posix()
    return [
        # requirement 3: ordinary pushes are not refused
        (PUSH, d["elsewhere"]),
        (f"git -C {a} push origin x", d["a"]),
        (f'git -C "{a}" push origin x', d["a"]),
        (f"cd {a} && {PUSH}", d["a"]),
        (f"cd {a}; {PUSH}", d["a"]),
        (f"git push origin HEAD:refs/heads/$BRANCH", d["elsewhere"]),
        (f'git commit -F "$MSG" && {PUSH}', d["elsewhere"]),
        (f'echo "git -C $X push" && {PUSH}', d["elsewhere"]),
        ('git commit -m "docs: git -C $X push, cd $Y && git push"', d["elsewhere"]),
        # requirement 1c: the last directory counts
        (f"cd {a} && cd {b} && {PUSH}", d["b"]),
        (f"cd {a} && echo hi && {PUSH}", d["a"]),
        (f"cd {a} && make && git status && {PUSH}", d["a"]),
        (f"git -C {a} -C sub push origin x", d["a"] / "sub"),
        (f"git -C sub -C {a} push origin x", d["a"]),
        (f"cd {a} && git -C sub push origin x", d["a"] / "sub"),
        (f"cd {a}\n{PUSH}", d["a"]),
        (f"cd {a} && cd sub && {PUSH}", d["a"] / "sub"),
        # requirement 1a: assigned literals, $HOME, ~, $PWD
        (f'W={a}; git -C "$W" push origin x', d["a"]),
        (f'W={a} && cd "$W" && {PUSH}', d["a"]),
        (f'W={a}\ncd "${{W}}" && {PUSH}', d["a"]),
        (f'export W={a}; cd $W && {PUSH}', d["a"]),
        (f'W={a}; X="$W/sub"; git -C "$X" push origin x', d["a"] / "sub"),
        ('cd "$HOME" && ' + PUSH, d["home"]),
        ("cd ~ && " + PUSH, d["home"]),
        ("git -C ~ push origin x", d["home"]),
        ('git -C "$PWD" push origin x', d["elsewhere"]),
        (f'cd {a} && git -C "$PWD/sub" push origin x', d["a"] / "sub"),
        # requirement 1b / 1d: a literal that is no directory behaves as before
        (f"git -C {a}/missing push origin x", d["elsewhere"]),
        (f"cd {a}/missing && {PUSH}", d["elsewhere"]),
        ("git -C '$lit' push origin x", d["$lit"]),
        ("cd '$lit' && " + PUSH, d["$lit"]),
        ("git -C '$nothing' push origin x", d["elsewhere"]),
        # PowerShell assigned literal
        (f'$W = "{a}"; git -C $W push origin x', d["a"]),
        (f'$env:W = "{a}"; Set-Location $env:W; {PUSH}', d["a"]),
        (f"Set-Location {a}; {PUSH}", d["a"]),
        # review round 1: a pipe, a redirection or a compound command changes nothing
        (f"cd {a} && git commit -m x 2>/dev/null; {PUSH}", d["a"]),
        (f"cd {a} && git status | head && {PUSH}", d["a"]),
        (f"cd {a} && echo hi | cat; {PUSH}", d["a"]),
        (f"cd {a} && ({PUSH})", d["a"]),
        (f"cd {a} && {{ git status; {PUSH}; }}", d["a"]),
        (f"cd {a} && if git diff --quiet; then {PUSH}; fi", d["a"]),
        (f"cd {a} && for b in x y; do git push origin HEAD:refs/heads/$b; done", d["a"]),
        (f"(cd {a} && git status); {PUSH}", d["elsewhere"]),
        (f"cd {a} && git status; cd - ; {PUSH}", d["elsewhere"]),
        # a push inherits the directory of the place it stands in
        (f"cd {a} && {{ {PUSH}; }} 2>&1 | tail -3", d["a"]),
        (f"cd {a} && ! {PUSH}", d["a"]),
        (f"cd {a} && echo x | xargs git push origin", d["a"]),
        (f"echo x | xargs git push origin; cd {a}", d["elsewhere"]),
        (f"cd {a} && git log | while read l; do {PUSH}; done", d["a"]),
        (f"(cd {a} && {PUSH})", d["a"]),
        (f"cd {a} | tee x && {PUSH}", d["elsewhere"]),
        (f"cd {a} || {PUSH}", d["a"]),
        # a cd in ( ), a pipe element or a background command ends with it
        (f"cd {a} & {PUSH}", d["elsewhere"]),
        (f"(cd {a}); {PUSH}", d["elsewhere"]),
        (f"cd {a} | cat; {PUSH}", d["elsewhere"]),
        (f"(cd {a}; cd {d['b'].as_posix()}); cd {a} && {PUSH}", d["a"]),
        # a cd in { } at the top level counts as at the top level
        (f"{{ cd {a}; }}; {PUSH}", d["a"]),
        (f"{{ cd {a} && git status; }} && {PUSH}", d["a"]),
        # a branch that ends where it began, a cd right before the push in its branch
        (f"if x; then cd {a}; else cd {a}; fi; {PUSH}", d["a"]),
        (f"if x; then cd {a}; {PUSH}; fi", d["a"]),
        (f"for i in 1 2; do cd {a}; {PUSH}; done", d["a"]),
        (f"x || {{ cd {a}; {PUSH}; }}", d["a"]),
        (f"test -d {a} && cd {a} && {PUSH}", d["a"]),
        # forms that are resolved, not refused
        (f"builtin cd {a}; {PUSH}", d["a"]),
        (f"HOME={a}; cd ~ && {PUSH}", d["a"]),
        (f"HOME={a}; cd && {PUSH}", d["a"]),
        (f"PWD={a}; git -C $PWD push origin x", d["a"]),
        (f"cd {a}; cd sub; cd - && {PUSH}", d["a"]),
        (f"cd {a}; cd $OLDPWD && {PUSH}", d["elsewhere"]),
        (f"CDPATH=.; cd {a} && {PUSH}", d["a"]),
        (f"D=sub; cd {a} && cd $D && {PUSH}", d["a"] / "sub"),
        (f"D=sub; D={a}; cd $D && {PUSH}", d["a"]),
        (f"cd {a} && echo \"cd x\" && {PUSH}", d["a"]),
        # variables that agree after a branch are kept, also across many other variables
        (f"D={a}; if x; then D={a}; fi; cd $D && {PUSH}", d["a"]),
        ("".join(f"V{i}=1; " for i in range(60)) + f"D={a}; if x; then D={a}; V3=2; fi; cd $D && {PUSH}",
         d["a"]),
        # #576 (a): a push in `$( )` or backquotes runs in a subshell that starts where the command is
        (f"x=$({PUSH})", d["elsewhere"]),
        (f"cd {a} && x=$({PUSH})", d["a"]),
        (f"echo $(cd {a} && {PUSH})", d["a"]),
        (f'x="$(cd {a}; {PUSH})"; cd {d["b"].as_posix()}', d["a"]),
        (f'cd {a}; echo "$(cd sub; {PUSH})"', d["a"] / "sub"),
        (f"x=`cd {a}; {PUSH}` y", d["a"]),
        (f"echo `{PUSH}`; cd {a}", d["elsewhere"]),
        (f"cd {a}; y=$(echo $(cd sub && {PUSH}))", d["a"] / "sub"),
        (f"x=$(cd {a}); {PUSH}", d["elsewhere"]),  # the cd stays in the substitution
        (f"x=`cd {a}`; {PUSH}", d["elsewhere"]),
        (f'git commit -m "$(date)" && {PUSH}', d["elsewhere"]),
        # #576 (b): a function that is defined and called later
        (f"f() {{ true; }}; cd {a} && f && {PUSH}", d["a"]),
        (f"f() {{ {PUSH}; }}; f", d["elsewhere"]),
        (f"function f {{ {PUSH}; }}; f", d["elsewhere"]),
        (f"cd {a}; f() {{ {PUSH}; }}; f", d["a"]),
        (f"function f {{ true; }}; cd {a}; {PUSH}", d["a"]),
        # #576 (c): variables set by `read`, `printf -v`, `let` and `local` that the push does not use
        (f'D={a}; read X; cd "$D" && {PUSH}', d["a"]),
        (f'D={a}; printf -v X %s 1; cd "$D" && {PUSH}', d["a"]),
        (f'D={a}; let X=1; cd "$D" && {PUSH}', d["a"]),
        (f'f() {{ local D={a}; git -C "$D" push origin x; }}; f', d["a"]),
        # #576 (d): a cd to a directory that exists is no guess, whatever ran before it
        (f"mkdir -p x; cd {a} && {PUSH}", d["a"]),
        (f"git worktree add ../n1 && cd {a} && {PUSH}", d["a"]),
        # an escaped backquote is text, not a substitution
        (f"echo \\`cd {a}; {PUSH}\\`", d["elsewhere"]),
        (f'git commit -m "see \\`cd {a}; git push\\`" && {PUSH}', d["elsewhere"]),
        # text in a quoted heredoc is data, also when it holds a substitution
        (f"cat <<'EOF'\n$(cd {a}; {PUSH})\nEOF\n{PUSH}", d["elsewhere"]),
        (f"cd {a}\ncat <<'EOF'\n`{PUSH}`\nEOF\n{PUSH}", d["a"]),
        (f"git commit -m \"$(cat <<'EOF'\nfix: cd (x) `y` and push\nEOF\n)\" && cd {a} && {PUSH}", d["a"]),
        # #584: a backquote in double quotes and another in single quotes, with a cd and a push
        (f"git commit -m \"fix: `x` here\" && git commit -m 'a `y` b' && cd {a} && {PUSH}", d["a"]),
        (f"git commit -m 'a `y` b'; git commit -m \"fix: `x` here\"; cd {a}; {PUSH}", d["a"]),
        (f"cd {a}\ngit commit -m \"fix: `x`\" -m 'and `y`'\n{PUSH}", d["a"]),
        (f"git commit -m 'a `y` b' && git commit -m \"fix: `cd {a}; {PUSH}`\"", d["a"]),
        # #584: `$((1<<n))` is arithmetic, not a heredoc, also with the cd and push on later lines
        (f"n=3; x=$((1<<n)); cd {a} && {PUSH}", d["a"]),
        (f"x=$((1<<n))\ncd {a}\n{PUSH}", d["a"]),
        (f"cd {a}; echo $(( 1 << n )) $((2<<n)); {PUSH}", d["a"]),
        (f"echo $((1<<n))\ncat <<EOF\nbody\nEOF\ncd {a}\n{PUSH}", d["a"]),
    ]


# #584: what #577 put on the list of commands that make no directory a `cd` could name, with the
# command of a row for each. `sed -i`, `tee` and `touch` make files, and the others make nothing a
# `cd` names: `rm` removes, `diff`, `stat`, `which`, `type`, `jq` and `sleep` only read. The
# checkers (`pytest`, `ruff`, `mypy`, `flake8`, `black`) make cache directories (`.pytest_cache`,
# `.ruff_cache`, `.mypy_cache`): a cd into one, or below it, after a checker is refused (rule in
# docs/install-claude.md).
_NO_DIRECTORY_COMMANDS = {
    "pytest": "pytest -q tests/x.py", "ruff": "ruff check .", "mypy": "mypy src",
    "flake8": "flake8 src", "black": "black --check .", "diff": "diff a.txt b.txt",
    "sed": "sed -i 's/a/b/' f.txt", "tee": "echo hi | tee out.txt", "rm": "rm -f out.txt",
    "touch": "touch out.txt", "sleep": "sleep 1", "stat": "stat f.txt", "which": "which git",
    "type": "type git", "jq": "jq . f.json",
}


@pytest.mark.parametrize("tool", sorted(_NO_DIRECTORY_COMMANDS))
def test_a_command_on_the_no_directories_list_does_not_make_a_cd_to_a_missing_directory_refused(
        tool: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    """The row is located (the cd to a missing directory fails, the push stays here); without the entry it is refused."""
    monkeypatch.chdir(dirs["elsewhere"])
    command = f"{_NO_DIRECTORY_COMMANDS[tool]}; cd {dirs['a'].as_posix()}/missing; {PUSH}"
    assert tool in guard_adapter._NO_DIRECTORIES
    assert _same(guard_adapter.push_directory(command, str(dirs["elsewhere"])), dirs["elsewhere"])
    monkeypatch.setattr(guard_adapter, "_NO_DIRECTORIES",
                        guard_adapter._NO_DIRECTORIES - {tool})
    with pytest.raises(guard_adapter.UnresolvedPushTarget) as raised:
        guard_adapter.push_directory(command, str(dirs["elsewhere"]))
    assert "may have made" in str(raised.value)


@pytest.mark.parametrize("tool,cache", [
    ("pytest -q", ".pytest_cache"), ("pytest -q", ".pytest_cache/v"), ("ruff check .", ".ruff_cache"),
    ("mypy src", ".mypy_cache"), ("mypy src", ".mypy_cache/3.12"), ("black .", "~/.cache/black"),
    ("flake8 src", "__pycache__"),
])
@pytest.mark.parametrize("shape", ["{t} && cd {c} && " + PUSH, "{t}; cd {c}; " + PUSH,
                                   "{t}\ncd {c}\n" + PUSH, "{t} && git -C {c} push origin x",
                                   "{t}; git -C {c} push origin x"])
def test_a_cd_into_a_cache_directory_of_a_checker_is_refused(
        tool: str, cache: str, shape: str, dirs: dict[str, Path],
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The checker makes the cache, so the cd does not fail in bash: the guard must not say it does (#584)."""
    monkeypatch.chdir(dirs["elsewhere"])
    with pytest.raises(guard_adapter.UnresolvedPushTarget) as raised:
        guard_adapter.push_directory(shape.format(t=tool, c=cache), str(dirs["elsewhere"]))
    assert "cache directory" in str(raised.value)


@pytest.mark.parametrize("tool,made", [
    ("pytest --basetemp=out", "out"), ("pytest -o cache_dir=cc", "cc"),
    ("pytest --junitxml=rep/x.xml", "rep"), ("mypy --cache-dir=mc src", "mc"),
    ("ruff check --cache-dir rc .", "rc"), ("pytest --html=h/r.html", "h"),
    ("pytest --cov-report=html:cv", "cv"), ("pytest -p plug", "x"), ("mypy --weird src", "x"),
])
@pytest.mark.parametrize("shape", ["{t} && cd {m} && " + PUSH, "{t}; cd {m}; " + PUSH,
                                   "{t}; git -C {m} push origin HEAD:refs/heads/x"])
def test_a_checker_with_an_option_that_may_make_a_directory_makes_a_later_cd_refused(
        tool: str, made: str, shape: str, dirs: dict[str, Path],
        monkeypatch: pytest.MonkeyPatch) -> None:
    """An option can name a directory the checker makes, so a later cd to it is not a failed cd (#584)."""
    monkeypatch.chdir(dirs["elsewhere"])
    with pytest.raises(guard_adapter.UnresolvedPushTarget):
        guard_adapter.push_directory(shape.format(t=tool, m=made), str(dirs["elsewhere"]))


@pytest.mark.parametrize("tool", [
    "pytest -q -x -s -rfE --tb=short -k name -m mark --lf --ff tests/x.py", "pytest -xvs",
    "ruff check --fix -q .", "ruff format --check --diff .", "mypy --strict -q src",
    "black --check --diff -q .", "flake8 -q --count src"])
def test_a_checker_with_only_plain_options_stays_a_command_that_makes_no_directory(
        tool: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(dirs["elsewhere"])
    assert _same(guard_adapter.push_directory(
        f"{tool}; cd {dirs['a'].as_posix()}/missing; {PUSH}", str(dirs["elsewhere"])),
        dirs["elsewhere"])


@pytest.mark.parametrize("prefix", [
    "pytest @args.txt", "pytest -q @args.txt tests/x.py",
    "PYTEST_ADDOPTS=--basetemp=X pytest", "PYTEST_ADDOPTS='--basetemp=X' pytest -q",
    "RUFF_CACHE_DIR=X ruff check .", "MYPY_CACHE_DIR=X mypy src",
    "export PYTEST_ADDOPTS=--basetemp=X; pytest -q", "PYTEST_ADDOPTS=--basetemp=X; pytest -q",
    "export PYTEST_ADDOPTS=--basetemp=X\npytest -q",
    "HYPOTHESIS_STORAGE_DIRECTORY=X pytest", "export HYPOTHESIS_STORAGE_DIRECTORY=X; pytest -q",
])
@pytest.mark.parametrize("shape", ["{t} && cd X && " + PUSH, "{t}; cd X; " + PUSH,
                                   "{t}; git -C X push origin HEAD:refs/heads/x"])
def test_a_checker_with_an_args_file_or_option_variable_makes_a_later_cd_refused(
        prefix: str, shape: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    """The directory is named outside the command line (args file, environment): #592."""
    monkeypatch.chdir(dirs["elsewhere"])
    with pytest.raises(guard_adapter.UnresolvedPushTarget):
        guard_adapter.push_directory(shape.format(t=prefix), str(dirs["elsewhere"]))


def test_the_callers_option_variables_do_not_reach_a_guard_test() -> None:
    """The suite and the verifier set one; conftest.py clears them all before each guard test (#859)."""
    assert guard_adapter._OPTION_VARIABLES.intersection(os.environ) == set()


@pytest.mark.parametrize("name", sorted(guard_adapter._OPTION_VARIABLES))
def test_an_option_variable_in_the_hooks_own_environment_makes_pytest_may_make(
        name: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(dirs["elsewhere"])
    command = f"pytest -q; cd {dirs['a'].as_posix()}/missing; {PUSH}"
    assert _same(guard_adapter.push_directory(command, str(dirs["elsewhere"])), dirs["elsewhere"])
    monkeypatch.setenv(name, "--basetemp=X")
    with pytest.raises(guard_adapter.UnresolvedPushTarget):
        guard_adapter.push_directory(command, str(dirs["elsewhere"]))


def test_another_missing_directory_after_a_checker_stays_a_failed_cd(
        dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(dirs["elsewhere"])
    assert _same(guard_adapter.push_directory(
        f"pytest -q && cd {dirs['a'].as_posix()}/missing && {PUSH}", str(dirs["elsewhere"])),
        dirs["elsewhere"])


def test_the_rows_cover_every_entry_that_577_added() -> None:
    assert set(_NO_DIRECTORY_COMMANDS) == {
        "pytest", "ruff", "mypy", "flake8", "black", "diff", "sed", "tee", "rm", "touch", "sleep",
        "stat", "which", "type", "jq"}


@pytest.mark.parametrize("command", ["npm test", "npm run build", "uv run pytest -q", "uv run ruff check .",
                                     "make test"])
def test_the_runners_of_scripts_stay_off_the_list(
        command: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    """They run a script or create ``.venv``: a cd to a directory they may have made is refused (#584)."""
    monkeypatch.chdir(dirs["elsewhere"])
    with pytest.raises(guard_adapter.UnresolvedPushTarget) as raised:
        guard_adapter.push_directory(f"{command}; cd {dirs['a'].as_posix()}/missing; {PUSH}",
                                     str(dirs["elsewhere"]))
    assert "may have made" in str(raised.value)


def _ordinary(d: dict[str, Path]) -> list[tuple[str, Path]]:
    """Commands an agent writes every day: none may be refused. ``(command, directory)``."""
    a, e = d["a"].as_posix(), d["elsewhere"]
    p = "git push origin HEAD:refs/heads/claude/x"
    single: list[tuple[str, Path]] = [
        (p, e),
        (f"git commit -F .apipe/scratch/msg.txt && {p}", e),
        ("git commit -F - <<'EOF'\nfix: a thing\n\nbody with `ticks` and $VARS\nEOF\n" + p, e),
        (f"git commit -m \"$(cat <<'EOF'\nfix: x\nEOF\n)\" && {p}", e),
        (f"git add -A && git commit -m 'fix: x' && {p}", e),
        (f'BRANCH=claude/x; git push origin HEAD:refs/heads/$BRANCH', e),
        (f'BRANCH=claude/x\ngit push origin "HEAD:refs/heads/${{BRANCH}}"', e),
        (f'BODY=.apipe/scratch/pr.md; gh pr edit 5 --body-file "$BODY" && {p}', e),
        (f"uv run pytest -q 2>&1 | tail -5 && {p}", e),
        (f"uv run pytest -q 2>&1 | tail -5; {p}", e),
        (f"uv run pytest -q tests/x.py > .apipe/scratch/out.txt 2>&1 && {p}", e),
        (f"{p} || true", e),
        (f"{p} 2>&1 | tail -3", e),
        (f"{p} 2>&1 || echo failed", e),
        (f"{p} && gh pr create --title t --body-file b.md", e),
        (f"if git diff --quiet; then {p}; fi", e),
        (f"if [ -n \"$(git status --short)\" ]; then echo dirty; else {p}; fi", e),
        (f"for b in x y; do git push origin HEAD:refs/heads/$b; done", e),
        (f"while ! {p}; do sleep 1; done", e),
        (f"git fetch origin && git rebase origin/main && {p}", e),
        (f"git status --short | head -5; {p}", e),
        (f"git log --oneline | head -3 && {p}", e),
        (f"git diff --stat origin/main...HEAD | tail -1 && {p}", e),
        (f"echo 'pushing' && {p}", e),
        (f"git push --force-with-lease origin HEAD:refs/heads/x", e),
        (f"git push -u origin HEAD:refs/heads/x", e),
        (f"git -c core.hooksPath=/dev/null push origin HEAD:refs/heads/x", e),
        (f"git push origin HEAD:refs/heads/x 2>/dev/null", e),
        (f"git push origin HEAD:refs/heads/x &> .apipe/scratch/log", e),
        (f"git push origin HEAD:refs/heads/x > out.txt 2>&1; cat out.txt", e),
        (f"test -f .apipe/scratch/msg.txt && {p}", e),
        (f"[ -d .git ] && {p}", e),
        (f"git diff --quiet || git commit -am wip; {p}", e),
        (f"git stash; {p}; git stash pop", e),
        (f"(git status && {p})", e),
        (f"{{ git status; {p}; }}", e),
        (f"! git diff --quiet && {p}", e),
        (f"export GIT_TERMINAL_PROMPT=0; {p}", e),
        (f"GIT_TERMINAL_PROMPT=0 {p}", e),
        (f"timeout 60 {p}", e),
        (f"cd {a} && git commit -F .apipe/scratch/msg.txt && {p}", d["a"]),
        (f"cd {a} && git commit -F - <<'EOF'\nmsg\nEOF\n{p}", d["a"]),
        (f"cd {a}\ngit commit -m x\n{p}", d["a"]),
        (f"cd {a} && uv run pytest -q 2>&1 | tail -5 && {p}", d["a"]),
        (f"cd {a}; uv run pytest -q 2>&1 | tail -5; {p}", d["a"]),
        (f"cd {a}; a | b; {p} && gh pr create --title t --body-file b.md", d["a"]),
        (f"cd {a} && {p} || true", d["a"]),
        (f"cd {a} && if git diff --quiet; then {p}; fi", d["a"]),
        (f"cd {a} && for b in x y; do git push origin HEAD:refs/heads/$b; done", d["a"]),
        (f"(cd {a} && {p})", d["a"]),
        (f"(cd {a} && git status) && {p}", e),
        (f"cd {a} || exit 1; {p}", d["a"]),
        (f"cd {a} || {{ echo no; exit 1; }}; {p}", d["a"]),
        (f"cd {a} 2>/dev/null && {p}", d["a"]),
        (f"cd \"{a}\" && git status >/dev/null && {p}", d["a"]),
        (f"git -C {a} status | head -3 && git -C {a} push origin x", d["a"]),
        (f"git -C {a} commit -F .apipe/scratch/msg.txt && git -C {a} push origin x", d["a"]),
        (f"W={a}; git -C \"$W\" commit -m x && git -C \"$W\" push origin x", d["a"]),
        (f"W={a}; cd \"$W\" && git status | head && {p}", d["a"]),
        (f"W={a}\ncd $W\nuv run pytest -q 2>&1 | tail -5\n{p}", d["a"]),
        (f"cd {a} && echo 'a || b' && {p}", d["a"]),
        (f"cd {a} && echo \"x | y\" && {p}", d["a"]),
        # #576: functions, `read`, `local` and substitutions that leave the directory of the push alone
        (f"f() {{ echo hi; }}; f; {p}", e),
        (f"function f {{ echo hi; }}; f && {p}", e),
        (f"cd {a} && f() {{ git status; }}; f; {p}", d["a"]),
        (f"f() {{ local x=1; echo $x; }}; f && {p}", e),
        (f"read -r line < .apipe/scratch/in.txt; {p}", e),
        (f"while read -r line; do echo $line; done < .apipe/scratch/in.txt; {p}", e),
        (f"cd {a} && read -r line < .apipe/scratch/in.txt && {p}", d["a"]),
        (f"BRANCH=$(git branch --show-current); git push origin HEAD:refs/heads/$BRANCH", e),
        (f"OUT=$({p} 2>&1)", e),
        (f'echo "$({p})"', e),
        (f"cd {a} && OUT=$({p} 2>&1) && echo $OUT", d["a"]),
        (f'git commit -m "$(date)" && {p}', e),
        (f"echo `date` && {p}", e),
        (f"url=$(git remote get-url origin) && {p}", e),
        (f"mkdir -p .apipe/scratch && {p}", e),
        (f"mkdir -p .apipe/scratch && cd {a} && {p}", d["a"]),
        (f"mkdir -p .apipe/scratch; git -C {a} push origin x", d["a"]),
        (f"let n=1+1; {p}", e),
        # #672: a maker that runs later, or a cd to a directory that exists, is not a race
        (f"cd n1; mkdir n1; {p}", e),
        (f"cd n1; {p}; mkdir n1", e),
        (f"{p} 2>&1 | tail -5", e),
        (f"cd {a} && {p} | mkdir n1", d["a"]),
        (f"cd {a} && {p} & mkdir n1", d["a"]),
        (f"gh pr create --title x --body \"$(cat file)\"; {p}", e),
        (f"gh pr create --title x --body \"$(cat file)\" && cd {a} && {p}", d["a"]),
        # #576 round 3: nested double quotes in a substitution that holds no directory command
        (f'BODY="$(git log -1 --format="%b")"; cd {a} && {p}', d["a"]),
        (f'X="$(cat "$F")"; cd {a} && {p}', d["a"]),
        (f'echo "$(git log -1 --format="%s")" && cd {a} && {p}', d["a"]),
        (f'gh pr create --title t --body "$(cat "$F")" && cd {a} && {p}', d["a"]),
        (f'gh pr create --body "$(cat "$F")"; cd {a}; {p}', d["a"]),
        (f'git commit -m "fix: cd, mkdir and push $(git log -1 --format="%s")" && cd {a} && {p}', d["a"]),
        (f'git commit -m "cd (x) mkdir `y` push $(cat "$F")"; {p}', e),
        (f'BODY="`cat "$F"`"; cd {a} && {p}', d["a"]),
        (f"pytest -q; ruff check .; cd {a}/missing; {p}", e),
        (f"git commit -m 'fix: cd to `x` (mkdir) and the function push' && {p}", e),
        (f'git commit -m "fix: `cd x`, (mkdir), function and push" && {p}', e),
        (f"git commit -m \"$(cat <<'EOF'\nfix: cd (x) mkdir `y`\n\nfunction push\nEOF\n)\" && {p}", e),
        (f'BRANCH=$(git branch --show-current) && git push origin "HEAD:refs/heads/$BRANCH"', e),
        (f"mkdir -p .apipe/scratch && git add -A && git commit -F .apipe/scratch/m && {p}", e),
        (f"git fetch && git worktree list && {p}", e),
        (f'D=$(git rev-parse --show-toplevel) && git -C "$D" status && {p}', e),
        (f"git worktree list && cd {a} && {p}", d["a"]),
        (f'printf -v msg %s hi; git commit -m "$msg" && {p}', e),
        # PowerShell forms
        (f"Set-Location {a}; {p}", d["a"]),
        (f"Set-Location {a}; git status | Select-Object -First 3; {p}", d["a"]),
        (f"cd {a}; git status 2>&1 | Out-String; {p}", d["a"]),
        (f"$W = \"{a}\"; Set-Location $W; {p}", d["a"]),
        (f"$env:W = \"{a}\"; git -C $env:W push origin x", d["a"]),
        (f"if ($true) {{ git status }}; {p}", e),
        (f"Set-Location {a}; if ($LASTEXITCODE -eq 0) {{ {p} }}", d["a"]),
        (f"foreach ($b in 'x','y') {{ git push origin \"HEAD:refs/heads/$b\" }}", e),
        (f"uv run pytest -q 2>&1 | Select-Object -Last 5; {p}", e),
        (f"git status; if ($?) {{ {p} }} else {{ echo no }}", e),
        (f"Set-Location {a}; try {{ {p} }} catch {{ echo failed }}", d["a"]),
    ]
    # a literal cd in front of several shapes of push command
    heads = [f"cd {a} && ", f"cd {a}; ", f"cd {a}\n", f"git status && cd {a} && ",
             f"(cd {a} && git fetch) ; cd {a} && "]
    tails = [p, f"{p} 2>&1 | tail -3", f"{p} || true", f"if true; then {p}; fi",
             f"for b in x; do {p}; done", f"{{ {p}; }}", f"({p})", f"! {p}"]
    return single + [(head + tail, d["a"]) for head in heads for tail in tails]


@pytest.mark.parametrize("which", range(3))
def test_ordinary_agent_commands_are_not_refused(
        which: int, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    """At least 80 everyday commands: each is located, none refused."""
    monkeypatch.chdir(dirs["elsewhere"])
    commands = _ordinary(dirs)
    assert len(commands) >= 80
    wrong = []
    for command, expected in commands[which::3]:
        try:
            got = guard_adapter.push_directory(command, str(dirs["elsewhere"]))
        except guard_adapter.UnresolvedPushTarget as exc:
            wrong.append((command, f"refused: {exc.target}"))
            continue
        if not _same(got, expected):
            wrong.append((command, got))
    assert not wrong, wrong


def test_push_directory_table(dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(dirs["elsewhere"])
    failures = []
    for command, expected in _forms(dirs):
        try:
            got = guard_adapter.push_directory(command, str(dirs["elsewhere"]))
        except guard_adapter.UnresolvedPushTarget as exc:
            failures.append((command, f"refused: {exc}"))
            continue
        if not _same(got, expected):
            failures.append((command, got))
    assert not failures, failures


def _refusals(d: dict[str, Path]) -> list[tuple[str, str]]:
    a = d["a"].as_posix()
    return [
        ('D=$(pick); cd "$D" && ' + PUSH, "$D"),
        ('git -C "$D" push origin x', "$D"),
        ('git -C "$(git rev-parse --show-toplevel)" push origin x', "$("),
        ("cd `pwd` && " + PUSH, "`pwd`"),
        ('cd "$(mktemp -d)" && ' + PUSH, "$("),
        (f'cd {a} && cd "$D" && {PUSH}', "$D"),
        (f'cd "$D" && cd {a} && git -C "$E" push origin x', "$E"),
        ('git -C "$D" -C sub push origin x', "$D"),
        (f'git -C {a} -C "$D" push origin x', "$D"),
        ("cd %REPO% && " + PUSH, "%REPO%"),
        ("cd $env:REPO; " + PUSH, "$env:REPO"),
        ("Set-Location $env:REPO; " + PUSH, "$env:REPO"),
        ('$D = Get-Item x; Set-Location $D; ' + PUSH, "$D"),
        ("W=$(pick); git -C $W push origin x", "$W"),
        ("W=`pick`; git -C $W push origin x", "$W"),
        ('export W=$(pick); git -C "$W" push origin x', "$W"),
        ('bash -c "cd $D && git push origin x"', "$D"),
        # a cd the guard cannot follow
        ("cd - && " + PUSH, "cd -"),
        (f"cd {a} && popd && {PUSH}", "popd"),
        (f"if true; then cd {a}; fi; {PUSH}", "cd inside an if"),
        (f"for i in 1 2; do cd {a}; done; {PUSH}", "cd inside a loop"),
        (f"case $x in y) cd {a};; esac; {PUSH}", "cd inside a case"),
        (f"f() {{ cd {a}; }}; {PUSH}", "cd inside a function body"),
        (f"false || cd {a}; {PUSH}", "cd after `||`"),
        (f"test -d x && cd {a}; {PUSH}", "cd after `&&`"),
        (f"if x; then cd {a}; else cd {d['b'].as_posix()}; fi; {PUSH}", "cd inside an if"),
        # pushes from different directories
        (f"git -C {a} push origin x && git push origin y", "different"),
        # the forms that used to give a wrong directory without a word
        (f"CDPATH={a}; cd sub && {PUSH}", "CDPATH"),
        (f"CDPATH=/x cd sub && {PUSH}", "CDPATH"),
        (f"eval 'cd {a}'; {PUSH}", "eval"),
        (f"HOME=$(pick); cd && {PUSH}", "cd"),
        (f"PWD=$(pick); git -C $PWD push origin x", "$PWD"),
        (f"cd {a}/*; {PUSH}", "glob"),
        (f"git -C {a}/s* push origin x", "glob"),
        (f"D={a}; D+=/sub; cd $D && {PUSH}", "$D"),
        (f"D={a}; unset D; cd $D && {PUSH}", "$D"),
        (f"declare -n R=D; D={a}; cd $R && {PUSH}", "declare -n"),
        (f"false && D={a}; cd $D && {PUSH}", "$D"),
        (f"D={a} || D={a}; cd $D && {PUSH}", "$D"),
        (f"env -C {a} {PUSH}", "env -C"),
        (f"env --chdir={a} {PUSH}", "env -C"),
        (f"cd {a}; cd $OLDPWD2 && {PUSH}", "$OLDPWD2"),
        (f"cd - && {PUSH}", "cd -"),
        (f"for b in x y; do cd $b; done; {PUSH}", "cd"),
        (f"for b in x y; do cd $b && {PUSH}; done", "$b"),
        # variables that differ after a branch are unknown, also across many other variables
        (f"D={a}; if x; then D=sub; fi; cd $D && {PUSH}", "$D"),
        ("".join(f"V{i}=1; " for i in range(60)) + f"D={a}; if x; then D=sub; fi; cd $D && {PUSH}",
         "$D"),
        ("".join(f"V{i}=1; " for i in range(60)) + f"D={a}; unset D; cd $D && {PUSH}", "$D"),
        # #570 (a): the cd in an if condition ran before the condition failed
        (f"if cd {a} && false; then true; else {PUSH}; fi", "an if condition"),
        (f"if cd {a} && false; then true; elif x; then true; else {PUSH}; fi", "an if condition"),
        # #570 (b): a relative cd after a cd to a directory that does not exist yet
        (f"cd {a}/new && mkdir -p x && cd x && cd ..; {PUSH}", "may have made"),
        (f"cd {a}/new && mkdir -p x && cd x && cd .. && {PUSH}", "may have made"),
        (f"cd {a}/new && cd x && cd ..; {PUSH}", "does not exist"),
        (f"mkdir -p x; cd x; {PUSH}", "may have made"),
        # #570 (c): `cd -` without a previous directory fails, so the next cd of the chain did not run
        (f"cd - && cd {a}; {PUSH}", "may not have run"),
        (f"cd {a}/new && cd {a}; {PUSH}", "cd after `&&`"),
        # #576 (b): a function that is defined and called later
        (f"f() {{ {PUSH}; }}; cd {a}; f", "A function with a push"),
        (f"function f {{ {PUSH}; }}; cd {a} && f", "A function with a push"),
        (f"f() {{ {PUSH}; }}; (cd {a}; f)", "A function with a push"),
        (f"f() {{ cd {a}; {PUSH}; }}; f", "A function with a push"),
        (f"function f {{ cd {a}; }}; f; {PUSH}", "cd inside a function body"),
        (f"function f {{ cd {a}; }}; {PUSH}", "cd inside a function body"),
        # #576 (c): variables set by builtins other than `=`
        (f'D={a}; read D; cd "$D" && {PUSH}', "$D"),
        (f'D={a}; read -r -p "dir: " D; cd "$D" && {PUSH}', "$D"),
        (f'D={a}; read; cd "$REPLY" && {PUSH}', "$REPLY"),
        (f'D={a}; mapfile D; cd "$D" && {PUSH}', "$D"),
        (f'D={a}; printf -v D %s sub; cd "$D" && {PUSH}', "$D"),
        (f'D={a}; let D=3; cd "$D" && {PUSH}', "$D"),
        (f'D={a}; let "D+=1"; cd "$D" && {PUSH}', "$D"),
        (f'D={a}; local D; cd "$D" && {PUSH}', "$D"),
        (f'local D={a}; cd "$D" && {PUSH}', "$D"),
        (f'declare D={a}; read D; git -C "$D" push origin x', "$D"),
        # #576 (d): a directory that mkdir makes in the same command
        (f"mkdir -p {a}/new && cd {a}/new && {PUSH}", "may have made"),
        (f"mkdir {a}/new; cd {a}/new; {PUSH}", "may have made"),
        (f"mkdir -p {a}/new/deep && cd {a}/new && {PUSH}", "may have made"),
        (f"mkdir -p {a}/new && git -C {a}/new push origin x", "may have made"),
        (f"W={a}; mkdir -p $W/new && cd $W/new && {PUSH}", "may have made"),
        (f'mkdir -p "$D"; cd {a}/new && {PUSH}', "may have made"),
        # whatever an earlier command may have made: a cd or -C to a missing directory is refused
        (f"mkdir -p {a}/other && cd {a}/missing && {PUSH}", "may have made"),
        (f"mkdir -p {a}/other; git -C {a}/missing push origin x", "may have made"),
        (f"mkdir -p {{n1,n2}}; cd n1; {PUSH}", "may have made"),
        (f"mkdir -p s; git worktree add n1; cd n1; {PUSH}", "may have made"),
        (f"mkdir -p s && git worktree add ../n1 && cd ../n1 && {PUSH}", "may have made"),
        (f"git worktree add ../n1 && cd ../n1 && {PUSH}", "separate command"),
        (f"git clone u n1 && cd n1 && {PUSH}", "may have made"),
        (f"mkdir -p s; git clone u n1; cd n1; {PUSH}", "may have made"),
        (f"cp -r a n1 && cd n1 && {PUSH}", "may have made"),
        (f"mkdir -p s; cp -r a n1; cd n1; {PUSH}", "may have made"),
        (f"tar xf f.tar && cd n1 && {PUSH}", "may have made"),
        (f"mkdir -p s; tar xf f.tar; cd n1; {PUSH}", "may have made"),
        (f'mkdir -p "$HOME/n1"; cd ~/n1; {PUSH}', "may have made"),
        (f"mkdir -p ~/n1; cd $HOME/n1; {PUSH}", "may have made"),
        (f"make dirs; git -C n1 push origin x", "may have made"),
        # #576 (a): shapes of `$( )` that the lexer reads wrongly, with a cd and a push
        (f"cd {a}\ncat <<EOF\n$(cd sub; {PUSH})\nEOF", "heredoc"),
        (f"cd {a}\ncat <<EOF\n`{PUSH}`\nEOF", "heredoc"),
        (f"cat <<EOF\n$(mkdir -p n1)\nEOF\ncd n1; {PUSH}", "heredoc"),
        (f'echo "a $(echo "$(cd {a}; {PUSH})")"', "inside double quotes"),
        (f'echo "$(echo "`cd {a}; {PUSH}`")"; cd {a}', "inside double quotes"),
        (f"echo \"$(echo '\"'; cd {a}; {PUSH})\"", "inside double quotes"),
        (f'echo "$(echo \\"; cd {a}; {PUSH})"', "inside double quotes"),
        (f"echo $(echo \\(); cd {a}; {PUSH}", "quoted parenthesis"),
        (f"echo $(case x in x) cd {a}; {PUSH};; esac)", "case"),
        (f"cat <(cd {a}; {PUSH}); cd {a}", "redirection"),
        (f"echo >(cd {a}; {PUSH})", "redirection"),
        (f'cat <<< "$(cd {a}; {PUSH})"; cd {a}', "redirection"),
        (f"echo x > $(cd {a}; {PUSH}); cd {a}", "redirection"),
        (f"echo `echo \\`cd {a}; {PUSH}\\``", "both with and without a backslash"),
        (f"cd {a}\necho `{PUSH}`\n{PUSH}", "end of a line"),
        (f"echo `cd {a}; {PUSH}`; git commit -m 'fix `y`'", "single quotes"),
        (f"echo $(cd {a}; {PUSH})\ncat <<EOF\nx\nEOF; cd {a}", "terminator"),
        (f"cd {a}\ncat <<EOF\n$(cd sub)\nEOF\n{PUSH}", "heredoc"),
        (f"git -C {a} {PUSH[4:]}\ncat <<-EOF\n\t$({PUSH})\n\tEOF", "heredoc"),
        (f"echo $(echo '('); cd {a}; {PUSH}", "quoted parenthesis"),
        (f"echo $(echo ')'); cd {a}; {PUSH}", "quoted parenthesis"),
        (f'echo $(echo "("); cd {a}; {PUSH}', "quoted parenthesis"),
        (f"echo `echo '('; cd {a}; {PUSH}`", "quoted parenthesis"),
        # #576 round 3: a directory command in a nested double-quoted substitution, or one the
        # lexer may have read as ending the quotes
        (f'echo "$(echo "x"; cd {a}); {PUSH}"; cd {a}', "inside double quotes"),
        (f'X="$(cat "$F"; mkdir -p n1)"; cd n1; {PUSH}', "inside double quotes"),
        (f'X="$(cd "{a}" && {PUSH})"; cd {a}', "inside double quotes"),
        (f'echo "$(echo "(" ; cd {a})"; cd {a}; {PUSH}', "inside double quotes"),
        (f'X="`cat "$F"; cd {a}`"; cd {a}; {PUSH}', "inside double quotes"),
        (f"make test; cd {a}/missing; {PUSH}", "may have made"),
        # #672: a maker in a later stage of the pipe, or in the background, races the missed directory
        (f"if cd n1; then {PUSH} & cd sub; else cd n1; fi | mkdir -p {{n1,n2}}", "may have made"),
        (f"cd n1 && {PUSH} | mkdir n1", "may have made"),
        (f"(cd n1; {PUSH}) | mkdir n1", "may have made"),
        ("git -C n1 push origin x | mkdir n1", "may have made"),
        ("git -C n1 push origin x |& mkdir n1", "may have made"),
        (f"cd n1 && {PUSH} |& mkdir n1", "may have made"),
        (f"cd n1 && {PUSH} & mkdir n1", "may have made"),
        (f"mkdir n1 & cd n1 && {PUSH}", "may have made"),
        # the push and the maker in different walks (substitution, script flag)
        (f"cd n1 && {PUSH} | echo $(mkdir n1)", "may have made"),
        (f"cd n1 && {PUSH} | echo `mkdir n1`", "may have made"),
        (f'cd n1 && {PUSH} | echo "$(mkdir n1)"', "may have made"),
        (f'cd n1 && {PUSH} | echo "`mkdir n1`"', "may have made"),
        (f"cd n1 && bash -c '{PUSH}' | mkdir n1", "may have made"),
        (f"cd n1 && {PUSH} > >(mkdir n1)", "redirection"),  # refused as before, by the process-substitution rule
    ]


def test_push_directory_refuses_what_it_cannot_resolve(
        dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(dirs["elsewhere"])
    wrong = []
    for command, named in _refusals(dirs):
        try:
            got = guard_adapter.push_directory(command, str(dirs["elsewhere"]))
        except guard_adapter.UnresolvedPushTarget as exc:
            if named not in str(exc):
                wrong.append((command, f"message lacks {named!r}: {exc}"))
        else:
            wrong.append((command, f"not refused, checks {got}"))
    assert not wrong, wrong


@pytest.mark.parametrize("command", [
    "cd n1 | mkdir n1",
    "cd n1 & mkdir n1",
    "cd n1 && echo x | echo $(mkdir n1)",
    "cd n1 && bash -c 'echo x' | mkdir n1",
])
def test_a_command_without_a_push_is_not_refused_for_a_concurrent_maker(
        command: str, dirs: dict[str, Path]) -> None:
    got = guard_adapter.push_directory(command, str(dirs["elsewhere"]))  # no refusal: no push
    assert Path(got) == dirs["elsewhere"]


_TOO_LONG = "b" * 300 # a path component over NAME_MAX: the file system answers ENAMETOOLONG


@pytest.mark.skipif(os.name == "nt", reason="Windows answers False for a long name")
@pytest.mark.parametrize("command", [
    f"cd /{_TOO_LONG} && {PUSH}",
    f"git -C /{_TOO_LONG} push origin x",
    f"cd /{_TOO_LONG}/c; {PUSH}",
])
def test_a_path_component_over_255_characters_is_refused_with_a_message(
        command: str, dirs: dict[str, Path]) -> None:
    with pytest.raises(guard_adapter.UnresolvedPushTarget) as raised:
        guard_adapter.push_directory(command, str(dirs["elsewhere"]))
    assert "The file system rejects the path" in str(raised.value)
    assert "literally" in str(raised.value)


@pytest.mark.parametrize("error", [OSError(36, "File name too long"), ValueError("embedded null byte")])
@pytest.mark.parametrize("command", [
    "cd {t} && " + PUSH, "git -C {t} push origin x", "cd {t}/x; " + PUSH,
])
def test_an_error_of_a_file_system_check_is_a_refusal_with_a_message(
        error: Exception, command: str, dirs: dict[str, Path],
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Any ``OSError`` or ``ValueError`` of ``Path.is_dir`` ends in a normal refusal, on every platform."""
    real = Path.is_dir

    def is_dir(self: Path) -> bool:
        if "broken" in str(self):
            raise error
        return real(self)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    target = (dirs["a"] / "broken").as_posix()
    with pytest.raises(guard_adapter.UnresolvedPushTarget) as raised:
        guard_adapter.push_directory(command.format(t=target), str(dirs["elsewhere"]))
    assert "The file system rejects the path" in str(raised.value)


def test_the_refusal_tells_the_agent_to_write_the_path_literally(
        dirs: dict[str, Path]) -> None:
    with pytest.raises(guard_adapter.UnresolvedPushTarget) as raised:
        guard_adapter.push_directory('git -C "$D" push origin x', str(dirs["elsewhere"]))
    text = str(raised.value)
    assert "$D" in text and "literally" in text and "git -C" in text


def _hook(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str,
          cwd: Path, tool: str = "Bash") -> tuple[int, str, list[str]]:
    """Run ``guard_adapter.main`` on a Claude Code payload; return (exit, stderr, gate dirs)."""
    ran: list[str] = []

    def fake_gates(directory: str, source: str = "HEAD", *_: object, **__: object) -> list[str]:
        ran.append(directory)
        return []

    monkeypatch.setattr(guard_adapter, "push_gate_failures", fake_gates)
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", "")  # g0:allow:secrets #146 env var name, not a credential
    payload = {"agent_id": "t1", "tool_name": tool, "cwd": str(cwd),
               "tool_input": {"command": command}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    code = guard_adapter.main()
    return code, capsys.readouterr().err, ran


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
def test_the_hook_refuses_a_variable_cd_and_runs_no_gate(
        tool: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    command = 'D=$(pick); cd "$D" && git push origin HEAD:refs/heads/x'
    code, err, ran = _hook(monkeypatch, capsys, command, dirs["elsewhere"], tool)
    assert code == 2, err
    assert "[G-A]" in err and "$D" in err and "literally" in err
    assert ran == [], "the gates must not run on the session cwd"


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
def test_the_hook_entry_point_refuses_a_variable_cd(tool: str, tmp_path: Path) -> None:
    """The same refusal through ``python -m agentic_pipeline.guard_hook``, as Claude Code runs it."""
    env = {k: v for k, v in os.environ.items()
           if k not in {"PIPELINE_GUARD_DISABLE", "HERMES_KANBAN_WORKSPACE"}}  # g0:allow:secrets #146 env var name, not a credential
    env["PYTHONPATH"] = str(ROOT / "src")
    payload = {"agent_id": "t1", "tool_name": tool, "cwd": str(tmp_path),
               "tool_input": {"command": 'D=$(pick); cd "$D" && git push origin HEAD:refs/heads/x'}}
    proc = subprocess.run([sys.executable, "-m", "agentic_pipeline.guard_hook"],
                          input=json.dumps(payload), capture_output=True, text=True,
                          env=env, cwd=tmp_path, timeout=60)
    assert proc.returncode == 2, proc.stderr
    assert "[G-A]" in proc.stderr and "$D" in proc.stderr
    assert "diff gates CI runs" not in proc.stderr


@pytest.mark.parametrize("command", [
    "git push origin HEAD:refs/heads/x",
    'git commit -F "$MSG" && git push origin HEAD:refs/heads/x',
    'echo "git -C $X push origin HEAD:refs/heads/x"',
])
def test_the_hook_does_not_refuse_ordinary_pushes(
        command: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    code, err, ran = _hook(monkeypatch, capsys, command, dirs["elsewhere"])
    assert code == 0, err
    assert ran in ([str(dirs["elsewhere"])], [])


def test_the_hook_runs_the_gates_in_the_directory_that_is_pushed(
        dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    command = f"W={dirs['a'].as_posix()}; cd $W && cd sub && {PUSH}"
    code, err, ran = _hook(monkeypatch, capsys, command, dirs["elsewhere"])
    assert code == 0, err
    assert [Path(r).resolve() for r in ran] == [(dirs["a"] / "sub").resolve()]


def test_a_push_from_a_worktree_checks_that_worktree(
        dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    code, err, ran = _hook(monkeypatch, capsys, PUSH, dirs["a"])
    assert code == 0, err
    assert [Path(r).resolve() for r in ran] == [dirs["a"].resolve()]


# --- _widen_to_project -------------------------------------------------------------


def _workspace(tmp_path: Path, name: str = "ws") -> Path:
    ws = tmp_path / name
    (ws / ".git").mkdir(parents=True)
    return ws.resolve()


def test_a_project_dir_without_git_does_not_widen_the_workspace(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "plain"
    ws = _workspace(project)  # the workspace has .git, its parent (the project dir) has none
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "elsewhere"))
    assert guard_plugin._widen_to_project(ws) == ws


def test_a_project_dir_with_git_still_widens_to_the_checkout(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "proj"
    (project / ".git").mkdir(parents=True)
    ws = project / ".worktrees" / "w"
    ws.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "elsewhere"))
    assert guard_plugin._widen_to_project(ws.resolve()) == project.resolve()


def test_a_git_directory_at_the_home_directory_does_not_widen_the_boundary(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A dotfiles repository at ~ must not make every directory under ~ the workspace."""
    home = tmp_path / "home"
    (home / ".git").mkdir(parents=True)
    project = home / "work" / "proj"
    project.mkdir(parents=True)
    ws = project / ".worktrees" / "w"
    ws.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert guard_plugin._widen_to_project(ws.resolve()) == ws.resolve()


def test_a_git_directory_above_the_home_directory_does_not_widen_the_boundary(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".git").mkdir()
    home = tmp_path / "users" / "me"
    project = home / "proj"
    ws = project / "w"
    ws.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert guard_plugin._widen_to_project(ws.resolve()) == ws.resolve()


def test_a_git_directory_at_a_filesystem_root_does_not_widen_the_boundary(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(tmp_path.resolve().anchor)
    monkeypatch.setattr(Path, "exists", lambda self: self == root / ".git" or self.is_dir())
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "elsewhere"))
    ws = tmp_path.resolve() / "ws"
    assert guard_plugin._widen_to_project(ws) == ws


# --- the guard against real bash ---------------------------------------------------

_STUB_GIT = """#!/bin/sh
if [ "$1" = -C ]; then cd "$2" || exit 1; shift 2; fi
case "$1" in
  worktree) if [ "$2" = add ]; then mkdir -p "$3"; fi ;;
  clone) mkdir -p "$3" ;;
esac
for word in "$@"; do
  if [ "$word" = push ]; then echo "pushed:$(pwd -P)" >> "$PUSHLOG"; exit 0; fi
done
exit 0
"""


def _generate(rng: random.Random, dirs: list[str], depth: int = 0, rare: float = 0.08) -> str:
    """A random command from a small grammar of cd, assignments, pipes, groups, if/for and lists.

    The last four entries of the choice are the shapes of #576: a push in a substitution,
    a function, variables set by other builtins than ``=``, and a directory made by
    ``mkdir``. Each is one entry, so a command stays mostly plain and few commands push
    from two directories (which is a refusal).
    """
    def atom() -> str:
        target = rng.choice(dirs)
        substitution = rng.choice([
            f"x=$({PUSH})", f'echo "$(cd {target}; {PUSH})"', f"x=`cd {target}; {PUSH}` y",
            f"echo $(cd {target} && {PUSH})", f"echo `{PUSH}` y", f"y=$(cd {target}; true)"])
        function = rng.choice([
            "f() { true; }", "f", f"f() {{ cd {target}; }}", f"f() {{ cd {target}; {PUSH}; }}",
            f"f() {{ {PUSH}; }}", f"function f {{ cd {target}; }}", f"function f {{ {PUSH}; }}"])
        variable = rng.choice([
            f"read D < <(echo {target})", f"printf -v D %s {target}", "let D=3",
            f"declare D={target}", f"local D={target}", "read -r D < <(echo x)", "local D"])
        made = rng.choice([f"mkdir -p {dirs[-1]}", f"mkdir -p {dirs[-1]}/x",
                           f"git -C {dirs[-1]} status"])
        if rng.random() < rare:  # the shapes of the second round: makers other than mkdir, a cd to
            # what they made, and the substitutions that the lexer reads wrongly
            return rng.choice([
                "mkdir -p {n1,n2}", "git worktree add n1", "git clone u n1", "cp -r ../a n1",
                'mkdir -p "$HOME/n1"', "mkdir -p ~/n1", "git worktree list", "git fetch",
                "cd n1", "cd ../n1", "cd $HOME/n1", "cd ~/n1", "git -C n1 status",
                f'echo "a $(echo "$(cd {target}; {PUSH})")"',
                f"echo $(echo '('); cd {target}; {PUSH}", f"echo $(echo ')'); cd {target}; {PUSH}",
                f"echo `echo '('; cd {target}; {PUSH}`", f"echo $(cd {target}; echo '('); {PUSH}"])
        return rng.choice([
            PUSH, PUSH, f"cd {target}", f"cd {target}", f"cd {target}", "cd ..", "cd -",
            "cd sub", f"D={target}", 'cd "$D"', 'cd "$D"', "echo hi", "true", "false",
            "git status", "mkdir -p x", "cd x", f"cd {dirs[-1]}", f"cd {dirs[-1]}/x",
            substitution, function, variable, made,
        ])

    if depth >= 3 or rng.random() < 0.3:
        return atom()
    first, second = (_generate(rng, dirs, depth + 1, rare) for _ in range(2))
    shape = rng.randrange(15)
    return [
        f"{first} && {second}", f"{first} || {second}", f"{first}; {second}",
        f"{first} | {second}", f"({first}); {second}", f"{{ {first}; }}; {second}",
        f"{first} & {second}", f"if {first}; then {second}; fi",
        f"for i in 1 2; do {first}; done; {second}", f"{first}\n{second}",
        f"if {first}; then {second}; else {first}; fi", f"! {first}; {second}",
        f"if {first} && false; then {second}; else {first}; fi",
        f"if {first}; then {second}; elif {second}; then {first}; else {second}; fi",
        f"{first} && {second} || {first}",
    ][shape]


def _generate_ordinary(rng: random.Random, dirs: list[str], missing: str) -> str:
    """A command of the kind an agent writes every day, ending in a push (#576, round 3).

    Test runners, ``gh pr create --body "$(cat "$F")"``, assignments and echo with nested double
    quotes in a substitution, commit messages that mention cd, parentheses and backquotes,
    quoted heredoc messages, fetch, worktree list/add, clone, mkdir, a cd to an existing directory
    (rarely to a missing one) and the ``-C`` forms. None of it is an odd shape: a refusal of one
    is a false refusal, so the test counts them. A heredoc step ends with a newline after its
    terminator line and the next step follows it without a separator, so bash runs the rest (#584).
    """
    existing = rng.choice(dirs)
    steps = [
        "pytest -q", "npm test", "make test", "ruff check .", "uv run pytest -q 2>&1 | tail -5",
        'gh pr create --body "$(cat "$F")"', 'X="$(cat "$F")"',
        'gh pr create --title t --body "$(cat "$F")"',
        'echo "$(git log -1 --format="%s")"', 'BODY="$(git log -1 --format="%b")"',
        'git commit -m "fix: cd (x) `y` mkdir and push"',
        'git commit -m "fix: cd, mkdir and push $(git log -1 --format="%s")"',
        "git commit -m 'fix: cd to `x` (mkdir) and push'",
        "git commit -F - <<'EOF'\nfix: cd (x) `y` mkdir push\nEOF\n",  # the newline ends the heredoc
        'git commit -m "$(cat <<\'EOF\'\nfix: cd (x) `y`\nEOF\n)"',
        "x=$((1<<n))", "echo $((2<<n)) done", "git fetch origin", "git worktree list", "git worktree add n1", "git clone u n1",
        "mkdir -p n1", "git add -A", "git status --short | head -3", f"git -C {existing} status",
        f"cd {existing}", f"cd {existing}", f"cd {existing}",
    ]
    if rng.random() < 0.1:
        steps.append(f"cd {missing}")
    chosen = [rng.choice(steps) for _ in range(rng.randint(0, 3))]
    if rng.random() < 0.5:
        chosen.append(f"cd {existing}")
    push = rng.choice(["git push origin HEAD:refs/heads/x", f"git -C {existing} push origin x"])
    command = ""
    for step in [*chosen, push]:
        if command and not command.endswith("\n"):  # a heredoc ends with its newline: no separator
            command += rng.choice(["; ", " && ", "\n"])
        command += step
    return command


def _real_directories(command: str, cwd: Path, bin_dir: Path) -> set[str]:
    log = bin_dir / "pushed.log"  # the stub appends here, so a push inside `$( )` is seen too
    env = {"PATH": f"{bin_dir}{os.pathsep}/usr/bin:/bin", "HOME": str(cwd), "PUSHLOG": str(log),
           "F": str(bin_dir / "git")}
    subprocess.run(["bash", "-c", command], cwd=cwd, env=env, capture_output=True,
                   text=True, timeout=30, stdin=subprocess.DEVNULL)
    lines = log.read_text().splitlines() if log.exists() else []
    log.unlink(missing_ok=True)
    return {line.removeprefix("pushed:") for line in lines if line.startswith("pushed:")}


def compare_with_bash(seed: int, count: int, ordinary: bool = False,
                      ) -> tuple[list[tuple[str, str, list[str]]], int, int]:
    """Run ``count`` seeded random commands in bash with a stub git and ask the guard for each.

    The commands come from the odd-shape grammar, or from the grammar of ordinary commands.
    Returns the wrong answers (command, guard directory, real directories), the
    number of refusals and the number of commands that were located.
    """
    root = Path(tempfile.mkdtemp()).resolve()
    try:
        bin_dir = root / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").write_text(_STUB_GIT)
        (bin_dir / "git").chmod(0o755)
        for tool in ("gh", "pytest", "npm", "make", "ruff", "uv"):  # tools that do nothing
            (bin_dir / tool).write_text("#!/bin/sh\nexit 0\n")
            (bin_dir / tool).chmod(0o755)
        for name in ("a/sub", "b", "c", "elsewhere"):
            (root / "w" / name).mkdir(parents=True, exist_ok=True)
        base = root / "w" / "elsewhere"
        # the grammar's directory names are absolute for the shell and relative ones for `cd`;
        # the last one never exists
        dirs = [str(root / "w" / n) for n in ("a", "b", "c", "a/sub")] + ["sub", "..",
                                                                          str(root / "w" / "new")]
        here = [f"cat <<{quote}\n{body}\nEOF" for quote in ("EOF", "'EOF'")
                for body in ("$(cd {t}; " + PUSH + ")", "`" + PUSH + "`")]
        rng = random.Random(seed)
        wrong: list[tuple[str, str, list[str]]] = []
        refused = checked = 0
        for _ in range(count):
            if ordinary:
                command = _generate_ordinary(rng, dirs[:4], dirs[-1])
            else:
                command = _generate(rng, dirs)
            if not ordinary and rng.random() < 0.1:  # a heredoc whose body holds a substitution
                command = rng.choice(here).format(t=rng.choice(dirs)) + "\n" + command
            real = _real_directories(command, base, bin_dir)
            for name in ("x", "new", "n1", "n2"):  # what `mkdir -p` of the command just run made
                for made in (root / "w").rglob(name):
                    shutil.rmtree(made, ignore_errors=True)
            try:
                got = guard_adapter.push_directory(command, str(base))
            except guard_adapter.UnresolvedPushTarget:
                refused += 1
                continue
            checked += 1
            if real and {os.path.realpath(got)} != real:
                wrong.append((command, got, sorted(real)))
        wrong = [(c.replace(str(root), ""), g.replace(str(root), ""),
                  [r.replace(str(root), "") for r in rs]) for c, g, rs in wrong]
        return wrong, refused, checked
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("seed", [326, 570, 1, 2, 3])
def test_push_directory_never_names_another_directory_than_real_bash(seed: int) -> None:
    """Seeded random commands run in bash with a stub git: the guard gives that directory or refuses."""
    wrong, refused, checked = compare_with_bash(seed, 400)
    assert not wrong, "\n".join(repr(w) for w in wrong[:6])
    # Most commands are located, not refused: a guard that refuses everything is never wrong.
    # The bound is 1.5, not 4 (#576): the rule "a cd or -C to a missing directory after a command
    # that may make one is refused" and the refused shapes of `$( )` make about 31 of 100 grammar
    # commands refusals. Measured over seeds 1 to 25 of 400 commands: checked/refused 1.86 to 2.74,
    # 6900 and 3100 in all (2.23); the lowest is seed 25 (260, 140) and the next seed 12 (1.96).
    # These five seeds: 2.01 (326: 267, 133), 2.31 (570: 279, 121), 2.20 (1: 275, 125), 1.99
    # (2: 266, 134), 2.36 (3: 281, 119); so 1.5 leaves 0.49 under the lowest of them and 0.36
    # under the lowest of all 25 seeds. A guard that refuses everything is never wrong, so the
    # bound stays; the seeds are fixed, so it cannot flake. 326 and 570 are the seeds of #326
    # and #570.
    assert checked * 2 > 3 * refused, (checked, refused)


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("seed", [326, 570, 1, 2, 3])
def test_ordinary_commands_are_located_as_real_bash_does_and_rarely_refused(seed: int) -> None:
    """Seeded ordinary commands (``_generate_ordinary``): never wrong, and refused only rarely.

    The generator ends a heredoc with a newline after its terminator line, so bash runs what
    follows it (before #584 it wrote ``EOF; git push``, so the heredoc never ended and bash ran
    nothing after it: the test measured the generator). Measured against real bash over seeds 1 to
    10, 326 and 570 of 400 commands each (4800 in all): this head refuses 3.8 % (182) and is wrong on
    none. Per seed: 3.0 % (1), 3.0 % (2), 6.0 % (3), 3.2 % (4), 3.0 % (5), 3.5 % (6), 4.2 % (7),
    5.0 % (8), 3.8 % (9), 3.2 % (10), 2.8 % (326), 4.8 % (570). The causes: 180 are a cd after
    ``&&`` behind a command that can fail (``pytest -q && cd a && git push``, the rule of #326
    that stays), 2 are a ``cd`` to a directory that does not exist behind a command that may have
    made it. ``main`` (abee6ae0) on the same commands refuses 10.3 % (496), also wrong on none: 324 of
    them are ``$((1<<n))`` read as a heredoc without a terminator, 11 a backquote in double quotes
    and one in single quotes in one text (both located since #584), the rest those of this head.
    The bound is 8 %, the highest of the seeds (6.0 %) plus a margin: it fails if the refusals of
    ordinary commands grow; the seeds are fixed, so it cannot flake.
    """
    wrong, refused, checked = compare_with_bash(seed, 400, ordinary=True)
    assert not wrong, "\n".join(repr(w) for w in wrong[:6])
    assert refused * 100 <= 8 * (refused + checked), (checked, refused)


# --- speed: a command near the 256 KiB limit -----------------------------------------

_NEAR_LIMIT = 250 * 1024
_SLOW_ENOUGH = 10.0  # seconds; generous, an idle machine takes well under one (#570)


@pytest.mark.parametrize("unit", [
    "echo hi; ",
    "V{i}=x{i}; echo $V{i}; ",
    "V{i}=y; if x; then V{i}=z; fi; ",
    "D{i}={a}; cd $D{i}; ",
    "(cd {a}; true); ",
    "if x; then echo a; fi; ",
    "x{i}=$(date); ",
    "x{i}=$(echo $(date)); ",
    "y{i}=`date`; ",
    "z=$(cd {a}; true); ",
    "mkdir -p d{i}; ",
    "mkdir -p d{i}; cd {a}; ",
], ids=["lists", "variables", "ifs-with-variables", "cd-variables", "subshells", "ifs",
        "substitutions", "nested-substitutions", "backquotes", "substitutions-with-cd", "mkdirs",
        "mkdirs-and-cds"])
def test_a_command_near_the_size_limit_is_walked_fast(
        unit: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    monkeypatch.chdir(dirs["elsewhere"])
    a = dirs["a"].as_posix()
    count = _NEAR_LIMIT // len(unit.format(i=10000, a=a))
    command = "".join(unit.format(i=i, a=a) for i in range(count)) + f"cd {a}; {PUSH}"
    assert len(command) < 256 * 1024
    start = time.perf_counter()
    got = guard_adapter.push_directory(command, str(dirs["elsewhere"]))
    elapsed = time.perf_counter() - start
    assert _same(got, dirs["a"])
    assert elapsed < _SLOW_ENOUGH, f"{elapsed:.1f}s"
