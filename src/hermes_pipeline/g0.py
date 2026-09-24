"""G0 — static anti-laziness gate (t_0b7d66f8 comment 6 section 5, binding via C6)."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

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


def parse_diff(diff_text: str) -> list[DiffFile]:
    """Parse a unified diff into DiffFile records with correct new-file line numbers."""
    files: list[DiffFile] = []
    current: DiffFile | None = None
    new_line = 0
    old_line = 0

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if current is not None:
                files.append(current)
            current = DiffFile(path=line.split(" b/", 1)[-1], added=[], removed=[])
            continue
        if current is None:
            continue
        if line.startswith("deleted file"):
            current.deleted = True
            continue
        if line.startswith(("--- ", "+++ ", "index ", "new file", "similarity")):
            continue
        if line.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line)
            if m:
                new_line = int(m.group(1))
                old_m = re.match(r"@@ -(\d+)", line)
                old_line = int(old_m.group(1)) if old_m else 1
            continue
        if line.startswith("+"):
            current.added.append((new_line, line[1:].rstrip("\r")))
            new_line += 1
        elif line.startswith("-"):
            current.removed.append((old_line, line[1:].rstrip("\r")))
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

TODO_RE = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b")
NOT_IMPLEMENTED = {
    "python": re.compile(r"\bNotImplementedError\b"),
    "dotnet": re.compile(r"\bNotImplementedException\b"),
    "rust": re.compile(r"\btodo!\(|\bunimplemented!\("),
    "node": re.compile(r"throw new Error\(\s*['\"]not implemented['\"]\s*\)", re.I),
}
PRAGMA_RE = re.compile(r"g0:allow:([\w-]+)\s*(.*)")


@dataclass
class Violation:
    rule: str
    path: str
    line: int
    evidence: str
    gate: str = "g0"

    def format(self) -> str:
        return f"GATE:{self.gate}:{self.rule}:{self.path}:{self.line}: {self.evidence}"


@dataclass
class G0Result:
    violations: list[Violation] = field(default_factory=list)
    warnings: list[Violation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    _test_files: int = field(default=0, repr=False)
    _test_net_removed: int = field(default=0, repr=False)
    _test_paths: list[str] = field(default_factory=list, repr=False)

    def __iter__(self):
        return iter(self.violations)

    def __len__(self) -> int:
        return len(self.violations)

    def lines(self) -> list[str]:
        return [v.format() for v in self.violations + self.warnings]


def _empty_python_body(added: list[tuple[int, str]], idx: int) -> bool:
    """def at added[idx]; True when the first body line is pass/... (regex fallback)."""
    def_indent = len(added[idx][1]) - len(added[idx][1].lstrip())
    for _, text in added[idx + 1 : idx + 4]:
        if not text.strip() or text.strip().startswith("#"):
            continue
        if len(text) - len(text.lstrip()) <= def_indent:
            break
        return text.strip() in ("pass", "...", "raise NotImplementedError")
    return False


def _maybe_allow(
    result: G0Result,
    f: DiffFile,
    line_no: int,
    text: str,
    rule: str,
    emit,
) -> None:
    """Emit a violation unless an allow-pragma with a reference covers the line."""
    pm = PRAGMA_RE.search(text)
    if pm and pm.group(1) == rule:
        reference = pm.group(2).strip()
        if reference:
            result.notes.append(
                f"g0: allowed {rule} at {f.path}:{line_no} (reference: {reference})"
            )
            return
        result.violations.append(
            Violation("pragma-no-reference", f.path, line_no, text.strip())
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
            continue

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

            # TODO tokens (all languages, comments or strings alike)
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
            if eff_lang == "node" and re.search(r"=>\s*\{\s*\}", text):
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

        _scan_test_deletion(f, result, eff_lang)
        _scan_comment_out(f, result, eff_lang)
    summarize_test_deletion(files, result)
    return result


def _normalize_code_line(text: str, comment_prefix: str) -> str:
    """Strip whitespace + comment prefix; None-ish marker for empty results."""
    s = text.strip()
    if s.startswith(comment_prefix):
        s = s[len(comment_prefix) :].strip()
    return s


def _scan_comment_out(f: DiffFile, result: G0Result, eff_lang: str | None) -> None:
    prefix = "#" if (eff_lang or "python") == "python" else "//"
    removed_code: list[str] = []
    for _, text in f.removed:
        s = text.strip()
        if not s or s.startswith(prefix):
            continue  # removed line was itself a comment -> never pairs
        removed_code.append(_normalize_code_line(s, prefix))

    added_commented: list[str] = []
    for _, text in f.added:
        s = text.strip()
        if s.startswith(prefix):
            added_commented.append(_normalize_code_line(s, prefix))

    if not removed_code or not added_commented:
        return

    pairs = 0
    for removed in removed_code:
        for commented in added_commented:
            if difflib.SequenceMatcher(None, removed, commented).ratio() >= 0.9:
                pairs += 1
                break

    if not pairs:
        return

    pct = pairs / len(removed_code) if removed_code else 0
    if pairs >= 2 or pct > 0.30:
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


def _scan_test_deletion(f: DiffFile, result: G0Result, eff_lang: str | None) -> None:
    added_n = len(f.added)
    removed_n = len(f.removed)

    # (b) added skip markers without an allow pragma — checked per line above
    marker = SKIP_MARKERS.get(eff_lang or "") if eff_lang else None
    for line_no, text in f.added:
        if marker and marker.search(text):
            pm = PRAGMA_RE.search(text)
            if pm and pm.group(1) == "skip-marker" and pm.group(2).strip():
                result.notes.append(
                    f"g0: allowed skip-marker at {f.path}:{line_no} "
                    f"(reference: {pm.group(2).strip()})"
                )
            else:
                result.violations.append(
                    Violation("skip-marker", f.path, line_no, text.strip())
                )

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
