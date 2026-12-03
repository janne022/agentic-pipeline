"""Diff gates read whole lines: a diff line ends only at LF, as git writes it.

``str.splitlines()`` and universal newlines also end a line at CR, VT, FF, FS, GS,
RS, NEL, U+2028 and U+2029. Text after such a character inside an added line then
had no leading ``+``, was taken as context, and no gate scanned it; later line
numbers were wrong too, and a fake ``diff --git`` line could be planted inside a
line.

Trigger text is built at run time from harmless parts, and the special characters
are written as escapes, so the repo's own gates do not flag this file.
"""

from __future__ import annotations

import random
import re
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import diffsource, gate_entry
from agentic_pipeline.dbguard import scan_db_guard
from agentic_pipeline.g0 import g0_scan, parse_diff, strip_vendored, vendored_list_changes
from agentic_pipeline.secrets import scan_secrets

BREAKS = {
    "CR": "\r",
    "VT": "\x0b",
    "FF": "\x0c",
    "FS": "\x1c",
    "GS": "\x1d",
    "RS": "\x1e",
    "NEL": "\x85",
    "LS": "\u2028",
    "PS": "\u2029",
}
IDS = sorted(BREAKS)

# One trigger per gate, built from parts.
SECRET = "aws = '" + "AKIA" + "IOSFODNN7EXAMPLQ'"
LAZY = "# TO" + "DO: finish"
DB = "TRUN" + "CATE TABLE users;"
TRIGGER = {"secrets": SECRET, "g0-laziness": LAZY, "db-guard": DB}
GATES = sorted(TRIGGER)
POSITIONS = ("after", "before", "next")


def _scan(gate: str, diff: str):
    """(path, line) of every violation of one gate."""
    if gate == "secrets":
        res = scan_secrets(diff)
    elif gate == "db-guard":
        res = scan_db_guard(diff)
    else:
        res = g0_scan(diff, stacks=["python"])
    return sorted((v.path, v.line) for v in res.violations)


def _added(path: str, lines: list[str]) -> str:
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n"
        f"+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n"
        + "".join(f"+{ln}\n" for ln in lines)
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=repo, check=True, capture_output=True,
    )


def _make_repo(root: Path, files: dict[str, bytes]) -> Path:
    repo = root / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "core.quotepath", "false")
    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    for name, data in files.items():
        (repo / name).write_bytes(data)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "work")
    return repo


def _file_bytes(char: str) -> dict[str, bytes]:
    """Nine files, one per gate and position, each with the finding on a known line."""
    out: dict[str, bytes] = {}
    for gate, trig in TRIGGER.items():
        tag = gate.replace("-", "")
        out[f"{tag}_after.py"] = f"ok = 1\nx = 1{char}{trig}\nok = 2\n".encode()
        out[f"{tag}_before.py"] = f"ok = 1\n{trig}{char}ok = 2\nok = 3\n".encode()
        out[f"{tag}_next.py"] = f"ok = 1\nx = 1{char}y = 2\n{trig}\n".encode()
    return out


EXPECTED_LINE = {"after": 2, "before": 2, "next": 3}


@pytest.fixture(scope="module")
def repos(tmp_path_factory):
    made = {}
    for name, char in BREAKS.items():
        made[name] = _make_repo(tmp_path_factory.mktemp(name), _file_bytes(char))
    return made


def _real_diff(repo: Path, monkeypatch) -> str:
    monkeypatch.setenv("APIPE_DIFF_SOURCE", "HEAD~1...HEAD")
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    text, _receipt = gate_entry._read_diff(repo, "test")
    return text


@pytest.mark.parametrize("position", POSITIONS)
@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize("name", IDS)
def test_finding_next_to_the_character_is_reported_at_its_line(name, gate, position, repos, monkeypatch):
    diff = _real_diff(repos[name], monkeypatch)
    tag = gate.replace("-", "")
    path = f"{tag}_{position}.py"
    assert BREAKS[name] in diff
    assert (path, EXPECTED_LINE[position]) in _scan(gate, diff)


@pytest.mark.parametrize("name", IDS)
def test_the_readers_keep_the_character(name, repos, monkeypatch, tmp_path):
    repo = repos[name]
    via_entry = _real_diff(repo, monkeypatch)
    receipt = diffsource.read_diff(repo, diff_source="HEAD~1...HEAD")
    assert receipt.text == via_entry
    patch = tmp_path / "w.patch"
    patch.write_bytes(via_entry.encode("utf-8"))
    from_file = diffsource.read_diff(repo, diff_path=patch)
    assert from_file.text == via_entry
    assert BREAKS[name] in from_file.text
    assert from_file.added_lines == receipt.added_lines


