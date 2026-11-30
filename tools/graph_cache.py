#!/usr/bin/env python3
"""Keep this repository's code-graph store between CI runs.

Each CI checkout wipes `.apipe/graph`, so the graph tests used to rebuild the
store from scratch (10-20 minutes). This tool copies the store to a
runner-local cache after a run and back before the next one. The cache key is
what changes the store's shape: the extractor source, `uv.lock`, the Python
minor version and a format constant. The build itself is incremental by file
digest, so a restored store is refreshed by the tests, never served stale.

Usage:

    python tools/graph_cache.py restore [--repo R] [--cache-dir D]
    python tools/graph_cache.py save    [--repo R] [--cache-dir D]
    python tools/graph_cache.py run [--repo R] [--cache-dir D] -- <cmd...>

`run` restores, runs the command, then saves even if the command failed, and
exits with the command's status. A cache problem prints a warning and never
changes the exit code.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

FORMAT = "1"
STORE_FILES = ("repo.duckdb", "repo.sqlite3")
ACTIVE_MARKER = "active.json"  # repo_graph.store.ACTIVE_MARKER
STAMP = "built-for-run"
EXTRACTOR_DIR = Path("src") / "agentic_pipeline" / "repo_graph"


def cache_key(repo: Path) -> str:
    digest = hashlib.sha256()
    root = repo / EXTRACTOR_DIR
    for path in sorted(root.glob("**/*.py")):
        if "__pycache__" in path.parts:
            continue
        digest.update(path.relative_to(repo).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    lock = repo / "uv.lock"
    if lock.is_file():
        digest.update(lock.read_bytes())
    digest.update(f"{sys.version_info.major}.{sys.version_info.minor}".encode())
    digest.update(FORMAT.encode())
    return digest.hexdigest()[:24]


def default_cache_dir() -> Path:
    override = os.environ.get("HERMES_GRAPH_CACHE_DIR")
    if override:
        return Path(override)
    return Path(os.environ.get("RUNNER_TOOL_CACHE") or Path.home() / ".cache") / "agentic-pipeline-graph"


@contextlib.contextmanager
def _locked(cache_dir: Path):
    """Exclusive lock on the cache dir: runners may share a home directory."""
    try:
        import fcntl
    except ImportError:  # Windows
        yield
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    with open(cache_dir / ".lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _has_store(directory: Path) -> bool:
    return any((directory / name).is_file() for name in STORE_FILES)


def _retarget_marker(graph_dir: Path) -> None:
    """Point the active-store marker at this checkout, or drop it if unreadable."""
    marker = graph_dir / ACTIVE_MARKER
    if not marker.is_file():
        return
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        name = Path(data["store"].replace("\\", "/")).name
        if not name:
            raise ValueError("empty store name")
        data["store"] = str(graph_dir / name)
        marker.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        marker.unlink(missing_ok=True)


def restore(repo: Path, cache_dir: Path) -> bool:
    key = cache_key(repo)
    with _locked(cache_dir):
        source = cache_dir / key
        if not (source.is_dir() and _has_store(source)):
            print(f"graph cache: miss {key}")
            return False
        graph_dir = repo / ".apipe" / "graph"
        graph_dir.mkdir(parents=True, exist_ok=True)
        for item in source.iterdir():
            if item.is_file():
                shutil.copy2(item, graph_dir / item.name)
    _retarget_marker(graph_dir)
    print(f"graph cache: hit {key}")
    return True


def save(repo: Path, cache_dir: Path) -> bool:
    graph_dir = repo / ".apipe" / "graph"
    if not _has_store(graph_dir):
        print("graph cache: no store to save")
        return False
    key = cache_key(repo)
    with _locked(cache_dir):
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = cache_dir / f".tmp-{key}-{os.getpid()}"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        try:
            for item in graph_dir.iterdir():
                if not item.is_file() or item.is_symlink():
                    continue
                if item.suffix in (".lock", ".tmp") or item.name == STAMP:
                    continue
                shutil.copy2(item, tmp / item.name)
            target = cache_dir / key
            shutil.rmtree(target, ignore_errors=True)
            os.replace(tmp, target)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        for entry in cache_dir.iterdir():
            if entry.name not in (key, ".lock"):
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    entry.unlink(missing_ok=True)
    print(f"graph cache: saved {key}")
    return True


def _warn(action: str, error: BaseException) -> None:
    print(f"graph cache: warning: {action} failed: {error}", file=sys.stderr)


def _safely(action: str, func, repo: Path, cache_dir: Path) -> None:
    try:
        func(repo, cache_dir)
    except Exception as error:  # a cache problem must never fail CI
        _warn(action, error)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("restore", "save", "run"):
        p = sub.add_parser(name)
        p.add_argument("--repo", type=Path, default=Path.cwd())
        p.add_argument("--cache-dir", type=Path, default=None)
        if name == "run":
            p.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    cache_dir = args.cache_dir or default_cache_dir()

    if args.command == "restore":
        _safely("restore", restore, repo, cache_dir)
        return 0
    if args.command == "save":
        _safely("save", save, repo, cache_dir)
        return 0

    cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    if not cmd:
        print("graph cache: run needs a command after --", file=sys.stderr)
        return 2
    _safely("restore", restore, repo, cache_dir)
    try:
        return subprocess.call(cmd, cwd=repo)
    finally:
        _safely("save", save, repo, cache_dir)


if __name__ == "__main__":
    sys.exit(main())
