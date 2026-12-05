"""A push in text the guard cannot split, and in backquote shapes that hid it (#582).

The push strings are built from the ``PUSH`` of tests/test_guard_push_refs.py.
"""

from __future__ import annotations

import pytest

from agentic_pipeline import guard_plugin

PUSH = "git pu" + "sh"
FEATURE = f"{PUSH} origin HEAD:refs/heads/claude/x"


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #582 env var name, not a credential
    monkeypatch.delenv("HERMES_KANBAN_WORKSPACE", raising=False)  # g0:allow:secrets #582 env var name, not a credential


def _decision(command: str):
    return guard_plugin._on_pre_tool_call("terminal", {"command": command})


def _blocked(command: str) -> bool:
    result = _decision(command)
    return bool(result) and result.get("action") == "block"


# Requirement 1: a push the structural split cannot see because later text is unreadable.
@pytest.mark.parametrize("command", [
    f"{PUSH} >out\necho don't",
    f"{PUSH} > log.txt\necho \"unbalanced",
    f"{PUSH} origin >out\necho don't",
    f"{PUSH} origin >out\necho don't\\",
    f"{PUSH}\necho don't",
    f"{PUSH} origin main\necho don't",
    f"{PUSH} >out \\",
    f"echo don't\n{PUSH} origin main",
    f"echo \"; {PUSH} origin HEAD:refs/heads/claude/x",  # a push may hide after the quote
    f"echo it's; {PUSH} origin HEAD:refs/heads/claude/x",
    f"cat <<EOF\nbody\nEOF\n{PUSH} >out\necho don't",
    f"@'\nit's\n'@\n{PUSH} >out\necho don't",
])
def test_push_in_unsplittable_text_is_refused(command):
    assert _blocked(command), repr(command)


def test_refusal_names_the_cause_and_a_separate_command():
    for command in (f"{PUSH} >out\necho don't", f"echo \"; {FEATURE}"):
        message = _decision(command)["message"]
        assert "unbalanced quote" in message and "separate command" in message, message


@pytest.mark.parametrize("command", [
    FEATURE,
    f"{FEATURE} \\",  # a trailing backslash after a whole push
    f"{FEATURE} 'oops",  # the readable part is a whole push to a feature branch
    f"{FEATURE}\necho don't",
    f"# it's a note\n{FEATURE}",
    f"{FEATURE} # it's fine",
    # heredocs (quoted, unquoted, <<-) and here-strings are data before quotes are counted
    f"git commit -F - <<'EOF'\nit's a message\nEOF\n{FEATURE}",
    f"cat <<EOF\nit's the {PUSH} flow\nEOF\n{FEATURE}",
    f"cat <<-EOF\n\tit's\n\tEOF\n{FEATURE}",
    "gh pr create --title t --body \"$(cat <<'EOF'\n## Summary\nit's the `foo`\nit's a `\nEOF\n)\"\n"
    f"{FEATURE}",
    f"@'\nit's text\n'@ | Set-Content f.txt\n{FEATURE}",
    f"@\"\nsay \"hi\" and \"bye\nit's\n\"@ | Set-Content f.txt\n{FEATURE}",
    f"$body = @'\nit's the {PUSH} flow\n'@\n{FEATURE}",
    f"$body = @\"\nit's \"odd\n\"@\n{FEATURE}",
])
def test_ordinary_text_with_quotes_stays_allowed(command):
    assert not _blocked(command), repr(command)


def test_push_segments_reads_the_part_it_can():
    segments, unsplittable, unreadable = guard_plugin._push_segments(f"{PUSH} >out\necho don't")
    assert (unsplittable, unreadable) == (True, False)
    assert [PUSH.split()[0], PUSH.split()[1]] in segments
    assert guard_plugin._push_segments(f"echo \"x; {PUSH}")[2] is True
    assert guard_plugin._push_segments(FEATURE) == (guard_plugin._command_segments(FEATURE), False, False)


# Requirement 2: a `#` directly after an operator starts a comment.
OPERATORS = [";", "&&", "||", "|", "&", "(", "; ", "&& "]
PUSHES = [PUSH, f"{PUSH} origin", f"{PUSH} origin main", f"{PUSH} --all origin",
          f"{PUSH} origin HEAD:main"]


@pytest.mark.parametrize("push", PUSHES)
@pytest.mark.parametrize("operator", OPERATORS)
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_push_after_operator_comment_ending_in_backquote_is_refused(operator, push, eol):
    command = eol.join([f"echo a{operator}# note `", f"{push} `", "echo done"])
    assert _blocked(command), repr(command)


@pytest.mark.parametrize("operator", OPERATORS)
def test_chain_of_comments_after_operator(operator):
    command = f"echo a{operator}#c `\n# more `\n{PUSH} origin main `\n"
    assert _blocked(command), repr(command)