@pytest.mark.parametrize("name", IDS)
def test_vendored_runner_finds_it_too(name, repos):
    import os

    from agentic_pipeline.init import vendor_pipeline

    repo = repos[name]
    vendor_pipeline(repo)  # untracked: not part of the committed diff
    (repo / ".apipe" / "pipeline.yaml").write_text("version: 1\nstacks: [python]\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "APIPE_", "PYTHONUTF8"))}
    env["APIPE_DIFF_SOURCE"] = "HEAD~1...HEAD"
    proc = subprocess.run(
        [sys.executable, str(repo / ".apipe" / "pipeline" / "run_gate.py"), "secrets", "db-guard"],
        cwd=repo, env=env, capture_output=True, timeout=120,
    )
    text = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    assert proc.returncode == 1, text
    assert ":secrets_next.py:3:" in text and ":dbguard_next.py:3:" in text, text


# --- parse_diff and the helper ----------------------------------------------


@pytest.mark.parametrize("name", IDS)
def test_parse_diff_keeps_the_whole_added_line(name):
    ch = BREAKS[name]
    files = parse_diff(_added("a.py", [f"first{ch}MARKER", "second"]))
    assert [(f.path, f.added) for f in files] == [
        ("a.py", [(1, f"first{ch}MARKER"), (2, "second")])
    ]


@pytest.mark.parametrize("name", IDS)
def test_a_fake_file_header_inside_a_line_hides_nothing(name):
    ch = BREAKS[name]
    diff = _added("a.py", [f"ok{ch}diff --git a/q b/yarn.lock", DB])
    assert [f.path for f in parse_diff(diff)] == ["a.py"]
    assert ("a.py", 2) in _scan("db-guard", diff)


@pytest.mark.parametrize("name", IDS)
def test_a_fake_hunk_header_inside_a_line_moves_no_line_number(name):
    ch = BREAKS[name]
    diff = _added("a.py", [f"ok{ch}@@ -0,0 +100 @@", LAZY])
    assert _scan("g0-laziness", diff) == [("a.py", 2)]


@pytest.mark.parametrize("name", IDS)
def test_a_path_with_the_character_cannot_forge_headers(name):
    ch = BREAKS[name]
    path = f"d{ch}diff --git a/evil b/evil.py"
    diff = (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n"
        f"+++ b/{path}\n@@ -0,0 +1,1 @@\n+{LAZY}\n"
    )
    files = parse_diff(diff)
    assert [f.path for f in files] == [path]
    assert not files[0].deleted
    assert _scan("g0-laziness", diff) == [(path, 1)]


@pytest.mark.parametrize("name", IDS)
def test_a_path_cannot_forge_a_deleted_file_mark(name):
    ch = BREAKS[name]
    path = f"d{ch}deleted file mode 100644"
    diff = (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n"
        f"+++ b/{path}\n@@ -0,0 +1,1 @@\n+x\n"
    )
    assert [f.deleted for f in parse_diff(diff)] == [False]


@pytest.mark.parametrize("name", IDS)
def test_a_quoted_path_is_still_scanned(name):
    ch = BREAKS[name]
    quoted = '"a/x' + "".join(f"\\{b:03o}" for b in ch.encode()) + '.py"'
    diff = (
        f"diff --git {quoted} {quoted.replace('a/', 'b/', 1)}\nnew file mode 100644\n"
        f"--- /dev/null\n+++ {quoted.replace('a/', 'b/', 1)}\n@@ -0,0 +1,2 @@\n+ok\n+{SECRET}\n"
    )
    assert len(parse_diff(diff)) == 1
    assert [line for _p, line in _scan("secrets", diff)] == [2]
    kept, notes, _ = strip_vendored(diff, ["skills/imp"], "secrets")
    assert kept == diff and notes == []


@pytest.mark.parametrize("name", IDS)
def test_vendored_filter_does_not_skip_a_file_named_with_the_character(name):
    ch = BREAKS[name]
    path = f"skills/imp/a{ch}../../src/evil.py"
    diff = _added(path, [LAZY])
    kept, notes, _ = strip_vendored(diff, ["skills/imp"], "g0-laziness")
    assert kept == diff and notes == []


@pytest.mark.parametrize("name", IDS)
def test_vendored_list_change_in_a_line_with_the_character(name):
    ch = BREAKS[name]
    diff = (
        "diff --git a/.apipe/pipeline.yaml b/.apipe/pipeline.yaml\n--- a/.apipe/pipeline.yaml\n"
        "+++ b/.apipe/pipeline.yaml\n@@ -1,0 +2,3 @@\n+vendored:\n"
        f"+  - skills/imp{ch}\n+  - skills/other\n"
    )
    notes = vendored_list_changes(diff, "secrets")
    assert notes and "skills/other" in notes[0]


# --- CRLF, classic Mac ------------------------------------------------------


def test_crlf_files_give_the_same_findings_and_line_numbers():
    lines = ["ok = 1", LAZY, SECRET, DB]
    lf = _added("a.py", lines)
    content_crlf = lf.replace("\n+", "\r\n+").replace("@@\r\n+", "@@\n+")
    all_crlf = lf.replace("\n", "\r\n")
    for variant in (content_crlf, all_crlf):
        for gate in GATES:
            assert _scan(gate, variant) == _scan(gate, lf)
        assert [(f.path, f.added) for f in parse_diff(variant)] == [
            (f.path, f.added) for f in parse_diff(lf)
        ]


def test_a_crlf_file_in_git_keeps_its_line_numbers(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, {"c.py": f"ok = 1\r\n{LAZY}\r\nok = 2\r\n".encode()})
    diff = _real_diff(repo, monkeypatch)
    assert _scan("g0-laziness", diff) == [("c.py", 2)]


def test_a_lone_cr_file_is_scanned_to_its_end(tmp_path, monkeypatch):
    # classic Mac: the whole file is one line for git
    data = f"ok = 1\r{SECRET}\r{LAZY}\r{DB}\r".encode()
    repo = _make_repo(tmp_path, {"mac.py": data})
    diff = _real_diff(repo, monkeypatch)
    for gate in GATES:
        assert _scan(gate, diff) == [("mac.py", 1)], gate


# --- markers: a special line is excused by none --------------------------------
#
# A special line holds one of the nine characters (the one CR that ends a CRLF line
# is no such character). On it no allow marker excuses anything, in any gate: git,
# Python and JavaScript end a line at different ones, so no text can be shown to be
# covered. A bare or garbled marker is reported as on a normal line.


MARK = "# g0:allow:" + "TO" + "DO #558"
SEC_MARK = "# g0:allow:" + "secrets #558"
DB_MARK = "# db-guard:allow:" + "db-name-guard #558"
MARKER = {"secrets": SEC_MARK, "g0-laziness": MARK, "db-guard": DB_MARK}
BARE = {
    "secrets": "# g0:allow:" + "secrets",
    "g0-laziness": "# g0:allow:" + "TO" + "DO",
    "db-guard": "# db-guard:allow:" + "db-name-guard",
}
GARBLED = {
    "secrets": "# g0:allow:" + "secr�ts #558",
    "g0-laziness": "# g0:allow:" + "TO�DO #558",
    "db-guard": "# db-guard:allow:" + "db-name-g�ard #558",
}
# a trigger that only the whole-line views find: the character splits the token (g0
# and db-guard), or sits where a space is (secrets, the api-key shape)
SPLIT = {
    "secrets": lambda ch: "api" + "_key" + ch + "= 'Zx9fQ2mK8vL1pR7sT3'",
    "g0-laziness": lambda ch: "# TO" + ch + "DO later",
    "db-guard": lambda ch: "TRUN" + ch + "CATE TABLE users;",
}
NOTE_TEXT = "allow markers do not count"


def _run(gate: str, diff: str):
    if gate == "secrets":
        return scan_secrets(diff)
    if gate == "db-guard":
        return scan_db_guard(diff)
    return g0_scan(diff, stacks=["python"])


def _diff(path: str, added: list[str], removed: list[str] = ()) -> str:
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -1,{len(removed)} +1,{len(added)} @@\n"
        + "".join(f"-{r}\n" for r in removed)
        + "".join(f"+{a}\n" for a in added)
    )


