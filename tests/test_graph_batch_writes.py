"""The graph store writes its rows in batches and stores what it stored before.

Small temp repos only; no session graph fixture.  The legacy writer below is
the row-by-row code the store used before batching.  It is kept here as the
oracle for the order the per-file deletes and inserts happen in.
"""

from __future__ import annotations

import json
from pathlib import Path
import random
import shutil

import pytest

from agentic_pipeline.repo_graph import build_graph
from agentic_pipeline.repo_graph import extract as extraction
from agentic_pipeline.repo_graph import store as storage
from agentic_pipeline.repo_graph.cochange import History
from agentic_pipeline.repo_graph.extract import file_children
from agentic_pipeline.repo_graph.store import GraphStore

TABLES = ("snapshots", "files", "nodes", "edges", "declared_features", "cochange", "file_history")


@pytest.fixture(params=["duckdb", "sqlite"])
def backend(request, monkeypatch) -> str:
    if request.param == "sqlite":
        monkeypatch.setattr(storage, "duckdb_available", lambda: False)
    else:
        pytest.importorskip("duckdb")
    return request.param


class Spy:
    """A connection that counts statements and can fail one."""

    def __init__(self, inner, fail=None):
        self.inner = inner
        self.statements: list[str] = []
        self.fail = fail

    def execute(self, sql, params=None):
        self.statements.append(sql)
        if self.fail is not None and self.fail(sql):
            raise RuntimeError("injected batch failure")
        return self.inner.execute(sql) if params is None else self.inner.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self.inner, name)


@pytest.fixture
def spies(monkeypatch):
    """Every store opened for writing gets a Spy; `spies.fail` fails statements."""
    made: list[Spy] = []
    holder = type("Holder", (), {"fail": None})()
    real = GraphStore.open.__func__

    def opened(cls, path, *, mode="read"):
        store = real(cls, path, mode=mode)
        if mode != "read":
            store.connection = Spy(store.connection, fail=lambda sql: holder.fail and holder.fail(sql))
            made.append(store.connection)
        return store

    monkeypatch.setattr(GraphStore, "open", classmethod(opened))
    holder.made = made
    return holder