def test_push_readings_see_a_comment_after_an_operator():
    readings = guard_plugin._push_readings
    assert readings(f"a;# c `\n{PUSH} `\ny")[1].split("\n")[1] == f"{PUSH} "
    # no comment: the line is emptied, as before
    assert readings(f"a; c `\n{PUSH} `\ny")[1].split("\n")[1] == ""


# Requirement 3: a push split by a PowerShell continuation after a comment line.
@pytest.mark.parametrize("comment", ["# note `", "echo a # note `", "echo a;# note `",
                                     "true &&# note `", "(# note `"])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize("continuation", ["  HEAD:refs/heads/claude/x", " HEAD:refs/heads/claude/x",
                                          "HEAD:refs/heads/claude/x", "refs/heads/claude/x"])
def test_continued_push_after_comment_is_judged_joined(comment, eol, continuation):
    command = eol.join([comment, f"{PUSH} origin `", continuation])
    assert not _blocked(command), repr(command)


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize("tail", ["  HEAD:refs/heads/claude/x\"", "  HEAD:refs/heads/claude/x${B}\"",
                                  "  HEAD:refs/heads/claude/x$B\"", "  HEAD:refs/heads/claude/x'"])
@pytest.mark.parametrize("opening", [
    "echo \"",  # double quotes: bash pairs the two backquotes as a substitution
    "cat <<EOF",  # unquoted heredoc body
    "cat <<-EOF",
    "cat <<< \"",  # here-string
    "echo '",  # single quote still open
    "echo \"a\"; echo \"",
])
def test_comment_inside_an_open_construct_is_not_joined(opening, tail, eol):
    # bash runs `git push origin` without the continuation (a substitution, or data), so it is refused
    command = eol.join([opening, "# note `", f"{PUSH} origin `", tail, "EOF"])
    assert _blocked(command), repr(command)
    assert _blocked(eol.join([opening, "# note `", f"{PUSH} origin `", tail])), repr(command)


def test_joined_reading_needs_a_closed_text_before_the_comment():
    safe = guard_plugin._joined_reading_is_safe_in_bash
    assert safe(["# note `", f"{PUSH} origin `", "  HEAD:x"], 1)
    assert safe(["echo 'a'", "echo a # note `", f"{PUSH} origin `", "  HEAD:x"], 2)
    assert not safe(["echo \"", "# note `", f"{PUSH} origin `", "  HEAD:x\""], 2)
    assert not safe(["cat <<EOF", "# note `", f"{PUSH} origin `", "  HEAD:x"], 2)
    assert not safe(["x <<< '", "# note `", f"{PUSH} origin `", "  HEAD:x"], 2)


@pytest.mark.parametrize("continuation", ["  main", "  HEAD:main", " refs/heads/main", "refs/heads/main",
                                          "  --all"])
def test_continued_push_after_comment_to_main_is_still_refused(continuation):
    command = f"# note `\n{PUSH} origin `\n{continuation}"
    assert _blocked(command), repr(command)


def test_chain_of_continuations_after_comment():
    # a second backquote closes a substitution in bash, so the chain is not safe in both readings
    for tail in ("HEAD:refs/heads/claude/x", "main"):
        refused = f"# note `\n{PUSH} `\n  origin `\n  {tail}"
        assert _blocked(refused), repr(refused)


@pytest.mark.parametrize("substituted", ["./evil.sh", "main", "HEAD:main", "--all", "echo main"])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_backquote_substitution_as_refspec_after_comment_is_refused(substituted, eol):
    # PowerShell: the joined push `git push origin ./evil.sh`; bash: the output of the
    # substitution is the refspec. Both readings must be allowed.
    command = eol.join(["# note `", f"{PUSH} origin `", f"{substituted} `"])
    assert _blocked(command), repr(command)
    command = eol.join(["# note `", f"{PUSH} origin `", f"{substituted} `", "echo done"])
    assert _blocked(command), repr(command)


def test_dollar_paren_in_the_rest_of_a_continued_push_is_refused():
    command = f"# note `\n{PUSH} origin `\n  HEAD:refs/heads/claude/$(echo x)"
    assert _blocked(command), repr(command)


# Requirement 5: `file://C:/x` is a drive path on Windows, not a share.
def test_file_url_with_a_drive_authority_is_a_drive_path():
    assert guard_plugin._file_url_path("file://C:/ws/.mcp.json", True) == "C:/ws/.mcp.json"
    assert guard_plugin._file_url_path("file://c|/ws/x", True) == "c:/ws/x"
    assert guard_plugin._file_url_path("file://host/share/x", True) == "//host/share/x"
    assert guard_plugin._file_url_path("file://C:/ws/x", False) == "//C:/ws/x"
