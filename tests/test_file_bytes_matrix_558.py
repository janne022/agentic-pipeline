"""Findings next to undecodable bytes: the gates against the same text without them (#558).

A branch diff can hold bytes that are not valid UTF-8. They are replaced by
U+FFFD when the diff is read, so every ASCII character stays. This matrix puts a
planted finding (built at run time from harmless parts) before, on and after the
bad byte, with incomplete multi-byte starts and overlong forms, and checks for each of `secrets`,
`g0-laziness` and `db-guard`, through both readers (`gate_entry._read_diff`, the
vendored runner's, and `diffsource.read_diff`), that the finding has the right file
and line. The file uses only names that `origin/main` has too, so
the same cases can run against its sources (`cases()` and `findings()` below).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

_IDENT = ["-c", "user.email=t@t", "-c", "user.name=t"]
LAZY = b"raise Not" + b"ImplementedError"
SECRET = b"AK" + b"IA" + b"Q7ZX4M2WJ9PLK3VB"
DB = b"DR" + b"OP " + b"TABLE users"

# gate -> (file, trigger line, allow marker with a reference, marker without one)
GATES = {
    "secrets": ("s.py", b"k = '" + SECRET + b"'",
                b"  # g0:allow:secrets #558", b"  # g0:allow:secrets"),
    "g0-laziness": ("g.py", LAZY,
                    b"  # g0:allow:not-implemented #558", b"  # g0:allow:not-implemented"),
    "db-guard": ("d.py", DB,
                 b"  # db-guard:allow:db-name-guard #558", b"  # db-guard:allow:db-name-guard"),
}

F1, F2, F3 = b"a = 1", b"b = 2", b"c = 3"
E5 = b"\xe5"
BYTES = {
    "e5": E5,
    "c3": b"\xc3",
    "e2-82": b"\xe2\x82",
    "f0-9f": b"\xf0\x9f",
    "c0-af": b"\xc0\xaf",
    "ff-fe": b"\xff\xfe",
}


def _layout(before: list[bytes], trigger: list[bytes], after: list[bytes]):
    """(lines, 1-based line numbers of the trigger lines)."""
    first = len(before) + 1
    return before + trigger + after, list(range(first, first + len(trigger)))


def position_cases() -> dict:
    """id -> function(trigger) -> (file lines, expected finding lines)."""
    c: dict = {}
    # the finding before, on and after the line that holds the byte 0xE5
    c["e5-line-after-finding"] = lambda t: _layout(
        [F1], [t], [b"x = 1  # " + E5, F3])
    c["e5-same-line-before-trigger"] = lambda t: _layout([F1], [E5 + t], [F3])
    c["e5-same-line-after-trigger"] = lambda t: _layout([F1], [t + E5], [F3])
    c["e5-same-line-both-sides"] = lambda t: _layout([F1], [E5 + t + E5], [F3])
    c["e5-line-before-finding"] = lambda t: _layout(
        [F1, b"x = 1  # " + E5], [t], [F3])
    c["e5-both-neighbour-lines"] = lambda t: _layout(
        [F1, b"x = 1  # " + E5], [t], [b"y = 2  # " + E5, F3])
    # an incomplete multi-byte start, and an overlong or invalid sequence
    for key in ("c3", "e2-82", "f0-9f", "c0-af", "ff-fe"):
        b = BYTES[key]
        c[f"{key}-directly-before-trigger"] = lambda t, b=b: _layout([F1], [b + t], [F3])
        c[f"{key}-directly-after-trigger"] = lambda t, b=b: _layout([F1], [t + b, t], [F3])
        c[f"{key}-before-newline-of-line-before"] = lambda t, b=b: _layout(
            [F1, b"x = 1  # " + b], [t], [F3])
        c[f"{key}-on-both-sides"] = lambda t, b=b: _layout([F1], [b + t + b], [F3])
    # a byte that decodes to a line end for str.splitlines (NEL), on the line before the trigger
    for key, b in (("0x85", b"\x85"),):
        c[f"{key}-on-line-before"] = lambda t, b=b: _layout(
            [F1, b"x = 1  # " + b + b" y"], [t], [F3])
        c[f"{key}-on-line-before-newline"] = lambda t, b=b: _layout(
            [F1, b"x = 1  # " + b], [t], [F3])
    return c


def _name(marker: bytes) -> bytes:
    """The rule name of `# <prefix>:allow:<rule>[ <reference>]`."""
    return marker.split(b":allow:", 1)[1].split(b" ")[0]


def _bare(marker: bytes) -> bytes:
    return marker.replace(b" #558", b"")


def allow_cases() -> dict:
    """id -> (file lines with the byte, the twin lines it must give the same result as).

    Twins: the same line with nothing in place of the byte; the line with no marker
    (the finding stays, the marker does not count); the line with the bare marker
    (a missing reference). Arguments: trigger, marker with reference, bare marker, byte.
    """
    return {
        "byte-before-trigger": (
            lambda t, m, m0, b: [F1, b + t + m, F3], lambda t, m, m0: [F1, t + m, F3]),
        "byte-between-trigger-and-marker": (
            lambda t, m, m0, b: [F1, t + b + m, F3], lambda t, m, m0: [F1, t + m, F3]),
        "byte-after-marker": (
            lambda t, m, m0, b: [F1, t + m + b, F3], lambda t, m, m0: [F1, t + m, F3]),
        "byte-in-the-line-before": (
            lambda t, m, m0, b: [F1, b"x = 1  # " + b, t + m],
            lambda t, m, m0: [F1, b"x = 1  # ", t + m]),
        "no-reference-byte-after": (
            lambda t, m, m0, b: [F1, t + m0 + b, F3], lambda t, m, m0: [F1, t + m0, F3]),
        "no-reference-byte-between": (
            lambda t, m, m0, b: [F1, t + b + m0, F3], lambda t, m, m0: [F1, t + m0, F3]),
        "no-reference-byte-before": (
            lambda t, m, m0, b: [F1, b + t + m0, F3], lambda t, m, m0: [F1, t + m0, F3]),
        # the byte ends the rule name: the marker names no rule, the finding stays
        "byte-between-name-and-space-and-real-reference": (
            lambda t, m, m0, b: [F1, t + m0 + b + b" #558", F3], lambda t, m, m0: [F1, t, F3]),
        "reference-of-only-bad-bytes": (
            lambda t, m, m0, b: [F1, t + m0 + b" " + b + b, F3],
            lambda t, m, m0: [F1, t + m0, F3]),
        "real-reference-with-a-bad-byte": (
            lambda t, m, m0, b: [F1, t + m + b" caf" + b, F3],
            lambda t, m, m0: [F1, t + m + b" caf", F3]),
        "byte-inside-the-rule-name": (
            lambda t, m, m0, b: [F1, t + m.replace(_name(m), _name(m)[:3] + b + _name(m)[3:]), F3],
            lambda t, m, m0: [F1, t, F3]),
        "byte-before-g0": (
            lambda t, m, m0, b: [F1, t + b"  # " + b + m.split(b"# ", 1)[1], F3],
            lambda t, m, m0: [F1, t + m, F3]),
    }


def binary_cases() -> dict:
    """id -> function(trigger) -> file bytes that git treats as binary."""
    return {
        "utf16-le-with-bom": lambda t: (t.decode("ascii") + "\n").encode("utf-16"),
        "utf16-be": lambda t: (t.decode("ascii") + "\n").encode("utf-16-be"),
        "nul-after-trigger": lambda t: F1 + b"\n" + t + b"\x00\n",
    }


def _file(lines: list[bytes]) -> bytes:
    return b"\n".join(lines) + b"\n"


def make_repo(root: Path, files: dict[str, bytes]) -> Path:
    repo = root / "r"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "a.py").write_text("x = 1\n")
    subprocess.run(["git", *_IDENT, "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", *_IDENT, "commit", "-q", "-m", "base"], cwd=repo, check=True)
    for name, data in files.items():
        (repo / name).write_bytes(data)
    subprocess.run(["git", *_IDENT, "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", *_IDENT, "commit", "-q", "-m", "work"], cwd=repo, check=True)
    return repo


def read_texts(repo: Path, monkeypatch=None) -> dict[str, str]:
    """The diff text as each reader gives it: key -> text."""
    import os

    from agentic_pipeline import gate_entry
    from agentic_pipeline.diffsource import read_diff

    old = {k: os.environ.get(k) for k in ("APIPE_DIFF_SOURCE", "GITHUB_BASE_REF")}
    os.environ["APIPE_DIFF_SOURCE"] = "HEAD~1...HEAD"
    os.environ.pop("GITHUB_BASE_REF", None)
    try:
        entry_text, _ = gate_entry._read_diff(repo, "matrix")
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return {
        "gate_entry": entry_text,
        "diffsource": read_diff(repo, diff_source="HEAD~1...HEAD").text,
    }


def findings(text: str) -> dict[str, dict]:
    """gate -> {"violations": sorted (path, line, rule), "allowed": count}."""
    from agentic_pipeline.dbguard import scan_db_guard
    from agentic_pipeline.g0 import g0_scan
    from agentic_pipeline.secrets import scan_secrets

    out = {}
    for gate, result in (
        ("secrets", scan_secrets(text)),
        ("g0-laziness", g0_scan(text, ["python"])),
        ("db-guard", scan_db_guard(text)),
    ):
        out[gate] = {
            "violations": sorted((v.path, v.line, v.rule) for v in result.violations),
            "allowed": sum(1 for n in result.notes if " allowed " in n),
        }
    return out


def _where(found: dict) -> dict:
    """The findings without their rule names. A marker whose name touches a bad byte
    names no rule, so the planted finding stays under its own rule, where the twin with
    a bare marker reports `pragma-no-reference`; both are a finding on the same line."""
    return {g: ([(p, ln) for p, ln, _ in r["violations"]], r["allowed"])
            for g, r in found.items()}


def _lines_of(found: dict, gate: str, path: str) -> list[int]:
    return sorted(line for p, line, _ in found[gate]["violations"] if p == path)


POSITION = position_cases()


def _position_params():
    for case in sorted(POSITION):
        yield pytest.param(case, id=case)


@pytest.mark.parametrize("case", list(_position_params()))
def test_every_gate_reports_the_finding_with_the_right_file_and_line(tmp_path, case):
    files, expected = {}, {}
    for gate, (name, trigger, _m, _m0) in GATES.items():
        lines, expected[gate] = POSITION[case](trigger)
        files[name] = _file(lines)
    texts = read_texts(make_repo(tmp_path, files))
    assert texts["gate_entry"] == texts["diffsource"]
    for reader, text in texts.items():
        found = findings(text)
        for gate, (name, *_rest) in GATES.items():
            assert [(p, ln) for p, ln, _ in found[gate]["violations"]] == \
                [(name, ln) for ln in expected[gate]], (reader, gate, found[gate])


@pytest.mark.parametrize("byte_key", ["e5", "e2-82", "c0-af"])
@pytest.mark.parametrize("case", sorted(allow_cases()))
def test_an_allow_marker_with_a_bad_byte_gives_the_result_of_its_twin(
        tmp_path, case, byte_key):
    """A bad byte never turns a rejected marker into an accepted one (#558)."""
    with_byte_of, twin_of = allow_cases()[case]
    byte = BYTES[byte_key]
    with_byte, twin = {}, {}
    for gate, (name, trigger, marker, bare) in GATES.items():
        with_byte[name] = _file(with_byte_of(trigger, marker, bare, byte))
        twin[name] = _file(twin_of(trigger, marker, bare))
    a = tmp_path / "with"
    b = tmp_path / "twin"
    a.mkdir()
    b.mkdir()
    texts = read_texts(make_repo(a, with_byte))
    reference = findings(read_texts(make_repo(b, twin))["diffsource"])
    for reader, text in texts.items():
        assert _where(findings(text)) == _where(reference), (reader,)


@pytest.mark.parametrize("case", sorted(binary_cases()))
def test_a_file_git_treats_as_binary_gives_no_finding_and_no_crash(tmp_path, case):
    """UTF-16 and NUL: git prints "Binary files differ". The gates read a file with
    an extension they have rules for as text anyway (diff-binary-marked), so the
    NUL-after-trigger file now gives its finding; UTF-16 is not decoded."""
    files = {name: binary_cases()[case](trigger)
             for _g, (name, trigger, _m, _m0) in GATES.items()}
    texts = read_texts(make_repo(tmp_path, files))
    for reader, text in texts.items():
        if case == "nul-after-trigger":
            assert "Binary files" not in text, (reader, text)
            for gate, (name, *_rest) in GATES.items():
                assert [(p, ln) for p, ln, _ in findings(text)[gate]["violations"]] == \
                    [(name, 2)], (reader, gate)
            continue
        # UTF-16 is not decoded, but a line with NULs is read with them removed
        # (a NUL is a special character, see g0.LINE_BREAKS), so the trigger may be
        # found: then on its own file and line, never elsewhere.
        for gate, result in findings(text).items():
            name = GATES[gate][0]
            assert [(p, ln) for p, ln, _ in result["violations"]] in ([], [(name, 1)]), (
                reader, gate, result)
