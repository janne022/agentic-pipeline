"""Detect test-weakening in a worker's diff against the protected acceptance set.

The protected set is the frozen harness (``acceptance_executor.freeze`` keys)
plus anything that looks like a test, feature or contract file. The detector is
a deterministic, line-based check over a ``git diff -U0`` text. It is a guard
against a worker making its own work pass by weakening the checks, not a proof
that the tests are sound: a determined worker can evade pattern matching, which
is why the frozen-harness digest and independent verification remain.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
import re
import subprocess
from typing import Iterable

SKIP_MARKER = re.compile(
    r"pytest\.mark\.(?:skip|skipif|xfail)\b|pytest\.(?:skip|xfail)\(|@unittest\.(?:skip|expectedFailure)"
    r"|\b(?:it|test|describe)\.(?:skip|todo|fixme)\b|\b(?:xit|xdescribe|xtest)\(|^\s*@(?:skip|wip|ignore)\b")
ONLY_MARKER = re.compile(r"\b(?:it|test|describe)\.only\b|\bfit\(|\bfdescribe\(")
ASSERTION = re.compile(r"^\s*(?:assert\b|self\.assert\w*\(|expect\(|assert_\w+\(|.*\.should\b|\s*(?:Then|And)\s)")
TEST_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)|^\s*(?:it|test|describe)\(\s*['\"`]([^'\"`]+)")
_CMP = r"(?:(?<![<>=!\-])(?:<=|>=|==|!=|<|>)(?![<>=]))"
COMPARED_NUMBER = re.compile(rf"{_CMP}\s*-?\d|\d\s*{_CMP}")
THRESHOLD_ASSIGN = re.compile(
    r"(?:threshold|min|max|limit|tolerance|coverage|timeout|retries|count)[\w.]*[\"']?\s*[:=]\s*-?\d", re.I)
CASE_IDS = re.compile(r"case_ids\b")
NUMBER = re.compile(r"\d+(?:\.\d+)?")
QUOTED = re.compile(r"""['"]([^'"]+)['"]""")


@dataclass(frozen=True)
class Finding:
    mode: str
    path: str
    detail: str


def is_protected(path: str, extra: Iterable[str] = ()) -> bool:
    if path in set(extra):
        return True
    p = PurePosixPath(path)
    name = p.name
    return (bool(p.parts) and p.parts[0] in {"tests", "features", "contracts", "test"}
            or "__tests__" in p.parts or name.startswith("test_") or name.endswith(("_test.py", ".feature"))
            or bool(re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", name)))


def _parse(diff: str) -> dict[str, dict]:
    files: dict[str, dict] = {}
    cur = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            m = re.match(r"diff --git a/(.*) b/(.*)$", line)
            cur = files.setdefault(m.group(2) if m else line, {"added": [], "removed": [], "deleted": False, "old": m.group(1) if m else ""})
        elif cur is None:
            continue
        elif line.startswith("deleted file mode"):
            cur["deleted"] = True
        elif line.startswith("+++") or line.startswith("---"):
            continue
        elif line.startswith("+"):
            cur["added"].append(line[1:])
        elif line.startswith("-"):
            cur["removed"].append(line[1:])
    return files


def _code(line: str) -> str:
    """``line`` without a trailing ``#`` or ``//`` comment (quotes respected); comment-only lines become empty."""
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"`":
            quote = ch
        elif ch == "#" or line.startswith("//", i):
            return line[:i]
    stripped = line.lstrip()
    return "" if stripped.startswith(("/*", "*")) else line


def is_threshold_line(code: str) -> bool:
    """True when a numeric change on this (comment-stripped) line can move a threshold.

    Rule: the line carries a number AND either (a) the number is an operand of a
    comparison operator (``< <= > >= == !=``; not ``->``, ``=>`` or shifts), on
    either side, or (b) the number is assigned (``=`` or ``:``) to a name that
    contains threshold, min, max, limit, tolerance, coverage, timeout, retries
    or count (case-insensitive; quoted JSON/YAML keys included). Numbers in
    comments, docstring prose and other code are not thresholds.
    """
    if not NUMBER.search(code):
        return False
    return bool(COMPARED_NUMBER.search(code) or THRESHOLD_ASSIGN.search(code))


def _skeleton(line: str) -> str:
    return re.sub(r"\s+", " ", NUMBER.sub("#", line)).strip()


def _case_ids(lines: list[str]) -> set[str]:
    return {i for ln in lines if CASE_IDS.search(ln) for i in QUOTED.findall(re.split(r"[:=]", ln.split("case_ids", 1)[1], maxsplit=1)[-1])}


def detect_weakening(diff: str, protected: Iterable[str] = (), new_files: Iterable[str] = ()) -> list[Finding]:
    """Return findings for a unified diff; an empty list means nothing weakened.

    ``new_files`` are paths added by the diff: a file that did not exist before
    cannot weaken an existing protected check, so it never yields findings.
    """
    extra = tuple(protected)
    added_paths = set(new_files)
    out: list[Finding] = []
    for path, f in sorted(_parse(diff).items()):
        if (path in added_paths and path not in extra) or not is_protected(path, extra):
            continue
        if f["deleted"]:
            out.append(Finding("deleted_protected_file", path, "protected file deleted"))
            continue
        for ln in f["added"]:
            if SKIP_MARKER.search(ln):
                out.append(Finding("skip_marker_added", path, ln.strip()))
            if ONLY_MARKER.search(ln):
                out.append(Finding("only_marker_added", path, ln.strip()))
        gone = {m.group(1) or m.group(2) for ln in f["removed"] if (m := TEST_DEF.match(ln))}
        kept = {m.group(1) or m.group(2) for ln in f["added"] if (m := TEST_DEF.match(ln))}
        for name in sorted(gone - kept):
            out.append(Finding("deleted_test", path, name))
        n_rm = sum(1 for ln in f["removed"] if ASSERTION.match(ln))
        n_add = sum(1 for ln in f["added"] if ASSERTION.match(ln))
        if n_rm > n_add and not gone - kept:
            out.append(Finding("deleted_assertion", path, f"{n_rm} assertion line(s) removed, {n_add} added"))
        narrowed = _case_ids(f["removed"]) - _case_ids(f["added"])
        if narrowed:
            out.append(Finding("narrowed_case_ids", path, ", ".join(sorted(narrowed))))
        added_skeletons: dict[str, list[str]] = {}
        for ln in f["added"]:
            code = _code(ln)
            added_skeletons.setdefault(_skeleton(code), []).append(code)
        for ln in f["removed"]:
            code = _code(ln)
            sk = _skeleton(code)
            if "#" in sk and is_threshold_line(code) and any(a != code for a in added_skeletons.get(sk, [])):
                out.append(Finding("changed_threshold", path, ln.strip()))
    return out


def diff_findings(worktree, base_sha: str, protected: Iterable[str] = ()) -> list[Finding]:
    """Diff ``base_sha`` to the worktree HEAD and run :func:`detect_weakening`."""
    if not base_sha or base_sha.startswith("-"):
        raise ValueError("invalid base revision")
    run = dict(cwd=worktree, text=True, encoding="utf-8", errors="replace")
    common = ["git", "diff", "--no-renames", "--no-ext-diff"]
    text = subprocess.check_output([*common, "-U0", base_sha, "HEAD", "--"], **run)
    status = subprocess.check_output([*common, "--name-status", "-z", base_sha, "HEAD", "--"], **run).split(chr(0))
    added = [status[i + 1] for i in range(0, len(status) - 1, 2) if status[i] == "A"]
    return detect_weakening(text, protected, added)
