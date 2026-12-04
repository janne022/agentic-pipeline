"""G0 — static anti-laziness gate (t_0b7d66f8 comment 6 section 5, binding via C6)."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

EXTENSION_LANG = {
    ".py": "python",
    ".js": "node",
    ".jsx": "node",
    ".mjs": "node",
    ".cjs": "node",
    ".ts": "node",
    ".tsx": "node",
    ".cs": "dotnet",
    ".go": "go",
    ".rs": "rust",
    ".kt": "java-kotlin",
    ".kts": "java-kotlin",
    ".java": "java",
}


@dataclass
class DiffFile:
    path: str
    added: list[tuple[int, str]]
    removed: list[tuple[int, str]]
    deleted: bool = False
    language: str | None = field(default=None, init=False)

    def __post_init__(self):
        suffix = "." + self.path.rsplit(".", 1)[-1] if "." in self.path else ""
        self.language = EXTENSION_LANG.get(suffix)


# --- what a diff line is ------------------------------------------------------
#
# A diff line ends only at LF, as git writes it. `str.splitlines()` and Python's
# universal newlines also end a line at CR, VT, FF, FS, GS, RS, NEL, U+2028 and
# U+2029: text after one of them inside an added line then had no leading `+`, was
# read as context and scanned by no gate, and a `diff --git`, `+++` or `@@` planted
# after one was taken for a real header. Every parser of diff text splits with
# `split_diff_lines`, and every reader decodes with `decode_diff`, which keeps
# the characters.
#
# The rules then see the whole line. Python and JavaScript end a source line at some
# of these characters, so text after one can be code even when the text before it
# is a comment. A "special line" is an added line that holds one of the nine (the
# one CR that ends a CRLF line is stripped by `parse_diff`, so it is not one).
# The three gates scan the added lines of a file that has a special line once per
# view (`file_views`): the whole line with each character read as a space; with
# each removed; with its non-empty parts joined by a space; and with each part as
# a line of its own. The findings are the union, once per rule and line
# (`scan_file_views`). So a token a character splits (`throw\x0bnew Error(`) or
# sits inside (`Error\x0b(`) is found as on a normal line, and an exemption that
# holds in one view (a test path is per file, a placeholder value, `abstractmethod`,
# a comment-only line, ...) never silences another.
#
# On a special line no allow marker excuses anything, in any gate: the text the
# marker would cover is not the same for git, Python and JavaScript, and the
# stricter choice is no excuse. A bare or garbled marker is reported as on a normal
# line. A finding on a special line says so (`NO_MARKER_NOTE`).
NO_MARKER_NOTE = (
    "(allow markers do not count on a line that holds CR, VT, FF, FS, GS, RS, NEL, "
    "U+2028, U+2029 or NUL: git, Python and JavaScript end a line at different ones, "
    "and a NUL ends nothing the same way twice, so "
    "no text can be shown to be covered; remove the character or move the code)"
)
# NUL (a file git marks as binary, read as text, see `gitdiff`) is read like a line
# end: the rules see each part of the line, and no marker excuses it.
LINE_BREAKS = "\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029\x00"
_BREAK_RE = re.compile("[" + LINE_BREAKS + "]")
_BREAK_AS_SPACE = str.maketrans({c: " " for c in LINE_BREAKS})
_BREAK_REMOVED = str.maketrans("", "", LINE_BREAKS)


def split_diff_lines(text: str) -> list[str]:
    """The lines of diff text, split at LF only (a final LF ends the last line)."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def decode_diff(raw: bytes) -> str:
    """Diff bytes as text: UTF-8, an undecodable byte as U+FFFD (#558), and no
    newline translation, so a lone CR stays in its line."""
    return raw.decode("utf-8", errors="replace")


def line_parts(text: str) -> list[str]:
    """The parts of a line between the characters that end a line in source code."""
    return _BREAK_RE.split(text) if _BREAK_RE.search(text) else [text]


def line_views(text: str) -> list[str]:
    """The whole-line views of a special line: each character read as a space, each
    removed, and the non-empty parts joined by one space (a character at the start
    or end is then no indentation). A normal line has one view, itself."""
    if not _BREAK_RE.search(text):
        return [text]
    return [
        text.translate(_BREAK_AS_SPACE), text.translate(_BREAK_REMOVED),
        " ".join(p for p in _BREAK_RE.split(text) if p),
    ]


def is_special_line(text: str) -> bool:
    """True when an added line holds one of the nine characters."""
    return _BREAK_RE.search(text) is not None


def special_lines(added: list[tuple[int, str]]) -> frozenset[int]:
    return frozenset(n for n, t in added if _BREAK_RE.search(t))


