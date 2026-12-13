"""The orphan adjudication queue: which files nothing points at and nothing
changes with.

Adjudication, never cleanup. An entry carries what was checked — no inbound
reference, no co-change partner — and when the file last moved, so a human
decides. The graph measures structure, not value: a structure-free module may
be a rare-but-critical config path, and "isolated" means "explain yourself".

Reference resolution is deliberately conservative: target text that could name
a file counts as a reference, so the queue under-reports rather than call a
referenced file isolated. Dangling target text is still not evidence of
independence — reflection, generated code and unsupported languages hide
relationships — so this is a queue to adjudicate, not a verdict.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import posixpath
from typing import Any, Iterable

CONTAINS = "CONTAINS"
SYMBOL_TYPES = {"function", "class"}
_SUFFIXES = (
    "",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".css",
    ".json",
    ".md",
    ".yaml",
    ".yml",
    ".toml",
    "/index.ts",
    "/index.tsx",
    "/index.js",
    "/__init__.py",
)


def inbound_references(
    nodes: Iterable[dict[str, Any]], edges: Iterable[dict[str, Any]]
) -> dict[str, set[str]]:
    """``file -> the files that reference it``.

    Only structural CONTAINS edges are ignored: they are the store's own spine,
    not a reference. Every other edge from another file is resolved by its
    target text, and an edge the extractor already resolved to a node counts.
    """

    nodes = list(nodes)
    id_to_file = {node["id"]: node["file"] for node in nodes if node.get("file")}
    files = {node["file"] for node in nodes if node["type"] == "file" and node.get("file")}
    modules = _python_modules(files)
    stems: dict[str, set[str]] = {}
    symbols: dict[str, set[str]] = {}
    for node in nodes:
        path = node.get("file")
        if not isinstance(path, str) or path not in files:
            continue
        stems.setdefault(Path(path).stem.lower(), set()).add(path)
        if node["type"] in SYMBOL_TYPES:
            symbols.setdefault(node["name"], set()).add(path)

    references: dict[str, set[str]] = {}
    for edge in edges:
        if edge["type"] in (CONTAINS, "TESTED_BY", "STEP_DEFINED_BY"):
            # A coverage link is neither a use of the code nor of the test.
            continue
        src = id_to_file.get(edge["src"])
        if src is None:
            continue
        target = id_to_file.get(edge["dst"])
        targets = (
            {target}
            if target is not None
            else _name_targets(edge["dst"], src, files, modules, stems, symbols)
        )
        for path in targets:
            if path != src:
                references.setdefault(path, set()).add(src)
    return references


def adjudication_queue(
    nodes: Iterable[dict[str, Any]],
    edges: Iterable[dict[str, Any]],
    last_changed: dict[str, tuple[str, str]],
    pairs: Iterable[tuple[str, str]],
    *,
    today: datetime | None = None,
) -> list[dict[str, Any]]:
    """Files with no inbound reference and no co-change partner, oldest first."""

    nodes = list(nodes)
    references = inbound_references(nodes, edges)
    partners: dict[str, set[str]] = {}
    for left, right in pairs:
        partners.setdefault(left, set()).add(right)
        partners.setdefault(right, set()).add(left)
    symbols: Counter[str] = Counter()
    file_nodes: dict[str, dict[str, Any]] = {}
    for node in nodes:
        path = node.get("file")
        if path is None:
            continue
        if node["type"] in SYMBOL_TYPES:
            symbols[path] += 1
        if (
            node["type"] == "file"
            and node.get("lang") != "gherkin"
            and not node["id"].startswith("file:")
        ):
            # A parsed file has two file-level nodes; the language-prefixed id
            # is the stable one the rest of the graph refers to.
            file_nodes.setdefault(path, node)

    now = today or datetime.now(timezone.utc)
    queue: list[dict[str, Any]] = []
    for path, node in sorted(file_nodes.items()):
        if path not in last_changed:
            # No commit means no age and, by construction, no measured
            # co-change: the path is unmeasured, not isolated.
            continue
        if references.get(path) or partners.get(path):
            continue
        sha, date = last_changed[path]
        queue.append(
            {
                "path": path,
                "node": node["id"],
                "lang": node["lang"],
                "last_commit": sha,
                "last_changed": date,
                "age_days": _age_days(date, now),
                "inbound_references": 0,
                "cochange_partners": 0,
                "symbols": symbols.get(path, 0),
            }
        )
    queue.sort(key=lambda row: (-(row["age_days"] or 0), row["path"]))
    return queue


def _name_targets(
    text: str,
    src: str,
    files: set[str],
    modules: dict[str, str],
    stems: dict[str, set[str]],
    symbols: dict[str, set[str]],
) -> set[str]:
    """Files this target text could name. Over-matching keeps the queue honest."""

    raw = text.strip().strip("\"'`")
    if not raw:
        return set()
    call = raw.split("(", 1)[0]
    targets: set[str] = set()
    if call in modules:
        targets.add(modules[call])
    segment = _segment(call)
    if segment:
        targets |= stems.get(segment.lower(), set())
        targets |= symbols.get(segment, set())
    targets |= {path for path in _relative_candidates(src, call) if path in files}
    return targets


def _segment(text: str) -> str:
    """The name a module path, import path or call text ends with."""

    if "/" in text:
        return Path(text.replace("\\", "/")).stem
    return text.rsplit(".", 1)[-1]


def _relative_candidates(src: str, text: str) -> tuple[str, ...]:
    """Sibling-relative import text resolved against the importing file."""

    if not text.startswith(("./", "../")):
        return ()
    stem = posixpath.normpath(str(PurePosixPath(src).parent / text))
    return tuple(f"{stem}{suffix}" for suffix in _SUFFIXES)


def _python_modules(files: Iterable[str]) -> dict[str, str]:
    """Dotted module path -> the ``.py`` file the snapshot has for it."""

    mapping: dict[str, str] = {}
    for path in sorted(files):
        if not path.endswith(".py"):
            continue
        parts = PurePosixPath(path).parts
        root = next((index for index, part in enumerate(parts) if part == "src"), 0)
        dotted = ".".join(parts[root + (1 if parts[root] == "src" else 0):-1])
        if path.endswith("/__init__.py"):
            mapping.setdefault(dotted, path)
        else:
            mapping.setdefault(dotted + ("." if dotted else "") + PurePosixPath(path).stem, path)
    return mapping


def _age_days(date: str, now: datetime) -> int | None:
    if not date:
        return None
    try:
        changed = datetime.fromisoformat(date)
    except ValueError:
        return None
    if changed.tzinfo is None:
        changed = changed.replace(tzinfo=timezone.utc)
    return max(0, (now - changed).days)
