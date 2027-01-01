"""Rule G-I: issue relationships are set with gh's flags, not written in the body (#892).

A help, not a boundary: every body the rule cannot read is allowed.
"""

from __future__ import annotations

import os

import pytest

from agentic_pipeline import activity_ledger, guard_adapter, guard_plugin

URL = "https://github.com/janne022/agentic-pipeline/issues/12"


@pytest.fixture(autouse=True)
def _no_bypass(monkeypatch):
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #892 env var name, not a credential
    monkeypatch.delenv("HERMES_KANBAN_WORKSPACE", raising=False)  # g0:allow:secrets #892 env var name, not a credential


def run(command, cwd=None):
    args = {"command": command}
    if cwd is not None:
        args["cwd"] = str(cwd)
    return guard_plugin._on_pre_tool_call("terminal", args)


def refused(command, cwd=None):
    directive = run(command, cwd)
    assert directive is not None, command
    assert directive["message"].startswith("[G-I] "), directive
    return directive["message"]


def create(body):
    """A `gh issue create` with the body as one single-quoted word."""
    return "gh issue create --title t --body '" + body.replace("'", "'\\''") + "'"


# --- the text forms -----------------------------------------------------------------

REFUSED = [
    "Part of #12",
    "part of #12.",
    "PART OF #12",
    "Parent #12",
    "Parent: #12",
    "Blocked by #12",
    "Blocked by: #12",
    "Depends on #12",
    "Blocks #12",
    "Blocking #12",
    "Needs #12",
    "Sub-issue of #12",
    "Part of owner/repo#12",
    f"Part of {URL}",
    f"Part of [#12]({URL})",
    "- Part of #12",
    "* Blocked by #12",
    "1. Depends on #12",
    "> Part of #12",
    "## Blocked by #12",
    "**Part of** #12",
    "**Blocked by:** #12",
    "_Needs #12_",
    "- [ ] Part of #12",
    "Some text. Part of #12",
    "Is it ready? Blocked by #12 for now.",
    "First line\n\nPart of #12\n",
    "- [ ] #12",
    "- [x] #12",
    "* [ ] owner/repo#12",
    f"- [ ] {URL}",
    "1. [ ] **#12**",
    "  - [ ] #12.",
]

ALLOWED = [
    "Nothing to see.",
    "found in #12",
    "Found in #12 while testing.",
    "fixed by #34",
    "see #5",
    "See #5. Fixed by #6",
    "It needs #12 to land first, says the owner",
    "Needs step 1",
    "This is part of the design (#12)",
    "- [ ] #12 gets a test",
    "- [ ] Test the fix from #12",
    "- #12",
    "#12",
    "```\nPart of #12\n```",
    "~~~text\n- [ ] #12\n~~~",
    "````\n```\nBlocked by #12\n````",
    "```\nPart of #12",
    "Write `Part of #12` in the body",
    "`Part of #12`",
    '"Part of #12" is refused',
    'The old body said "Done. Blocked by #3." at the end',
    "Parenthood #12",
    "Part of #12abc",
    "Needs: nothing",
]


@pytest.mark.parametrize("body", REFUSED)
def test_relationship_text_is_refused(body):
    refused(create(body))


@pytest.mark.parametrize("body", ALLOWED)
def test_ordinary_mention_is_allowed(body):
    assert run(create(body)) is None


def test_the_message_names_the_line_and_the_create_flags():
    message = refused(create("Intro\n- Blocked by #12\nmore"))
    assert "- Blocked by #12" in message
    for flag in ("--parent N", "--blocked-by N", "--blocking N", "type/", "area/"):
        assert flag in message, flag
    assert "--add-" not in message
    assert activity_ledger.refusal_rule_id(message) == "G-I"


def test_the_message_for_edit_names_the_edit_flags():
    message = refused("gh issue edit 3 --body 'Part of #12'")
    for flag in ("--parent N", "--add-sub-issue N", "--add-blocked-by N", "--add-blocking N"):
        assert flag in message, flag


def test_the_matching_flag_does_not_excuse_the_text():
    message = refused("gh issue create --parent 12 --body 'Part of #12'")
    assert "Remove that line" in message


def test_a_long_line_is_cut_in_the_message():
    message = refused(create("Part of #12 " + "x" * 5000))
    assert len(message) < 600


# --- the command forms --------------------------------------------------------------


