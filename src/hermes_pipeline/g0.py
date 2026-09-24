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
                old_line = int(re.match(r"@@ -(\d+)", line).group(1))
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
    on its own files. The extension alone decides a file's language.
    """
    live = [f for f in files if not f.deleted and f.language is not None]
    if not live:
        return "SINGLE", None
    counts: dict[str, int] = {}
    for f in live:
        counts[f.language] = counts.get(f.language, 0) + 1
    total = len(live)
    if total < 3:
        return "SINGLE", max(counts, key=counts.get)
    top_lang, top_count = max(counts.items(), key=lambda kv: kv[1])
    if top_count / total >= 0.8:
        return "SINGLE", top_lang
    return "MULTI", None
