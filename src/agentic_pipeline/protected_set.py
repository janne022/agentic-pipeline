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

from ._controller_git import GIT_PREFIX, git_env, run_git
from .gitdiff import BINARY_EXTENSIONS, read_range_diff
from .g0 import _header_block, decode_diff, diff_header_paths, line_parts, split_diff_lines

SKIP_MARKER = re.compile(
    r"pytest\.mark\.(?:skip|skipif|xfail)\b|pytest\.(?:skip|xfail)\(|@unittest\.(?:skip|expectedFailure)"
    r"|\b(?:it|test|describe)\.(?:skip|todo|fixme)\b|\b(?:xit|xdescribe|xtest)\(|^\s*@(?:skip|wip|ignore)\b")
ONLY_MARKER = re.compile(r"\b(?:it|test|describe)\.only\b|\bfit\(|\bfdescribe\(")
ASSERTION = re.compile(r"^\s*(?:assert\b|self\.assert\w*\(|expect\(|assert_\w+\(|.*\.should\b|\s*(?:Then|And)\s)")
TEST_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)|^\s*(?:it|test|describe)\(\s*['\"`]([^'\"`]+)")
#: The pre-#365 rule, kept so no detection is lost: a threshold-like word or comparison anywhere on the code.
LEGACY_THRESHOLD_KEY = re.compile(r"threshold|min|max|limit|timeout|retries|coverage|count|[<>]=?|==", re.I)
TOLERANCE_WORD = re.compile(r"\b(?:rel|abs|tol|tolerance|approx|delta)\b", re.I)
_CMP = r"(?:(?<![<>=!\-])(?:<=|>=|==|!=|<|>)(?![<>=]))"
COMPARED_NUMBER = re.compile(rf"{_CMP}\s*-?\d|\d\s*{_CMP}")
THRESHOLD_ASSIGN = re.compile(
    r"(?:threshold|min|max|limit|tolerance|coverage|timeout|retries|count)[\w.]*[\"']?\s*[:=]\s*-?\d", re.I)
CASE_IDS = re.compile(r"case_ids\b")
NUMBER = re.compile(r"\d+(?:\.\d+)?")
QUOTED = re.compile(r"""['"]([^'"]+)['"]""")


BINARY_DETAIL = "protected file is binary after the change and cannot be read; its change cannot be judged"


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
    all_lines = split_diff_lines(diff)
    for idx, line in enumerate(all_lines):
        line = line.rstrip("\r")  # a CRLF diff; a lone CR inside a line stays
        if line.startswith("diff --git "):
            found = diff_header_paths(_header_block(all_lines, idx))
            if found:  # the header parser: quoted paths, a space or ` b/` inside a name
                key, old = found[1], found[0][0]
            else:
                m = re.match(r"diff --git a/(.*) b/(.*)$", line)
                key, old = (m.group(2), m.group(1)) if m else (line, "")
            cur = files.setdefault(key, {"added": [], "removed": [], "deleted": False, "new": False, "binary": False, "old": old})
        elif cur is None:
            continue
        elif line.startswith("deleted file mode"):
            cur["deleted"] = True
        elif line.startswith("new file mode"):
            cur["new"] = True
        elif line.startswith("Binary files ") and line.endswith(" differ"):
            cur["binary"] = True
        elif line.startswith("+++") or line.startswith("---"):
            continue
        elif line.startswith("+"):
            cur["added"].extend(line_parts(line[1:]))  # a part is a line of its own
        elif line.startswith("-"):
            cur["removed"].extend(line_parts(line[1:]))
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

    ``code`` is the line with comments stripped (see ``_code``). Rule: the line
    carries a number AND any of (a) the pre-#365 key rule matches (threshold,
    min, max, limit, timeout, retries, coverage, count or a comparison anywhere
    on the code), (b) a number is an operand of ``< <= > >= == !=`` (not ``->``,
    ``=>`` or shifts), (c) a number is assigned (``=``/``:``) to a name
    containing threshold, min, max, limit, tolerance, coverage, timeout,
    retries or count, or (d) the line uses rel/abs/tol/tolerance/approx/delta.
    This is a superset of the old rule except that numbers in comments no
    longer count.
    """
    if not NUMBER.search(code):
        return False
    return bool(LEGACY_THRESHOLD_KEY.search(code) or COMPARED_NUMBER.search(code)
                or THRESHOLD_ASSIGN.search(code) or TOLERANCE_WORD.search(code))


def _skeleton(line: str) -> str:
    return re.sub(r"\s+", " ", NUMBER.sub("#", line)).strip()


def _case_ids(lines: list[str]) -> set[str]:
    return {i for ln in lines if CASE_IDS.search(ln) for i in QUOTED.findall(re.split(r"[:=]", ln.split("case_ids", 1)[1], maxsplit=1)[-1])}


def detect_weakening(diff: str, protected: Iterable[str] = (), new_files: Iterable[str] = ()) -> list[Finding]:
    """Return findings for a unified diff; an empty list means nothing weakened.

    ``new_files`` are paths added by the diff: a file that did not exist before
    cannot weaken an existing protected check, so it never yields findings.

    A protected file that git still shows as ``Binary files ... differ`` (after the
    reader of ``gitdiff`` has read the binary-marked text files as text) and that
    was modified, not added or deleted, gives ``binary_protected_modified``: a test
    file replaced by binary data, or one with a NUL and bytes that are no text, loses
    its assertions unseen. The rule: a modified binary protected file is a finding
    unless its extension is on ``gitdiff.BINARY_EXTENSIONS`` (a screenshot baseline,
    an image or data fixture under ``tests/`` changes in ordinary work and is data,
    not a check; refusing each would make every baseline update a test correction).
    A changed fixture of another binary extension (``.dat``, ``.mat``, ``.obj``) is
    a finding: the user files a test correction naming its path (it covers this
    mode by path), or renames the fixture to a listed extension.
    Gap: a text test file whose name carries such an extension and that is replaced
    by binary data is not seen. Added files give nothing, deleted ones
    ``deleted_protected_file`` as before.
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
        if f["binary"]:
            if not f["new"] and not path.lower().endswith(tuple(BINARY_EXTENSIONS)):
                out.append(Finding("binary_protected_modified", path, BINARY_DETAIL))
            continue
        if path.endswith(".feature") and not f["new"] and (f["added"] or f["removed"]):
            # A scenario is the acceptance contract (#418): any edit to an existing one is a test correction.
            out.append(Finding("feature_modified", path, "existing .feature file edited"))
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
    """Diff ``base_sha`` to the worktree HEAD and run :func:`detect_weakening`.

    The text comes from ``gitdiff.read_range_diff`` (no renames), so a protected file
    that git marks binary but that holds text is read as text. A failing git command
    raises ``subprocess.CalledProcessError``; it is never read as "no finding".
    """
    if not base_sha or base_sha.startswith("-"):
        raise ValueError("invalid base revision")
    got = read_range_diff(worktree, (base_sha, "HEAD"), no_renames=True, git_args=GIT_PREFIX, env=git_env())
    if got.returncode != 0:
        raise subprocess.CalledProcessError(got.returncode, got.command, output=got.text, stderr=got.stderr)
    status = decode_diff(
        run_git(worktree, ["diff", "--no-renames", "--no-ext-diff", "--name-status", "-z", base_sha, "HEAD", "--"],
                check=True).stdout
    ).split(chr(0))
    added = [status[i + 1] for i in range(0, len(status) - 1, 2) if status[i] == "A"]
    return detect_weakening(got.text, protected, added)