@pytest.mark.parametrize("command", [
    "gh issue create --body 'Part of #12'",
    "gh issue create -b 'Part of #12'",
    "gh issue create -b'Part of #12'",
    "gh issue create --body='Part of #12'",
    'gh issue create --title "t" --body "Intro\nPart of #12"',
    "gh issue new --body 'Part of #12'",
    "gh issue edit 3 --body 'Part of #12'",
    "gh issue edit --body 'Part of #12' 3",
    "gh --repo o/r issue create --body 'Part of #12'",
    "gh -R o/r issue create --body 'Part of #12'",
    "gh issue -R o/r create --body 'Part of #12'",
    "gh issue --repo=o/r edit 3 --body 'Part of #12'",
    "gh issue create --repo o/r --body 'Part of #12'",
    "gh issue create \\\n  --title t \\\n  --body 'Part of #12'",
    "gh issue create --body 'Use `x`.\nPart of #12'",
    'gh issue create --body "Costs \\$5.\nPart of #12"',
    "GH_TOKEN=x gh issue create --body 'Part of #12'",
    "timeout 30 gh issue create --body 'Part of #12'",
    "env -u GH_TOKEN gh issue create --body 'Part of #12'",
    "command gh issue create --body 'Part of #12'",
    "nohup time gh issue create --body 'Part of #12'",
    "sudo gh issue create --body 'Part of #12'",
    "/usr/bin/gh issue create --body 'Part of #12'",
    "cd /tmp && gh issue create --body 'Part of #12'",
    "echo hi; gh issue create --body 'Part of #12'",
    "if true; then gh issue create --body 'Part of #12'; fi",
])
def test_command_forms_are_refused(command):
    refused(command)


@pytest.mark.parametrize("command", [
    "gh pr create --body 'Part of #12'",
    "gh pr edit 3 --body 'Part of #12'",
    "gh issue comment 3 --body 'Part of #12'",
    "gh issue close 3 --comment 'Blocked by #12'",
    "gh issue view 3",
    "gh issue create --title 'Part of #12' --body x",
    "gh issue create --title -b --label 'Part of #12'",
    "echo 'gh issue create --body \"Part of #12\"'",
    "git commit -m 'gh issue create\nPart of #12'",
    "cat <<'EOF' > notes.md\ngh issue create --body 'Part of #12'\nEOF",
    "# gh issue create --body 'Part of #12'",
    "gh issue create --body \"$BODY\"",
    "gh issue create --body $BODY",
    "gh issue create --body \"Part of #12 $EXTRA\"",
    "gh issue create --body \"Part of #12 `date`\"",
    "gh issue create --body \"$(cat body.md)\"",
    "gh issue create --body 'Part of #12",
])
def test_other_commands_and_unreadable_bodies_are_allowed(command):
    assert run(command) is None, command


def test_the_bypass_is_honoured(monkeypatch):
    monkeypatch.setenv("PIPELINE_GUARD_DISABLE", "1")  # g0:allow:secrets #892 env var name, not a credential
    assert run("gh issue create --body 'Part of #12'") is None


def test_a_security_rule_still_decides_first():
    directive = run("git push origin main && gh issue create --body 'Part of #12'")
    assert directive["message"].startswith("[G-A]")


def test_an_internal_error_in_the_rule_allows(monkeypatch):
    def boom(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(guard_plugin, "_relationship_line", boom)
    assert run("gh issue create --body 'Part of #12'") is None


# --- heredocs on --body-file - -----------------------------------------------------


@pytest.mark.parametrize("command", [
    "gh issue create --title t --body-file - <<'EOF'\n## Why\n\nPart of #12\nEOF",
    "gh issue create -F - <<EOF\nBlocked by #12\nEOF",
    "gh issue edit 3 --body-file=- <<-'END'\n\tDepends on #12\n\tEND",
    "gh issue create -F- <<'EOF'\n- [ ] #12\nEOF",
    "cat <<'A'\nx\nA\ngh issue create -F - <<'B'\nPart of #12\nB",
    "gh issue create -F - <<'EOF'\nit's `code`\nPart of #12\nEOF",
])
def test_literal_heredoc_is_refused(command):
    refused(command)


@pytest.mark.parametrize("command", [
    "gh issue create -F - <<'EOF'\nfound in #12\nEOF",
    "gh issue create -F - <<EOF\nPart of #12\n$EXTRA\nEOF",
    "gh issue create -F - <<EOF\nPart of #12\n$(date)\nEOF",
    "gh issue create -F - < body.md",
    "gh issue create -F -",
])
def test_other_stdin_is_allowed(command):
    assert run(command) is None, command


# --- body files --------------------------------------------------------------------


@pytest.fixture
def body_dir(tmp_path):
    (tmp_path / "bad.md").write_text("## Why\n\nPart of #12\n", encoding="utf-8")
    (tmp_path / "good.md").write_text("found in #12\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "bad.md").write_text("Blocks #12\n", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("command", [
    "gh issue create --body-file bad.md",
    "gh issue create -F bad.md",
    "gh issue create -Fbad.md",
    "gh issue create --body-file=bad.md",
    "gh issue edit 3 -F ./bad.md",
    "cd sub && gh issue create -F bad.md",
    "gh issue view 3 && gh issue create -F bad.md",
])
def test_body_file_is_refused(body_dir, command):
    refused(command, body_dir)