def _rules(gate: str, lines: list[str]):
    res = _run(gate, _added("a.py", lines))
    return sorted((v.rule, v.line) for v in res.violations), res


@pytest.mark.parametrize("shape", ("same_part", "marker_first", "split_trigger"))
@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize("name", IDS)
def test_a_valid_marker_excuses_nothing_on_a_special_line(name, gate, shape):
    ch = BREAKS[name]
    mark, trig = MARKER[gate], TRIGGER[gate]
    line = {
        "same_part": f"{trig}  {mark}{ch}ok",
        "marker_first": f"x = 1  {mark}{ch} {trig}",
        # the finding is in the whole-line view only: a marker in the other part
        "split_trigger": f"x = 1  {mark}{ch} {SPLIT[gate](ch)}",
    }[shape]
    found, res = _rules(gate, [line])
    assert found, (gate, shape)
    assert {line_no for _r, line_no in found} == {1}
    assert not [n for n in res.notes if "allowed" in n]
    assert all(NOTE_TEXT in v.evidence for v in res.violations)


@pytest.mark.parametrize("gate", GATES)
def test_the_same_marker_still_excuses_a_normal_line(gate):
    found, res = _rules(gate, [f"{TRIGGER[gate]}  {MARKER[gate]}"])
    assert found == []
    assert len([n for n in res.notes if "allowed" in n]) == 1


