"""Repository graph build and query facade."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .extract import extract_repository, tier_a_available
from .store import GraphStore, load_state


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

    fallback_mode = not tier_a_available()
    store_path = (
        graph_fallback_store_path(repo_path)
        if fallback_mode
        else graph_store_path(repo_path)
    )
    previous_files, previous_git_sha, _ = load_state(store_path)
    extracted = extract_repository(
        repo_path,
        previous_files=previous_files,
        previous_git_sha=previous_git_sha,
        incremental=incremental,
    )
    store = GraphStore.open(store_path, mode="stdlib" if fallback_mode else extracted.mode)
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

    store = GraphStore.open(Path(store_path), mode="read")
    try:
        return store.query(kind, value)
    finally:
        store.close()