def test_absolute_body_file_needs_no_cwd(body_dir):
    refused(f"gh issue create -F '{(body_dir / 'bad.md').as_posix()}'")


@pytest.mark.parametrize("command", [
    "gh issue create -F good.md",
    "gh issue create -F missing.md",
    "gh issue create -F sub",
    "gh issue create -F \"$DIR/bad.md\"",
    "gh issue create -F ~/bad.md",
    "gh issue create -F bad.m*",
    "cd \"$DIR\" && gh issue create -F bad.md",
    "cd missing-dir && gh issue create -F bad.md",
    "cat > bad.md <<'EOF'\nfine\nEOF\ngh issue create -F bad.md",
    "echo fine > bad.md && gh issue create -F bad.md",
    "python3 make_body.py && gh issue create -F bad.md",
    "printf fine | tee bad.md; gh issue create -F bad.md",
])
def test_unreadable_or_generated_body_file_is_allowed(body_dir, command):
    assert run(command, body_dir) is None, command


def test_relative_body_file_without_a_cwd_is_allowed(body_dir, monkeypatch):
    monkeypatch.chdir(body_dir)
    assert run("gh issue create -F bad.md") is None


def test_huge_body_file_is_allowed(body_dir):
    text = "Part of #12\n" + "x" * guard_plugin._MAX_BODY_BYTES
    (body_dir / "huge.md").write_text(text, encoding="utf-8")
    assert run("gh issue create -F huge.md", body_dir) is None


def test_non_utf8_body_file_is_allowed(body_dir):
    (body_dir / "latin.md").write_bytes(b"Part of #12\n\xff\n")
    assert run("gh issue create -F latin.md", body_dir) is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_fifo_is_not_opened(body_dir):
    os.mkfifo(body_dir / "pipe")
    assert run("gh issue create -F pipe", body_dir) is None


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a file mode")
def test_a_file_without_read_permission_is_allowed(body_dir):
    (body_dir / "bad.md").chmod(0)
    assert run("gh issue create -F bad.md", body_dir) is None


# --- the Claude Code hook passes the cwd -------------------------------------------


def test_the_adapter_resolves_the_body_file_against_the_tool_call_cwd(body_dir, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(body_dir))  # g0:allow:secrets #892 env var name, not a credential
    message = guard_adapter.guard_directive(
        "Bash", {"command": "gh issue create -F bad.md"}, str(body_dir))
    assert message is not None and message.startswith("[G-I] ")


def test_a_huge_inline_body_is_judged_quickly():
    import time

    body = ("* " * 20_000) + "\n" + ("parent " + " " * 40_000) + "\n" + ("`x " * 10_000)
    started = time.monotonic()
    assert run(create(body)) is None
    assert time.monotonic() - started < 10


# --- the command that led to #892 ---------------------------------------------------

_ISSUE_892_SHAPE = """\
cat > 0.md <<'XEOF'
## Why

Some text.

## Steps
STEPS
XEOF
cat > 1.md <<'XEOF'
{first}
XEOF
D=o/r
mkissue() {{ gh issue create --repo $D --title "$1" --label "$2" --body-file $3 | tail -1; }}
E=$(mkissue "Epic title" "type/epic" 0.md)
E=${{E##*/}}
steps=""
sed -i "s/#EPIC/#$E/" 1.md; n=$(mkissue "Step one" "type/feature,area/guard" 1.md)
{step}
sed -i "s/STEPS/$steps/" 0.md
gh issue edit $E --body-file 0.md
"""
_ISSUE_892_FIRST = "Part of #EPIC. Blocks all other steps.\n\n## What\n\nText."
_ISSUE_892_STEP = 'steps="$steps- [ ] #$n\n"'


def test_the_command_that_led_to_issue_892_is_refused(tmp_path):
    command = _ISSUE_892_SHAPE.format(first=_ISSUE_892_FIRST, step=_ISSUE_892_STEP)
    assert "Part of #EPIC. Blocks all other steps." in refused(command, tmp_path)