def test_a_marker_before_a_special_line_hides_nothing_on_it():
    # F1: a part handled a rule with a marker, and the whole line still holds a finding
    line = (
        "const a = 1; // g0:allow:" + "secrets #558 api" + "_key = 'Zx9fQ2mK8vL1pR7sT3'"
    )
    res = scan_secrets(_added("a.py", [line]))
    assert [(v.rule, v.line) for v in res.violations] == [("api-key", 1)]
    assert NOTE_TEXT in res.violations[0].evidence
    line = "x = 1  " + MARK + " # TO" + " DO later"
    assert _rules("g0-laziness", [line])[0] == [("todo-token", 1)]
    line = "x = 1  " + DB_MARK + "  TRUN" + " CATE TABLE users;"
    assert _rules("db-guard", [line])[0] == [("db-name-guard", 1)]


@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize("name", IDS)
def test_a_bare_marker_is_reported_on_a_special_line_as_on_a_normal_one(name, gate):
    ch = BREAKS[name]
    trig, bare = TRIGGER[gate], BARE[gate]
    normal, _ = _rules(gate, [f"{trig}  {bare}"])
    assert [r for r, _l in normal] == ["pragma-no-reference"]
    special, res = _rules(gate, [f"{trig}  {bare}{ch}"])
    assert [r for r, _l in special] == ["pragma-no-reference"]
    assert NOTE_TEXT not in res.violations[0].evidence  # unchanged, as on a normal line


@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize("name", IDS)
def test_a_garbled_marker_excuses_nothing_on_either_kind_of_line(name, gate):
    ch = BREAKS[name]
    trig, garbled = TRIGGER[gate], GARBLED[gate]
    normal, _ = _rules(gate, [f"{trig}  {garbled}"])
    special, _ = _rules(gate, [f"{trig}  {garbled}{ch}ok"])
    assert normal == special and normal


def test_a_marker_on_a_normal_line_of_a_file_with_a_special_line_counts_once():
    lines = [f"x = 1\x0b{LAZY}", f"{LAZY}  {MARK}", "ok = 2"]
    found, res = _rules("g0-laziness", lines)
    assert found == [("todo-token", 1)]
    assert len([n for n in res.notes if "allowed" in n]) == 1


def test_a_clean_file_and_a_crlf_file_report_what_they_always_did():
    lines = ["a = 1", f"{LAZY}  {MARK}", LAZY, "pass"]
    for variant in (_added("a.py", lines), _added("a.py", [ln + "\r" for ln in lines])):
        res = g0_scan(variant, stacks=["python"])
        assert [(v.rule, v.line) for v in res.violations] == [("todo-token", 3)]
        assert [n for n in res.notes if "allowed" in n] == [
            "g0: allowed TO" + "DO at a.py:2 (reference: #558)"
        ]
        assert all(NOTE_TEXT not in v.evidence for v in res.violations)


# --- an exemption of one part or view silences no other ----------------------
#
# Per file (one answer for every view): the language and stack, a deleted file, the
# lockfile skip of db-guard, the test-path counts of `test-deletion`, `.d.ts`,
# the JSX/UI file kind. Per view (each view of a file is scanned on its own): a
# placeholder or exempt value, `abstractmethod`, the Protocol scope, a
# comment-only line, a mock no-op, an allowed database name.


@pytest.mark.parametrize("name", IDS)
def test_a_placeholder_in_one_part_does_not_hide_a_secret_in_another(name):
    ch = BREAKS[name]
    line = "api" + "_key = 'changeme'" + ch + "api" + "_key = 'Zx9fQ2mK8vL1pR7sT3'"
    assert _rules("secrets", [line])[0] == [("api-key", 1)]


@pytest.mark.parametrize("name", IDS)
def test_an_allowed_database_name_in_one_part_does_not_hide_another(name):
    ch = BREAKS[name]
    line = f"DROP DATABASE test_x;{ch}DROP DATABASE prod;"
    found, res = _rules("db-guard", [line])
    assert found == [("db-name-guard", 1)]
    assert "prod" in res.violations[0].evidence


@pytest.mark.parametrize("name", IDS)
def test_abstractmethod_on_a_part_does_not_exempt_a_def_that_a_part_follows(name):
    ch = BREAKS[name]
    plain = ["@abc.abstractmethod", "def f():", "    pass"]
    assert _rules("g0-laziness", plain)[0] == []
    lines = [f"@abc.abstractmethod{ch}y = 1", "def f():", "    pass"]
    assert _rules("g0-laziness", lines)[0] == [("empty-body", 2)]


@pytest.mark.parametrize("name", IDS)
def test_a_mock_noop_in_one_part_does_not_hide_an_empty_body_in_another(name):
    ch = BREAKS[name]
    diff = _added("a.test.js", ["vi.fn(() => {})", f"vi.fn(() => {{}}){ch}const h = () => {{}}"])
    res = g0_scan(diff, stacks=["node"])
    assert [(v.rule, v.line) for v in res.violations] == [("empty-body", 2)]


