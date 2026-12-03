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


# --- markers ----------------------------------------------------------------


MARK = "# g0:allow:" + "TO" + "DO #558"


def _lazy(lines: list[str]):
    res = g0_scan(_added("a.py", lines), stacks=["python"])
    return sorted((v.rule, v.line) for v in res.violations), res.notes


@pytest.mark.parametrize("name", IDS)
def test_a_marker_after_the_character_excuses_nothing_before_it(name):
    ch = BREAKS[name]
    found, _notes = _lazy([f"# TO" + f"DO x{ch}{MARK}"])
    assert found == [("todo-token", 1)]


@pytest.mark.parametrize("name", IDS)
def test_a_marker_before_the_character_excuses_nothing_after_it(name):
    ch = BREAKS[name]
    found, _notes = _lazy([f"x = 1  {MARK}{ch}# TO" + "DO later"])
    assert found == [("todo-token", 1)]


@pytest.mark.parametrize("name", IDS)
def test_a_marker_excuses_its_own_part_as_on_a_normal_line(name):
    ch = BREAKS[name]
    found, notes = _lazy([f"# TO" + f"DO x  {MARK}{ch}harmless"])
    assert found == []
    assert len(notes) == 1 and "#558" in notes[0]
    found, notes = _lazy([f"# TO" + f"DO x  {MARK}"])
    assert found == [] and len(notes) == 1


@pytest.mark.parametrize("name", IDS)
def test_secrets_and_db_guard_markers_stay_with_their_part(name):
    ch = BREAKS[name]
    sec_mark = "  # g0:allow:" + "secrets #558"
    res = scan_secrets(_added("a.py", [f"{SECRET}{sec_mark}{ch}ok"]))
    assert not res.violations and len(res.notes) == 1
    res = scan_secrets(_added("a.py", [f"{SECRET}{ch}{sec_mark}"]))
    assert [v.line for v in res.violations] == [1]
    db_mark = "  # db-guard:allow:" + "db-name-guard #558"
    res = scan_db_guard(_added("a.py", [f"{DB}{ch}{db_mark}"]))
    assert [v.line for v in res.violations] == [1]
    res = scan_db_guard(_added("a.py", [f"{DB[:-1]}{db_mark}{ch}ok"]))
    assert not res.violations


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
