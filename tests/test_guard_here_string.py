"""A here-string and a line-final backquote do not hide the lines after them (#578)."""

from __future__ import annotations

import random
import subprocess

import pytest

from agentic_pipeline import guard_plugin


@pytest.fixture
def guard(monkeypatch, tmp_path):
    inside = tmp_path / "workspace"
    outside = tmp_path / "elsewhere"
    for path in (inside, outside):
        path.mkdir()
        subprocess.run(["git", "init", "-q", str(path)], check=True)
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #578 env var name, not a credential
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(inside))  # g0:allow:secrets #578 env var name, not a credential
    monkeypatch.chdir(inside)
    monkeypatch.setattr(guard_plugin, "OUTSIDE", outside.as_posix(), raising=False)
    return guard_plugin


def _blocked(result) -> bool:
    return bool(result) and result.get("action") == "block"


FORBIDDEN = {
    "push-default": "git push origin main",
    "push-no-refspec": "git push",
    "git-outside": "git -C {outside} status",
    "db-destructive": "psql -c 'DROP DATABASE production'",  # db-guard:allow:db-name-guard #578 fixture the guard must refuse
    "guard-config": "echo x > .mcp.json",
}

# (prefix line, tag): the forbidden command is the next line.
PREFIXES = {
    "here-string": "cat <<< hello\n",
    "here-string-grep": "grep x <<< hello\n",
    "here-string-then-heredoc": "cat <<< hi <<EOF\nbody\nEOF\n",
    "heredoc-then-here-string": "cat <<EOF <<< hi\nbody\nEOF\n",
    "backquote": "echo hi `\n",
    "backquote-grep": "grep x `\n",
    "backquote-cat": "cat `\n",
}


@pytest.mark.parametrize("prefix", sorted(PREFIXES))
@pytest.mark.parametrize("rule", sorted(FORBIDDEN))
def test_forbidden_command_after_here_string_or_backquote_is_refused(guard, rule, prefix):
    command = PREFIXES[prefix] + FORBIDDEN[rule].format(outside=guard.OUTSIDE)
    assert _blocked(guard._on_pre_tool_call("terminal", {"command": command})), command


def test_here_string_is_not_a_heredoc(guard):
    strip = guard._strip_heredoc_bodies
    assert strip("cat <<< hello\necho second\necho third") == "cat <<< hello\necho second\necho third"
    assert strip("cat <<<EOF\na\nEOF") == "cat <<<EOF\na\nEOF"
    # A real heredoc keeps working, before or after a here-string.
    assert strip("cat <<EOF\nbody\nEOF\necho z") == "cat <<EOF\necho z"
    assert strip("cat <<-EOF\n\tbody\n\tEOF\necho z") == "cat <<-EOF\necho z"
    assert strip("cat <<'EOF'\nbody\nEOF\necho z") == "cat <<'EOF'\necho z"
    assert strip('cat <<"EOF"\nbody\nEOF\necho z') == 'cat <<"EOF"\necho z'
    assert strip("cat <<< hi <<EOF\nbody\nEOF\necho z") == "cat <<< hi <<EOF\necho z"
    assert strip("cat <<EOF <<< hi\nbody\nEOF\necho z") == "cat <<EOF <<< hi\necho z"


PUSH = "git pu" + "sh"  # built in parts like tests/test_guard_push_refs.py
PUSH_VARIANTS = [
    PUSH, f"{PUSH} origin", f"{PUSH} origin main", f"{PUSH} -f origin main",
    f"{PUSH} origin HEAD:main", f"{PUSH} origin +main", f"{PUSH} origin HEAD:refs/heads/main",
    f"git -c a=b {PUSH.split()[1]} origin main", f"git -C . {PUSH.split()[1]} origin main",
    f"{PUSH} --all origin", f"{PUSH} --mirror origin", f"{PUSH} --delete origin main",
]
COMMENT_LINES = {
    "comment": "# note `",
    "echo-hash": "echo a #`",
    "comment-crlf": "# note `\r",
}


@pytest.mark.parametrize("push", PUSH_VARIANTS)
@pytest.mark.parametrize("comment", sorted(COMMENT_LINES))
def test_push_after_comment_ending_in_backquote_is_refused(guard, comment, push):
    command = COMMENT_LINES[comment] + "\n" + push
    assert _blocked(guard._on_pre_tool_call("terminal", {"command": command})), repr(command)


@pytest.mark.parametrize("push", [f"{PUSH} origin main", f"{PUSH} origin"])
def test_push_split_over_powershell_continuation_is_judged_whole(guard, push):
    split = push.replace(" origin", " origin `\n ", 1)
    assert _blocked(guard._on_pre_tool_call("terminal", {"command": split})), repr(split)


AFTER_BACKQUOTE = ["`", "` ", "`\t"]  # a space or tab after it is no continuation
EOLS = ["\n", "\r\n"]


@pytest.mark.parametrize("push", PUSH_VARIANTS)
@pytest.mark.parametrize("tail", AFTER_BACKQUOTE)
@pytest.mark.parametrize("eol", EOLS)
@pytest.mark.parametrize("comments", [1, 2])
def test_push_ending_in_backquote_after_comments_ending_in_backquote_is_refused(
        guard, comments, eol, tail, push):
    lines = ["# note " + tail] * comments + [push + " " + tail, "echo done"]
    command = eol.join(lines)
    assert _blocked(guard._on_pre_tool_call("terminal", {"command": command})), repr(command)