@pytest.mark.parametrize("name", IDS)
def test_the_per_file_exemptions_stay_per_file(name):
    ch = BREAKS[name]
    # db-guard skips a lockfile, whatever it holds
    res = scan_db_guard(_added("yarn.lock", [f"x{ch}{DB}"]))
    assert not res.violations and any("lockfile" in n for n in res.notes)
    # a .d.ts file has no empty-body rule
    res = g0_scan(_added("a.d.ts", [f"x{ch}const h = () => {{}}"]), stacks=["node"])
    assert not res.violations
    # a deleted file is not scanned for UI rules
    diff = (
        "diff --git a/a.tsx b/a.tsx\ndeleted file mode 100644\n--- a/a.tsx\n+++ /dev/null\n"
        f"@@ -1,1 +0,0 @@\n-window.confirm('x'){ch}y\n"
    )
    assert not g0_scan(diff, stacks=["node"]).warnings


# --- rules that count or pair lines: a line counts once ----------------------


def _comment_out(removed: list[str], added: list[str]):
    res = g0_scan(_diff("a.py", added, removed), stacks=["python"])
    return (
        [v for v in res.violations if v.rule == "comment-out"],
        [w for w in res.warnings if w.rule == "comment-out"],
    )


@pytest.mark.parametrize("name", IDS)
def test_extra_parts_do_not_dilute_the_comment_out_percentage(name):
    # F2: one of three removed lines is commented out (33 percent, over the 30)
    ch = BREAKS[name]
    removed = ["foo(1)", f"bar{ch}(2)", "baz(3)"]
    violations, warnings = _comment_out(removed, ["# foo(1)"])
    assert len(violations) == 1 and not warnings
    plain = _comment_out(["foo(1)", "bar (2)", "baz(3)"], ["# foo(1)"])
    assert (len(plain[0]), len(plain[1])) == (1, 0)


@pytest.mark.parametrize("name", IDS)
def test_a_removed_line_counts_once_however_many_parts_match(name):
    ch = BREAKS[name]
    removed = [f"foo(1){ch}zzz", "aaa = 1", "bbb = 2", "ccc = 3"]
    violations, warnings = _comment_out(removed, ["# foo(1)", "# zzz"])
    assert not violations and len(warnings) == 1  # one pair in four lines


@pytest.mark.parametrize("name", IDS)
def test_a_removed_line_pairs_through_one_of_its_parts(name):
    ch = BREAKS[name]
    removed = [f"x = compute(1){ch}junk", f"y = compute(2){ch}junk"]
    violations, _w = _comment_out(removed, ["# x = compute(1)", "# y = compute(2)"])
    assert len(violations) == 1 and violations[0].line == 1


@pytest.mark.parametrize("name", IDS)
def test_commented_out_code_in_a_part_pairs_whatever_the_line_starts_with(name):
    ch = BREAKS[name]
    removed = ["x = compute(1)", "y = compute(2)"]
    violations, _w = _comment_out(removed, [f"ok = 1{ch}# x = compute(1){ch}# y = compute(2)"])
    assert len(violations) == 1


@pytest.mark.parametrize("name", IDS)
def test_test_deletion_counts_a_line_once(name):
    ch = BREAKS[name]
    diff = _diff("tests/test_a.py", [ch * 5 + "x = 1"], ["a = 1", "b = 2", "c = 3"])
    res = g0_scan(diff, stacks=["python"])
    assert [(v.rule, v.evidence) for v in res.violations] == [
        ("test-deletion", "only test files changed, net 2 lines removed")
    ]


@pytest.mark.parametrize("name", IDS)
def test_an_empty_body_is_found_through_a_split_body_line(name):
    ch = BREAKS[name]
    assert _rules("g0-laziness", ["def f():", f"    pa{ch}ss"])[0] == [("empty-body", 1)]
    assert _rules("g0-laziness", [f"def f():{ch}", "    pass"])[0] == [("empty-body", 1)]
    # a body line is one line: characters do not push it out of the three-line window
    lines = ["def f():", f"    {ch * 4}", "    # c", "    pass"]
    assert _rules("g0-laziness", lines)[0] == [("empty-body", 1)]
    lines = ["def f():", "    x = 1", f"    pass{ch}"]
    assert _rules("g0-laziness", lines)[0] == []


# --- a line with thousands of the character ---------------------------------


@pytest.mark.parametrize("gate", GATES)
@pytest.mark.parametrize("name", ("CR", "VT", "NEL", "PS"))
def test_a_long_line_gives_one_finding_per_rule_and_line(name, gate):
    ch = BREAKS[name]
    trig = TRIGGER[gate]
    single, _ = _rules(gate, [f"x = 1{ch}{trig}"])
    long_line = (trig + ch) * 1500 + ch * 3000
    found, res = _rules(gate, ["ok", long_line, "ok"])
    assert sorted(r for r, _l in found) == sorted(r for r, _l in single)
    assert {line_no for _r, line_no in found} == {2}
    assert len(found) == len(set(found))
    cut = _rules(gate, [long_line.replace(ch, " ") + ch])[0]
    assert sorted(r for r, _l in cut) == sorted(r for r, _l in single)


