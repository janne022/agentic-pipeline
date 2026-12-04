"""Diff gates read text files that git shows as binary.

`git diff --unified=0` prints "Binary files ... differ" for a file with a `binary`
or `-diff` attribute, with a driver marked binary, and for a file with a NUL byte;
a driver with a textconv shows the converted text. Then `secrets`, `g0-laziness` and
`db-guard` saw no added line of the file. `gitdiff.read_range_diff` reads such a
file again with `--text`; this file checks the result on real git ranges through
both readers (`gate_entry._read_diff`, `diffsource.read_diff`) and the vendored runner.

Trigger text is built at run time from harmless parts, so the repo's own gates do
not flag this file.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import diffsource, gate_entry, gitdiff
from agentic_pipeline.dbguard import scan_db_guard
from agentic_pipeline.g0 import g0_scan
from agentic_pipeline.secrets import scan_secrets

SECRET = "AK" + "IA" + "Q7ZX4M2WJ9PLK3VB"
LAZY_PY = "raise Not" + "ImplementedError"
LAZY_JS = "throw new Error('not " + "implemented')"
DB = "DR" + "OP TABLE users"
SPEC = "HEAD~1...HEAD"
GATES = ("secrets", "g0-laziness", "db-guard")


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=repo, check=check, capture_output=True,
    )


def _text(*lines: str) -> bytes:
    return ("\n".join(lines) + "\n").encode()


def _py(extra_first: str = "ok = 1") -> bytes:
    """A file whose line 2 holds a secret, line 3 a laziness and line 4 a db finding."""
    return _text(extra_first, f"k = '{SECRET}'", LAZY_PY, f"q = '{DB}'")


def _js_with_nul() -> bytes:
    return (f"// a\x00comment\nvar k = '{SECRET}';\n{LAZY_JS};\nvar q = '{DB}';\n").encode()


def make_repo(root: Path, base: dict[str, bytes], work: dict[str, bytes | None],
              config: dict[str, str] | None = None, chmod: tuple[str, ...] = ()) -> Path:
    """A base commit with `base`, then a commit with `work` (None deletes a file)."""
    repo = root / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    for key, value in {"core.autocrlf": "false", "core.quotepath": "false",
                       **(config or {})}.items():
        _git(repo, "config", key, value)
    (repo / "base.txt").write_text("base\n")
    for name, data in base.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(data)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    for name, data in work.items():
        if data is None:
            (repo / name).unlink()
        else:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_bytes(data)
    _git(repo, "add", "-A")
    for name in chmod:
        _git(repo, "update-index", "--chmod=+x", name)
    _git(repo, "commit", "-q", "-m", "work")
    return repo


def readers(repo: Path, monkeypatch, spec: str = SPEC) -> dict[str, str]:
    monkeypatch.setenv("APIPE_DIFF_SOURCE", spec)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    entry_text, _receipt = gate_entry._read_diff(repo, "test")
    return {"gate_entry": entry_text,
            "diffsource": diffsource.read_diff(repo, diff_source=spec).text}


def findings(text: str) -> dict[str, list[tuple[str, int]]]:
    out = {}
    for gate, result in (("secrets", scan_secrets(text)),
                         ("g0-laziness", g0_scan(text, ["python", "node"])),
                         ("db-guard", scan_db_guard(text))):
        out[gate] = sorted((v.path, v.line) for v in result.violations)
    return out


def plain_git_diff(repo: Path, spec: str = SPEC) -> str:
    return _git(repo, "diff", "--unified=0", spec).stdout.decode("utf-8", "replace")


ATTRIBUTES = (
    "m_binary.py binary\n"
    "m_nodiff.py -diff\n"
    "m_driver.py diff=drvbin\n"
    "m_textconv.py diff=drvtc\n"
)
CONFIG = {"diff.drvbin.binary": "true", "diff.drvtc.textconv": "echo CONVERTED"}
MARKED = ("m_binary.py", "m_nodiff.py", "m_driver.py", "m_textconv.py")


@pytest.fixture()
def marked_repo(tmp_path):
    work = {name: _py() for name in MARKED}
    work["n.js"] = _js_with_nul()
    return make_repo(tmp_path, {".gitattributes": ATTRIBUTES.encode()}, work, CONFIG)


@pytest.mark.parametrize("name", MARKED + ("n.js",))
def test_git_alone_hides_the_file(marked_repo, name):
    """The gap: the plain command shows no added line of the file."""
    text = plain_git_diff(marked_repo)
    block = text.split(f"diff --git a/{name} ")[1].split("\ndiff --git ")[0]
    assert SECRET not in block


def test_both_readers_report_each_marking_with_file_and_line(marked_repo, monkeypatch):
    texts = readers(marked_repo, monkeypatch)
    assert texts["gate_entry"] == texts["diffsource"]
    found = findings(texts["gate_entry"])
    for gate, line in (("secrets", 2), ("g0-laziness", 3), ("db-guard", 4)):
        assert found[gate] == sorted((name, line) for name in (*MARKED, "n.js")), (gate, found)


def test_vendored_runner_reports_each_marking(marked_repo):
    from agentic_pipeline.init import vendor_pipeline

    vendor_pipeline(marked_repo)  # untracked: not part of the committed diff
    (marked_repo / ".apipe" / "pipeline.yaml").write_text("version: 1\nstacks: [python, node]\n")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GITHUB_", "APIPE_", "PYTHONUTF8"))}
    env["APIPE_DIFF_SOURCE"] = SPEC
    proc = subprocess.run(
        [sys.executable, str(marked_repo / ".apipe" / "pipeline" / "run_gate.py"), *GATES],
        cwd=marked_repo, env=env, capture_output=True, timeout=120,
    )
    text = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    assert proc.returncode == 1, text
    for name in (*MARKED, "n.js"):
        for line in (2, 3, 4):
            assert f"{name}:{line}:" in text, (name, line, text)
    assert "read as text although git marks them as binary" in text


def test_the_note_names_the_files_and_is_bounded(tmp_path, monkeypatch, capsys):
    work = {f"f{i:02d}.dat": _py() for i in range(13)}
    repo = make_repo(tmp_path, {".gitattributes": b"*.dat binary\n"}, work)
    monkeypatch.setenv("APIPE_DIFF_SOURCE", SPEC)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    gate_entry._read_diff(repo, "test")
    err = capsys.readouterr().err
    notes = [ln for ln in err.splitlines() if "although git marks them as binary" in ln]
    assert len(notes) == 1
    assert "f00.dat" in notes[0] and "f09.dat" in notes[0] and "f10.dat" not in notes[0]
    assert "(and 3 more)" in notes[0]
    receipt = diffsource.read_diff(repo, diff_source=SPEC)
    assert receipt.state == "SCANNED" and len(receipt.files) == 13
    assert any("although git marks them as binary" in t for t in receipt.trail)


def test_a_png_stays_unread(tmp_path, monkeypatch):
    png = b"\x89PNG\r\n\x1a\n\x00\x00" + SECRET.encode() + b"\n" + DB.encode() + b"\n"
    repo = make_repo(tmp_path, {}, {"logo.png": png, "ok.py": _py()})
    texts = readers(repo, monkeypatch)
    assert "Binary files /dev/null and b/logo.png differ" in texts["gate_entry"]
    assert texts["gate_entry"] == texts["diffsource"]
    assert [p for g in findings(texts["gate_entry"]).values() for p, _ in g] == ["ok.py"] * 3


def test_a_marked_file_without_a_nul_and_a_ext_unknown_to_the_gates(tmp_path, monkeypatch):
    """`.dat` has no rule of its own: read when there is no NUL, and with one only
    when its content is text (here: not, because of the bytes that are no UTF-8)."""
    repo = make_repo(
        tmp_path, {".gitattributes": b"*.dat binary\n"},
        {"text.dat": _py(), "zero.dat": _py() + b"\x00\xff\xfe\x01", "list.sql": _py() + b"\x00"})
    texts = readers(repo, monkeypatch)
    text = texts["gate_entry"]
    assert text == texts["diffsource"]
    assert "Binary files /dev/null and b/zero.dat differ" in text
    assert "Binary files /dev/null and b/text.dat differ" not in text
    assert "+++ b/text.dat" in text and "+++ b/list.sql" in text  # .sql: read despite the NUL
    paths = {p for g in findings(text).values() for p, _ in g}
    assert paths == {"text.dat", "list.sql"}


def test_a_nul_after_8000_bytes_does_not_make_the_file_binary_for_git_and_us(tmp_path, monkeypatch):
    big = b"x = 1\n" * 1500 + f"k = '{SECRET}'\n".encode() + b"\x00\n"
    repo = make_repo(tmp_path, {".gitattributes": b"*.dat binary\n"}, {"late.dat": big})
    text = readers(repo, monkeypatch)["gate_entry"]
    assert "Binary files" not in text
    assert findings(text)["secrets"] == [("late.dat", 1501)]


def test_deleted_renamed_and_mode_changed_marked_files(tmp_path, monkeypatch):
    attrs = {".gitattributes": b"*.dat binary\n"}
    body = b"".join(f"line {i}\n".encode() for i in range(40))
    base = {**attrs, "gone.dat": _py(), "old.dat": body, "mode.dat": body}
    repo = make_repo(
        tmp_path, base,
        {"gone.dat": None, "old.dat": None,
         "new.dat": body + f"k = '{SECRET}'\n".encode(),
         "mode.dat": body + f"q = '{DB}'\n".encode()},
        chmod=("mode.dat",))
    texts = readers(repo, monkeypatch, "HEAD~1...HEAD")
    text = texts["gate_entry"]
    assert text == texts["diffsource"]
    assert "Binary files a/gone.dat and /dev/null differ" in text  # needs no text
    assert "rename from old.dat" in text and "rename to new.dat" in text
    assert "old mode 100644" in text and "new mode 100755" in text
    found = findings(text)
    assert found["secrets"] == [("new.dat", 41)]
    assert found["db-guard"] == [("mode.dat", 41)]
    assert text.count("diff --git ") == 3


@pytest.mark.parametrize("name", ["sp ace.dat", "ünï.dat", "g[lo]b.dat", "-lead.dat"])
def test_odd_paths_go_to_git_literally(tmp_path, monkeypatch, name):
    other = {"glb.dat": _py("other = 1"), "gob.dat": _py("other = 2"), "lead.dat": _py("other = 3")}
    repo = make_repo(tmp_path, {".gitattributes": b"*.dat binary\n"}, {name: _py(), **other})
    text = readers(repo, monkeypatch)["gate_entry"]
    assert "Binary files" not in text
    assert findings(text)["secrets"] == sorted([(name, 2), ("glb.dat", 2), ("gob.dat", 2),
                                                ("lead.dat", 2)])
    assert text.count("diff --git ") == 4


def test_many_files_exceed_the_command_line_limit(tmp_path, monkeypatch):
    count = 500
    names = [f"{'d' * 40}_{i:04d}.dat" for i in range(count)]
    assert sum(len(n) + 3 for n in names) > 3 * gitdiff.MAX_ARGV_CHARS
    work = {n: _text(f"v = {i}", "ok = 1") for i, n in enumerate(names)}
    work[names[-1]] = _py()
    repo = make_repo(tmp_path, {".gitattributes": b"*.dat binary\n"}, work)
    got = gitdiff.read_range_diff(repo, SPEC)
    assert got.returncode == 0 and "Binary files" not in got.text
    assert got.text.count("diff --git ") == count + 0
    assert got.binary_as_text == sorted(names)
    heads = [ln for ln in got.text.splitlines() if ln.startswith("diff --git ")]
    assert heads == [f"diff --git a/{n} b/{n}" for n in sorted(names)]
    assert findings(got.text)["secrets"] == [(names[-1], 2)]


@pytest.mark.parametrize("failing", ["--numstat", "--raw", "--text", "cat-file"])
def test_a_failing_later_command_ends_the_gate_like_the_first(tmp_path, monkeypatch, failing, capsys):
    repo = make_repo(tmp_path, {".gitattributes": b"*.dat binary\n"}, {"a.dat": _py()})
    real_run, real_popen = subprocess.run, subprocess.Popen

    def run(argv, *a, **kw):
        if failing in argv:
            return subprocess.CompletedProcess(argv, 128, b"", b"fatal: boom")
        return real_run(argv, *a, **kw)

    def popen(argv, *a, **kw):
        if failing in argv:
            return real_popen([sys.executable, "-c", "import sys; sys.exit(128)"], *a, **kw)
        return real_popen(argv, *a, **kw)

    monkeypatch.setattr(gitdiff.subprocess, "run", run)
    monkeypatch.setattr(gitdiff.subprocess, "Popen", popen)
    # `a.dat` has an unknown extension: the blob is probed, so cat-file runs too
    monkeypatch.setenv("APIPE_DIFF_SOURCE", SPEC)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    with pytest.raises(SystemExit) as exc:
        gate_entry._read_diff(repo, "test")
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "no gate ran: the diff could not be obtained." in err
    with pytest.raises(diffsource.DiffCommandError) as dexc:
        diffsource.read_diff(repo, diff_source=SPEC)
    assert dexc.value.returncode != 0
    assert dexc.value.receipt.state == diffsource.STATE_ERROR


def test_a_gitattributes_changed_in_the_same_diff(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"a.dat": b"first\n"},
                     {".gitattributes": b"*.dat binary\n", "a.dat": _py()})
    text = readers(repo, monkeypatch)["gate_entry"]
    assert "diff --git a/.gitattributes b/.gitattributes" in text
    assert findings(text)["secrets"] == [("a.dat", 2)]
    assert "Binary files" not in text


def test_a_diff_without_binary_files_is_git_s_own_and_costs_one_command(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"a.py": b"x = 1\n"},
                     {"a.py": b"x = 2\ny = 3\n", "b.txt": b"hello\r\nworld\n", "sub/c.py": _py()})
    calls: list[list[str]] = []
    real_run = subprocess.run

    def spy(argv, *a, **kw):
        calls.append(list(argv))
        return real_run(argv, *a, **kw)

    monkeypatch.setattr(gitdiff.subprocess, "run", spy)
    got = gitdiff.read_range_diff(repo, SPEC)
    assert len(calls) == 1
    assert got.text == plain_git_diff(repo) and got.text
    assert got.binary_as_text == [] and got.note() is None


def test_config_cannot_change_the_text(tmp_path, monkeypatch):
    """An external driver, mnemonic or no prefixes, and colour do not reach the gates."""
    repo = make_repo(
        tmp_path, {".gitattributes": b"*.py diff=ext\n"}, {"a.py": _py()},
        {"diff.ext.command": "echo EXTERNAL", "diff.noprefix": "true",
         "diff.mnemonicPrefix": "true", "color.ui": "always", "color.diff": "always"})
    text = readers(repo, monkeypatch)["gate_entry"]
    assert "diff --git a/a.py b/a.py" in text and "\x1b[" not in text
    assert findings(text)["secrets"] == [("a.py", 2)]


def test_a_custom_driver_gives_the_same_added_lines(tmp_path, monkeypatch):
    (tmp_path / "p").mkdir()
    (tmp_path / "d").mkdir()
    plain = make_repo(tmp_path / "p", {}, {"a.py": _py()})
    driver = make_repo(
        tmp_path / "d", {".gitattributes": b"*.py diff=weird\n"}, {"a.py": _py()},
        {"diff.weird.textconv": "echo NOPE", "diff.weird.xfuncname": "^x"})
    a = readers(plain, monkeypatch)["gate_entry"]
    b = readers(driver, monkeypatch)["gate_entry"]
    assert findings(a) == findings(b)
    assert a == b


def test_gitdiff_is_vendored_and_flat():
    from agentic_pipeline import init

    assert "gitdiff.py" in init.VENDORED_MODULES
    assert init.VENDORED_MODULES.index("gitdiff.py") < init.VENDORED_MODULES.index("gate_entry.py")
    src = Path(gitdiff.__file__).read_text(encoding="utf-8")
    flat = init._flat(src)
    assert "from .g0" not in flat and "from g0 import" in flat


# --- a file with a NUL and no listed extension: text by name, `#!` or content ----


def _script(first: str, nul_line: str = "# a\x00comment") -> bytes:
    """Line 3 holds a secret; line 2 holds a NUL (git shows the file as binary)."""
    return (f"{first}\n{nul_line}\nk='{SECRET}'\n").encode()


READ_AS_TEXT = {
    "run": _script("#!/bin/sh"),
    "bom_run": b"\xef\xbb\xbf" + _script("#!/bin/sh"),
    "nul_run": b"\x00\x00" + _script("#!/bin/sh"),
    "Dockerfile": _script("FROM scratch"),
    "dockerfile.prod": _script("FROM scratch"),
    "MAKEFILE": _script("all:"),
    "justfile": _script("default:"),
    "Jenkinsfile": _script("pipeline {}"),
    "tool": _script("x=1"),  # no name, no `#!`: UTF-8 once the NUL is removed
    "sub/deploy": _script("#!/usr/bin/env bash", "echo \x00\x1b[0m\ttab"),
}


def test_a_file_with_a_nul_is_read_by_shebang_name_or_content(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {}, dict(READ_AS_TEXT))
    got = gitdiff.read_range_diff(repo, SPEC)
    assert got.returncode == 0 and "Binary files" not in got.text
    assert plain_git_diff(repo).count("Binary files") == len(READ_AS_TEXT)
    assert findings(got.text)["secrets"] == sorted((n, 3) for n in READ_AS_TEXT)
    assert sorted(got.binary_as_text) == sorted(READ_AS_TEXT)
    texts = readers(repo, monkeypatch)
    assert texts["gate_entry"] == texts["diffsource"] == got.text


def test_a_changed_file_is_judged_on_the_worktree_bytes_when_not_committed(tmp_path):
    repo = make_repo(tmp_path, {"run": b"#!/bin/sh\n"}, {"other.txt": b"o\n"})
    (repo / "run").write_bytes(_script("#!/bin/sh"))  # not added: the blob id is zero
    got = gitdiff.read_range_diff(repo, "HEAD")
    assert findings(got.text)["secrets"] == [("run", 3)]


def _png() -> bytes:
    return (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x06"
            b"\x00\x00\x00\x1f\xf3\xff\x61\x00\x00\x00\x04gAMA\x00\x00\xb1\x8f\x0b\xfc\x61")


BINARY_FORMATS = {  # kind -> (extension, the first bytes of a real file)
    "png": ("png", _png()),
    "jpg": ("jpg", b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xdb"),
    "zip": ("zip", b"PK\x03\x04\x14\x00\x00\x00\x08\x00\x00\x00!\x00\x00\x00\x00\x00\x00"),
    "woff2": ("woff2", b"wOF2\x00\x01\x00\x00\x00\x00\x04\x2c\x00\x00\x00\x0c\x00\x00\x03\xe8"),
    "pdf": ("pdf", b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<</Length 5>>\nstream\n\x00\x01\x02"),
    "ico": ("ico", b"\x00\x00\x01\x00\x01\x00\x10\x10\x00\x00\x01\x00 \x00h\x04\x00\x00\x16\x00"),
    "sqlite": ("sqlite", b"SQLite format 3\x00\x10\x00\x01\x01\x00@  \x00\x00\x00\x01\x00\x00"),
    "utf16bom": ("dat", "﻿".encode("utf-16-le")),
    "utf16le": ("dat", b""),
    "utf16be": ("dat", b""),
}


def _payload(kind: str) -> bytes:
    ext, head = BINARY_FORMATS[kind]
    body = f"k = '{SECRET}'\n{DB}\n"
    if kind == "utf16bom":
        return head + body.encode("utf-16-le")
    if kind == "utf16le":
        return body.encode("utf-16-le")
    if kind == "utf16be":
        return body.encode("utf-16-be")
    return head + b"\x00" * 24 + body.encode()


def test_real_binary_formats_stay_unread_and_give_no_note(tmp_path, monkeypatch):
    work = {}
    for kind, (ext, _head) in BINARY_FORMATS.items():
        work[f"noext_{kind}"] = _payload(kind)
        work[f"file_{kind}.{ext}"] = _payload(kind)
    work["latin1"] = b"caf\xe9 = 1\n\x00\n" + f"k = '{SECRET}'\n".encode()
    work["ok.py"] = _py()
    repo = make_repo(tmp_path, {}, work)
    got = gitdiff.read_range_diff(repo, SPEC)
    assert got.returncode == 0 and got.binary_as_text == [] and got.note() is None
    assert got.text.count("Binary files") == len(work) - 1
    assert [p for g in findings(got.text).values() for p, _ in g] == ["ok.py"] * 3
    texts = readers(repo, monkeypatch)
    assert texts["gate_entry"] == texts["diffsource"] == got.text


def test_a_binary_extension_with_a_shebang_or_text_name_is_read(tmp_path):
    """The `#!` test and the text names come first: they are what an interpreter runs."""
    repo = make_repo(tmp_path, {}, {"x.png": _script("#!/bin/sh"), "Makefile.bin": _script("all:")})
    got = gitdiff.read_range_diff(repo, SPEC)
    assert sorted(got.binary_as_text) == ["Makefile.bin", "x.png"]


def test_a_decision_past_the_probe_is_for_reading(tmp_path):
    """Only the first 64 KiB are judged; a file that is text up to there is read."""
    body = b"x = 1\n" * 12000  # 72000 bytes
    data = b"# a\x00comment\n" + body[: gitdiff.CONTENT_PROBE_BYTES + 10] + b"\xff\xfe" + body
    repo = make_repo(tmp_path, {}, {"late_bytes": data})
    assert gitdiff.read_range_diff(repo, SPEC).binary_as_text == ["late_bytes"]


# --- the points of git configuration and entry types ----------------------------


def test_a_textconv_command_cannot_hide_the_text(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {".gitattributes": b"*.py diff=hide\n"}, {"a.py": _py()},
                     {"diff.hide.textconv": "echo CLEAN"})
    plain = plain_git_diff(repo)
    assert SECRET not in plain and "CLEAN" in plain  # git alone is fooled
    texts = readers(repo, monkeypatch)
    assert "CLEAN" not in texts["gate_entry"]
    assert findings(texts["gate_entry"])["secrets"] == [("a.py", 2)]


def test_a_filter_attribute_does_not_change_what_is_read(tmp_path):
    attrs = b"*.dat binary filter=f\n"
    config = {"filter.f.clean": "cat", "filter.f.smudge": "echo SMUDGED"}
    repo = make_repo(tmp_path, {".gitattributes": attrs}, {"a.dat": _py(), "b.dat": _js_with_nul()},
                     config)
    got = gitdiff.read_range_diff(repo, SPEC)
    assert got.returncode == 0 and "Binary files" not in got.text and "SMUDGED" not in got.text
    assert findings(got.text)["secrets"] == [("a.dat", 2), ("b.dat", 2)]
    # a worktree diff runs the clean filter
    (repo / "a.dat").write_bytes(_py() + f"k2 = '{SECRET}'\n".encode())
    assert findings(gitdiff.read_range_diff(repo, "HEAD").text)["secrets"] == [("a.dat", 5)]


def test_a_working_tree_encoding_gives_the_text_of_the_blob(tmp_path):
    attrs = b"*.dat -diff working-tree-encoding=UTF-16LE\n"
    repo = make_repo(tmp_path, {".gitattributes": attrs},
                     {"w.dat": _py().decode().encode("utf-16-le")})
    assert _git(repo, "cat-file", "-p", "HEAD:w.dat").stdout.startswith(b"ok = 1")  # blob: UTF-8
    got = gitdiff.read_range_diff(repo, SPEC)
    assert got.returncode == 0 and "Binary files" not in got.text
    assert findings(got.text)["secrets"] == [("w.dat", 2)]


def test_core_attributes_file_is_honoured_by_git_and_read_by_us(tmp_path, monkeypatch):
    attrs = tmp_path / "global-attributes"
    attrs.write_text("*.dat binary\n")
    repo = make_repo(tmp_path, {}, {"a.dat": _py()}, {"core.attributesFile": str(attrs)})
    assert "Binary files /dev/null and b/a.dat differ" in plain_git_diff(repo)
    texts = readers(repo, monkeypatch)
    assert "Binary files" not in texts["gate_entry"]
    assert findings(texts["gate_entry"])["secrets"] == [("a.dat", 2)]


def test_a_symlink_and_a_submodule_entry_lose_nothing(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {".gitattributes": b"*.dat binary\nsub -diff\nlink.dat -diff\n"},
                     {"real.dat": _py(), "ok.py": _py()})
    target = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input=b"real.dat",
                            capture_output=True, check=True).stdout.decode().strip()
    head = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    _git(repo, "update-index", "--add", "--cacheinfo", f"120000,{target},link.dat")
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
    _git(repo, "commit", "-q", "--amend", "--no-edit")
    plain_heads = [ln for ln in plain_git_diff(repo).splitlines() if ln.startswith("diff --git ")]
    assert any("a/sub " in ln for ln in plain_heads) and any("link.dat" in ln for ln in plain_heads)
    texts = readers(repo, monkeypatch)
    text = texts["gate_entry"]
    assert text == texts["diffsource"]
    assert [ln for ln in text.splitlines() if ln.startswith("diff --git ")] == plain_heads
    assert findings(text)["secrets"] == [("ok.py", 2), ("real.dat", 2)]
    assert "Subproject commit" in text or "Binary files /dev/null and b/sub differ" in text
    assert "+real.dat" in text or "Binary files /dev/null and b/link.dat differ" in text


@pytest.mark.skipif(sys.platform == "win32", reason="these file names cannot exist on Windows")
def test_glob_colon_paren_and_newline_paths_are_literal(tmp_path):
    odd = ["a*b.dat", "q?.dat", "[x].dat", ":(top)x.dat", ":(glob)**.dat", "nl\nname.dat"]
    siblings = ["aab.dat", "qz.dat", "x.dat", "top.dat", "zz.dat"]
    work = {n: _py() for n in odd + siblings}
    repo = make_repo(tmp_path, {".gitattributes": b"*.dat binary\n"}, work)
    got = gitdiff.read_range_diff(repo, SPEC)
    assert got.returncode == 0 and "Binary files" not in got.text
    assert sorted(got.binary_as_text) == sorted(odd + siblings)
    assert len(findings(got.text)["secrets"]) == len(work)
    assert got.text.count("\ndiff --git ") + 1 == len(work)


@pytest.mark.parametrize("failing", ["--numstat", "--raw"])
def test_a_failing_second_or_third_command_ends_like_a_failing_first(tmp_path, monkeypatch,
                                                                     failing, capsys):
    repo = make_repo(tmp_path, {".gitattributes": b"*.dat binary\n"}, {"a.dat": _py()})
    monkeypatch.setenv("APIPE_DIFF_SOURCE", "no-such-ref...HEAD")
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    with pytest.raises(SystemExit) as first:
        gate_entry._read_diff(repo, "test")
    first_err = capsys.readouterr().err.splitlines()

    real_run = subprocess.run

    def run(argv, *a, **kw):
        if failing in argv:
            return subprocess.CompletedProcess(argv, 128, b"", b"fatal: boom")
        return real_run(argv, *a, **kw)

    monkeypatch.setattr(gitdiff.subprocess, "run", run)
    monkeypatch.setenv("APIPE_DIFF_SOURCE", SPEC)
    with pytest.raises(SystemExit) as later:
        gate_entry._read_diff(repo, "test")
    later_err = capsys.readouterr().err.splitlines()
    assert first.value.code == later.value.code == 2
    assert first_err[-1] == later_err[-1] == "no gate ran: the diff could not be obtained."
    assert first_err[0].startswith("test: `git diff") and "` exited 128: " in first_err[0]
    assert later_err[0].startswith("test: `git diff") and "` exited 128: fatal: boom" in later_err[0]
    got = gitdiff.read_range_diff(repo, SPEC)
    assert (got.returncode, got.text) == (128, "")  # nothing to scan


def test_a_plain_range_is_gits_own_bytes_in_one_command(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"a.py": b"x = 1\n"},
                     {"a.py": b"x = 2\ny = 3\n", "b.txt": "hällo\r\nw\n".encode(), "c.py": _py()})
    calls: list[list[str]] = []
    real_run, real_popen = subprocess.run, subprocess.Popen

    def spy_run(argv, *a, **kw):
        calls.append(list(argv))
        return real_run(argv, *a, **kw)

    def spy_popen(argv, *a, **kw):  # `run` itself calls Popen: only count a direct one
        if argv[:2] == ["git", "cat-file"]:
            calls.append(list(argv))
        return real_popen(argv, *a, **kw)

    monkeypatch.setattr(gitdiff.subprocess, "run", spy_run)
    monkeypatch.setattr(gitdiff.subprocess, "Popen", spy_popen)
    got = gitdiff.read_range_diff(repo, SPEC)
    monkeypatch.undo()
    own = subprocess.run(["git", "diff", "--unified=0", SPEC], cwd=repo, capture_output=True,
                         check=True).stdout
    assert got.text.encode("utf-8") == own and own
    assert len(calls) == 1 and calls[0][-1] == SPEC and "--text" not in calls[0]


def test_content_that_looks_like_git_output_is_still_content(tmp_path, monkeypatch):
    lines = ["Binary files a/x and b/x differ", "diff --git a/x b/x", "+++ b/other.py",
             "@@ -0,0 +1 @@", "--- a/x", f"k = '{SECRET}'"]
    work = {"x.dat": _text(*lines), "y.js": ("\n".join(lines) + "\n\x00\n").encode(),
            "logo.png": _png() + b"\x00", "ok.py": _py()}
    repo = make_repo(tmp_path, {".gitattributes": b"*.dat binary\n"}, work)
    texts = readers(repo, monkeypatch)
    text = texts["gate_entry"]
    assert text == texts["diffsource"]
    assert [ln for ln in text.splitlines() if ln.startswith("diff --git ")] == [
        f"diff --git a/{n} b/{n}" for n in sorted(work)]
    assert "Binary files /dev/null and b/logo.png differ" in text
    assert findings(text)["secrets"] == [("ok.py", 2), ("x.dat", 6), ("y.js", 6)]


# --- a NUL in the text hides nothing ------------------------------------------


def _added(path: str, line: str) -> str:
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n"
            f"+++ b/{path}\n@@ -0,0 +1,1 @@\n+{line}\n")


@pytest.mark.parametrize("shape", ["before", "after", "between", "alone"])
def test_a_nul_in_a_line_does_not_hide_a_finding(shape):
    lines = {
        "before": f"x = 1\x00 k = '{SECRET}'",
        "after": f"k = '{SECRET}'\x00 x = 1",
        "between": f"k = 'AK\x00IA{SECRET[4:]}' ; k2 = '{SECRET}'",
        "alone": f"\x00k = '{SECRET}'",
    }
    assert [(v.path, v.line) for v in scan_secrets(_added("a.py", lines[shape])).violations] == [("a.py", 1)]
    assert [(v.path, v.line) for v in scan_db_guard(_added("a.py", f"q\x00 = '{DB}'")).violations] == [("a.py", 1)]
    assert [(v.path, v.line) for v in g0_scan(_added("a.py", f"x\x00 = 1; {LAZY_PY}"), ["python"]).violations] == [("a.py", 1)]


def test_an_allow_marker_does_not_excuse_a_line_with_a_nul():
    marker = "  # g0:allow:secrets #123"
    clean = scan_secrets(_added("a.py", f"k = '{SECRET}'{marker}"))
    assert clean.violations == []
    nul = scan_secrets(_added("a.py", f"k = '{SECRET}'\x00{marker}"))
    assert [(v.path, v.line) for v in nul.violations] == [("a.py", 1)]
    assert "allow markers do not count" in nul.violations[0].evidence