def test_the_892_checklist_assignment_alone_is_refused():
    command = _ISSUE_892_SHAPE.format(first="Step one.", step=_ISSUE_892_STEP)
    assert "- [ ] #$n" in refused(command)


def test_the_892_shape_without_relationships_is_allowed():
    command = _ISSUE_892_SHAPE.format(first="Step one.", step='steps="$steps $n"')
    assert run(command) is None


# --- heredocs anywhere in a command that creates or edits an issue -------------------

_BAD_FILE = "cat > 1.md <<'EOF'\nPart of #12\nEOF\n"


@pytest.mark.parametrize("command", [
    _BAD_FILE + "gh issue create -F 1.md",
    _BAD_FILE + "gh issue edit 3 --body-file 1.md",
    _BAD_FILE + "f() { gh issue create -F $1; }\nf 1.md",
    _BAD_FILE + "f()\n{\n  gh issue create -F $1\n}\nf 1.md",
    _BAD_FILE + "function f { gh issue create -F $1; }; f 1.md",
    _BAD_FILE + "for f in 1.md; do gh issue create -F \"$f\"; done",
    _BAD_FILE + "while read -r f; do\n  gh issue create -F \"$f\"\ndone < list",
    _BAD_FILE + "n=$(gh issue create -F $f)",
    _BAD_FILE + "n=\"$(gh issue create -F $f | tail -1)\"",
    _BAD_FILE + "n=`gh issue create -F $f`",
    _BAD_FILE + "echo \"made $(gh issue create --title \"t\" -F $f)\"",
    "gh issue create -F x.md\n" + _BAD_FILE,
    "cat <<'EOF' | gh issue create -F -\nPart of #12\nEOF",
    "cat <<'A'\nPart of #12\nA\ngh issue create -F - <<'B'\nfine\nB",
    "tee 1.md <<\\EOF >/dev/null\nPart of #12\nEOF\ngh issue create -F 1.md",
    "BODY=$(cat <<'EOF'\nPart of #12\nEOF\n)\ngh issue create --body \"$BODY\"",
    "cat > 1.md <<EOF\nPart of #$E\nEOF\ngh issue create -F 1.md",
    "gh issue create -F - <<EOF\nBlocked by #${E}\nEOF",
])
def test_a_heredoc_beside_an_issue_command_is_refused(command):
    refused(command)


@pytest.mark.parametrize("command", [
    "gh issue create --body fine\ngit commit -F - <<'EOF'\nPart of #12\nEOF",
    "gh issue create --body fine && git commit -m \"$(cat <<'EOF'\nPart of #12\nEOF\n)\"",
    "gh issue create --body fine\ngh pr create --body \"$(cat <<'EOF'\nPart of #12\nEOF\n)\"",
    "gh issue create --body fine\ngh pr create -F - <<'EOF'\nPart of #12\nEOF",
    "gh issue create --body fine\ncat <<'EOF' | gh pr edit 3 -F -\nPart of #12\nEOF",
    "gh issue create --body fine\ngh -R o/r issue comment 3 -F - <<'EOF'\nPart of #12\nEOF",
    "cat > n.md <<'EOF'\nPart of #12\nEOF\necho \"gh issue create\"",
    "git commit -F - <<'EOF'\ngh issue create\nPart of #12\nEOF",
    "cat > n.md <<'EOF'\nPart of #12\nEOF\ngh issue view 3",
    "gh issue create --body fine\ncat > n.md <<EOF\nPart of #12\n$EXTRA\nEOF",
    "gh issue create --body fine\ncat > n.md <<'EOF'\nfound in #12\nEOF",
])
def test_other_heredocs_are_allowed(command):
    assert run(command) is None, command


# --- --body "$(cat <<EOF ...)" ------------------------------------------------------


@pytest.mark.parametrize("command", [
    "gh issue create --body \"$(cat <<'EOF'\nPart of #12\nEOF\n)\"",
    "gh issue create --title t --body \"$(cat <<EOF\nPart of #12\nEOF\n)\"",
    "gh issue create --body \"$(cat <<EOF\nPart of #12\n$EXTRA\nEOF\n)\"",
    "gh issue create -b \"$(cat <<-'EOF'\n\tPart of #12\n\tEOF\n)\"",
    "gh issue create --body=\"$(cat <<'EOF'\nit's `code` (x\n\nPart of #12\nEOF\n)\"",
    "gh issue edit 3 --body \"$(cat <<'EOF'\nBlocked by #12\nEOF\n)\"",
    "gh issue create --body \"$(cat <<'EOF'\nPart of #12\nEOF)\"",
])
def test_a_cat_heredoc_body_is_judged(command):
    assert "#12" in refused(command)