# --- rules that look at more than one line ----------------------------------


@pytest.mark.parametrize("name", IDS)
def test_commented_out_code_after_the_character_pairs_with_removed_code(name):
    ch = BREAKS[name]
    removed = ["x = compute(1)", "y = compute(2)"]
    diff = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,1 @@\n"
        + "".join(f"-{r}\n" for r in removed)
        + f"+# x = compute(1){ch}# y = compute(2)\n"
    )
    res = g0_scan(diff, stacks=["python"])
    assert [v.rule for v in res.violations] == ["comment-out"]


@pytest.mark.parametrize("name", IDS)
def test_a_removed_line_with_code_after_a_comment_part_still_pairs(name):
    ch = BREAKS[name]
    diff = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n"
        f"-# old{ch}x = compute(1)\n-y = compute(2)\n"
        "+# x = compute(1)\n+# y = compute(2)\n"
    )
    res = g0_scan(diff, stacks=["python"])
    assert any(v.rule == "comment-out" for v in res.violations + res.warnings)


@pytest.mark.parametrize("name", IDS)
def test_js_code_after_a_comment_part_is_scanned(name):
    ch = BREAKS[name]
    diff = _added("a.tsx", [f"// note{ch}window.confirm('x')"])
    res = g0_scan(diff, stacks=["node"])
    assert [w.rule for w in res.warnings] == ["ui-native-confirm"]


@pytest.mark.parametrize("name", IDS)
def test_an_empty_python_body_split_by_the_character_is_found(name):
    ch = BREAKS[name]
    res = g0_scan(_added("a.py", [f"def f():{ch}    pass"]), stacks=["python"])
    assert [(v.rule, v.line) for v in res.violations] == [("empty-body", 1)]


@pytest.mark.parametrize("name", IDS)
def test_a_js_pattern_with_the_character_in_place_of_a_space_is_found(name):
    ch = BREAKS[name]
    line = "throw" + ch + "new Error('not " + "implemented')"
    res = g0_scan(_added("a.js", [line]), stacks=["node"])
    assert [(v.rule, v.line) for v in res.violations] == [("not-implemented", 1)]


# --- protected set and the other diff parsers --------------------------------


@pytest.mark.parametrize("name", IDS)
def test_protected_set_sees_a_deleted_test_after_the_character(name):
    from agentic_pipeline.protected_set import detect_weakening

    ch = BREAKS[name]
    diff = (
        "diff --git a/tests/test_a.py b/tests/test_a.py\n--- a/tests/test_a.py\n"
        f"+++ b/tests/test_a.py\n@@ -1,1 +0,0 @@\n-x = 1{ch}def test_a():\n"
    )
    assert [f.mode for f in detect_weakening(diff)] == ["deleted_test"]


def test_protected_set_crlf_path_is_clean():
    from agentic_pipeline.protected_set import detect_weakening

    diff = (
        "diff --git a/tests/test_a.py b/tests/test_a.py\r\n--- a/tests/test_a.py\r\n"
        "+++ b/tests/test_a.py\r\n@@ -1,1 +0,0 @@\r\n-def test_a():\r\n"
    )
    assert [(f.mode, f.path) for f in detect_weakening(diff)] == [("deleted_test", "tests/test_a.py")]


@pytest.mark.parametrize("name", IDS)
def test_contract_orphans_and_hunk_headers_split_at_lf_only(name):
    from agentic_pipeline.contractorphans import _touched_files
    from agentic_pipeline.dev_mcp import parse_hunk_headers

    ch = BREAKS[name]
    diff = _added("a.py", [f"ok{ch}diff --git a/q b/evil.py{ch}@@ -1 +1 @@ ctx"])
    assert _touched_files(diff) == {"a.py"}
    assert parse_hunk_headers(diff) == [{"file": "a.py", "hunks": ["-0,0 +1,1"]}]
    crlf = diff.replace("\n", "\r\n")
    assert _touched_files(crlf) == {"a.py"}
    assert parse_hunk_headers(crlf) == [{"file": "a.py", "hunks": ["-0,0 +1,1"]}]


# --- never see less: seeded random ------------------------------------------


BASE_LINES = [
    "api" + "_key = 'Zx9fQ2mK8vL1pR7sT3'",
    "aws = '" + "AKIA" + "IOSFODNN7EXAMPLQ'",
    "# TO" + "DO fix",
    "raise Not" + "ImplementedError",
    "TRUN" + "CATE TABLE users;",
    "DROP " + "TABLE accounts;",
    "mig" + "rate --down --database prod",
    "db " + "reset",
    "    x = compute(1)",
]
BASE_BLOCK = ["def f():", "    pass"]


