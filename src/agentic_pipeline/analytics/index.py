"""The derived SQLite index: built into a new file, then swapped in."""
from __future__ import annotations

import ast
import contextlib
import dataclasses
import functools
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Sequence

from . import events as ev

INDEX_DIR = Path(".apipe/artifacts/analytics")
_COLUMNS = [f.name for f in dataclasses.fields(ev.Event)]
_NAMES = ", ".join(f'"{c}"' for c in _COLUMNS)
_STALE_TMP_SECONDS = 3600
_SWAP_SECONDS = 30.0


@dataclasses.dataclass
class Loaded:
    events: list[ev.Event]
    links: list[ev.Link]
    sources: list[dict]
    built_at: float
    fingerprint: str
    stale_after: float = 0.0  # see events.ReadResult
    refreshed: bool = False


def index_path(repo: Path) -> Path:
    return Path(repo) / INDEX_DIR / "index.db"


def _module_file(package: Path, parts: list[str]) -> Path | None:
    base = package.joinpath(*parts)
    for candidate in (base.with_name(base.name + ".py"), base / "__init__.py") if parts else ():
        if candidate.is_file():
            return candidate
    return None


def imported(package: Path, start: Sequence[Path]) -> list[Path]:
    """``start`` and every module of ``package`` that they import, directly or through another, lazy imports
    included. Found in the source, so that a new import of a reader needs no list to be kept."""
    found: set[Path] = set()
    todo = list(start)
    while todo:
        path = todo.pop()
        if path in found:
            continue
        found.add(path)
        inside = list(path.relative_to(package).with_suffix("").parts)[:-1]  # the package the module is in
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                names = [a.name.split(".") for a in node.names]
                names = [n[1:] for n in names if n[0] == package.name]
            elif isinstance(node, ast.ImportFrom):
                module = node.module.split(".") if node.module else []
                if node.level:
                    base = inside[:len(inside) - node.level + 1] + module
                elif module[:1] == [package.name]:
                    base = module[1:]
                else:
                    continue
                names = [base, *([*base, a.name] for a in node.names)]  # a name may be a module or a member
            else:
                continue
            for parts in names:
                for depth in range(1, len(parts) + 1):  # importing a module runs the packages around it
                    if module_file := _module_file(package, parts[:depth]):
                        todo.append(module_file)
    return sorted(found)


@functools.lru_cache(maxsize=1)
def code_files() -> tuple[Path, ...]:
    """The modules that shape an event: the analytics ones and what they import."""
    here = Path(__file__).resolve().parent
    return tuple(imported(here.parent, sorted(here.glob("*.py"))))


def fingerprint(readers: Sequence[ev.Reader]) -> str:
    """Name, size and change time of every source file and code module. An empty SQLite WAL counts as none."""
    seen: list[list] = [["schema", ev.SCHEMA_VERSION]]
    for code in code_files():  # an upgraded reader must not answer from an old index
        seen.append([str(code), code.stat().st_size, code.stat().st_mtime_ns])
    for reader in readers:
        seen.append([reader.name, getattr(reader, "named", "")])  # a --db that is missing has no file to list
        for path in reader.paths():
            for candidate in (Path(path), Path(f"{path}-wal")):
                try:
                    stat = candidate.stat()
                except OSError:
                    continue
                if stat.st_size or candidate == Path(path):
                    seen.append([str(candidate), stat.st_size, stat.st_mtime_ns])
    return json.dumps(seen)


def refresh(repo: Path, readers: Sequence[ev.Reader]) -> Path:
    """Rebuild from the sources. A concurrent or killed refresh leaves the previous index in place."""
    target = index_path(repo)
    target.parent.mkdir(parents=True, exist_ok=True)
    ignore = Path(repo) / INDEX_DIR.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    _drop_stale_tmp(target.parent)
    mark = fingerprint(readers)  # before reading: a change during the read makes the index stale
    results = [reader.read() for reader in readers]
    tmp = target.parent / f"index.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        _write(tmp, results, mark)
        _swap(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    return target


def _write(path: Path, results: Sequence[ev.ReadResult], mark: str) -> None:
    rows: dict[str, ev.Event] = {}
    links: set[ev.Link] = set()
    sources = []
    for result in results:
        for event in result.events:
            if event.id in rows:
                result.skip("a second record with the same id")
                continue
            rows[event.id] = event
        links.update(result.links)
        sources.append({"name": result.name, "path": result.path, "status": result.status,
                        "read": result.read, "skipped": result.skipped,
                        **({"partly": sorted(result.partly)} if result.partly else {})})
    ordered = sorted(rows.values(), key=lambda e: (e.at, e.id))
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute(f"CREATE TABLE events ({_NAMES})")
        conn.execute("CREATE TABLE links (src TEXT, type TEXT, dst TEXT)")
        conn.executemany(f"INSERT INTO events VALUES ({', '.join('?' * len(_COLUMNS))})",
                         ([json.dumps(list(e.files)) if c == "files" else getattr(e, c) for c in _COLUMNS]
                          for e in ordered))
        conn.executemany("INSERT INTO links VALUES (?, ?, ?)",
                         ((x.src, x.type, x.dst) for x in sorted(links) if x.src in rows and x.dst in rows))
        stale_after = min((r.stale_after for r in results if r.stale_after), default=0.0)
        conn.executemany("INSERT INTO meta VALUES (?, ?)", [
            ("fingerprint", mark), ("built_at", repr(time.time())), ("sources", json.dumps(sources)),
            ("stale_after", repr(stale_after))])
        conn.commit()


def _swap(tmp: Path, target: Path) -> None:
    """Atomic replace. Windows refuses while a reader has the target open, so retry for a while."""
    deadline = time.monotonic() + _SWAP_SECONDS
    delay = 0.01
    while True:
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.2)


def _drop_stale_tmp(directory: Path) -> None:
    for tmp in directory.glob("index.*.tmp"):
        with contextlib.suppress(OSError):
            if time.time() - tmp.stat().st_mtime > _STALE_TMP_SECONDS:
                tmp.unlink()


def load(path: Path) -> Loaded:
    """Everything in the index. Raises sqlite3.Error, KeyError or ValueError when it is not one."""
    with contextlib.closing(sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)) as conn:
        meta = dict(conn.execute("SELECT key, value FROM meta"))
        rows = []
        for values in conn.execute(f"SELECT {_NAMES} FROM events ORDER BY rowid"):
            record = dict(zip(_COLUMNS, values, strict=True))
            record["files"] = tuple(json.loads(record["files"]))
            rows.append(ev.Event(**record))
        links = [ev.Link(*r) for r in conn.execute("SELECT src, type, dst FROM links ORDER BY rowid")]
    return Loaded(rows, links, json.loads(meta["sources"]), float(meta["built_at"]), meta["fingerprint"],
                  float(meta["stale_after"]))


def ensure(repo: Path, readers: Sequence[ev.Reader]) -> Loaded:
    """The index, rebuilt first when it is missing, unreadable or older than a source."""
    path = index_path(repo)
    with contextlib.suppress(sqlite3.Error, KeyError, ValueError, TypeError):
        if path.is_file():
            loaded = load(path)
            over = loaded.stale_after and time.time() >= loaded.stale_after
            if loaded.fingerprint == fingerprint(readers) and not over:
                return loaded
    loaded = load(refresh(repo, readers))
    loaded.refreshed = True
    return loaded
