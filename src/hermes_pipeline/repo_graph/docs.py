"""Markdown in the graph: doc pointers and decision records as edges.

Card t_52d5b97c D2.1/D2.2. Three edge types, all `resolved: "declared"` with
`confidence: 1.0`, because every one of them is read from a committed file
rather than inferred from code:

- ``DOCUMENTED_BY``  file -> the ``index.md``/``README.md`` that heads it, plus
  one edge per directory -> the doc that heads it, so a doc covers a subtree.
- ``RATIONALE_FOR``  accepted decision record -> every file under its ``scope``
  (``*`` is one edge to the synthetic ``repo:`` root, never one per file).
- ``SUPERSEDES``     decision record -> the record named by ``supersedes:``.

A graph edge is navigation evidence, not proof: every result built on this
module says so in its own output.
"""

from __future__ import annotations

import fnmatch
from pathlib import PurePosixPath
import re
from typing import Any, Callable, Iterable

import yaml

from .ir import GraphEdge

DOC_NAMES = ("index.md", "README.md")
# Card t_52d5b97c D2.1: the IR reserves 1.0 for declared/semantic evidence.
DECLARED = "declared"
DECLARED_CONFIDENCE = 1.0
GOVERNING_STATUS = "accepted"
REPO_WIDE_SCOPE = "*"
DECISION_SECTION = "Decision"
# Two passes, not three: a doc pointer and a decision record's frontmatter are
# two distinct reads. RATIONALE_FOR (scope) and SUPERSEDES (supersedes) both
# come from the second, so they share its name rather than claiming to be two.
DOC_PASS = "doc-pointer"
RECORD_PASS = "decision-record"

RECORD_KEYS = ("key", "status", "scope", "supersedes", "decided_by", "decided_at")

# The values a `supersedes:` key parses to that mean "supersedes nothing",
# per the record format pinned by t_f0d0f40b.
ABSENT = frozenset({"", "none", "null", "~"})

_SECTION_RE = re.compile(
    rf"^##\s+{DECISION_SECTION}\s*$(.*?)(?=^##\s|\Z)", re.M | re.S
)

CAVEAT = (
    "Navigation evidence, not proof. Read the referenced markdown before "
    "acting on it: an edge is a pointer, not the decision itself."
)


def decision_section(text: str) -> str:
    """Body text under `## Decision`, verbatim. Empty when there is no heading."""
    match = _SECTION_RE.search(text)
    return match.group(1).strip() if match else ""


def parse_record(text: str) -> dict[str, Any] | None:
    """Read a decision record's frontmatter plus its `## Decision` body text.

    None means "not a record", so a note dropped beside the records stays a
    plain document. A record without `key` or `scope` cannot govern anything,
    so it is treated as a plain document too and the decision-records card is
    the one that reports it.
    """
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 3)
    if end == -1:
        return None
    try:
        data = yaml.safe_load(text[4:end])
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    key = str(data.get("key") or "").strip()
    scope = str(data.get("scope") or "").strip()
    if not key or not scope:
        return None
    supersedes = str(data.get("supersedes") or "").strip()
    return {
        "key": key,
        "status": str(data.get("status") or "").strip().lower(),
        "scope": scope,
        "supersedes": None if supersedes.lower() in ABSENT else supersedes,
        "decided_by": str(data.get("decided_by") or "").strip(),
        "decided_at": str(data.get("decided_at") or "").strip(),
        "decision": decision_section(text[end + len("\n---\n") :]),
    }


def markdown_node_id(service: str, relative: str) -> str:
    return f"markdown:{service}/{relative}"


def file_node_id(service: str, relative: str) -> str:
    return f"file:{service}/{relative}"


def directory_node_id(service: str, directory: str) -> str:
    """A directory node. The repository root is `dir:<service>`, no trailing slash."""
    parent = PurePosixPath(directory).as_posix()
    return f"dir:{service}" if parent in {".", ""} else f"dir:{service}/{parent}"


def repo_node_id(service: str) -> str:
    return f"repo:{service}"


def relative_dir(relative: str) -> str:
    return PurePosixPath(relative).parent.as_posix()


def doc_chain(relative: str, has_doc: Callable[[str], bool]) -> list[str]:
    """The index.md/README.md walk-up for `relative`, nearest first.

    `has_doc` decides whether a candidate exists, so the build (which asks the
    filesystem) and the `documentation` query (which asks the snapshot) share
    one walk-up and cannot disagree about which doc heads a path.
    """
    current = relative_dir(relative)
    chain: list[str] = []
    while True:
        for name in DOC_NAMES:
            candidate = name if current in {".", ""} else f"{current}/{name}"
            if has_doc(candidate):
                chain.append(candidate)
                break
        if current in {".", ""}:
            return chain
        current = relative_dir(current)