def _mutate(rng: random.Random, line: str) -> str:
    ch = rng.choice(list(BREAKS.values()))
    spaces = [i for i, c in enumerate(line) if c == " "]
    kind = rng.choice(["replace", "before", "after", "start", "end"])
    if kind == "replace" and spaces:
        i = rng.choice(spaces)
        return line[:i] + ch + line[i + 1:]
    if kind == "before" and spaces:
        i = rng.choice(spaces)
        return line[:i] + ch + line[i:]
    if kind == "after" and spaces:
        i = rng.choice(spaces)
        return line[: i + 1] + ch + line[i + 1:]
    if kind == "start":
        return ch + line
    return line + ch


def _all(diff: str) -> set[tuple[str, str, int]]:
    out: set[tuple[str, str, int]] = set()
    for gate in GATES:
        out |= {(gate, p, n) for p, n in _scan(gate, diff)}
    return out


def test_inserting_or_swapping_in_the_character_never_removes_a_finding():
    rng = random.Random(558)
    for _round in range(150):
        lines = [rng.choice(BASE_LINES) for _ in range(rng.randint(1, 4))]
        lines.insert(rng.randint(0, len(lines)), BASE_BLOCK[0])
        lines.insert(lines.index(BASE_BLOCK[0]) + 1, BASE_BLOCK[1])
        before = _all(_added("a.py", lines))
        assert before
        mutated = list(lines)
        for _ in range(rng.randint(1, 3)):
            k = rng.randrange(len(mutated))
            mutated[k] = _mutate(rng, mutated[k])
        after = _all(_added("a.py", mutated))
        assert before <= after, (lines, mutated, before - after)


# The vocabulary of the random diffs: triggers, harmless code, comment-out shapes,
# exemptions (placeholder, allowed name, abstractmethod, mock no-op), markers (valid,
# bare, garbled) and tokens a character may split. Built from parts, so the repo's
# own gates do not flag this file.
TRIGGER_TOKENS = [
    "api" + "_key = 'Zx9fQ2mK8vL1pR7sT3'",
    SECRET,
    LAZY,
    "raise Not" + "ImplementedError",
    DB,
    "DROP " + "TABLE accounts;",
    "mig" + "rate --down --database prod",
    "@pytest.mark." + "skip",
    "def f():",
    "    pass",
]
HARMLESS_TOKENS = [
    "x = compute(1)", "y = compute(2)", "ok = 1", "    ", "    return 1",
    "# x = compute(1)", "# y = compute(2)", "# note",
]
EXEMPT_TOKENS = [
    "api" + "_key = 'changeme'",
    "DROP " + "DATABASE test_x;",
    "@abc." + "abstractmethod",
    "vi.fn(() => {})",
    "class P(Pro" + "tocol):",
]
VALID_MARKERS = [
    MARK, SEC_MARK, DB_MARK,
    "# g0:allow:" + "skip-marker #1",
    "# g0:allow:" + "empty-body #1",
    "# g0:allow:" + "not-implemented #1",
]
BARE_MARKERS = [*BARE.values(), "# g0:allow:" + "empty-body"]
GARBLED_MARKERS = list(GARBLED.values())
MARKER_TOKENS = VALID_MARKERS + BARE_MARKERS + GARBLED_MARKERS
SPLITTABLE = ["TO" + "DO", "TRUN" + "CATE", "pass", "api" + "_key", "AKIA" + "IOSFODNN7EXAMPLQ", "def f"]
REMOVED_TOKENS = ["x = compute(1)", "y = compute(2)", "z = 3", "foo(1)", "bar(2)"]
NINE = list(BREAKS.values())


def random_line(rng: random.Random, with_chars: bool) -> str:
    pool = TRIGGER_TOKENS + HARMLESS_TOKENS + EXEMPT_TOKENS + MARKER_TOKENS
    parts = [rng.choice(pool) for _ in range(rng.randint(1, 3))]
    line = rng.choice(["  ", " ", "", "  "]).join(parts)
    if not with_chars:
        return line + rng.choice(["", "", "\r"])
    for _ in range(rng.choice([0, 1, 1, 2, 3])):
        kind = rng.choice(["split", "join", "end", "start", "space"])
        ch = rng.choice(NINE)
        if kind == "split":
            words = [w for w in SPLITTABLE if w in line]
            if words:
                word = rng.choice(words)
                at = line.index(word) + rng.randint(1, len(word) - 1)
                line = line[:at] + ch + line[at:]
                continue
        spaces = [i for i, c in enumerate(line) if c == " "]
        if kind == "space" and spaces:
            i = rng.choice(spaces)
            line = line[:i] + ch + line[i + 1:]
        elif kind == "join" and spaces:
            i = rng.choice(spaces)
            line = line[:i] + ch + line[i:]
        elif kind == "start":
            line = ch + line
        else:
            line = line + ch
    return line