def _w(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _module(i: int, count: int, tag: str = "") -> str:
    """A module that imports its neighbours on both sides."""
    neighbours = [j for j in (i - 1, i + 1) if 0 <= j < count]
    lines = [f"from pkg.mod{j} import f{j}" for j in neighbours]
    body = "\n".join(f"    f{j}()" for j in neighbours) or "    pass"
    text = "\n".join(lines) + "\n\n\n" + f"def f{i}():\n{body}\n    return {i}\n"
    if tag:
        text += f"\n\ndef g{i}{tag}():\n    return f{i}()\n"
    return text


def _repo(tmp_path: Path, count: int = 8, name: str = "app") -> Path:
    repo = tmp_path / name
    for i in range(count):
        _w(repo / "src" / "pkg" / f"mod{i}.py", _module(i, count))
    _w(repo / "src" / "pkg" / "__init__.py", "")
    _w(repo / "tests" / "test_mod.py", "from pkg.mod1 import f1\n\n\ndef test_it():\n    assert f1()\n")
    _w(repo / "docs" / "guide.md", "# Guide\n\nSee `src/pkg/mod0.py`.\n")
    return repo


def _tables(store_path: Path) -> dict[str, list[str]]:
    store = GraphStore.open(store_path, mode="read")
    try:
        return {
            table: sorted(
                repr(tuple(row)) for row in store.connection.execute(f"SELECT * FROM {table}").fetchall()
            )
            for table in TABLES
        }
    finally:
        store.close()


# ---------------------------------------------------------------- values


NASTY = [
    "plain",
    "it's \"quoted\" ''",
    "back\\slash \\' \\\\",
    "$1 and $2 ? ?? :name %s {0}",
    "-- comment */ /* ; SELECT 1; '--",
    "nul\x00inside",
    "café 日本語 \U0001f600",
    "x" * 200_000,
    "lone\ud800surrogate",
    "",
    None,
]


def _scratch(path: Path, backend_name: str) -> GraphStore:
    store = GraphStore.open(path / ("g.sqlite" if backend_name == "sqlite" else "g.duckdb"), mode="write")
    store._create_schema()
    return store


def _outcome(store: GraphStore, table: str, row: list, bound: bool):
    """Insert one row (bound parameters, or through `_insert_rows`); what was stored or the error class."""
    store.connection.execute(f"DELETE FROM {table}")
    try:
        if bound:
            store.connection.execute(
                f"INSERT INTO {table} VALUES ({', '.join('?' for _ in row)})", row
            )
        else:
            store._insert_rows(table, [row])
    except Exception as exc:  # noqa: BLE001 - the class is the observation
        return type(exc).__name__
    # repr, so that a stored nan equals a nan
    return repr([tuple(r) for r in store.connection.execute(f"SELECT * FROM {table}").fetchall()])


def _rows_for(value, float_value=0.5):
    """One row per table with text columns, the value in a text column."""
    return {
        "nodes": ["n1", value, "t", "svc", "py", "f.py", 1, 2, "{}"],
        "edges": [value, "dst", "CALLS", "declared", float_value, "p", 1, 2, value],
        "files": ["p.py", "python", value],
        "declared_features": ["norm", value, "[]"],
        "cochange": [value, "b", 3],
        "file_history": ["p.py", value, "2026-01-01"],
    }


@pytest.mark.parametrize("index", range(len(NASTY)))
def test_text_values_store_as_bound_parameters_store_them(tmp_path, backend, index):
    value = NASTY[index]
    store = _scratch(tmp_path, backend)
    try:
        for table, row in _rows_for(value).items():
            assert _outcome(store, table, row, bound=False) == _outcome(store, table, row, bound=True), (
                table,
                repr(value)[:40],
            )
    finally:
        store.close()


@pytest.mark.parametrize(
    "number", [0.0, -0.0, 1.5, 1e300, 5e-324, float("nan"), float("inf"), float("-inf"), 7, True, 2**70]
)
def test_numbers_store_as_bound_parameters_store_them(tmp_path, backend, number):
    store = _scratch(tmp_path, backend)
    try:
        row = _rows_for("x", float_value=number)["edges"]
        assert _outcome(store, "edges", row, bound=False) == _outcome(store, "edges", row, bound=True)
        row = _rows_for("x")["nodes"]
        row[6] = number
        assert _outcome(store, "nodes", row, bound=False) == _outcome(store, "nodes", row, bound=True)
    finally:
        store.close()


def test_a_row_that_must_be_bound_does_not_disturb_its_neighbours(tmp_path, backend):
    store = _scratch(tmp_path, backend)
    try:
        rows = [
            [f"s{i}", "d", "CALLS", "declared", 1.0, "p", None, None, "{}"] for i in range(5)
        ]
        rows[2][0] = "with\x00nul"
        rows[3][4] = float("inf")
        store.connection.execute("DELETE FROM edges")
        store._insert_rows("edges", rows)
        stored = store.connection.execute("SELECT src FROM edges").fetchall()
        assert sorted(r[0] for r in stored) == sorted(r[0] for r in rows)
    finally:
        store.close()


def test_batches_are_limited_by_rows_and_by_text(tmp_path):
    pytest.importorskip("duckdb")
    store = _scratch(tmp_path, "duckdb")
    try:
        spy = store.connection = Spy(store.connection)
        rows = [["p%d" % i, "python", "x"] for i in range(storage._BATCH_ROWS * 2 + 1)]
        store._insert_rows("files", rows)
        assert len(spy.statements) == 3
        spy.statements.clear()
        big = "y" * (storage._BATCH_CHARS // 3)
        store._insert_rows("files", [["big%d" % i, "python", big] for i in range(7)])
        assert 3 <= len(spy.statements) <= 4
        count = store.connection.execute("SELECT count(*) FROM files").fetchone()[0]
        assert count == len(rows) + 7
    finally:
        store.close()


def test_every_table_with_text_columns_takes_nasty_rows_through_a_build(tmp_path, backend):
    repo = _repo(tmp_path, 3)
    _w(repo / "src" / "pkg" / "it's -- $1 é.py", "def odd():\n    return 1\n")
    report = build_graph(repo, incremental=False)
    store = GraphStore.open(report.store_path, mode="write")
    try:
        history = History(
            commits=1,
            pairs={("a'b", "c\\d"): 2, ("$1", "?"): 1},
            last_changed={"it's.py": ("abc'--", "2026-01-01"), "é.py": ("d", "e")},
        )
        store.record_history(history)
        got = store.connection.execute("SELECT src, dst, count FROM cochange ORDER BY src").fetchall()
        assert [tuple(r) for r in got] == [("$1", "?", 1), ("a'b", "c\\d", 2)]
        got = store.connection.execute("SELECT path, last_commit FROM file_history ORDER BY path").fetchall()
        assert [tuple(r) for r in got] == [("it's.py", "abc'--"), ("é.py", "d")]
    finally:
        store.close()
    names = {r[0] for r in _query(report.store_path, "SELECT path FROM files")}
    assert "src/pkg/it's -- $1 é.py" in names


def _query(store_path: Path, sql: str):
    store = GraphStore.open(store_path, mode="read")
    try:
        return store.connection.execute(sql).fetchall()
    finally:
        store.close()


# ------------------------------------------------------------ statements


def test_a_full_duckdb_build_writes_in_batches_not_rows(tmp_path, spies):
    pytest.importorskip("duckdb")
    counts = {}
    for size in (10, 40):
        repo = _repo(tmp_path, size, name=f"app{size}")
        spies.made.clear()
        report = build_graph(repo, incremental=False)
        statements = spies.made[0].statements
        counts[size] = (len(statements), report.edges_indexed + report.nodes_indexed)
    small, big = counts[10], counts[40]
    assert big[1] > 3 * small[1] // 2  # more rows
    assert big[0] <= small[0] + 2  # not more statements: the count follows batches
    assert big[0] < big[1] // 5


# ------------------------------------------------------ same rows as before


def _legacy_delete_file(store, relative, service):
    rows = store.connection.execute("SELECT facts_json FROM files WHERE path = ?", [relative]).fetchall()
    node_ids = set()
    for (raw,) in rows:
        facts = json.loads(raw)
        node_ids.update(node["id"] for node in facts.get("nodes", []))
        if facts.get("file_id"):
            node_ids.add(facts["file_id"])
    node_ids.update(
        row[0] for row in store.connection.execute("SELECT id FROM nodes WHERE file = ?", [relative]).fetchall()
    )
    node_ids.add(f"file:{service}/{relative}")
    for node_id in sorted(node_ids):
        store.connection.execute("DELETE FROM edges WHERE src = ? OR dst = ?", [node_id, node_id])
    for node_id in sorted(node_ids):
        store.connection.execute("DELETE FROM nodes WHERE id = ?", [node_id])
    store.connection.execute("DELETE FROM files WHERE path = ?", [relative])


def _legacy_replace(store, extracted):
    """`replace_extracted` as it was: each file's delete directly before its inserts."""
    ins = "INSERT INTO {} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
    store._create_schema()
    prior = store._load_file_rows()
    if extracted.full_rebuild:
        for table in ("nodes", "edges", "files"):
            store.connection.execute(f"DELETE FROM {table}")
        prior = {}
    for path in extracted.removed_files:
        _legacy_delete_file(store, path, extracted.service)
    service = extracted.service
    for relative in sorted(extracted.files):
        _legacy_delete_file(store, relative, service)
        facts = extracted.files[relative]
        for node in facts.nodes:
            store.connection.execute(
                ins.format("nodes"),
                [node.id, node.name, node.type, node.service, node.lang, node.file,
                 node.span[0] if node.span else None, node.span[1] if node.span else None,
                 storage._json(node.props)],
            )
        for edge in facts.edges:
            store.connection.execute(
                ins.format("edges"),
                [edge.src, edge.dst, edge.type, edge.resolved, edge.confidence, edge.pass_name,
                 edge.span[0] if edge.span else None, edge.span[1] if edge.span else None,
                 storage._json(edge.props)],
            )
        file_id = f"file:{service}/{relative}"
        if facts.lang != "text":
            for node_id in (file_id, facts.file_id):
                store.connection.execute("DELETE FROM nodes WHERE id = ?", [node_id])
                store.connection.execute(
                    ins.format("nodes"),
                    [node_id, relative, "file", service, facts.lang, relative, None, None,
                     storage._json(facts.props)],
                )
            for src, dst in (
                (f"{facts.lang}:{service}", facts.file_id),
                (f"{facts.lang}:{service}", file_id),
                (file_id, facts.file_id),
            ):
                store.connection.execute(
                    ins.format("edges"), [src, dst, "CONTAINS", "declared", 1.0, "structure", None, None, "{}"]
                )
            for node in file_children(facts):
                store.connection.execute(
                    ins.format("edges"),
                    [file_id, node.id, "CONTAINS", "declared", 1.0, "structure", None, None, "{}"],
                )
        store.connection.execute(
            "INSERT INTO files VALUES (?, ?, ?)", [relative, facts.lang, storage._json(storage._facts_dict(facts))]
        )
    store._replace_doc_edges(extracted.doc_edges)
    store._replace_declared(extracted)
    store._replace_tested_by(extracted.tested_by_edges)
    store._write_snapshot(extracted, prior)


def _step(repo: Path, new_path: Path, old_path: Path, incremental: bool = True):
    """Extract once against the new store's state; write the result with both writers."""
    previous, sha, _ = storage.load_state(new_path)
    extracted = extraction.extract_repository(
        repo, previous_files=previous, previous_git_sha=sha, incremental=incremental
    )
    mode = "stdlib" if new_path.suffix == ".sqlite" else extracted.mode
    old = GraphStore.open(old_path, mode=mode)
    try:
        _legacy_replace(old, extracted)
    finally:
        old.close()
    new = GraphStore.open(new_path, mode=mode)
    try:
        new.replace_extracted(extracted)
    finally:
        new.close()
    return extracted


def _paths(tmp_path: Path, backend_name: str, tag: str) -> tuple[Path, Path]:
    suffix = "sqlite" if backend_name == "sqlite" else "duckdb"
    base = tmp_path / "stores" / tag
    base.mkdir(parents=True, exist_ok=True)
    return base / "new" / f"g.{suffix}", base / "old" / f"g.{suffix}"


def _same_rows(new_path: Path, old_path: Path) -> None:
    assert _tables(new_path) == _tables(old_path)


def test_files_that_link_both_ways_changed_in_one_build_store_what_the_old_order_stored(tmp_path, backend):
    repo = _repo(tmp_path, 6)
    new_path, old_path = _paths(tmp_path, backend, "both")
    _step(repo, new_path, old_path)
    _same_rows(new_path, old_path)
    # mod2 and mod3 import each other and both change in the same build
    _w(repo / "src" / "pkg" / "mod2.py", "from pkg.mod3 import f3\n\n\ndef f2():\n    return f3() + 1\n")
    _w(repo / "src" / "pkg" / "mod3.py", "from pkg.mod2 import f2\n\n\ndef f3():\n    return f2() + 1\n\n\ndef g3():\n    return f2()\n")
    extracted = _step(repo, new_path, old_path)
    assert {"src/pkg/mod2.py", "src/pkg/mod3.py"} <= set(extracted.files)
    _same_rows(new_path, old_path)


def test_a_full_build_stores_what_the_old_order_stored(tmp_path, backend):
    repo = _repo(tmp_path, 7)
    new_path, old_path = _paths(tmp_path, backend, "full")
    _step(repo, new_path, old_path, incremental=False)
    _same_rows(new_path, old_path)
    _step(repo, new_path, old_path, incremental=False)
    _same_rows(new_path, old_path)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_random_edits_renames_and_deletions_store_what_the_old_order_stored(tmp_path, backend, seed):
    rng = random.Random(seed)
    count = 9
    repo = _repo(tmp_path, count)
    new_path, old_path = _paths(tmp_path, backend, f"seed{seed}")
    _step(repo, new_path, old_path)
    _same_rows(new_path, old_path)
    src = repo / "src" / "pkg"
    serial = 0
    for _ in range(6):
        for _ in range(rng.randint(1, 4)):
            serial += 1
            files = sorted(p for p in src.glob("mod*.py"))
            action = rng.choice(["edit", "edit", "rename", "delete", "add"])
            if action == "add" or not files:
                i = rng.randint(count, count + 5)
                _w(src / f"mod{i}.py", _module(i, count + 6))
            elif action == "edit":
                target = rng.choice(files)
                i = int(target.stem[3:])
                _w(target, _module(i, count + 6, tag=f"_v{serial}"))
            elif action == "rename":
                target = rng.choice(files)
                target.rename(src / f"renamed{serial}_{target.name}")
            elif len(files) > 3:
                rng.choice(files).unlink()
        _step(repo, new_path, old_path)
        _same_rows(new_path, old_path)


# ------------------------------------------------------------ a failing batch


def test_a_batch_that_fails_leaves_a_store_the_next_build_repairs(tmp_path, backend, spies):
    repo = _repo(tmp_path, 6)
    build_graph(repo)
    store_path = Path(build_graph(repo).store_path)
    state_before = storage._state_path(store_path).read_text(encoding="utf-8")
    _w(repo / "src" / "pkg" / "mod2.py", "def f2():\n    return 22\n")
    _w(repo / "src" / "pkg" / "mod3.py", "def f3():\n    return 33\n")
    spies.fail = lambda sql: sql.startswith("INSERT INTO edges")
    with pytest.raises(RuntimeError, match="injected"):
        build_graph(repo)
    spies.fail = None
    # The snapshot and the state file are as before, so the changed files are
    # still changed for the next build.
    assert storage._state_path(store_path).read_text(encoding="utf-8") == state_before
    build_graph(repo)
    full = tmp_path / "full" / repo.name
    shutil.copytree(repo, full, ignore=shutil.ignore_patterns(".apipe"))
    full_report = build_graph(full, incremental=False)
    assert _tables(store_path)["files"] == _tables(Path(full_report.store_path))["files"]
    assert _tables(store_path)["nodes"] == _tables(Path(full_report.store_path))["nodes"]
    assert _tables(store_path)["edges"] == _tables(Path(full_report.store_path))["edges"]


# ------------------------------------------- edges to a node of a later file


def _facts(service: str, relative: str, symbols: list[str], links: list[str], owner: str | None = None, digest="d"):
    from agentic_pipeline.repo_graph.ir import FileFacts, GraphEdge, GraphNode

    file_id = f"python:{service}/{relative}"
    nodes = tuple(
        GraphNode(f"{file_id}#{s}", s, service, "python", "function", owner or relative, {}, (1, 2))
        for s in symbols
    )
    edges = tuple(
        GraphEdge(f"{file_id}#{symbols[0]}" if symbols else file_id, dst, "CALLS", "resolved", 0.9, "t", (3, 3), {})
        for dst in links
    )
    return FileFacts("python", file_id, nodes, edges, {}, digest, None)


def _graph(service, files, removed=(), full=False):
    from agentic_pipeline.repo_graph.extract import ExtractedGraph

    return ExtractedGraph(Path("."), service, "sha", "tier-a", files, tuple(removed), (), (), full_rebuild=full)


def _write_both(new_path: Path, old_path: Path, extracted) -> None:
    mode = "stdlib" if new_path.suffix == ".sqlite" else "write"
    for path, writer in ((old_path, lambda s: _legacy_replace(s, extracted)), (new_path, lambda s: s.replace_extracted(extracted))):
        store = GraphStore.open(path, mode=mode)
        try:
            writer(store)
        finally:
            store.close()


def test_edges_to_a_later_files_nodes_are_dropped_as_the_old_order_dropped_them(tmp_path, backend):
    """Order case: file A's edge to a node id of file B (B sorts later) is deleted
    by B's own delete when B is in the same incremental build and already had that
    node; in a full build B has no prior facts, so only its file node id counts."""
    new_path, old_path = _paths(tmp_path, backend, "order")
    svc = "svc"
    b_id = f"python:{svc}/b.py#fb"
    first = {
        "a.py": _facts(svc, "a.py", ["fa"], []),
        "b.py": _facts(svc, "b.py", ["fb"], []),
        "c.py": _facts(svc, "c.py", ["fc"], [], owner="b.py"),  # a node whose file is b.py
    }
    _write_both(new_path, old_path, _graph(svc, first, full=True))
    _same_rows(new_path, old_path)
    second = {
        "a.py": _facts(svc, "a.py", ["fa"], [b_id, f"file:{svc}/b.py", f"python:{svc}/c.py#fc"], digest="e"),
        "b.py": _facts(svc, "b.py", ["fb"], [], digest="e"),
    }
    _write_both(new_path, old_path, _graph(svc, second))
    _same_rows(new_path, old_path)
    edges = {r[1] for r in _query(new_path, "SELECT src, dst FROM edges WHERE type = 'CALLS'")}
    assert b_id not in edges and f"file:{svc}/b.py" not in edges  # main loses these as well
    # the same two files in a full build keep the edge to B's symbol
    full_new, full_old = _paths(tmp_path, backend, "order-full")
    _write_both(full_new, full_old, _graph(svc, {**first, **second}, full=True))
    _same_rows(full_new, full_old)
    kept = {r[1] for r in _query(full_new, "SELECT src, dst FROM edges WHERE type = 'CALLS'")}
    assert b_id in kept
