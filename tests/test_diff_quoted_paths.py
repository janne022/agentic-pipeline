"""A path git writes in quotes is a path like any other (ticket diff-quoted-paths).

With the default `core.quotepath`, git quotes a path that holds a non-ASCII letter,
`"`, `\\`, tab or another control character. The header parser decodes it, so the
file has its language, the vendored filter knows it, and the other readers of a
`diff --git` line (protected_set, contractorphans, dev_mcp) agree with it.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import contractorphans, dev_mcp, protected_set
from agentic_pipeline.g0 import (
    DiffFile,
    decode_diff,
    decode_quoted_path,
    diff_header_paths,
    display_path,
    g0_scan,
    parse_diff,
    strip_vendored,
)
from agentic_pipeline.secrets import scan_secrets

LAZY_PY = "# TO" + "DO: finish"
LAZY_TS = "// TO" + "DO: finish"
SECRET = "aws = '" + "AKIA" + "IOSFODNN7EXAMPLQ'"


# --- the decoder -------------------------------------------------------------


@pytest.mark.parametrize("text, want", [
    (r'"a\ab"', "a\x07b"),
    (r'"a\bb"', "a\x08b"),
    (r'"a\tb"', "a\tb"),
    (r'"a\nb"', "a\nb"),
    (r'"a\vb"', "a\x0bb"),
    (r'"a\fb"', "a\x0cb"),
    (r'"a\rb"', "a\rb"),
    (r'"a\"b"', 'a"b'),
    (r'"a\\b"', "a\\b"),
    (r'"\303\245.py"', "å.py"),
    (r'"mapp \303\251/x.ts"', "mapp é/x.ts"),
    (r'"\360\237\230\200"', "\U0001f600"),  # four-byte sequence
    (r'"\000"', "\x00"),
    (r'"\377"', "�"),  # invalid UTF-8: as decode_diff reads a bad byte
    (r'"ok\303"', "ok�"),  # a truncated multi-byte sequence
    ('""', ""),
    ('"plain"', "plain"),
])
def test_decoder_reads_each_escape(text, want):
    assert decode_quoted_path(text) == want


@pytest.mark.parametrize("text", [
    "",
    '"',
    "plain",
    '"no end',
    'no start"',
    '"a\\"',  # the closing quote is escaped, so there is none
    '"a\\',  # lone backslash
    '"a\\4"',  # truncated octal
    '"a\\40"',
    '"a\\400"',  # above \377
    '"a\\9"',
    '"a\\xb"',  # not a git escape
    '"a"b"',  # unescaped quote inside
])
def test_decoder_gives_none_for_a_malformed_path(text):
    assert decode_quoted_path(text) is None


def test_decoder_never_raises_on_odd_text():
    for text in ['"\ud800"', '"\udfff\\303"', '"\x00"', '"' + "\\" * 7 + '"']:
        decode_quoted_path(text)


# --- real git ranges ---------------------------------------------------------


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True,
    ).stdout


def _init(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "core.quotepath", "true")
    (repo / "seed.txt").write_text("seed\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _write(repo: Path, rel: str, text: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("utf-8"))


def _commit(repo: Path, msg: str = "change") -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)


def _range(repo: Path, *extra: str) -> str:
    return decode_diff(_git(repo, "diff", "--no-ext-diff", *extra, "HEAD~1", "HEAD", "--"))


def test_a_laziness_finding_in_a_non_ascii_file_is_reported_with_path_and_line(tmp_path):
    repo = _init(tmp_path)
    _write(repo, "å.py", f"x = 1\n{LAZY_PY}\n")
    _write(repo, "mapp é/x.ts", f"export const a = 1;\n{LAZY_TS}\n")
    _commit(repo)
    diff = _range(repo)
    assert '"b/\\303\\245.py"' in diff  # git quoted it, as it does by default
    res = g0_scan(diff, stacks=["python", "node"])
    found = sorted((v.rule, v.path, v.line) for v in res.violations)
    assert ("todo-token", "å.py", 2) in found
    assert ("todo-token", "mapp é/x.ts", 2) in found


def test_a_laziness_finding_in_a_renamed_non_ascii_file_is_reported(tmp_path):
    repo = _init(tmp_path)
    body = "".join(f"line {i} of the file\n" for i in range(12))
    _write(repo, "old å.py", body)
    _commit(repo, "add")
    (repo / "old å.py").rename(repo / "ny ö.py")
    _write(repo, "ny ö.py", body + LAZY_PY + "\n")
    _commit(repo, "rename")
    diff = _range(repo, "--find-renames")
    assert "rename from \"old \\303\\245.py\"" in diff
    files = parse_diff(diff)
    assert [f.path for f in files] == ["ny ö.py"]
    assert files[0].language == "python"
    res = g0_scan(diff, stacks=["python"])
    assert [(v.rule, v.path, v.line) for v in res.violations] == [("todo-token", "ny ö.py", 13)]
    found = diff_header_paths(_header(diff))
    assert found == (["old å.py", "ny ö.py"], "ny ö.py")


def _header(diff: str) -> list[str]:
    lines = diff.split("\n")
    end = next((i for i, ln in enumerate(lines) if ln.startswith("@@")), len(lines))
    return lines[:end]


def test_binary_and_mode_only_files_with_quoted_names_have_their_path(tmp_path):
    repo = _init(tmp_path)
    (repo / "å.bin").write_bytes(b"\x00\x01\x02binary\x00")
    _write(repo, "ö.sh", "echo hi\n")
    _commit(repo, "add")
    _git(repo, "config", "core.fileMode", "false")  # `git add -A` keeps the index mode
    _git(repo, "update-index", "--chmod=+x", "ö.sh")
    (repo / "ä.bin").write_bytes(b"\x00\x01")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "mode and another binary")
    diff = _range(repo)
    files = {f.path: f for f in parse_diff(diff)}
    assert sorted(files) == ["ä.bin", "ö.sh"]
    for block in diff.split("diff --git ")[1:]:
        found = diff_header_paths(_header("diff --git " + block))
        assert found is not None and len(found[0]) == 1
    assert diff_header_paths(['diff --git "a/\\303\\245.bin" "b/\\303\\245.bin"']) == (
        ["å.bin"], "å.bin")


def test_one_side_quoted_and_the_other_not():
    q = chr(34)
    both = [f"diff --git a/x.bin {q}b/x.bin{q}"]
    assert diff_header_paths(both) == (["x.bin"], "x.bin")
    left = [f"diff --git {q}a/x.bin{q} b/x.bin"]
    assert diff_header_paths(left) == (["x.bin"], "x.bin")
    # a space and ` b/` inside a quoted name stay one path
    odd = [f"diff --git {q}a/q b/\\303\\245 y.bin{q} {q}b/q b/\\303\\245 y.bin{q}"]
    assert diff_header_paths(odd) == (["q b/å y.bin"], "q b/å y.bin")
    # ambiguous or malformed lines still give None
    assert diff_header_paths([f"diff --git {q}a/x.bin{q} {q}b/y.bin{q}"]) is None
    assert diff_header_paths([f"diff --git {q}a/x.bin {q}b/x.bin{q}"]) is None
    assert diff_header_paths([f"diff --git {q}a/x\\4{q} {q}b/x\\4{q}"]) is None
    assert diff_header_paths(["diff --git a/x b/y.png b/z"]) is None


@pytest.mark.parametrize("name", [
    "plain.py",
    "café.py",
    "sp ace/å ö.py",
    "日本語.py",
    "emoji\U0001f600.py",
    pytest.param("tab\there.py", marks=pytest.mark.skipif(sys.platform == "win32", reason="file system")),
    pytest.param('quo"te.py', marks=pytest.mark.skipif(sys.platform == "win32", reason="file system")),
    pytest.param("back\\slash.py", marks=pytest.mark.skipif(sys.platform == "win32", reason="file system")),
    pytest.param("new\nline.py", marks=pytest.mark.skipif(sys.platform == "win32", reason="file system")),
    pytest.param("ctl\x01\x1b.py", marks=pytest.mark.skipif(sys.platform == "win32", reason="file system")),
])
def test_round_trip_against_git_diff(tmp_path, name):
    repo = _init(tmp_path)
    _write(repo, name, "x = 1\n")
    _commit(repo)
    diff = _range(repo)
    assert [f.path for f in parse_diff(diff)] == [name]
    assert diff_header_paths(_header(diff)) == ([name], name)
    # the path of a file with no ---/+++ lines (an empty file) is read from the diff line
    repo2 = _init(tmp_path / "second")
    _write(repo2, name, "")
    _commit(repo2)
    assert [f.path for f in parse_diff(_range(repo2))] == [name]


# --- parse_diff labels --------------------------------------------------------


def test_unparsed_header_keeps_the_suffix_in_its_label():
    q = chr(34)
    diff = f"diff --git {q}a/x\\4.py{q} {q}b/x\\4.py{q}\n--- {q}a/x\\4.py{q}\n"
    assert [f.path for f in parse_diff(diff)] == ["x\\4.py"]
    assert DiffFile("x.py", [], []).language == "python"
    crlf = diff.replace("\n", "\r\n")
    assert [f.path for f in parse_diff(crlf)][0].endswith(".py")


def test_plain_labels_are_unchanged():
    diff = "diff --git a/x b/y b/z.py\nnew file mode 100644\n"
    assert [f.path for f in parse_diff(diff)] == ["y b/z.py"]  # the old ` b/` label, as before


# --- protected_set, contractorphans, dev_mcp ---------------------------------


def test_protected_test_file_with_a_non_ascii_name_that_loses_an_assertion_is_reported(tmp_path):
    repo = _init(tmp_path)
    _write(repo, "tests/test_å.py", "def test_a():\n    assert 1 == 1\n    assert 2 == 2\n")
    _commit(repo, "add test")
    _write(repo, "tests/test_å.py", "def test_a():\n    assert 1 == 1\n")
    _commit(repo, "weaken")
    base = _git(repo, "rev-parse", "HEAD~1").decode().strip()
    findings = protected_set.diff_findings(repo, base)
    assert [(f.mode, f.path) for f in findings] == [("deleted_assertion", "tests/test_å.py")]


def test_protected_set_handles_a_space_and_b_slash_inside_a_name():
    diff = (
        "diff --git a/tests/q b/test_x.py b/tests/q b/test_x.py\n"
        "--- a/tests/q b/test_x.py\n+++ b/tests/q b/test_x.py\n"
        "@@ -1,2 +1 @@\n-    assert 1\n x\n"
    )
    assert [(f.mode, f.path) for f in protected_set.detect_weakening(diff)] == [
        ("deleted_assertion", "tests/q b/test_x.py")]


def test_protected_set_plain_paths_as_before():
    diff = "diff --git a/tests/t.py b/tests/t.py\n--- a/tests/t.py\n+++ b/tests/t.py\n@@ -1 +0,0 @@\n-    assert 1\n"
    assert set(protected_set._parse(diff)) == {"tests/t.py"}
    assert protected_set._parse(diff)["tests/t.py"]["old"] == "tests/t.py"


def test_contractorphans_touched_files():
    q = chr(34)
    diff = (
        f"diff --git {q}a/\\303\\245.py{q} {q}b/\\303\\245.py{q}\n--- {q}a/\\303\\245.py{q}\n+++ {q}b/\\303\\245.py{q}\n@@ -1 +1 @@\n-a\n+b\n"
        "diff --git a/my dir/x.py b/my dir/x.py\n--- a/my dir/x.py\t\n+++ b/my dir/x.py\t\n@@ -1 +1 @@\n-a\n+b\n"
        "diff --git a/new.py b/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+a\n"
        "diff --git a/o.py b/n.py\nsimilarity index 90%\nrename from o.py\nrename to n.py\n"
    )
    assert contractorphans._touched_files(diff) == {"å.py", "my dir/x.py", "new.py", "o.py", "n.py"}


def test_dev_mcp_hunk_headers():
    q = chr(34)
    diff = (
        f"diff --git {q}a/\\303\\245.py{q} {q}b/\\303\\245.py{q}\n--- {q}a/\\303\\245.py{q}\n+++ {q}b/\\303\\245.py{q}\n@@ -1 +1 @@ ctx\n-a\n+b\n"
        "diff --git a/q b/z/x.py b/q b/z/x.py\n--- a/q b/z/x.py\n+++ b/q b/z/x.py\n@@ -3 +3,2 @@\n+a\n"
        "diff --git a/p.py b/p.py\n--- a/p.py\n+++ b/p.py\n@@ -1 +1 @@\n-a\n+b\n"
    )
    assert dev_mcp.parse_hunk_headers(diff) == [
        {"file": "å.py", "hunks": ["-1,1 +1,1 ctx"]},
        {"file": "q b/z/x.py", "hunks": ["-3,1 +3,2"]},
        {"file": "p.py", "hunks": ["-1,1 +1,1"]},
    ]


# --- vendored directories ----------------------------------------------------


def _quoted_add(path_escaped: str, lines: list[str]) -> str:
    q = chr(34)
    p = f"{q}b/{path_escaped}{q}"
    return (
        f"diff --git {q}a/{path_escaped}{q} {p}\nnew file mode 100644\n--- /dev/null\n+++ {p}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{ln}\n" for ln in lines)
    )


def test_a_quoted_path_under_a_vendored_directory_is_skipped_and_one_outside_is_scanned():
    inside = _quoted_add("skills/imp/caf\\303\\251.py", [LAZY_PY])
    outside = _quoted_add("src/caf\\303\\251.py", [LAZY_PY])
    kept, notes, _ = strip_vendored(inside + outside, ["skills/imp"], "g0-laziness")
    assert kept == outside
    assert notes == ["g0-laziness: skipped 1 vendored file(s) under skills/imp"]


@pytest.mark.parametrize("escaped", [
    "skills/imp/../src/caf\\303\\251.py",
    "skills/imp//caf\\303\\251.py",
    "skills/imp/./caf\\303\\251.py",
    "skills/imp/back\\\\slash\\303\\251.py",
    "/skills/imp/caf\\303\\251.py",
])
def test_a_quoted_path_that_is_not_canonical_is_never_vendored(escaped):
    diff = _quoted_add(escaped, [LAZY_PY])
    kept, notes, _ = strip_vendored(diff, ["skills/imp"], "g0-laziness")
    assert kept == diff and notes == []


def test_a_quoted_rename_out_of_a_vendored_directory_is_scanned():
    q = chr(34)
    diff = (
        f"diff --git {q}a/skills/imp/\\303\\245.py{q} {q}b/src/\\303\\245.py{q}\nsimilarity index 90%\n"
        f"rename from {q}skills/imp/\\303\\245.py{q}\nrename to {q}src/\\303\\245.py{q}\n"
    )
    kept, notes, _ = strip_vendored(diff, ["skills/imp"], "g0-laziness")
    assert kept == diff and notes == []


# --- printing -----------------------------------------------------------------


@pytest.mark.parametrize("escaped, shown", [
    ("x\\nGATE:g0:forged:evil.py:1: nothing", "x\\nGATE:g0:forged:evil.py:1: nothing"),
    ("x\\033[2Jy.py", "x\\x1b[2Jy.py"),
    ("x\\tz.py", "x\\tz.py"),
    ("x\\302\\205y.py", "x\\x85y.py"),
    ("x\\342\\200\\250y.py", "x\\u2028y.py"),
])
def test_control_characters_in_a_path_never_reach_the_report(escaped, shown):
    diff = _quoted_add(escaped + ".py", [LAZY_PY, SECRET])
    for res in (g0_scan(diff, stacks=["python"]), scan_secrets(diff)):
        assert res.violations
        for line in [v.format() for v in res.violations]:
            assert "\n" not in line and "\r" not in line
            assert line.isprintable(), line
            assert shown in line
        assert len(res.violations[0].format().splitlines()) == 1


def test_plain_and_non_ascii_paths_print_as_they_are():
    assert display_path("src/a b/å日\U0001f600.py") == "src/a b/å日\U0001f600.py"
    assert display_path("a b") == "a\\u2029b"
    diff = _quoted_add("caf\\303\\251.py", [LAZY_PY])
    (v,) = g0_scan(diff, stacks=["python"]).violations
    assert v.format().startswith("GATE:g0:todo-token:café.py:1: ")


def test_allowed_hit_notes_show_a_safe_path():
    marker = "# g0:allow:TO" + "DO test reference"
    diff = _quoted_add("a\\nb.py", [LAZY_PY + "  " + marker])
    res = g0_scan(diff, stacks=["python"])
    notes = [n for n in res.notes if "allowed" in n]
    assert notes and all("\n" not in n for n in notes)
    assert any("a\\nb.py" in n for n in notes)