def random_diff(rng: random.Random, with_chars: bool) -> tuple[str, list[str], list[str]]:
    """(diff text, added lines, removed lines) of one file `a.py`."""
    added = [random_line(rng, with_chars) for _ in range(rng.randint(1, 6))]
    removed = [rng.choice(REMOVED_TOKENS) + rng.choice(["", "", rng.choice(NINE) if with_chars else ""])
               + rng.choice(["", "", "x"]) for _ in range(rng.choice([0, 0, 1, 2, 4]))]
    if rng.random() < 0.3:
        added.insert(rng.randint(0, len(added)), "# " + rng.choice(REMOVED_TOKENS))
    return _diff("a.py", added, removed), added, removed


def _drop_cr(line: str) -> str:
    return line[:-1] if line.endswith("\r") else line


def _special(line: str) -> bool:
    return any(c in _drop_cr(line) for c in NINE)


def _disable_markers(line: str) -> str:
    # Still a marker (the first one swallows the rest of its line), but for a rule
    # no gate has, so it excuses nothing, as on a special line.
    for marker in VALID_MARKERS:
        line = line.replace(marker, marker.replace(":allow:", ":allow:q"))
    return line


def _findings(diff: str, back: list[int] | None = None) -> set[tuple[str, str, int]]:
    """(rule, path, line) of the findings of the three gates, as the line of the
    original diff (`back` maps the line number of a variant to it)."""
    out: set[tuple[str, str, int]] = set()
    g0 = g0_scan(diff, stacks=["python"])
    for kind, res in (("g0", g0), ("secrets", scan_secrets(diff)), ("db", scan_db_guard(diff))):
        for v in list(res.violations) + list(getattr(res, "warnings", [])):
            line = v.line if back is None else back[v.line - 1]
            out.add((f"{kind}:{v.rule}", v.path, line))
    return out


def variants(added: list[str], removed: list[str]):
    """The same diff with every special character read another way: as a space,
    removed, and each part a line of its own (mapped back to its line). Valid
    markers on a line that was special are made to excuse nothing, as there."""
    spec = [_special(a) for a in added]
    clean = [_disable_markers(_drop_cr(a)) if s else _drop_cr(a) for a, s in zip(added, spec)]
    rem = [_drop_cr(r) for r in removed]
    identity = list(range(1, len(added) + 1))
    as_space = [a.translate({ord(c): " " for c in NINE}) if s else a for a, s in zip(clean, spec)]
    gone = [a.translate({ord(c): None for c in NINE}) if s else a for a, s in zip(clean, spec)]
    yield "space", _diff("a.py", as_space, [r.translate({ord(c): " " for c in NINE}) for r in rem]), identity
    yield "removed", _diff("a.py", gone, [r.translate({ord(c): None for c in NINE}) for r in rem]), identity
    pieces: list[str] = []
    back: list[int] = []
    for n, (a, s) in enumerate(zip(clean, spec), start=1):
        for p in (re.split("[" + "".join(NINE) + "]", a) if s else [a]):
            pieces.append(p)
            back.append(n)
    yield "parts", _diff("a.py", pieces, [r.translate({ord(c): " " for c in NINE}) for r in rem]), back


def test_findings_never_shrink_when_the_characters_are_read_any_other_way():
    rng = random.Random(5581)
    seen_findings = 0
    for _round in range(400):
        diff, added, removed = random_diff(rng, with_chars=True)
        here = _findings(diff)
        for name, variant, back in variants(added, removed):
            there = _findings(variant, back)
            assert there <= here, (name, added, removed, sorted(there - here))
            seen_findings += len(there)
    assert seen_findings > 400  # the property is not vacuous


def test_a_diff_without_the_characters_is_unchanged_by_the_view_machinery():
    # no special line: one view, the file scanned as it always was
    rng = random.Random(5582)
    for _round in range(100):
        diff, added, removed = random_diff(rng, with_chars=False)
        plain = _diff("a.py", [_drop_cr(a) for a in added], [_drop_cr(r) for r in removed])
        crlf = _diff("a.py", [a + "\r" if not a.endswith("\r") else a for a in added], removed)
        for gate in GATES:
            a, b, c = _run(gate, diff), _run(gate, plain), _run(gate, crlf)
            for res in (b, c):
                assert [v.format() for v in res.violations] == [v.format() for v in a.violations]
                assert res.notes == a.notes
        assert [w.format() for w in g0_scan(plain, stacks=["python"]).warnings] == [
            w.format() for w in g0_scan(crlf, stacks=["python"]).warnings
        ]


def test_protected_set_reads_a_real_diff_with_a_lone_cr(tmp_path):
    from agentic_pipeline.protected_set import diff_findings

    repo = tmp_path / "r"
    (repo / "tests").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "tests" / "test_a.py").write_bytes(b"x = 1\rdef test_a():\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    (repo / "tests" / "test_a.py").write_bytes(b"x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "work")
    assert [(f.mode, f.detail) for f in diff_findings(repo, base)] == [("deleted_test", "test_a")]