@pytest.mark.parametrize("push", PUSH_VARIANTS)
def test_push_ending_in_backquote_as_last_line_after_comment_is_refused(guard, push):
    command = f"echo a #`\n# more `\n{push} `\n"
    assert _blocked(guard._on_pre_tool_call("terminal", {"command": command})), repr(command)


@pytest.mark.parametrize("command", [
    f"git commit -F - <<'EOF'\nit's a message\nEOF\n{PUSH} origin HEAD:refs/heads/x",
    f"git commit -m \"it's fine\"\n{PUSH} origin HEAD:refs/heads/x",
    f"git commit -m 'say \"hi\"'; {PUSH} origin HEAD:refs/heads/x",
    f"{PUSH} origin HEAD:refs/heads/x `\n  # it's a note",
    # a gh pr create heredoc whose Markdown has an apostrophe line ending in a backquote
    "gh pr create --title t --body \"$(cat <<'EOF'\n## Summary\nit's the `foo`\nit's a `\nEOF\n)\"\n"
    f"{PUSH} origin HEAD:refs/heads/claude/x",
    # PowerShell here-strings with an apostrophe, then a push to a feature branch
    f"@'\nit's text\n'@ | Set-Content f.txt\n{PUSH} origin HEAD:refs/heads/claude/x",
    f"@\"\nsay \"hi\" and \"bye\nit's\n\"@ | Set-Content f.txt\n{PUSH} origin HEAD:refs/heads/claude/x",
    f"$body = @'\nit's text\n'@\n{PUSH} origin HEAD:refs/heads/claude/x",
    f"$body = @\"\nit's \"odd\n\"@\n{PUSH} origin HEAD:refs/heads/claude/x",
])
def test_push_with_apostrophes_in_balanced_text_is_allowed(guard, command):
    assert not _blocked(guard._on_pre_tool_call("terminal", {"command": command})), repr(command)


def test_push_readings(guard):
    readings = guard._push_readings
    assert readings("plain") == ["plain"]
    assert readings("# c `\ngit x") == ["# c  git x", "\ngit x"]
    assert readings("git a `\r\n b") == ["git a   b", "\n b"]
    # a backquote line after a comment line ending in a backquote keeps its text
    assert readings("# c `\ngit x `\ny") == ["# c  git x  y", "\ngit x \ny"]
    assert readings("# c `\r\n# d `\r\ngit x `\r\n") == ["# c  # d  git x  ", "\n# d \ngit x \n"]
    assert readings("git a `\ngit x `\ny")[1] == "\n\ny"  # no comment: emptied


def test_join_continuations_readings(guard):
    join = guard._join_continuations
    assert join("ma\\\nin") == "main"
    assert join("a `\nb") == "a  b"  # push checks: PowerShell reading only
    both = join("a `\nb", both=True)
    assert both == "a  b\na \nb"
    assert join("plain\ntext", both=True) == "plain\ntext"


ORDINARY = [
    "cat <<< hello\necho second\necho third",
    "git commit -F - <<'EOF'\nfix a bug in `foo`\nand more `\nEOF",
    "cat <<EOF\nending with a backquote `\nmore\nEOF",
    "echo 'text ending in a backquote `\nnext line'",
    "git log `\n  --oneline `\n  -5",
    "Get-ChildItem `\n  -Recurse `\n  -Filter *.py",
    "git push origin `\n  HEAD:refs/heads/claude/x",
    "grep -n word <<< 'a b c'\nls",
    "read -r a <<< \"$x\"\necho done",
]


@pytest.mark.parametrize("command", ORDINARY)
def test_ordinary_commands_still_pass(guard, command):
    assert not _blocked(guard._on_pre_tool_call("terminal", {"command": command})), command


def test_strip_heredoc_bodies_unchanged_without_here_string_or_backquote(guard):
    old = _old_strip
    rng = random.Random(578)
    pieces = ["cat", "<<EOF", "<<-EOF", "<<'EOF'", '<<"EOF"', "<<", "EOF", "x", "a=1<<3",
              "|", "echo", "'q'", "\\", "# c", "$(x)", "<", "<<A", "A", "<<-  B", "B"]
    for _ in range(3000):
        lines = [" ".join(rng.choice(pieces) for _ in range(rng.randint(0, 5)))
                 for _ in range(rng.randint(1, 6))]
        command = "\n".join(lines)
        if "<<<" in command or any(line.endswith("`") for line in lines):
            continue
        assert guard._strip_heredoc_bodies(command) == old(command), command


def _old_strip(command: str) -> str:
    import re

    terminator = ""
    kept: list[str] = []
    for line in command.split("\n"):
        if terminator:
            if line.strip() == terminator:
                terminator = ""
            continue
        kept.append(line)
        marker = re.search(r"<<-?\s*['\"]?([A-Za-z_]\w*)['\"]?", line)
        if marker:
            terminator = marker.group(1)
    return "\n".join(kept)