def file_views(added: list[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    """The added lines as the views a gate scans, see the note above.

    A file without a special line has one view, `added` itself. Else the views are
    the three whole-line ones (every special line read the same way) and the parts
    (every part a line of its own, with the number of its line); equal views once.
    """
    if not any(_BREAK_RE.search(t) for _n, t in added):
        return [added]
    views = [[(n, line_views(t)[k if is_special_line(t) else 0]) for n, t in added] for k in range(3)]
    views.append([(n, p) for n, t in added for p in line_parts(t)])
    unique: list[list[tuple[int, str]]] = []
    for view in views:
        if view not in unique:
            unique.append(view)
    return unique


def _finding_key(name: str, item, special: frozenset[int]):
    if isinstance(item, str):
        return (name, item)
    if item.line in special:
        return (name, item.rule, item.path, item.line)  # once per rule and line
    return (name, item.rule, item.path, item.line, item.evidence)


def scan_file_views(result, f: "DiffFile", scan, added=None) -> None:
    """Run `scan(view)` over each view of the file's added lines and merge.

    `result._special` is the set of special line numbers while a scan runs: a gate
    lets no allow marker excuse a line in it. A file without a special line is
    scanned once, as it always was. Otherwise the first view's findings are kept
    as they come, and a finding of a later view is added unless the same rule on
    the same line (the same text, on a normal line) was found already. Findings
    on a special line, but a bare or garbled marker, carry `NO_MARKER_NOTE`.
    """
    added = f.added if added is None else added
    views = file_views(added)
    if views == [added]:
        result._special = frozenset()
        scan(added)
        return
    special = special_lines(added)
    names = [n for n in ("violations", "warnings", "notes") if hasattr(result, n)]
    seen: set = set()
    result._special = special
    try:
        for vi, view in enumerate(views):
            before = {n: len(getattr(result, n)) for n in names}
            scan(view)
            for n in names:
                lst = getattr(result, n)
                new = lst[before[n]:]
                del lst[before[n]:]
                for item in new:
                    key = _finding_key(n, item, special)
                    on_special = not isinstance(item, str) and item.line in special
                    if key in seen and (vi > 0 or on_special):
                        continue
                    seen.add(key)
                    if on_special and item.rule != "pragma-no-reference":
                        item = replace(item, evidence=f"{item.evidence} {NO_MARKER_NOTE}")
                    lst.append(item)
    finally:
        result._special = frozenset()


_QUOTE_ESCAPES = {
    "a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92,
}
_OCTAL = "01234567"


def _quoted_end(text: str) -> int | None:
    """Index of the closing quote of the quoted string that starts `text`."""
    i = 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == '"':
            return i
        else:
            i += 1
    return None


def decode_quoted_path(text: str) -> str | None:
    """A path as git writes it in quotes -> the path; None when malformed.

    `text` includes both quotes. Git's C-style quoting: `\\a \\b \\t \\n \\v \\f \\r
    \\" \\\\` and three-digit octal bytes (`\\303\\251`); every other byte is
    itself. The bytes are decoded as UTF-8 the way `decode_diff` decodes a diff
    (an undecodable byte becomes U+FFFD). Never raises. Malformed: no quotes at
    both ends, an unescaped quote inside, a truncated or unknown escape, an octal
    escape that is not three digits or exceeds \\377.
    """
    if len(text) < 2 or text[0] != '"' or text[-1] != '"':
        return None
    body = text[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == '"':
            return None
        if ch != "\\":
            out += ch.encode("utf-8", "surrogatepass")
            i += 1
            continue
        i += 1
        if i >= len(body):
            return None  # a lone backslash at the end
        esc = body[i]
        if esc in _QUOTE_ESCAPES:
            out.append(_QUOTE_ESCAPES[esc])
            i += 1
        elif esc in "0123" and len(body) >= i + 3 and all(c in _OCTAL for c in body[i:i + 3]):
            out.append(int(body[i:i + 3], 8))
            i += 3
        else:
            return None
    return decode_diff(bytes(out))


def display_path(path: str) -> str:
    """`path` for a report line: a control or other non-printable character
    (newline, ESC, U+2028, ...) as a backslash escape, so a file name cannot move
    the cursor or forge a line. Printable text, non-ASCII included, is unchanged."""
    if path.isprintable():
        return path
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in path)


def _unprefix(value: str, prefix: str) -> str | None:
    """`a/X` -> `X`, also from a quoted `"a/X"`; None when the prefix is missing
    or a quoted value is malformed."""
    value = value.split("\t", 1)[0].rstrip("\r")
    if value.startswith('"'):
        decoded = decode_quoted_path(value)
        if decoded is None:
            return None
        value = decoded
    if not value.startswith(prefix) or len(value) == len(prefix):
        return None
    return value[len(prefix):]


def _plain_or_quoted(value: str) -> str | None:
    """A `rename|copy from|to` value: quoted or not; None when malformed."""
    value = value.rstrip("\r")
    if value.startswith('"'):
        return decode_quoted_path(value)
    return value


def _git_line_path(rest: str) -> str | None:
    """The one path of `a/X b/X` (each side quoted or not), else None.

    Used for files with no ---/+++ lines (binary, mode-only), where both sides are
    the same path. A quote in a path forces git to quote the whole side, so an
    unquoted side holds none and the split is exact: after the closing quote of a
    quoted first side, or at the first ` "` before a quoted second side. With
    both sides unquoted the remainder must split exactly in half.
    """
    rest = rest.rstrip("\r")
    if rest.startswith('"'):
        end = _quoted_end(rest)
        if end is None or rest[end + 1:end + 2] != " ":
            return None
        left, right = rest[:end + 1], rest[end + 2:]
    elif ' "' in rest:
        i = rest.index(' "')
        left, right = rest[:i], rest[i + 1:]
    else:
        if not rest.startswith("a/"):
            return None
        body = rest[2:]
        half = (len(body) - 3) // 2
        if half < 1 or len(body) != 2 * half + 3 or body[half:half + 3] != " b/" \
                or body[:half] != body[half + 3:]:
            return None
        return body[:half]
    a = _plain_or_quoted(left)
    b = _plain_or_quoted(right)
    if a is None or b is None or not a.startswith("a/") or not b.startswith("b/"):
        return None
    if len(a) == 2 or a[2:] != b[2:]:
        return None
    return a[2:]


def diff_header_paths(header: list[str]) -> tuple[list[str], str | None] | None:
    """Paths one file's `diff --git` header block touches: (all paths, new path).

    `header` is the `diff --git` line plus the extended header lines up to the
    first hunk. Paths come from the unambiguous lines (`--- a/X`, `+++ b/X`,
    `rename|copy from|to`), never from splitting the `diff --git` line on
    " b/" (a directory named `q b` forges that split). Binary or mode-only
    files have no ---/+++ lines; for them the `diff --git a/X b/X` line is used
    only when it is unambiguous (both sides identical, remainder split exactly
    in half). Returns None when the path cannot be determined (an
    ambiguous or malformed header): callers must then scan the file. A path git
    writes in quotes is decoded (`decode_quoted_path`).
    """
    old: str | None = None
    new: str | None = None
    have_old = have_new = False
    for line in header[1:]:
        if line.startswith(("rename from ", "copy from ")):
            v = _plain_or_quoted(line.split(" from ", 1)[1])
            if v is None:
                return None
            old, have_old = v, True
        elif line.startswith(("rename to ", "copy to ")):
            v = _plain_or_quoted(line.split(" to ", 1)[1])
            if v is None:
                return None
            new, have_new = v, True
        elif line.startswith("--- ") and not have_old:
            if line[4:].startswith("/dev/null"):
                have_old = True
            else:
                v = _unprefix(line[4:], "a/")
                if v is None:
                    return None
                old, have_old = v, True
        elif line.startswith("+++ ") and not have_new:
            if line[4:].startswith("/dev/null"):
                have_new = True
            else:
                v = _unprefix(line[4:], "b/")
                if v is None:
                    return None
                new, have_new = v, True
    if not (have_old or have_new):
        old = new = _git_line_path(header[0][len("diff --git "):])
        if old is None:
            return None
    paths = [x for x in dict.fromkeys([old, new]) if x]
    return (paths, new or old) if paths else None


def _header_block(diff_lines: list[str], start: int) -> list[str]:
    end = start + 1
    while end < len(diff_lines) and not diff_lines[end].startswith(("@@", "diff --git ")):
        end += 1
    return diff_lines[start:end]


def _fallback_label(line: str) -> str:
    """The label of a file whose header paths are undeterminable: what follows the
    last ` b/`, without the closing quote of a quoted second side (it would end
    the label in `"` and hide the suffix)."""
    label = line.split(' "b/', 1)[-1] if ' "b/' in line else line.split(" b/", 1)[-1]
    if label.endswith('"'):
        return label[:-1]
    return label[:-2] if label.endswith('"\r') else label


def _drop_cr(text: str) -> str:
    """The line without the one CR that ends a CRLF line; any other CR stays."""
    return text[:-1] if text.endswith(chr(13)) else text


def parse_diff(diff_text: str) -> list[DiffFile]:
    """Parse a unified diff into DiffFile records with correct new-file line numbers."""
    files: list[DiffFile] = []
    current: DiffFile | None = None
    new_line = 0
    old_line = 0

    all_lines = split_diff_lines(diff_text)
    header_end = 0  # index one past the current file's header block
    for idx, line in enumerate(all_lines):
        if line.startswith("diff --git "):
            if current is not None:
                files.append(current)
            block = _header_block(all_lines, idx)
            header_end = idx + len(block)
            found = diff_header_paths(block)
            label = found[1] if found else _fallback_label(line)
            current = DiffFile(path=label, added=[], removed=[])
            continue
        if current is None:
            continue
        if idx < header_end:
            # Inside the header block only: `--- `/`+++ ` here are file
            # headers. In a hunk the same text is added/removed content.
            if line.startswith("deleted file"):
                current.deleted = True
            continue
        if line.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line)
            if m:
                new_line = int(m.group(1))
                old_m = re.match(r"@@ -(\d+)", line)
                old_line = int(old_m.group(1)) if old_m else 1
            continue
        if line.startswith("+"):
            current.added.append((new_line, _drop_cr(line[1:])))
            new_line += 1
        elif line.startswith("-"):
            current.removed.append((old_line, _drop_cr(line[1:])))
            old_line += 1
        else:
            new_line += 1
            old_line += 1

    if current is not None:
        files.append(current)
    return files


def classify_mode(files: list[DiffFile], stacks: list[str]) -> tuple[str, str | None]:
    """Extension census: SINGLE (>=80% share or <3 live files) or MULTI.

    `stacks` is a floor, not a veto: a listed language always keeps its rules
    on its own files even below the threshold. The extension alone decides a
    file's language — the census never reassigns it.
    """
    live = [f for f in files if not f.deleted and f.language is not None]
    if not live:
        return "SINGLE", None
    counts: dict[str, int] = {}
    for f in live:
        counts[f.language] = counts.get(f.language, 0) + 1
    total = len(live)
    if total < 3:
        return "SINGLE", max(counts, key=lambda k: counts[k])
    top_lang, top_count = max(counts.items(), key=lambda kv: kv[1])
    if top_count / total >= 0.8:
        return "SINGLE", top_lang
    return "MULTI", None


# --- content rules -----------------------------------------------------------

TODO_RE = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b")  # g0:allow:TODO apipe-vendor: token regex literal, not a TODO
NOT_IMPLEMENTED = {
    "python": re.compile(r"\bNotImplementedError\b"),
    "dotnet": re.compile(r"\bNotImplementedException\b"),
    "rust": re.compile(r"\btodo!\(|\bunimplemented!\("),
    "node": re.compile(r"throw new Error\(\s*['\"]not implemented['\"]\s*\)", re.I),
}
# An allow marker is `<prefix>:allow:<rule> <reference>`. One rule for every gate
# (#558): U+FFFD, the stand-in for an undecodable byte, is never part of a valid
# marker. It is kept in the rule-name group, so a marker whose name touches one
# (`secrets` + bad byte, `secr` + bad byte + `ets`) names no rule and counts for
# none, as the byte decodes to a letter on main. For text without U+FFFD the
# pattern matches exactly as `([\w-]+)\s*(.*)` did.
_BAD_BYTE = chr(0xFFFD)


def allow_marker_re(prefix: str) -> "re.Pattern[str]":
    return re.compile(re.escape(prefix) + r":allow:([\w" + _BAD_BYTE + r"-]+)\s*(.*)")


def marker_reference(raw: str) -> str:
    """The reference text of a marker: `raw` stripped, but "" when nothing but
    U+FFFD and whitespace is left, since a bad byte is no reference (#558)."""
    ref = raw.strip()
    return ref if ref.replace(_BAD_BYTE, "").strip() else ""


_CLOSERS = ("*/", "*/}", "*/)", "*/};", "*/,")


def allow_reference(pattern: "re.Pattern[str]", text: str, rule: str, closers: bool = True) -> str | None:
    """Reference of the allow marker for `rule` on `text`, else None (#558).

    None: no marker for this rule counts here; "": a marker for it has no
    reference (`pragma-no-reference`). Like main, only the first marker is
    consulted, and it swallows the rest of the line. The one rule for U+FFFD: a
    first marker whose name contains it excuses nothing (the byte might have been
    a letter), and no later marker excuses anything either, but a later marker
    for `rule` without a reference is still reported (the byte might have been
    a non-letter, which would have ended the garbled marker).
    """
    def reference(m: "re.Match[str]") -> str:
        ref = marker_reference(m.group(2))
        return "" if closers and ref.replace(_BAD_BYTE, "").strip() in _CLOSERS else ref

    m = pattern.search(text)
    if m is None:
        return None
    if _BAD_BYTE not in m.group(1):
        return reference(m) if m.group(1) == rule else None
    while m := pattern.search(text, m.start() + 1):
        if m.group(1) == rule and not reference(m):
            return ""
    return None


PRAGMA_RE = allow_marker_re("g0")


@dataclass
class Violation:
    rule: str
    path: str
    line: int
    evidence: str
    gate: str = "g0"

    def format(self) -> str:
        return f"GATE:{self.gate}:{self.rule}:{display_path(self.path)}:{self.line}: {self.evidence}"


VENDORED_FILE = "VENDORED.md"
_PROV_SOURCE_RE = re.compile(r"^\s*source:\s*(https://\S+)\s*$", re.I | re.M)
_PROV_COMMIT_RE = re.compile(r"^\s*commit:\s*([0-9a-f]{40})\s*$", re.I | re.M)


def _vendored_dir_of(path: str, vendored: list[str]) -> str | None:
    """The listed directory containing `path` (path-component match), if any.

    `skills/impeccable-other/x` is NOT inside `skills/impeccable`; the
    directory's own VENDORED.md is never inside (it is always scanned).
    """
    # A path with a `.`/`..`/empty segment or a backslash is not in canonical
    # form (`skills/imp/../../src/x.py` starts with `skills/imp/` yet names
    # `src/x.py`): never skip it, so the chunk is scanned.
    if "\\" in path or any(seg in ("", ".", "..") for seg in path.split("/")):
        return None
    for d in vendored:
        if path.startswith(d + "/") and path != f"{d}/{VENDORED_FILE}":
            return d
    return None


def _provenance_problem(repo_root: Path | None, d: str) -> str | None:
    if repo_root is None:
        return f"cannot read {d}/{VENDORED_FILE} (no repository root)"
    f = Path(repo_root) / d / VENDORED_FILE
    try:
        text = f.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return f"{d}/{VENDORED_FILE} is missing at HEAD"
    missing = []
    if not _PROV_SOURCE_RE.search(text):
        missing.append("`source: <https URL>`")
    if not _PROV_COMMIT_RE.search(text):
        missing.append("`commit: <40-hex sha>`")
    if missing:
        return f"{d}/{VENDORED_FILE} lacks " + " and ".join(missing)
    return None


def strip_vendored(
    diff_text: str,
    vendored: list[str] | None,
    gate: str,
    repo_root: Path | None = None,
) -> tuple[str, list[str], list[Violation]]:
    """Drop files under manifest `vendored:` directories from a unified diff.

    Returns (filtered diff, notes, violations). One note per skipped directory;
    one violation per directory that has non-deletion changes but no valid
    VENDORED.md provenance (`source:` https URL + `commit:` 40-hex sha).
    """
    if not vendored:
        return diff_text, [], []
    chunks = re.split(r"(?m)^(?=diff --git )", diff_text)
    kept: list[str] = []
    counts: dict[str, int] = {}
    live: set[str] = set()
    for chunk in chunks:
        if not chunk.startswith("diff --git "):
            kept.append(chunk)
            continue
        found = diff_header_paths(_header_block(split_diff_lines(chunk), 0))
        if found is None:
            kept.append(chunk)  # path undeterminable: fail safe, scan it
            continue
        dirs = [_vendored_dir_of(x, vendored) for x in found[0]]
        if any(x is None for x in dirs):
            kept.append(chunk)  # touches a non-vendored path (e.g. a rename)
            continue
        d = dirs[-1]
        counts[d] = counts.get(d, 0) + 1
        if not re.search(r"(?m)^deleted file", chunk):
            live.add(d)
    notes: list[str] = []
    violations: list[Violation] = []
    for d in vendored:
        if d not in counts:
            continue
        notes.append(f"{gate}: skipped {counts[d]} vendored file(s) under {d}")
        if d in live:
            problem = _provenance_problem(repo_root, d)
            if problem:
                violations.append(Violation(
                    "vendored-provenance", f"{d}/{VENDORED_FILE}", 0,
                    f"{problem}; a vendored directory is skipped by the diff "
                    "gates only with `source:` and `commit:` lines",
                    gate=gate,
                ))
    return "".join(kept), notes, violations


MANIFEST_PATH = ".apipe/pipeline.yaml"
_VENDORED_KEY_RE = re.compile(r"^vendored:\s*(?:\[(.*)\])?\s*(?:#.*)?$")
_LIST_ITEM_RE = re.compile(r"""^\s*-\s+["']?([^\s#"']+)["']?\s*(?:#.*)?$""")


def _manifest_vendored_block(repo_root: Path | None) -> tuple[int, int] | None:
    """(first, last) 1-based line of the `vendored:` block in the manifest at HEAD."""
    if repo_root is None:
        return None
    try:
        # Lines as git counts them (LF only), so a line number of the diff
        # is a line number here.
        lines = [ln.rstrip("\r") for ln in split_diff_lines(decode_diff(
            (Path(repo_root) / MANIFEST_PATH).read_bytes()))]
    except OSError:
        return None
    start = next(
        (i for i, ln in enumerate(lines, 1) if _VENDORED_KEY_RE.match(ln)), None)
    if start is None:
        return None
    end = start
    for i in range(start + 1, len(lines) + 1):
        ln = lines[i - 1]
        if ln.strip() and not ln.startswith((" ", "\t", "-", "#")):
            break
        end = i
    return start, end


def vendored_list_changes(
    diff_text: str, gate: str, repo_root: Path | None = None
) -> list[str]:
    """Notes naming entries a diff adds to or removes from the `vendored:` list.

    Listing a directory under `vendored:` exempts its files from the secrets,
    g0-laziness and db-guard diff gates, so a change to that list is a change
    to what the gates read. It is a note, not a failure: the owner reviews it
    (`.github/CODEOWNERS`). Lines are attributed to the list by hunk position
    (the manifest at HEAD locates the block) and by the `vendored:` key when a
    hunk shows it.
    """
    block = _manifest_vendored_block(repo_root)
    added: list[str] = []
    removed: list[str] = []
    for chunk in re.split(r"(?m)^(?=diff --git )", diff_text):
        if not chunk.startswith("diff --git "):
            continue
        lines = split_diff_lines(chunk)
        header = _header_block(lines, 0)
        found = diff_header_paths(header)
        if found is None or MANIFEST_PATH not in (*found[0], found[1]):
            continue
        in_block = False
        new_line = 0
        for ln in lines[len(header):]:
            if ln.startswith("@@"):
                m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", ln)
                new_line = int(m.group(1)) if m else 0
                in_block = bool(
                    block and m and block[0] <= new_line <= block[1] + 1)
                continue
            if not ln or ln[0] not in "+- ":
                continue
            sign, content = ln[0], ln[1:].rstrip("\r")
            key = _VENDORED_KEY_RE.match(content)
            if key:
                in_block = True
                if key.group(1) is not None:  # flow list on the key line
                    items = [x.strip().strip("\"'") for x in key.group(1).split(",")]
                    (added if sign == "+" else removed if sign == "-" else []).extend(
                        x.rstrip("/") for x in items if x)
            elif content.strip() and not content.startswith((" ", "\t", "-", "#")):
                in_block = False
            elif in_block and sign in "+-":
                item = _LIST_ITEM_RE.match(content)
                if item:
                    (added if sign == "+" else removed).append(
                        item.group(1).rstrip("/"))
            if sign != "-":
                new_line += 1
    gone = [x for x in dict.fromkeys(removed) if x not in added]
    new = [x for x in dict.fromkeys(added) if x not in removed]
    if not (gone or new):
        return []
    parts = []
    if new:
        parts.append("added: " + ", ".join(new))
    if gone:
        parts.append("removed: " + ", ".join(gone))
    return [
        f"{gate}: VENDORED LIST CHANGED in {MANIFEST_PATH} ({'; '.join(parts)}). "
        "Listed directories are skipped by the secrets, g0-laziness and db-guard "
        "diff gates; the repository owner must review this change"
    ]


@dataclass
class G0Result:
    violations: list[Violation] = field(default_factory=list)
    warnings: list[Violation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    _test_files: int = field(default=0, repr=False)
    _test_net_removed: int = field(default=0, repr=False)
    _test_paths: list[str] = field(default_factory=list, repr=False)
    _special: frozenset[int] = field(default=frozenset(), repr=False)  # see scan_file_views

    def __iter__(self):
        return iter(self.violations)

    def __len__(self) -> int:
        return len(self.violations)

    def lines(self) -> list[str]:
        return [v.format() for v in self.violations + self.warnings]


# --- V0 static UI rules (frontend-ux R3/R4/R6) --------------------------------
#
# The skill's V0 tier is a source scan inside this generic gate. Three limits
# are load-bearing, so they are stated in the code as well as the skill:
#
# 1. Severity is WARNING, never a violation. These are regex heuristics over
#    text, not measurements of a served DOM; a WARN cannot fail `apipe check`
#    (runner: failed = any status == "FAIL"). Promotion to blocking is deferred
#    until a measured noise rate justifies it.
# 2. Evidence is the diff. g0_scan sees only ADDED lines of CHANGED files, so a
#    pre-existing long form, a native confirm, an unlabelled icon button, or a
#    list view outside the diff is invisible here. A miss is silent; it is never
#    reported as a pass over the whole repository.
# 3. Every rule routes through the existing `_maybe_allow` escape hatch:
#    `g0:allow:<rule> <reference>` on the offending line. A pragma with no
#    reference stays a `pragma-no-reference` violation, as for every other rule.

UI_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
JSX_SUFFIXES = (".tsx", ".jsx")

_CONTROL_RE = re.compile(r"<(?:input|select|textarea)\b", re.I)
_FORM_OPEN_RE = re.compile(
    r"<form\b|role\s*=\s*[\"']dialog[\"']|<\w*(?:Dialog|Modal|Sheet|Drawer)\b"
)
_JSX_CLOSE_RE = re.compile(r"<\s*/\s*(\w+)\s*>")
_NATIVE_DIALOG_RE = re.compile(r"\bwindow\.confirm\s*\(|(?<![.\w])alert\s*\(")
_BUTTON_OPEN_RE = re.compile(r"<button\b")
_BUTTON_CLOSE_RE = re.compile(r"<\s*/\s*button\s*>")
_LABEL_ATTR_RE = re.compile(r"\baria-label(?:ledby)?\s*=", re.I)
_ICON_CHILD_RE = re.compile(
    r"^\s*<\s*(?:svg\b|[\w.]*(?:Icon|Icons)\b)[^<>]*(?:/>|>.*</[\w.]*>\s*)$", re.I
)
_TAGS_ONLY_RE = re.compile(r"<[^<>]*>")
_LIST_MAP_RE = re.compile(r"\.map\s*\(")
_JSX_TAG_RE = re.compile(r"<[A-Za-z]")
_LIST_RECEIVER_RE = re.compile(r"([\w.]+)\.map\s*\(")
# `{counters ? (<dl>…</dl>) : null}` is the standard React empty-state idiom:
# the render exists and the empty case already has a path. Only the ENCLOSING
# shape counts — an opener on its own line and a `: null` closer below it. A
# complete one-line ternary such as `{on ? go() : null}` is an expression
# inside the render, not a guard around it, and must not silence the rule.
_TERNARY_OPENER_RE = re.compile(r"\{\s*[\w.]+\s*(?:\?\?\s*[\w.]+\s*)?\?\s*\(?\s*$")
_TERNARY_CLOSER_RE = re.compile(r":\s*(?:null|undefined|false|<>|''|\"\")\s*\}?\s*$")
_TERNARY_LOOKBACK = 4
_TERNARY_LOOKAHEAD = 20
# Receivers that cannot be empty: a synthetic `Array.from({ length: N })` and a
# module-level CONSTANT. Neither is a collection a person can find empty, so R6
# ("a blank area where a list should be") does not apply to them.
#
# The CONSTANT case is decided by `_CONST_RECEIVER_RE` below, not here. A blanket
# `_\w+\.map(` clause used to stand in for it and silenced every underscore-named
# receiver, which is a real R6 dead end: `const _rows = items.filter(…)` can
# return nothing. Naming must not decide whether a collection is empty.
_SYNTHETIC_RECEIVER_RE = re.compile(
    r"Array\s*\.\s*from\s*\(|Object\s*\.\s*(?:keys|values|entries)\s*\("
)
# A module-level CONSTANT. The optional leading underscore (`_ROWS`) is
# hardening, not a corpus finding: the 114-file corpus contains no
# underscore-prefixed `.map` receiver at all (grep over first-party TSX returns
# zero; the only hits are vendored node_modules), and reverting this to
# `^[A-Z][A-Z0-9_]*$` reproduces the probe output byte for byte. It is kept
# because `_`-prefixed ALL-CAPS is still a CONSTANT by any reading, and a
# leading underscore must not decide whether a collection is empty.
_CONST_RECEIVER_RE = re.compile(r"^_?[A-Z][A-Z0-9_]*$")
# A local bound to a fixed array cannot be empty either. Only the provable
# assignments qualify — a synthetic array, an object-key list, or a non-empty
# array literal. `const rows = items.filter(…)` is deliberately NOT one of them:
# a filter can return nothing, which is exactly the dead end R6 describes.
_FIXED_ARRAY_ASSIGN_RE = re.compile(
    r"\b(?:const|let|var)\s+(\w+)\s*(?::[^=]+)?=\s*"
    r"(?:Array\s*\.\s*from\s*\(|Object\s*\.\s*(?:keys|values|entries)\s*\()"
)
_NON_EMPTY_LITERAL_RE = re.compile(
    r"\b(?:const|let|var)\s+(\w+)\s*(?::[^=]+)?=\s*\[[^\]\s][^\]]*\]"
)
_EMPTY_GUARD_RE = re.compile(
    r"\.(?:length|size)\b|isEmpty|\bEmpty[A-Z]|\bEmpty\b|NoResults|NoItems|NoData"
    r"|\bno\s+\w+\b[^<]{0,16}\b(?:yet|found|matches)\b",
    re.I,
)


@dataclass
class _UiRegion:
    """One form-like region: where it opens, its opening line, control count."""

    line: int
    text: str
    count: int = 0
    closer: str | None = None
    any_closer: bool = False


def _is_js_family(path: str) -> bool:
    return path.lower().endswith(UI_SUFFIXES)


def _is_jsx_file(path: str) -> bool:
    return path.lower().endswith(JSX_SUFFIXES)


def _strip_comment(text: str) -> str:
    """Code before the first line/block comment marker (a mention is not a call)."""
    cut = len(text)
    for marker in ("//", "/*"):
        idx = text.find(marker)
        if idx != -1:
            cut = min(cut, idx)
    return text[:cut]


def _jsx_tag_end(text: str, start: int) -> int:
    """Index of the `>` closing the tag opened at `start`, or -1 if unterminated.

    Bracket depth is tracked so `onClick={save}` does not end the tag early. An
    arrow function inside an attribute (`onClick={() => x}`) can fool it; the
    callers treat that as an undetermined element and stay silent, which is the
    intended direction for a heuristic.
    """
    depth = 0
    quote = ""
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif ch in "{[(":
            depth += 1
        elif ch in "}])":
            depth -= 1
        elif ch == ">" and depth <= 0:
            return i
    return -1


def _scan_ui_field_count(f: DiffFile, result: G0Result) -> None:
    """R4: more than eight controls in one form-like region.

    Regions are `<form>`, `role="dialog"`, and Dialog/Modal/Sheet/Drawer
    components. Controls are counted on ADDED lines only, per the diff-only
    evidence limit stated above, and only where they sit *inside* the region:
    a control sharing a line with `</form>` but positioned after it belongs to
    whatever follows, so the opening and closing tags bound the count.

    Each added line is walked as a sequence of events — open tag, close tag —
    so a one-line `<form>…</form><input />` is counted the way it reads. The
    count of a region that never closes inside the diff is whatever accumulated
    when the stack is unwound.
    """
    stack: list[_UiRegion] = []

    def emit(region: _UiRegion) -> None:
        if region.count <= 8:
            return
        _maybe_allow(
            result,
            f,
            region.line,
            region.text,
            "ui-field-count",
            lambda: result.warnings.append(
                Violation(
                    "ui-field-count",
                    f.path,
                    region.line,
                    f"{region.count} input/select/textarea controls in one "
                    f"form-like region (R4 threshold: more than 8; advisory V0)",
                )
            ),
        )

    for line_no, text in f.added:
        pos = 0
        while pos < len(text):
            opened = _FORM_OPEN_RE.search(text, pos)
            closed = _JSX_CLOSE_RE.search(text, pos)
            if opened is not None and (closed is None or opened.start() < closed.start()):
                tag = opened.group(0)
                if stack:
                    # Controls before a nested region still belong to it.
                    stack[-1].count += len(
                        _CONTROL_RE.findall(text[pos : opened.start()])
                    )
                stack.append(
                    _UiRegion(
                        line=line_no,
                        text=text,
                        count=0,
                        closer=None if tag.lower().startswith("role") else _tag_name(opened),
                        any_closer=tag.lower().startswith("role"),
                    )
                )
                pos = opened.end()
                continue

            if stack:
                if closed is None:
                    stack[-1].count += len(_CONTROL_RE.findall(text[pos:]))
                else:
                    popped = _pop_region(stack, closed.group(1))
                    if popped is None:
                        # Someone else's closer: the region is still open, so
                        # the whole line counts.
                        stack[-1].count += len(_CONTROL_RE.findall(text[pos:]))
                    else:
                        popped.count += len(
                            _CONTROL_RE.findall(text[pos : closed.start()])
                        )
                        emit(popped)
                        if stack:
                            stack[-1].count += len(
                                _CONTROL_RE.findall(text[closed.end() :])
                            )
            pos = len(text) if closed is None else closed.end()

    while stack:
        emit(stack.pop())


def _tag_name(m: re.Match[str]) -> str:
    m2 = re.match(r"<\s*([\w.]+)", m.group(0))
    return m2.group(1) if m2 else ""


def _pop_region(stack: list[_UiRegion], closer: str) -> _UiRegion | None:
    """Pop the innermost region the closing tag belongs to, else None."""
    for depth in range(len(stack) - 1, -1, -1):
        region = stack[depth]
        if region.closer and region.closer.lower() == closer.lower():
            return stack.pop(depth)
        if depth == len(stack) - 1 and region.any_closer:
            return stack.pop()
    return None


def _scan_ui_native_confirm(f: DiffFile, result: G0Result) -> None:
    """R3: `window.confirm(` or a bare `alert(` call in added JS/TS lines.

    `window.alert(` and any project-local `confirm` helper are deliberate
    misses: the rule covers exactly the two spellings the skill lists, and
    anything else needs the served DOM to judge.
    """
    for line_no, text in f.added:
        stripped = text.strip()
        if stripped.startswith(("//", "/*", "*", "<!--")):
            continue
        code = re.sub(
            r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`",
            '""',
            _strip_comment(text),
        )
        if not _NATIVE_DIALOG_RE.search(code):
            continue
        _maybe_allow(
            result,
            f,
            line_no,
            text,
            "ui-native-confirm",
            lambda: result.warnings.append(
                Violation(
                    "ui-native-confirm",
                    f.path,
                    line_no,
                    f"native confirm/alert dialog: {stripped[:120]} "
                    f"(R3: window.confirm cannot be themed or name the object; "
                    f"advisory V0)",
                )
            ),
        )


def _button_children(f: DiffFile, start: int) -> tuple[list[str], list[str], int] | None:
    """Delimit the <button> element whose opening tag starts at `start`.

    Returns (opening lines, non-empty child lines, index of the closing-tag
    line) or None when the element cannot be delimited in the added lines — an
    undetermined button is silent, never reported as labelled or unlabelled.
    """
    i = start
    opening: list[str] = []
    tag_end = -1
    while i < len(f.added):
        opening.append(f.added[i][1])
        tag_end = _jsx_tag_end(f.added[i][1], 0)
        if tag_end != -1:
            break
        i += 1
    else:
        return None
    if i >= len(f.added):
        return None

    # Single-line element: `<button ...><Icon /></button>` — the children sit
    # in the remainder of the opening-tag line.
    tail = opening[-1][tag_end + 1 :]
    close = _BUTTON_CLOSE_RE.search(tail)
    if close is not None:
        inner = tail[: close.start()].strip()
        return opening, ([inner] if inner else []), i

    children: list[str] = []
    for j in range(i + 1, len(f.added)):
        line = f.added[j][1]
        if _BUTTON_CLOSE_RE.search(line):
            return opening, children, j
        if line.strip():
            children.append(line)
    return None  # no closing tag inside the diff -> undetermined


def _pragma_reference(text: str, rule: str) -> str | None:
    """Reference from an allow-pragma for `rule` on `text`, else None.

    None means "no pragma for this rule here"; "" means a pragma for this rule
    with no reference (its own `pragma-no-reference` violation). Existing
    behaviour otherwise: the one addition is that a JSX/JS comment closer —
    `*/}` — is comment punctuation, not a reference, so `{/* g0:allow:rule */}`
    stays reference-less and cannot smuggle an allow past that rule.
    """
    return allow_reference(PRAGMA_RE, text, rule)


def _child_is_icon(line: str) -> bool:
    s = line.strip()
    if s.startswith("{") or s.endswith("}"):
        return False
    return bool(_ICON_CHILD_RE.match(s))


def _child_has_text(line: str) -> bool:
    s = _TAGS_ONLY_RE.sub(" ", line)
    return bool(s.strip())


def _scan_ui_icon_buttons(f: DiffFile, result: G0Result) -> None:
    """An added <button> whose only children are icon components, with no
    `aria-label`, `aria-labelledby`, and no text (including `sr-only` text).

    Conservative by construction: any child that is neither a recognisable
    icon nor recognisable text, a multi-line opening tag, an arrow function in
    an attribute, or a button whose body is not fully inside the diff all yield
    silence. A false positive here is worse than a miss.
    """
    if not _is_jsx_file(f.path):
        return
    i = 0
    while i < len(f.added):
        line = f.added[i][1]
        if not _BUTTON_OPEN_RE.search(line):
            i += 1
            continue
        found = _button_children(f, i)
        if found is None:
            i += 1
            continue
        opening, children, last = found
        line_no = f.added[i][0]
        # Label attributes may sit on any line of the (possibly multi-line)
        # opening tag; the closing tag carries none.
        head = " ".join(part.strip() for part in opening)
        if not _LABEL_ATTR_RE.search(head):
            kinds = [_child_is_icon(c) for c in children]
            if children and all(kinds) and not any(
                _child_has_text(c) for c in children
            ):
                _maybe_allow(
                    result,
                    f,
                    line_no,
                    line,
                    "ui-icon-button-no-label",
                    lambda: result.warnings.append(
                        Violation(
                            "ui-icon-button-no-label",
                            f.path,
                            line_no,
                            "icon-only <button> with no aria-label, "
                            "aria-labelledby, or text content (advisory V0)",
                        )
                    ),
                )
        i = last + 1


def _enclosing_ternary(f: DiffFile, i: int) -> bool:
    """True when the `.map(` at added[i] sits inside a `{x ? … : null}` guard.

    A guard around the render is the empty-state path. A ternary that opens and
    closes on one line elsewhere in the render is not — only the opener above
    and the empty branch below are counted, so an inline `{on ? go() : null}`
    expression cannot be mistaken for an empty state.
    """
    opener = next(
        (
            offset
            for offset, (_, t) in enumerate(f.added[max(0, i - _TERNARY_LOOKBACK) : i])
            if _TERNARY_OPENER_RE.search(t)
        ),
        None,
    )
    if opener is None:
        return False
    for _, after in f.added[i + 1 : i + 1 + _TERNARY_LOOKAHEAD]:
        if _TERNARY_CLOSER_RE.search(after):
            return True
    return False


def _render_cannot_be_empty(f: DiffFile, i: int, line: str) -> bool:
    """True when the receiver of the `.map(` on this line cannot be empty.

    `Array.from({ length: 4 }).map(…)` renders a fixed number of placeholders, a
    module-level CONSTANT array is not a collection a person searches, and a
    render already wrapped in `{x ? … : null}` has its empty path. R6 is about
    a blank area where a *person's* collection should be, so none of these is
    the dead end it describes, and warning on them is a false positive.
    """
    if _SYNTHETIC_RECEIVER_RE.search(line):
        return True
    receiver = _LIST_RECEIVER_RE.search(line)
    if receiver is not None and _CONST_RECEIVER_RE.match(receiver.group(1).split(".")[-1]):
        return True
    if receiver is not None and _fixed_binding(f, receiver.group(1).split(".")[-1]):
        return True
    return _enclosing_ternary(f, i)


def _fixed_binding(f: DiffFile, name: str) -> bool:
    """True when `name` is bound in this file to an array that cannot be empty."""
    for _, text in f.added:
        for pattern in (_FIXED_ARRAY_ASSIGN_RE, _NON_EMPTY_LITERAL_RE):
            m = pattern.search(text)
            if m is not None and m.group(1) == name:
                return True
    return False


def _list_render_line(f: DiffFile) -> tuple[int, str] | None:
    """The first added line that renders a collection, or None.

    A collection render is a `.map(` whose rendered JSX reaches the same line or
    a later one inside the element's braces — the common `items.map((x) => (` … `))}`
    shape puts `<li>` on the following line. A `*List`-named component counts
    only when it actually maps something: an animation wrapper that renders
    `{children}` (`StaggerList`) is named like a list but renders no collection,
    so it has no empty state to provide and stays silent.

    Return (line number, line text) for the first such line.
    """
    lines = f.added
    for i, (line_no, text) in enumerate(lines):
        s = text.strip()
        if s.startswith(("//", "/*", "*", "<!--")):
            continue
        mapped = _LIST_MAP_RE.search(text)
        if mapped is None:
            continue
        if _JSX_TAG_RE.search(text):
            if _render_cannot_be_empty(f, i, text):
                continue
            return line_no, text
        # JSX on the lines that follow: keep walking, but only while the map's
        # expression stays open (a `)` or `;` on the `.map(` line ends it).
        rest = text[mapped.end() :]
        for _, after in lines[i + 1 :]:
            if _JSX_TAG_RE.search(after):
                if _render_cannot_be_empty(f, i, text):
                    break
                return line_no, text
            if re.search(r"[);]\s*$", rest) and not _JSX_TAG_RE.search(after):
                break
            rest = after
    return None


def _scan_ui_list_empty_state(f: DiffFile, result: G0Result) -> None:
    """R6: a changed file renders a list and has no empty-state handling.

    A list render is a `.map(` that emits JSX, on the same added line or inside
    the lines its expression spans. Empty-state handling is a length/size guard,
    an `Empty*`/`No*` component, or the `{x ? … : null}` idiom, in the same
    file's added lines. Absence of the guard in a diff is not proof of absence
    in the file, which is why this is advisory and deliberately quiet.
    """
    if not _is_jsx_file(f.path):
        return
    found = _list_render_line(f)
    if found is None:
        return
    list_line, list_text = found
    # Comment text is not handling: `// g0:allow:ui-list-no-empty-state` would
    # otherwise satisfy this rule with the word "empty" in the pragma itself.
    if any(_EMPTY_GUARD_RE.search(_strip_comment(t)) for _, t in f.added):
        return
    _maybe_allow(
        result,
        f,
        list_line,
        list_text,
        "ui-list-no-empty-state",
        lambda: result.warnings.append(
            Violation(
                "ui-list-no-empty-state",
                f.path,
                list_line,
                "list render with no empty-state path in the added lines "
                "(R6; advisory V0 — check the whole file before acting)",
            )
        ),
    )


def _scan_ui_rules(f: DiffFile, result: G0Result) -> None:
    """V0 static UI heuristics for one changed JS/TS file (warnings only)."""
    if f.deleted or not _is_js_family(f.path):
        return
    _scan_ui_field_count(f, result)
    _scan_ui_native_confirm(f, result)
    _scan_ui_icon_buttons(f, result)
    _scan_ui_list_empty_state(f, result)


def _empty_python_body(added: list[tuple[int, str]], idx: int) -> bool:
    """def at added[idx]; True when the first body line is pass/... (regex fallback)."""
    def_indent = len(added[idx][1]) - len(added[idx][1].lstrip())
    for _, text in added[idx + 1 : idx + 4]:
        if not text.strip() or text.strip().startswith("#"):
            continue
        if len(text) - len(text.lstrip()) <= def_indent:
            break
        return text.strip() in ("pass", "...", "raise NotImplementedError")  # g0:allow:not-implemented apipe-vendor: token literal, not a stub
    return False


def _maybe_allow(
    result: G0Result,
    f: DiffFile,
    line_no: int,
    text: str,
    rule: str,
    emit,
) -> None:
    """Emit a violation unless an allow-pragma with a reference covers the line.

    On a special line (see `scan_file_views`) a marker with a reference excuses
    nothing; a bare one is still reported."""
    reference = _pragma_reference(text, rule)
    if reference is not None:
        if not reference:
            result.violations.append(
                Violation("pragma-no-reference", f.path, line_no, text.strip())
            )
            return
        if line_no not in result._special:
            result.notes.append(
                f"g0: allowed {rule} at {display_path(f.path)}:{line_no} (reference: {reference})"
            )
            return
    emit()


def g0_scan(diff_text: str, stacks: list[str] | None = None) -> G0Result:
    """Full G0 scan over a unified diff -> G0Result(violations, warnings, notes)."""
    stacks = stacks or []
    files = parse_diff(diff_text)
    mode, single_lang = classify_mode(files, stacks)
    result = G0Result()

    for f in files:
        if mode == "SINGLE":
            # stacks is a floor (§5.4): a listed language keeps its rules on
            # its own files even when the census put the diff in SINGLE mode.
            eff_lang = f.language if f.language in stacks else single_lang
        else:
            eff_lang = f.language
        if eff_lang is None:
            continue  # per file

        def line_rules(view, f=f, eff_lang=eff_lang):
            view_f = DiffFile(f.path, view, f.removed, f.deleted)
            _scan_lines(view_f, result, eff_lang)
            _scan_skip_markers(view_f, result, eff_lang)

        def ui_rules(view, f=f):
            _scan_ui_rules(DiffFile(f.path, view, f.removed, f.deleted), result)

        scan_file_views(result, f, line_rules)
        _scan_test_deletion(f, result, eff_lang)  # counts lines: once per file
        _scan_comment_out(f, result, eff_lang)  # counts lines: once per file
        scan_file_views(result, f, ui_rules)
    summarize_test_deletion(files, result)
    return result


def _scan_lines(f: DiffFile, result: G0Result, eff_lang: str) -> None:
    """The per-line rules over `f.added`: the todo and not-implemented tokens, empty
    bodies. `in_protocol` and `prev_line` are per scan, so they are per view."""
    in_protocol = False
    prev_line = ""
    for i, (line_no, text) in enumerate(f.added):
        stripped = text.strip()

        # python: class X(Protocol) opens an empty-body exemption scope
        if eff_lang == "python":
            if re.match(r"class\s+\w+[^:]*Protocol", text):
                in_protocol = True
            elif re.match(r"class\s+\w+", text):
                in_protocol = False

        # TODO tokens (all languages, comments or strings alike)  # g0:allow:TODO apipe-vendor: comment names the rule, not a TODO
        m = TODO_RE.search(text)
        if m:
            _maybe_allow(
                result,
                f,
                line_no,
                text,
                m.group(1),
                lambda: result.violations.append(
                    Violation("todo-token", f.path, line_no, stripped)
                ),
            )

        # not-implemented tokens per language
        ni = NOT_IMPLEMENTED.get(eff_lang)
        if ni and ni.search(text):
            _maybe_allow(
                result,
                f,
                line_no,
                text,
                "not-implemented",
                lambda: result.violations.append(
                    Violation("not-implemented", f.path, line_no, stripped)
                ),
            )

        # empty-body (python): def with only pass/...
        if eff_lang == "python" and re.match(r"def\s+\w+", text):
            if _empty_python_body(f.added, i) and not in_protocol:
                exempt = prev_line.strip().startswith("@") and (
                    "abstractmethod" in prev_line
                )
                if not exempt:
                    _maybe_allow(
                        result,
                        f,
                        line_no,
                        text,
                        "empty-body",
                        lambda: result.violations.append(
                            Violation("empty-body", f.path, line_no, stripped)
                        ),
                    )
        # empty-body (node/ts): empty arrow-function body
        empty_arrow_text = (
            _MOCK_NOOP_RE.sub("", text) if is_js_test_file(f.path) else text
        )
        if eff_lang == "node" and re.search(r"=>\s*\{\s*\}", empty_arrow_text):
            if not f.path.endswith(".d.ts") and "abstract" not in text:
                _maybe_allow(
                    result,
                    f,
                    line_no,
                    text,
                    "empty-body",
                    lambda: result.violations.append(
                        Violation("empty-body", f.path, line_no, stripped)
                    ),
                )

        prev_line = text


def _normalize_code_line(text: str, comment_prefix: str) -> str:
    """Strip whitespace + comment prefix; None-ish marker for empty results."""
    s = text.strip()
    if s.startswith(comment_prefix):
        s = s[len(comment_prefix) :].strip()
    return s


def _scan_comment_out(f: DiffFile, result: G0Result, eff_lang: str | None) -> None:
    """Removed code that reappears commented. A line counts once, whatever
    characters it holds; it pairs if one of its parts or views matches one of
    the parts or views of an added comment. Whether a removed line is code is
    judged in each of the three whole-line views in turn, and the strictest
    outcome is reported (a violation over a warning)."""
    if f.path.lower().endswith(".sql"):
        prefix = "--"  # SQL line comments, whatever language the diff census picked
    else:
        prefix = "#" if (eff_lang or "python") == "python" else "//"
    special = any(is_special_line(t) for _, t in f.added + f.removed)

    added_commented: list[list[str]] = []
    for _, text in f.added:
        views = line_views(text)
        if len(views) > 1:
            views = views + line_parts(text)
        found = dict.fromkeys(
            _normalize_code_line(v, prefix) for v in views if v.strip().startswith(prefix)
        )
        if found:
            added_commented.append(list(found))

    best: tuple[int, int, int] | None = None  # (violation?, pairs, removed lines)
    for base in range(3 if special else 1):
        removed_code: list[list[str]] = []
        for _, text in f.removed:
            views = line_views(text)
            s = views[base if len(views) > 1 else 0].strip()
            if not s or s.startswith(prefix):
                continue  # removed line was itself a comment -> never pairs
            cands = [_normalize_code_line(s, prefix)]
            if len(views) > 1:
                cands += [
                    _normalize_code_line(v, prefix)
                    for v in views + line_parts(text)
                    if v.strip() and not v.strip().startswith(prefix)
                ]
            removed_code.append(list(dict.fromkeys(cands)))

        if not removed_code or not added_commented:
            continue

        pairs = 0
        for removed in removed_code:
            if any(
                difflib.SequenceMatcher(None, r, c).ratio() >= 0.9
                for r in removed for commented in added_commented for c in commented
            ):
                pairs += 1
        if not pairs:
            continue
        rank = 2 if pairs >= 2 or pairs / len(removed_code) > 0.30 else 1
        if best is None or rank > best[0]:
            best = (rank, pairs, len(removed_code))

    if best is None:
        return
    rank, pairs, total = best
    pct = pairs / total
    if rank == 2:
        result.violations.append(
            Violation(
                "comment-out",
                f.path,
                f.added[0][0],
                f"{pairs} removed code line(s) reappear commented "
                f"({pct:.0%} of removed code lines)",
            )
        )
    else:
        result.warnings.append(
            Violation(
                "comment-out",
                f.path,
                f.added[0][0],
                f"1 removed code line reappears commented (WARNING; "
                f">= 2 pairs or > 30% is a violation)",
            )
        )


TEST_PATH_PATTERNS = {
    "python": ("tests/", "test_", "_test.py"),
    "node": (".test.", ".spec.", "__tests__"),
    "dotnet": ("Tests.cs",),
    "go": ("_test.go",),
    "rust": ("tests/",),
}

SKIP_MARKERS = {
    "python": re.compile(r"@pytest\.mark\.skip\b"),
    "node": re.compile(r"\b(?:it|test|describe)\.skip\("),
    "dotnet": re.compile(r"\[(?:Fact|Theory)\(Skip"),
    "java": re.compile(r"@Disabled\b"),
    "java-kotlin": re.compile(r"@Disabled\b"),
}


_JS_TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:[^/]+\.(?:test|spec)\.(?:js|jsx|ts|tsx|mjs|cjs|mts|cts)|__tests__/.+)$"
)


def is_js_test_file(path: str) -> bool:
    """`*.test.<ext>` / `*.spec.<ext>` or anything under `__tests__/` (#303, #324).

    `<ext>` is one of js, jsx, ts, tsx, mjs, cjs, mts, cts (lower case) and must
    end the path, so `foo.test.js.bak` and `x.test.py` do not match. Backslashes
    are normalised to `/`.
    """
    return bool(_JS_TEST_FILE_RE.search(path.replace("\\", "/")))


# An empty arrow passed directly as a mock/spy implementation (#303).
_MOCK_NOOP_RE = re.compile(
    r"(?:\.mockImplementation(?:Once)?|\b(?:vi|jest)\.fn)\(\s*(?:async\s+)?"
    r"(?:\([^()]*\)|\w+)\s*=>\s*\{\s*\}\s*\)"
)


def is_test_path(path: str) -> bool:
    parts = path.replace("\\", "/")
    for markers in TEST_PATH_PATTERNS.values():
        for m in markers:
            if m in ("tests/", "__tests__"):
                if f"/{m}" in f"/{parts}" or parts.startswith(m):
                    return True
            elif parts.startswith(m) or m in parts:
                return True
    return False


def _scan_skip_markers(f: DiffFile, result: G0Result, eff_lang: str | None) -> None:
    """(b) added skip markers without an allow pragma. On a special line a
    marker with a reference excuses nothing (see `scan_file_views`)."""
    marker = SKIP_MARKERS.get(eff_lang or "") if eff_lang else None
    for line_no, text in f.added:
        if marker and marker.search(text):
            reference = _pragma_reference(text, "skip-marker")
            if reference and line_no not in result._special:
                result.notes.append(
                    f"g0: allowed skip-marker at {display_path(f.path)}:{line_no} "
                    f"(reference: {reference})"
                )
            else:
                result.violations.append(
                    Violation("skip-marker", f.path, line_no, text.strip())
                )


def _scan_test_deletion(f: DiffFile, result: G0Result, eff_lang: str | None) -> None:
    added_n = len(f.added)  # a line counts once, whatever characters it holds
    removed_n = len(f.removed)

    # (a) every changed file is a test file AND net removed > net added
    if not is_test_path(f.path):
        return
    result._test_files += 1
    result._test_net_removed += removed_n - added_n
    result._test_paths.append(f.path)


def summarize_test_deletion(files: list[DiffFile], result: G0Result) -> None:
    """Rule (a) needs the whole diff: call once after all files are scanned."""
    if not result._test_paths:
        return
    test_only = all(is_test_path(f.path) for f in files)
    if test_only and result._test_net_removed > 0:
        result.violations.append(
            Violation(
                "test-deletion",
                result._test_paths[0],
                1,
                f"only test files changed, net {result._test_net_removed} lines removed",
            )
        )
    elif result._test_net_removed > 0:
        result.warnings.append(
            Violation(
                "test-deletion",
                result._test_paths[0],
                1,
                f"test lines removed alongside source changes (net {result._test_net_removed})",
            )
        )
