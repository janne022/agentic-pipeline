"""Repository graph build and query facade."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from . import extract as extraction
from . import store as storage


class GraphError(Exception):
    """Invalid graph operation or unavailable backend configuration."""


def graph_store_path(repo: Path | str) -> Path:
    return Path(repo).resolve() / ".hermes" / "graph" / "repo.duckdb"


def graph_fallback_store_path(repo: Path | str) -> Path:
    return Path(repo).resolve() / ".hermes" / "graph" / "repo.sqlite3"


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


def build_graph(
    repo: Path | str,
    *,
    incremental: bool = True,
) -> BuildReport:
    """Build or incrementally refresh the local graph under ``.hermes/graph/``."""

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
    store = storage.GraphStore.open(
        store_path, mode="stdlib" if fallback_mode or fallback_store else extracted.mode
    )
    try:
        return store.replace_extracted(extracted)
    finally:
        store.close()


def query_graph(
    store_path: Path | str,
    kind: Literal["definition", "references", "imports", "neighbors"],
    value: str = "",
) -> list[dict[str, Any]]:
    """Query the most recent snapshot in a graph store."""

    store = storage.GraphStore.open(Path(store_path), mode="read")
    try:
        return store.query(kind, value)
    finally:
        store.close()