def doc_edges(service: str, relative: str, doc: str | None) -> list[GraphEdge]:
    """DOCUMENTED_BY edges contributed by one indexed file.

    The file points at its nearest doc, and the doc that heads a directory
    points that directory at itself, so one edge covers the whole subtree. The
    head doc lives in the directory it heads, so its own file edge is dropped:
    a self-edge would be a tautology, not evidence.
    """
    edges: list[GraphEdge] = []
    if doc and doc != relative:
        edges.append(
            GraphEdge(
                file_node_id(service, relative),
                markdown_node_id(service, doc),
                "DOCUMENTED_BY",
                DECLARED,
                DECLARED_CONFIDENCE,
                DOC_PASS,
            )
        )
    if PurePosixPath(relative).name in DOC_NAMES and doc == relative:
        edges.append(
            GraphEdge(
                directory_node_id(service, relative_dir(relative)),
                markdown_node_id(service, relative),
                "DOCUMENTED_BY",
                DECLARED,
                DECLARED_CONFIDENCE,
                DOC_PASS,
            )
        )
    return edges


def record_edges(
    service: str,
    relative: str,
    record: dict[str, Any],
    *,
    all_paths: Iterable[str],
    record_paths: dict[str, str],
) -> list[GraphEdge]:
    """RATIONALE_FOR and SUPERSEDES edges contributed by one decision record."""
    source = markdown_node_id(service, relative)
    edges: list[GraphEdge] = []
    if record["status"] == GOVERNING_STATUS:
        scope = record["scope"]
        if scope == REPO_WIDE_SCOPE:
            # Repo-wide is one edge to the root. Expanding it would put one edge
            # per indexed file in the graph: complete, and useless to navigate.
            edges.append(
                GraphEdge(
                    source,
                    repo_node_id(service),
                    "RATIONALE_FOR",
                    DECLARED,
                    DECLARED_CONFIDENCE,
                    RECORD_PASS,
                )
            )
        else:
            for path in sorted(all_paths):
                if scope_matches(scope, path):
                    edges.append(
                        GraphEdge(
                            source,
                            file_node_id(service, path),
                            "RATIONALE_FOR",
                            DECLARED,
                            DECLARED_CONFIDENCE,
                            RECORD_PASS,
                        )
                    )
    superseded = record.get("supersedes")
    # Historical, not current state: a superseded record is never deleted, so
    # the edge stays and both records remain queryable.
    target_path = record_paths.get(superseded) if superseded else None
    if target_path:
        edges.append(
            GraphEdge(
                source,
                markdown_node_id(service, target_path),
                "SUPERSEDES",
                DECLARED,
                DECLARED_CONFIDENCE,
                RECORD_PASS,
            )
        )
    return edges


def scope_matches(scope: str, path: str) -> bool:
    """Does `path` fall under `scope`? `*` is repo-wide, a glob segment is
    matched per path, a plain prefix matches the subtree.

    A bare directory name matches that directory and its subtree, so a record
    scoped `src/feature` governs `src/feature/deep/inner.py` and the prefix
    `src/feature` alike.
    """
    if scope == REPO_WIDE_SCOPE:
        return True
    candidate = path.replace("\\", "/").lstrip("./")
    prefix = scope.replace("\\", "/").strip()
    while prefix.startswith("./"):
        prefix = prefix[2:]
    if "*" in prefix or "?" in prefix:
        return fnmatch.fnmatch(candidate, prefix.rstrip("/") + "/*")
    normalised = prefix.rstrip("/")
    return candidate == normalised or candidate.startswith(normalised + "/")


def select_records(value: str, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Records for a `decision` query: a bare key, or the records governing a path.

    An empty value lists every indexed record, so a superseded or rejected
    record stays discoverable even though it governs nothing.

    Matching is one-directional: the record's scope contains the query. A repo
    -wide `*` record therefore governs every path, but a record scoped
    `src/feature` is NOT offered for the query `src`, because nothing in the
    record claims the parent directory.
    """
    if not value:
        return sorted(records, key=lambda record: record["key"])
    by_key = {record["key"]: record for record in records}
    if value in by_key:
        return [by_key[value]]
    return sorted(
        (
            record
            for record in records
            if record["status"] == GOVERNING_STATUS
            and scope_matches(record["scope"], value)
        ),
        key=lambda record: record["key"],
    )


def decision_result(value: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "query": value,
        "records": select_records(value, records),
        "caveat": CAVEAT,
    }


def doc_summary(relative: str, props: dict[str, Any]) -> dict[str, Any]:
    """One entry of a `documentation` doc chain.

    A head doc is markdown too, so its `## Decision` section is extracted at
    build time even when the file carries no decision-record frontmatter: an
    agent reading the chain should not have to open the file to learn what it
    says.
    """
    return {"path": relative, "decision": props.get("decision", "")}


def documentation_result(
    node: str,
    relative: str,
    documents: list[str],
    doc_props: dict[str, dict[str, Any]],
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    """The `documentation` result: the doc chain plus the governing records."""
    return {
        "node": node,
        "file": relative,
        "documents": [
            doc_summary(path, doc_props.get(path, {})) for path in documents
        ],
        "decisions": select_records(relative, records) if relative else [],
        "caveat": CAVEAT,
    }
