"""Repository graph build and query facade."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
from typing import Any, Literal

from . import cochange
from . import extract as extraction
from . import store as storage


class GraphError(Exception):
    """Invalid graph operation or unavailable backend configuration."""


def graph_store_path(repo: Path | str) -> Path:
    return Path(repo).resolve() / ".apipe" / "graph" / "repo.duckdb"


def graph_fallback_store_path(repo: Path | str) -> Path:
    return Path(repo).resolve() / ".apipe" / "graph" / "repo.sqlite3"


def active_graph_store_path(repo: Path | str) -> Path:
    """Return the store selected by the most recent successful build.

    The marker is local derived state. A missing or stale marker falls back to
    the normal DuckDB path; query callers still validate backend compatibility.
    """
    marker = Path(repo).resolve() / ".apipe" / "graph" / storage.ACTIVE_MARKER
    if marker.is_file():
        try:
            selected = json.loads(marker.read_text(encoding="utf-8")).get("store")
        except (OSError, ValueError, TypeError):
            selected = None
        if isinstance(selected, str):
            candidate = Path(selected)
            if candidate.is_file():
                return candidate
    return graph_store_path(repo)


@dataclass(frozen=True)
class BuildReport:
    repo: Path
    store_path: Path
    backend: str
    mode: str
    snapshot_id: str
    files_indexed: int
    nodes_indexed: int
    edges_indexed: int
    files_changed: tuple[str, ...]
    files_removed: tuple[str, ...]
    history_commits: int = 0
    cochange_pairs: int = 0


def build_graph(
    repo: Path | str,
    *,
    incremental: bool = True,
) -> BuildReport:
    """Build or incrementally refresh the local graph under ``.apipe/graph/``."""

    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise GraphError(f"repository directory does not exist: {repo_path}")

    fallback_mode = not extraction.tier_a_available()
    fallback_store = not storage.duckdb_available()
    store_path = (
        graph_fallback_store_path(repo_path)
        if fallback_mode or fallback_store
        else graph_store_path(repo_path)
    )
    previous_files, previous_git_sha, _ = storage.load_state(store_path)
    extracted = extraction.extract_repository(
        repo_path,
        previous_files=previous_files,
        previous_git_sha=previous_git_sha,
        incremental=incremental,
    )
    history = cochange.read_history(repo_path)
    store = storage.GraphStore.open(
        store_path, mode="stdlib" if fallback_mode or fallback_store else extracted.mode
    )
    try:
        report = store.replace_extracted(extracted)
        store.record_history(history)
        return replace(
            report,
            history_commits=history.commits,
            cochange_pairs=len(history.pairs),
        )
    finally:
        store.close()


def query_graph(
    store_path: Path | str,
    kind: Literal[
        "definition",
        "references",
        "imports",
        "neighbors",
        "cochange",
        "orphans",
        "documentation",
        "decision",
        "feature-map",
        "tests",
        "untested",
    ],
    value: str = "",
) -> Any:
    """Query the most recent snapshot in a graph store.

    ``cochange`` returns measured pair weights (optionally for one path) and
    ``orphans`` the adjudication queue; both need a snapshot built by a store
    that recorded git history, and both fail loudly without it.

    A missing snapshot raises FileNotFoundError, which the CLI reports. A
    query never builds: a query-only task has no snapshot, and the fact that
    it does not is the answer (see the repo-graph skill's snapshot discipline).
    """

    store = storage.GraphStore.open(Path(store_path), mode="read")
    try:
        return store.query(kind, value)
    finally:
        store.close()


def graph_facts(store_path: Path | str) -> dict[str, list[dict[str, Any]]]:
    """Every node and edge row of the latest snapshot, decoded.

    Whole-graph consumers (the impact closure) need one read of both tables
    instead of N neighbor queries; this keeps the decode behind the facade.
    """

    store = storage.GraphStore.open(Path(store_path), mode="read")
    try:
        return store.all_facts()
    finally:
        store.close()