def test_a_harmless_cat_heredoc_body_is_allowed():
    assert run("gh issue create --body \"$(cat <<'EOF'\nfound in #12\nEOF\n)\"") is None


# --- placeholders -------------------------------------------------------------------


@pytest.mark.parametrize("body", [
    "Part of #EPIC", "Blocked by #$E", "Depends on #${E}", "Parent: #<n>", "Blocks #N",
    "Part of owner/repo#<epic number>", "- [ ] #$n", "- [ ] #EPIC", "- [ ] #<n>",
])
def test_a_placeholder_reference_is_refused(body):
    refused(create(body))


@pytest.mark.parametrize("body", [
    "Part of #Section", "Part of # 12", "# Title", "Needs # of retries",
    "- [ ] #todo-list", "Part of #epic", "Part of\n# Title",
])
def test_headings_and_other_hashes_are_allowed(body):
    assert run(create(body)) is None


@pytest.mark.parametrize("command", [
    "gh issue create --body \"Part of #$E\"",
    "gh issue create --body \"Part of #${EPIC}\"",
    "gh issue create --body \"- [ ] #$1\"",
    "steps=\"$steps- [ ] #$n\"; gh issue create --body \"$steps\"",
    "steps=\"${steps}\n- [ ] #$n\"; gh issue edit 3 --body \"$steps\"",
    "steps+=\"- [ ] #$n\\n\"; gh issue edit 3 --body \"$steps\"",
    "for n in 1 2; do s=\"$s- [ ] #$n\n\"; done; gh issue create --body \"$s\"",
])
def test_a_placeholder_the_shell_fills_in_is_refused(command):
    refused(command)


@pytest.mark.parametrize("command", [
    "gh issue create --body \"Part of #$E $EXTRA\"",
    "gh issue create --body \"Part of #$(cat n)\"",
    "title=\"$t #$n\"; gh issue create --body x",
    "steps=\"$other- [ ] #$n\"; gh issue create --body x",
    "steps=\"$steps- [ ] #$n test it\"; gh issue create --body x",
    "steps=\"$steps- [ ] #$n\"; gh pr create --body \"$steps\"",
])
def test_other_expansions_and_assignments_are_allowed(command):
    assert run(command) is None, command


# --- a heading over a list of bare references ---------------------------------------


@pytest.mark.parametrize("body", [
    "## Blocked by\n\n- #12\n- #13",
    "## Depends on\n- [ ] owner/repo#12",
    "### Parent\n* #12, #13",
    f"## **Parent:**\n1. {URL}",
    "# Blocked by\n- #EPIC and #13.",
])
def test_a_heading_over_bare_references_is_refused(body):
    refused(create(body))


@pytest.mark.parametrize("body", [
    "## Blocked by\n\nNothing",
    "## Blocked by\n- #12 because of the parser",
    "## Blocked by\nsee\n- #12",
    "## Related\n- #12",
    "## Parent\n#12",
    "```\n## Blocked by\n- #12\n```",
    "## Blocked by\n```\n- #12\n```",
])
def test_other_headings_and_lists_are_allowed(body):
    assert run(create(body)) is None


# --- speed --------------------------------------------------------------------------


@pytest.mark.parametrize("command", [
    "gh issue create --body x\n" + "cat > f <<'EOF'\nfound in #12\nEOF\n" * 6000,
    "gh issue create --body x\ncat > f <<'EOF'\n" + "found in #12\n" * 16000 + "EOF",
    "gh issue create --body x; " + "a;" * 100_000,
    "gh issue create --body \"" + "$(echo x) " * 20_000 + "\"",
    "gh issue create --body x " + "x" * 200_000,
    "gh issue create --body x\n## " + " " * 200_000,
    "gh issue create --body '## Blocked by" + " " * 100_000 + ":" + " " * 100_000 + "x'",
    "gh issue create --body '- [ ] #12" + " " * 200_000 + "x'",
    "gh issue create --body '## Parent\n- #12" + " " * 200_000 + "x'",
    "gh issue create --body x " + "\"$(cat <<'E'\nfine\nE\n)\" " * 9000,
    "gh issue create --body x\n" + "<<a " * 50_000,
], ids=["heredocs", "long-heredoc", "commands", "substitutions", "word", "comment", "heading",
        "checklist-spaces", "list-spaces", "many-substituted-heredocs", "heredoc-operators"])
def test_a_large_command_is_judged_quickly(command):
    import time

    assert len(command) > 190_000
    started = time.monotonic()
    assert guard_plugin._check_issue_relationships(command) is None
    assert time.monotonic() - started < 2
