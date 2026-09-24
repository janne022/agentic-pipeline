"""G0 — static anti-laziness gate (t_0b7d66f8 comment 6 section 5, binding via C6)."""

from __future__ import annotations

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

    def format(self) -> str:
        return f"GATE:g0:{self.rule}:{self.path}:{self.line}: {self.evidence}"


@dataclass
class G0Result:
    violations: list[Violation] = field(default_factory=list)
    warnings: list[Violation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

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
        eff_lang = single_lang if (mode == "SINGLE" and single_lang) else f.language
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
                result.violations.append(
                    Violation("not-implemented", f.path, line_no, stripped)
                )

            # empty-body (python): def with only pass/...
            if eff_lang == "python" and re.match(r"def\s+\w+", text):
                if _empty_python_body(f.added, i) and not in_protocol:
                    exempt = prev_line.strip().startswith("@") and (
                        "abstractmethod" in prev_line
                    )
                    if not exempt:
                        result.violations.append(
                            Violation("empty-body", f.path, line_no, stripped)
                        )
            # empty-body (node/ts): empty arrow-function body
            if eff_lang == "node" and re.search(r"=>\s*\{\s*\}", text):
                if not f.path.endswith(".d.ts") and "abstract" not in text:
                    result.violations.append(
                        Violation("empty-body", f.path, line_no, stripped)
                    )

            prev_line = text
    return result
