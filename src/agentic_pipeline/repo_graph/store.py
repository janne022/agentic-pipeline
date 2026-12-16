"""DuckDB-backed local graph store with stdlib fallback."""

from __future__ import annotations

import importlib
import json
import logging
import math
from pathlib import Path
import sqlite3
from typing import Any

from .cochange import History, storable_path
from .docs import (
    CAVEAT,
    decision_result,
    documentation_result,
    doc_chain,
    doc_summary,
    select_records,
)
from ..manifest import normalise_feature_name
from .extract import ExtractedGraph, file_children
from .featuremap import (
    DEFAULT_MAX_BYTES,
    MAX_LISTED,
    MAX_SCENARIOS,
    MAX_STEP_ROWS,
    code_summary,
    bound_listing,
    bound_result,
    match_features,
)
from .ir import FileFacts, GraphEdge, GraphNode
from .orphans import adjudication_queue
from .tested_by import CAVEAT as TESTED_BY_CAVEAT
from .steps import STEP_DEFINED_BY, StepLinks
from .endpoints import ENDPOINT, EXPOSES, PASS_NAME as ENDPOINT_PASS
from .tested_by import TESTED_BY, is_test_file, top_level_ids

_LOG = logging.getLogger(__name__)

DUCK = "duckdb"
SQLITE = "sqlite"
ACTIVE_MARKER = "active.json"

# Batch limits of `GraphStore._insert_rows`: rows and characters of SQL text
# to a DuckDB statement, values to a SQLite statement.
_BATCH_ROWS = 500
_BATCH_CHARS = 1_000_000
_SQLITE_PARAMS = 900

# Edge types derived for the whole snapshot (not owned by one file). The whole-graph
# readers were written without them and must give the same answer with them.
DERIVED_EDGE_TYPES = (TESTED_BY, STEP_DEFINED_BY)
_NOT_DERIVED = "type NOT IN (" + ", ".join(f"'{t}'" for t in DERIVED_EDGE_TYPES) + ")"

# The endpoint pass (#422) writes `endpoint` nodes and EXPOSES / CALLS edges. The
# queries below were written before it and keep their answer: `references`,
# `neighbors` and `orphans` leave them out. `neighbors` of a `route:` id still
# shows them, since that node did not exist before.
_NOT_ENDPOINT_EDGE = f"pass_name <> '{ENDPOINT_PASS}'"

# The three edge types the markdown pass owns as one set (card t_52d5b97c D2.1).
DOC_EDGE_TYPES = ("DOCUMENTED_BY", "RATIONALE_FOR", "SUPERSEDES")


def _state_path(path: Path) -> Path:
    """Keep snapshot state names distinct for DuckDB and SQLite stores."""
    path = Path(path)
    return path.with_name(f"{path.name}.state.json")


def _active_marker_path(path: Path) -> Path:
    return Path(path).parent / ACTIVE_MARKER


def _is_sqlite_path(path: Path) -> bool:
    return path.suffix in {".sqlite", ".sqlite3", ".db"}


class GraphStore:
    def __init__(self, path: Path, connection: Any, backend: str, mode: str) -> None:
        self.path = Path(path)
        self.connection = connection
        self.backend = backend
        self.mode = mode

    @classmethod
    def open(cls, path: Path, *, mode: str = "read") -> "GraphStore":
        path = Path(path)
        if mode == "read":
            if not path.exists():
                raise FileNotFoundError(path)
            if _is_sqlite_path(path) or not duckdb_available():
                return cls(path, sqlite3.connect(path), SQLITE, mode)
            import duckdb

            return cls(path, duckdb.connect(str(path), read_only=True), DUCK, mode)
        if mode == "stdlib" or _is_sqlite_path(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            return cls(path, sqlite3.connect(path), SQLITE, mode)
        if duckdb_available():
            import duckdb

            path.parent.mkdir(parents=True, exist_ok=True)
            return cls(path, duckdb.connect(str(path)), DUCK, mode)
        path.parent.mkdir(parents=True, exist_ok=True)
        return cls(path, sqlite3.connect(path), SQLITE, mode)

    def close(self) -> None:
        self.connection.close()

    def replace_extracted(self, extracted: ExtractedGraph):

        self._create_schema()
        prior = self._load_file_rows()
        if extracted.full_rebuild:
            self.connection.execute("DELETE FROM nodes")
            self.connection.execute("DELETE FROM edges")
            self.connection.execute("DELETE FROM files")
            prior = {}
        self._upsert_file_rows(extracted, prior)
        if not extracted.files:
            # A deletion-only refresh still changes the partition. Only a truly
            # empty change set advances metadata without touching graph rows.
            self._replace_doc_edges(extracted.doc_edges)
            self._replace_declared(extracted)
            self._replace_tested_by(extracted.tested_by_edges)
            self._replace_endpoints(extracted)
            self._replace_steps(extracted.steps)
            self._write_snapshot(extracted, prior)
            return self._report(extracted, snapshot_only=not extracted.removed_files)
        # After the file rows: `_delete_file` clears every edge touching a
        # file's own node ids, and a doc edge points at a markdown file node.
        self._replace_doc_edges(extracted.doc_edges)
        self._replace_declared(extracted)
        self._replace_tested_by(extracted.tested_by_edges)
        self._replace_endpoints(extracted)
        self._replace_steps(extracted.steps)
        self._write_snapshot(extracted, prior)
        return self._report(extracted)

    def _replace_declared(self, extracted: ExtractedGraph) -> None:
        """Install the declared features as a unit, like the doc edges.

        They depend on the manifest and on every `.feature` file, never on one
        file's facts, so no per-file ownership applies: the old set goes and
        the freshly derived set comes in on every build.
        """
        node_rows = [
            [
                node.id, node.name, node.type, node.service, node.lang,
                node.file, None, None, _json(node.props),
            ]
            for node in extracted.declared_nodes
        ]
        declared_rows = [
            [key, name, json.dumps(list(paths))]
            for key, name, paths in extracted.declared_features
        ]
        # All of it is checked before the first statement: the connection
        # autocommits on DuckDB, so a statement that fails half-way would leave
        # the earlier ones behind. A name or path the store cannot hold (a lone
        # surrogate the manifest check missed) drops the declared features and
        # the rest of the build is stored; the next build derives them again.
        try:
            for row in (*node_rows, *declared_rows):
                for value in row:
                    if isinstance(value, str):
                        value.encode("utf-8")
        except UnicodeEncodeError as exc:
            _LOG.warning("features: not stored, a declared value is not valid UTF-8 (%s)", exc.reason)
            node_rows, declared_rows = [], []
        self.connection.execute(
            "DELETE FROM nodes WHERE type = 'feature' AND lang = 'manifest'"
        )
        self.connection.execute("DELETE FROM declared_features")
        self._insert_rows("nodes", node_rows)
        self._insert_rows("declared_features", declared_rows)

    def _replace_doc_edges(self, doc_edges) -> None:
        """Install the markdown edge set as a unit.

        The set is derived over the whole snapshot, so replacing it wholesale
        is both cheaper and safer than per-file ownership: an incremental build
        that changed one markdown file cannot leave the previous run's doc
        edges for untouched files behind.
        """
        placeholders = ", ".join("?" for _ in DOC_EDGE_TYPES)
        self.connection.execute(
            f"DELETE FROM edges WHERE type IN ({placeholders})", list(DOC_EDGE_TYPES)
        )
        self._insert_rows(
            "edges",
            [
                [
                    edge.src,
                    edge.dst,
                    edge.type,
                    edge.resolved,
                    edge.confidence,
                    edge.pass_name,
                    edge.span_start,
                    edge.span_end,
                    _json(edge.props),
                ]
                for edge in doc_edges
            ],
        )

    def _replace_endpoints(self, extracted: ExtractedGraph) -> None:
        """Install the endpoint nodes and their EXPOSES / CALLS edges as a unit.

        Derived over the whole snapshot (a route joins a server file and a
        client file), so the old set goes and the derived set comes in. A
        snapshot written before this pass simply has none until the next build.
        """
        self.connection.execute("DELETE FROM nodes WHERE type = ?", [ENDPOINT])
        self.connection.execute(
            "DELETE FROM edges WHERE type = ? OR (type = 'CALLS' AND pass_name = ?)",
            [EXPOSES, ENDPOINT_PASS],
        )
        self._insert_rows(
            "nodes",
            [
                [n.id, n.name, n.type, n.service, n.lang, n.file, None, None, _json(n.props)]
                for n in extracted.endpoint_nodes
                if _storable([n.id, n.name])
            ],
        )
        self._insert_rows(
            "edges",
            [
                [e.src, e.dst, e.type, e.resolved, e.confidence, e.pass_name,
                 e.span_start, e.span_end, _json(e.props)]
                for e in extracted.endpoint_edges
                if _storable([e.src, e.dst])
            ],
        )

    def _replace_tested_by(self, edges) -> None:
        """Bring the TESTED_BY rows to the derived set, writing only the change."""
        self._replace_derived_edges(TESTED_BY, edges, "tested-by")

    def _replace_steps(self, links: StepLinks) -> None:
        """Bring the STEP_DEFINED_BY rows and the unmatched-step rows to the derived set.

        The edges go through the same function as TESTED_BY. The steps that
        gave no edge (``step_results``) go the same way, by scenario.
        ``links.unchanged``: nothing they depend on changed, the rows stay.
        """
        if links.unchanged:
            return
        self._replace_derived_edges(STEP_DEFINED_BY, links.edges, "steps")
        rows = [
            list(row) for row in links.rows
            if _storable([value for value in row if isinstance(value, str)])
        ]
        # Like the edges: only the scenarios whose rows differ are rewritten, so a
        # build after a small change writes a small change, not every row again.
        wanted = {tuple(row): row for row in rows}
        have = {
            tuple(row)
            for row in self.connection.execute(
                "SELECT scenario, line, keyword, text, status, detail_json FROM step_results"
            ).fetchall()
        }
        changed = {row[0] for row in have.symmetric_difference(wanted)}
        if not changed:
            return
        if len(changed) * 2 > len({row[0] for row in have} | {row[0] for row in wanted}):
            self.connection.execute("DELETE FROM step_results")
            self._insert_rows("step_results", [wanted[key] for key in sorted(wanted, key=_row_order)])
            return
        for fragment, params in self._in_lists(sorted(changed)):
            self.connection.execute(f"DELETE FROM step_results WHERE scenario IN {fragment}", params)
        self._insert_rows(
            "step_results",
            [wanted[key] for key in sorted(wanted, key=_row_order) if key[0] in changed],
        )

    def _replace_derived_edges(self, edge_type: str, edges, label: str) -> None:
        """Bring the rows of one derived edge type to the derived set, writing only the change.

        Like the doc edges the set is derived for the whole snapshot, so no file
        owns a row. After `_upsert_file_rows` the rows left are those whose two
        ends were untouched; what differs from the derived set is removed or
        added. The result is the derived set exactly, as after a full rebuild,
        but an unrelated change writes nothing, and the added rows go in as
        batches (DuckDB inserts one row at a time at about 12 ms under load).
        """
        wanted: dict[tuple[Any, ...], list[Any]] = {}
        for edge in edges:
            row = [
                edge.src, edge.dst, edge.type, edge.resolved, edge.confidence,
                edge.pass_name, edge.span_start, edge.span_end, _json(edge.props),
            ]
            if not _storable(row):
                _LOG.warning("%s: edge not stored (a value is not valid text)", label)
                continue
            wanted[tuple(row)] = row
        have = {
            tuple(row)
            for row in self.connection.execute(
                "SELECT src, dst, type, resolved, confidence, pass_name, span_start, "
                "span_end, props_json FROM edges WHERE type = ?",
                [edge_type],
            ).fetchall()
        }
        stale = have - set(wanted)
        if len(stale) * 2 > len(have):
            self.connection.execute("DELETE FROM edges WHERE type = ?", [edge_type])
            have = set()
        else:
            self._delete_edge_pairs(edge_type, sorted({(r[0], r[1]) for r in stale}))
            have -= stale
        self._insert_rows("edges", [wanted[key] for key in sorted(wanted, key=lambda k: (k[0], k[1])) if key not in have])

    def _delete_edge_pairs(self, edge_type: str, pairs: list[tuple[str, str]]) -> None:
        """Delete the rows of one edge type between these (src, dst) pairs, as text on DuckDB."""
        if self.backend == DUCK:
            for start in range(0, len(pairs), 500):
                values = ", ".join(
                    f"({_sql_literal(src)}, {_sql_literal(dst)})"
                    for src, dst in pairs[start:start + 500]
                )
                self.connection.execute(
                    f"DELETE FROM edges WHERE type = {_sql_literal(edge_type)} AND (src, dst) IN "
                    f"(SELECT * FROM (VALUES {values}) AS gone(src, dst))"
                )
            return
        for src, dst in pairs:
            self.connection.execute(
                "DELETE FROM edges WHERE type = ? AND src = ? AND dst = ?",
                [edge_type, src, dst],
            )

    def _insert_rows(self, table: str, rows: list[list[Any]]) -> None:
        """Insert rows into any table, many to a statement.

        DuckDB binds a parameter per value at about 30 ms per row (measured in
        #561: 1,491 edge rows took 69 s as one statement per row, 0.2 s as text
        batches), so its rows go in as SQL text, at most `_BATCH_ROWS` rows and
        `_BATCH_CHARS` characters to a statement (`facts_json` can be large).
        Every value of a text row passes `_sql_literal`. A row `_text_safe`
        refuses (a NUL, a lone surrogate, a float that is not finite, an integer
        beyond 64 bits, any type but str, int, float, bool or None) is bound as
        parameters on its own, after the batch before it, so what could be stored
        before still can be and what failed before fails with the same error.
        SQLite binds fast and keeps parameters, up to `_SQLITE_PARAMS` values to
        a statement (under its limit of 999).
        """
        if self.backend != DUCK:
            start = 0
            while start < len(rows):
                width = max(len(rows[start]), 1)
                part = rows[start:start + max(_SQLITE_PARAMS // width, 1)]
                marks = "(" + ", ".join("?" for _ in range(width)) + ")"
                self.connection.execute(
                    f"INSERT INTO {table} VALUES " + ", ".join(marks for _ in part),
                    [value for row in part for value in row],
                )
                start += len(part)
            return
        batch: list[str] = []
        size = 0

        def flush() -> None:
            nonlocal size
            if batch:
                self.connection.execute(f"INSERT INTO {table} VALUES " + ", ".join(batch))
                batch.clear()
                size = 0

        for row in rows:
            if all(_text_safe(value) for value in row):
                text = "(" + ", ".join(_sql_literal(value) for value in row) + ")"
                if batch and (len(batch) >= _BATCH_ROWS or size + len(text) > _BATCH_CHARS):
                    flush()
                batch.append(text)
                size += len(text)
            else:
                flush()
                marks = ", ".join("?" for _ in row)
                self.connection.execute(f"INSERT INTO {table} VALUES ({marks})", list(row))
        flush()

    def _in_lists(self, values: list[str]) -> list[tuple[str, list[str]]]:
        """Split values into `(fragment, params)` pieces for `col IN fragment`.

        DuckDB gets SQL text, `_BATCH_ROWS` values to a piece; a value that is
        not `_text_safe` gets a piece of its own with a bound parameter. SQLite
        gets placeholders, `_SQLITE_PARAMS // 2` values to a piece (a caller may
        use the piece twice).
        """
        pieces: list[tuple[str, list[str]]] = []
        if self.backend == DUCK:
            safe = [value for value in values if _text_safe(value)]
            for value in values:
                if not _text_safe(value):
                    pieces.append(("(?)", [value]))
            for start in range(0, len(safe), _BATCH_ROWS):
                literals = ", ".join(_sql_literal(v) for v in safe[start:start + _BATCH_ROWS])
                pieces.append((f"({literals})", []))
            return pieces
        step = _SQLITE_PARAMS // 2
        for start in range(0, len(values), step):
            part = values[start:start + step]
            pieces.append(("(" + ", ".join("?" for _ in part) + ")", part))
        return pieces

    def _delete_where_in(self, table: str, columns: tuple[str, ...], values: list[str]) -> None:
        """`DELETE FROM table WHERE col IN (values) [OR col2 IN (values)]`, in batches."""
        for fragment, params in self._in_lists(values):
            condition = " OR ".join(f"{column} IN {fragment}" for column in columns)
            self.connection.execute(
                f"DELETE FROM {table} WHERE {condition}", params * len(columns)
            )

    def _write_snapshot(
        self,
        extracted: ExtractedGraph,
        prior: dict[str, str] | None = None,
    ) -> None:
        snapshot_id = f"{extracted.service}:{extracted.git_sha}"
        self.connection.execute("DELETE FROM snapshots")
        self.connection.execute(
            "INSERT INTO snapshots VALUES (?, ?, ?)",
            (snapshot_id, extracted.git_sha, extracted.mode),
        )
        self.connection.commit()
        self._save_state(extracted, snapshot_id, prior or {})
        self._save_active_marker(extracted, snapshot_id)

    def _report(
        self,
        extracted: ExtractedGraph,
        *,
        snapshot_only: bool = False,
    ):
        from .service import BuildReport

        return BuildReport(
            repo=extracted.repo,
            store_path=self.path,
            backend=self.backend,
            mode=extracted.mode,
            snapshot_id=f"{extracted.service}:{extracted.git_sha}",
            files_indexed=0 if snapshot_only else len(extracted.files),
            nodes_indexed=0 if snapshot_only else len(extracted.nodes),
            edges_indexed=0 if snapshot_only else len(extracted.edges),
            files_changed=() if snapshot_only else tuple(sorted(extracted.files)),
            files_removed=() if snapshot_only else extracted.removed_files,
        )

    def _create_schema(self) -> None:
        ddl = """
            CREATE TABLE IF NOT EXISTS snapshots (
                id VARCHAR PRIMARY KEY,
                git_sha VARCHAR,
                mode VARCHAR
            );
            CREATE TABLE IF NOT EXISTS files (
                path VARCHAR PRIMARY KEY,
                lang VARCHAR,
                facts_json VARCHAR
            );
            CREATE TABLE IF NOT EXISTS nodes (
                id VARCHAR PRIMARY KEY,
                name VARCHAR,
                type VARCHAR,
                service VARCHAR,
                lang VARCHAR,
                file VARCHAR,
                span_start INTEGER,
                span_end INTEGER,
                props_json VARCHAR
            );
            CREATE TABLE IF NOT EXISTS edges (
                src VARCHAR,
                dst VARCHAR,
                type VARCHAR,
                resolved VARCHAR,
                confidence DOUBLE,
                pass_name VARCHAR,
                span_start INTEGER,
                span_end INTEGER,
                props_json VARCHAR
            );
            CREATE TABLE IF NOT EXISTS declared_features (
                norm VARCHAR PRIMARY KEY,
                name VARCHAR,
                paths_json VARCHAR
            );
            CREATE TABLE IF NOT EXISTS step_results (
                scenario VARCHAR,
                line INTEGER,
                keyword VARCHAR,
                text VARCHAR,
                status VARCHAR,
                detail_json VARCHAR
            );
            CREATE TABLE IF NOT EXISTS cochange (
                src VARCHAR,
                dst VARCHAR,
                count INTEGER
            );
            CREATE TABLE IF NOT EXISTS file_history (
                path VARCHAR PRIMARY KEY,
                last_commit VARCHAR,
                last_date VARCHAR
            );
        """
        if self.backend == SQLITE:
            self.connection.executescript(ddl)
        else:
            for statement in ddl.split(";"):
                if statement.strip():
                    self.connection.execute(statement)

    def _has_rows(self) -> bool:
        return self.connection.execute("SELECT 1 FROM files LIMIT 1").fetchone() is not None

    def _load_file_rows(self) -> dict[str, str]:
        return {
            row[0]: row[1]
            for row in self.connection.execute("SELECT path, facts_json FROM files").fetchall()
        }

    def _upsert_file_rows(self, extracted: ExtractedGraph, prior: dict[str, str]) -> None:
        """Replace the partition of every removed and every changed file.

        Each file's old partition goes before its new rows come in, and that
        order shapes the result: the delete of file B also removes the edges to
        B's node ids that file A inserted earlier in the same build, and a node
        another file inserted with the same id or `file`. The rows are therefore
        planned in memory in that order (`_PendingRows` drops what a later
        delete removes) and written afterwards in batches. The old rows come
        out of the store by the union of the ids the per-file deletes would
        have used, as batched `IN` deletes; a full rebuild has just emptied the
        tables and looks nothing up.

        File facts are the ownership boundary of an incremental update. The old
        symbols, both generated file nodes and every edge touching the
        partition go before the new facts come in; deleting only the new ids
        would leave stale nodes after a rename or replacement edit.
        """
        service = extracted.service
        order = [*extracted.removed_files, *sorted(extracted.files)]
        if not order:
            return
        full = extracted.full_rebuild
        stored_nodes: dict[str, list[str]] = {}
        if not full:
            for fragment, params in self._in_lists(sorted(set(order))):
                for node_id, file in self.connection.execute(
                    f"SELECT id, file FROM nodes WHERE file IN {fragment}", params
                ).fetchall():
                    stored_nodes.setdefault(file, []).append(node_id)
        pending = _PendingRows()
        gone: set[str] = set()  # node ids taken out of the stored nodes so far
        edge_ids: set[str] = set()  # ids whose stored edges are deleted
        file_rows: list[list[Any]] = []

        def drop_partition(relative: str) -> None:
            ids: set[str] = set()
            raw = prior.get(relative)
            if raw is not None:
                facts = json.loads(raw)
                ids.update(node["id"] for node in facts.get("nodes", []))
                if facts.get("file_id"):
                    ids.add(facts["file_id"])
            ids.update(i for i in stored_nodes.get(relative, ()) if i not in gone)
            ids.update(pending.node_ids_of_file(relative))
            ids.add(f"file:{service}/{relative}")
            gone.update(ids)
            edge_ids.update(ids)
            for node_id in ids:
                pending.drop_edges(node_id)
                pending.drop_node(node_id)

        for relative in extracted.removed_files:
            drop_partition(relative)
        for relative in sorted(extracted.files):
            # Replace, rather than merge, the whole file-owned partition.
            drop_partition(relative)
            facts = extracted.files[relative]
            for node in facts.nodes:
                pending.add_node(
                    [
                        node.id,
                        node.name,
                        node.type,
                        node.service,
                        node.lang,
                        node.file,
                        node.span[0] if node.span else None,
                        node.span[1] if node.span else None,
                        _json(_stored_props(node)),
                    ]
                )
            for edge in facts.edges:
                pending.add_edge(
                    [
                        edge.src,
                        edge.dst,
                        edge.type,
                        edge.resolved,
                        edge.confidence,
                        edge.pass_name,
                        edge.span[0] if edge.span else None,
                        edge.span[1] if edge.span else None,
                        _json(edge.props),
                    ]
                )
            file_id = f"file:{service}/{relative}"
            if facts.lang != "text":
                for node_id, node_type in (
                    (file_id, "file"),
                    (facts.file_id, "file"),
                ):
                    gone.add(node_id)
                    pending.drop_node(node_id)
                    pending.add_node(
                        [
                            node_id,
                            relative if node_type == "file" else service,
                            node_type,
                            service,
                            facts.lang,
                            relative,
                            None,
                            None,
                            _json(facts.props),
                        ]
                    )
                for src, dst in (
                    (f"{facts.lang}:{service}", facts.file_id),
                    (f"{facts.lang}:{service}", file_id),
                    (file_id, facts.file_id),
                ):
                    pending.add_edge([src, dst, "CONTAINS", "declared", 1.0, "structure", None, None, "{}"])
                for node in file_children(facts):
                    pending.add_edge(
                        [file_id, node.id, "CONTAINS", "declared", 1.0, "structure", None, None, "{}"]
                    )
            file_rows.append([relative, facts.lang, _json(_facts_dict(facts))])
        if not full:
            self._delete_where_in("edges", ("src", "dst"), sorted(edge_ids))
            self._delete_where_in("nodes", ("id",), sorted(gone))
            self._delete_where_in("files", ("path",), sorted(set(order)))
        self._insert_rows("nodes", pending.node_rows())
        self._insert_rows("edges", pending.edge_rows())
        self._insert_rows("files", file_rows)

    def all_nodes(self) -> list[dict[str, Any]]:
        """Every node row in the current snapshot, ordered by id.

        Read-only whole-snapshot access for projections that render the graph
        rather than look one value up. The existing ``query`` kinds stay the only
        path for targeted lookups; this exists so a tree view does not have to
        issue one query per node.
        """
        return self._query_nodes(
            "SELECT * FROM nodes WHERE type <> 'step' ORDER BY id", []
        )

    def all_edges(self) -> list[dict[str, Any]]:
        """Every edge row but the derived coverage edges, ordered for determinism.

        The whole-snapshot readers (the graph view) were written for the edges
        that exist without the tests and step passes and must give the same
        answer with them: no TESTED_BY, no STEP_DEFINED_BY, and no step nodes
        (see `all_nodes`). `neighbors`, `tests`, `untested` and `feature-map`
        show them.
        """
        return self._query_edges(
            f"SELECT * FROM edges WHERE {_NOT_DERIVED} "
            "ORDER BY src, dst, type, resolved, pass_name",
            [],
        )

    def latest_snapshot(self) -> dict[str, Any]:
        """The current snapshot's id, git sha and extraction mode."""
        row = self.connection.execute(
            "SELECT id, git_sha, mode FROM snapshots ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return {"id": None, "git_sha": None, "mode": None}
        return {"id": row[0], "git_sha": row[1], "mode": row[2]}

    def query(self, kind: str, value: str) -> Any:
        if kind == "definition":
            return self._query_nodes(
                "SELECT * FROM nodes WHERE (name = ? AND type IN "
                "('function', 'class', 'feature', 'scenario')) "
                "OR (id = ? AND type IN ('feature', 'scenario')) ORDER BY id",
                [value, value],
            )
        if kind == "references":
            targets = {value}
            bare_name = _stable_symbol_name(value)
            if bare_name:
                targets.add(bare_name)
            placeholders = ", ".join("?" for _ in targets)
            return self._query_edges(
                f"SELECT * FROM edges WHERE (src IN ({placeholders}) OR dst IN ({placeholders})) "
                f"AND type IN ('CALLS', 'DEPENDS_ON') AND {_NOT_ENDPOINT_EDGE} "
                "ORDER BY src, dst, pass_name",
                [*sorted(targets), *sorted(targets)],
            )
        if kind == "imports":
            return self._query_edges(
                "SELECT * FROM edges WHERE src = ? AND type = 'DEPENDS_ON' ORDER BY dst",
                [value],
            )
        if kind == "neighbors":
            # A derived edge shows on the node it starts at, not on the one it
            # points to: that node's neighbors are as they were.
            endpoint_clause = "" if value.startswith("route:") else f" AND {_NOT_ENDPOINT_EDGE}"
            return self._query_edges(
                f"SELECT * FROM edges WHERE (src = ? OR dst = ?) "
                f"AND ({_NOT_DERIVED} OR src = ?){endpoint_clause} ORDER BY src, dst, type",
                [value, value, value],
            )
        if kind == "cochange":
            return self._cochange(value)
        if kind == "orphans":
            return self._orphans()
        if kind == "documentation":
            return self._documentation(value)
        if kind == "decision":
            return self._decision(value)
        if kind == "feature-map":
            return self._feature_map(value)
        if kind == "tests":
            return self._tests(value)
        if kind == "untested":
            return self._untested()
        raise ValueError(f"unsupported graph query kind: {kind}")

    def record_history(self, history: History) -> None:
        """Rewrite the derived history rows: pair weights and last changes.

        History is repository-wide, not file-partitioned, so it is replaced
        whole on every build instead of patched per changed file. Commits
        themselves are never stored — only what the queries need.
        """

        self._create_schema()
        self.connection.execute("DELETE FROM cochange")
        self.connection.execute("DELETE FROM file_history")
        self._insert_rows(
            "cochange",
            [
                [storable_path(src), storable_path(dst), count]
                for (src, dst), count in sorted(history.pairs.items())
            ],
        )
        self._insert_rows(
            "file_history",
            [
                [storable_path(path), sha, date]
                for path, (sha, date) in sorted(history.last_changed.items())
            ],
        )
        self.connection.commit()

    def _history_rows(self) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, int]]]:
        """History tables, or a GraphError.

        An empty answer and an absent answer are different facts: without
        history nothing can be called isolated, so this fails loudly rather
        than reporting every file as an orphan.
        """

        from .service import GraphError

        try:
            changes = self.connection.execute(
                "SELECT path, last_commit, last_date FROM file_history"
            ).fetchall()
            pairs = self.connection.execute("SELECT src, dst, count FROM cochange").fetchall()
        except Exception as exc:  # duckdb CatalogException / sqlite no such table
            raise GraphError(
                f"this snapshot has no co-change history ({exc}); "
                "run `apipe graph build --repo <repo>` to record it"
            ) from exc
        if not changes:
            raise GraphError(
                "this snapshot has no git history; "
                "run `apipe graph build --repo <repo>` inside a git repository"
            )
        return list(changes), list(pairs)

    def _cochange(self, value: str) -> list[dict[str, Any]]:
        _, pairs = self._history_rows()
        rows = [
            {"src": src, "dst": dst, "count": count}
            for src, dst, count in sorted(pairs, key=lambda row: (-row[2], row[0], row[1]))
        ]
        if value:
            rows = [row for row in rows if value in (row["src"], row["dst"])]
        return rows

    def _orphans(self) -> list[dict[str, Any]]:
        changes, pairs = self._history_rows()
        return adjudication_queue(
            nodes=self._query_nodes(
                f"SELECT * FROM nodes WHERE type NOT IN ('step', '{ENDPOINT}')", []
            ),
            edges=self._query_edges(
                f"SELECT * FROM edges WHERE {_NOT_DERIVED} AND {_NOT_ENDPOINT_EDGE}", []
            ),
            last_changed={path: (sha, date) for path, sha, date in changes},
            pairs=((src, dst) for src, dst, _ in pairs),
        )

    def all_facts(self) -> dict[str, list[dict[str, Any]]]:
        """One decoded read of both tables, for whole-graph consumers.

        Without the derived edges and step nodes, like `all_edges`: the closure
        was written for the other edges and must not reach a test or a scenario
        through a coverage link.
        """
        return {
            "nodes": self._query_nodes(
                "SELECT * FROM nodes WHERE type <> 'step' ORDER BY id", []
            ),
            "edges": self._query_edges(
                f"SELECT * FROM edges WHERE {_NOT_DERIVED} ORDER BY src, dst, type, pass_name",
                [],
            ),
        }

    def _markdown_nodes(self) -> list[dict[str, Any]]:
        """Every indexed markdown file node, one row per file path.

        A file carries two node rows by design (`file:<service>/<path>` and
        `<lang>:<service>/<path>`), so the same file arrives twice. Keying on
        the path reports it once, keeping the `markdown:` id that the
        DOCUMENTED_BY / RATIONALE_FOR / SUPERSEDES edges use.
        """
        by_path: dict[str, dict[str, Any]] = {}
        for row in self._query_nodes(
            "SELECT * FROM nodes WHERE lang = 'markdown' AND file IS NOT NULL ORDER BY id",
            [],
        ):
            if not row["file"]:
                continue
            existing = by_path.get(row["file"])
            if existing is None or row["id"].startswith("markdown:"):
                by_path[row["file"]] = row
        return list(by_path.values())

    def _record_payload(self, row: dict[str, Any]) -> dict[str, Any]:
        """A decision record as the queries report it: path, body, status."""
        return {
            "node": row["id"],
            "path": row["file"],
            "key": row["props"].get("key"),
            "status": row["props"].get("status"),
            "scope": row["props"].get("scope"),
            "supersedes": row["props"].get("supersedes"),
            "decided_by": row["props"].get("decided_by"),
            "decided_at": row["props"].get("decided_at"),
            "decision": row["props"].get("decision", ""),
        }

    def _decision_records(self) -> list[dict[str, Any]]:
        return [
            self._record_payload(row)
            for row in self._markdown_nodes()
            if row["props"].get("key")
        ]

    def _documentation(self, value: str) -> dict[str, Any]:
        """The doc chain and governing decisions for one node.

        The chain is rebuilt from the snapshot's own markdown list rather than
        from the stored DOCUMENTED_BY edges, so a query answers the question
        even for a snapshot built before those edges existed.
        """
        markdown = self._markdown_nodes()
        indexed = {row["file"] for row in markdown}
        relative = _relative_for(self.connection, value)
        documents = doc_chain(relative, indexed.__contains__) if relative else []
        return documentation_result(
            value,
            relative or "",
            documents,
            {row["file"]: row["props"] for row in markdown},
            self._decision_records(),
        )

    def _feature_map(self, value: str) -> dict[str, Any]:
        """What belongs to a feature: scenarios, docs and governing decisions.

        Docs and decisions come from the `documentation` logic applied to the
        feature's own file and to the declared `paths` (a path may be a
        directory, so it is used as written). Each scenario lists the step
        definitions its steps match and the steps that gave no link
        (unmatched, ambiguous, unknown); the feature lists the code those step
        definitions call (`TESTED_BY`). `code` says what is linked and what
        is not, so an empty list is not read as "no code".
        """
        # An argument that is not valid text (a command-line byte that does not
        # decode leaves a lone surrogate) is shown with the escape written out:
        # a surrogate cannot be printed as UTF-8 or read back as JSON text.
        value = value.encode("utf-8", "backslashreplace").decode("utf-8")
        features = self._query_nodes(
            "SELECT * FROM nodes WHERE type = 'feature' ORDER BY id", []
        )
        how, matched, candidates = match_features(value, features)
        declared = self._declared_paths()
        markdown = self._markdown_nodes()
        indexed = {row["file"] for row in markdown}
        doc_props = {row["file"]: row["props"] for row in markdown}
        records = self._decision_records()
        all_paths = [r[0] for r in self.connection.execute("SELECT path FROM files").fetchall()]
        entries = []
        for node in matched:
            if node["lang"] == "manifest":
                sources = []
            else:
                sources = [node["file"]]
            for path in declared.get(normalise_feature_name(node["name"]), []):
                if path not in sources:
                    sources.append(path)
            documents: dict[str, dict[str, Any]] = {}
            decisions: dict[str, dict[str, Any]] = {}
            for source in sources:
                # A directory heads its own subtree: walk up from inside it.
                inside = any(p.startswith(source + "/") for p in all_paths)
                start = f"{source}/_" if inside else source
                for path in doc_chain(start, indexed.__contains__):
                    entry = documents.setdefault(
                        path, {**doc_summary(path, doc_props.get(path, {})), "via": []}
                    )
                    entry["via"].append(source)
                for record in select_records(source, records):
                    entry = decisions.setdefault(record["node"], {**record, "via": []})
                    entry["via"].append(source)
            scenarios, scenarios_total = self._feature_scenarios(node["id"])
            cut: dict[str, Any] = {}
            if scenarios_total > len(scenarios):
                cut["scenarios"] = {"total": scenarios_total, "loaded": len(scenarios)}
            code = self._step_links(scenarios, cut)
            # The declared paths come once, as `paths`, a list that can be cut.
            props = {k: v for k, v in node["props"].items() if k != "paths"}
            entries.append({
                "feature": {**node, "props": props},
                "paths": declared.get(normalise_feature_name(node["name"]), []),
                "scenarios": scenarios,
                "code": code,
                "documents": list(documents.values()),
                "decisions": list(decisions.values()),
                **({"limits": cut} if cut else {}),
            })
        return bound_result(
            {
                "query": value,
                "match": how,
                "features": entries,
                "candidates": candidates,
                "code": self._code_summary(),
                "caveat": CAVEAT,
            },
            DEFAULT_MAX_BYTES,
        )

    def _code_summary(self) -> dict[str, Any]:
        rows = self._query_nodes("SELECT * FROM nodes WHERE type = 'step'", [])
        note = self._linking_note()
        if not rows:
            none = (
                "no step definition was found in this snapshot, so no step is matched "
                "and the unmatched, ambiguous and unknown lists are empty"
            )
            note = f"{note}; {none}" if note else none
        return code_summary(
            len(rows),
            sum(1 for r in rows if not r["props"].get("evaluated")),
            TESTED_BY_CAVEAT,
            note,
        )

    def _feature_scenarios(self, feature_id: str) -> tuple[list[dict[str, Any]], int]:
        """At most `MAX_SCENARIOS` scenarios of a feature, in file order, and the total."""
        where = (
            "FROM edges e JOIN nodes n ON n.id = e.dst "
            "WHERE e.src = ? AND e.type = 'CONTAINS' AND n.type = 'scenario'"
        )
        total = int(self.connection.execute(f"SELECT COUNT(*) {where}", [feature_id]).fetchone()[0])
        has_span = "n.span_start IS NOT NULL AND n.span_end IS NOT NULL"
        rows = self.connection.execute(
            "SELECT n.id, n.name, n.file, n.span_start, n.span_end, n.props_json, "
            "e.type, e.resolved, e.confidence, e.pass_name "
            f"{where} ORDER BY CASE WHEN {has_span} THEN n.span_start ELSE 0 END, "
            f"CASE WHEN {has_span} THEN n.span_end ELSE 0 END, n.id LIMIT {MAX_SCENARIOS}",
            [feature_id],
        ).fetchall()
        scenarios = []
        for sid, name, file, start, end, props_json, etype, resolved, confidence, pass_name in rows:
            span = [start, end] if start is not None and end is not None else None
            scenarios.append({
                "id": sid, "name": name, "file": file, "span": span,
                "tags": json.loads(props_json).get("tags", []),
                "edge": {
                    "type": etype, "resolved": resolved,
                    "confidence": confidence, "pass_name": pass_name,
                },
            })
        return scenarios, total

    def _step_links(
        self, scenarios: list[dict[str, Any]], cut: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Fill each scenario row with its step definitions and unlinked steps.

        At most `MAX_STEP_ROWS` unlinked-step rows are read (by scenario, line);
        a cut is recorded in `cut["step_results"]`.

        Returns the code of these scenarios: the functions and classes their
        step definitions call, one row each, with the definitions they are
        reached through.
        """
        for scenario in scenarios:
            for name in ("step_definitions", "unmatched", "ambiguous", "unknown"):
                scenario[name] = []
        ids = [s["id"] for s in scenarios]
        if not ids:
            return []
        by_scenario: dict[str, list[dict[str, Any]]] = {}
        for fragment, params in self._in_lists(ids):
            for edge in self._query_edges(
                f"SELECT * FROM edges WHERE type = ? AND src IN {fragment} ORDER BY src, dst",
                [STEP_DEFINED_BY, *params],
            ):
                by_scenario.setdefault(edge["src"], []).append(edge)
        definitions = self._nodes_by_id(sorted({e["dst"] for es in by_scenario.values() for e in es}))
        for scenario in scenarios:
            for edge in by_scenario.get(scenario["id"], []):
                node = definitions.get(edge["dst"])
                if node is None:
                    continue
                scenario["step_definitions"].append({
                    "id": node["id"], "name": node["name"], "type": "step",
                    "file": node["file"], "span": node["span"],
                    "keyword": node["props"].get("keyword"),
                    "kind": node["props"].get("kind"),
                    "lines": edge["props"].get("lines", []),
                    "confidence": edge["confidence"],
                })
            scenario["step_definitions"].sort(
                key=lambda d: ((d["lines"] or [0])[0], d["id"])
            )
        try:
            results = []
            results_total = 0
            for fragment, params in self._in_lists(ids):
                results_total += int(self.connection.execute(
                    f"SELECT COUNT(*) FROM step_results WHERE scenario IN {fragment}", params
                ).fetchone()[0])
                room = MAX_STEP_ROWS - len(results)
                if room > 0:
                    results.extend(self.connection.execute(
                        "SELECT scenario, line, keyword, text, status, detail_json "
                        f"FROM step_results WHERE scenario IN {fragment} "
                        f"ORDER BY scenario, line, status LIMIT {room}",
                        params,
                    ).fetchall())
            if cut is not None and results_total > len(results):
                cut["step_results"] = {"total": results_total, "loaded": len(results)}
        except Exception:  # a snapshot built before step definitions were read
            results = []
        row_of = {s["id"]: s for s in scenarios}
        for scenario_id, line, keyword, text, status, detail in results:
            info = json.loads(detail)
            candidates = info.get("candidates", [])
            row: dict[str, Any] = {"line": line, "keyword": keyword, "name": text}
            if status != "unmatched":
                row["candidates"] = candidates[:MAX_LISTED]
                row["candidates_total"] = max(int(info.get("total", 0)), len(candidates))
            if info.get("reason"):
                row["reason"] = info["reason"]
            if status in row_of[scenario_id]:
                row_of[scenario_id][status].append(row)
        step_ids = sorted({d["id"] for s in scenarios for d in s["step_definitions"]})
        via: dict[str, list[str]] = {}
        for fragment, params in self._in_lists(step_ids):
            for edge in self._query_edges(
                f"SELECT * FROM edges WHERE type = ? AND dst IN {fragment} ORDER BY src, dst",
                [TESTED_BY, *params],
            ):
                via.setdefault(edge["src"], []).append(edge["dst"])
        code = []
        for node in self._nodes_by_id(sorted(via)).values():
            steps = sorted(set(via[node["id"]]))
            code.append({
                "id": node["id"], "name": node["name"], "type": node["type"],
                "file": node["file"], "span": node["span"],
                "steps": steps[:MAX_LISTED], "steps_total": len(steps),
            })
        code.sort(key=lambda c: (c["file"] or "", (c["span"] or [0])[0], c["id"]))
        return code

    def _nodes_by_id(self, ids: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for fragment, params in self._in_lists(ids):
            for row in self._query_nodes(f"SELECT * FROM nodes WHERE id IN {fragment}", params):
                out[row["id"]] = row
        return out

    def _scenarios_of_steps(self, step_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        """The scenarios linked to each step definition, by definition id."""
        edges: dict[str, list[dict[str, Any]]] = {}
        for fragment, params in self._in_lists(step_ids):
            for edge in self._query_edges(
                f"SELECT * FROM edges WHERE type = ? AND dst IN {fragment} ORDER BY dst, src",
                [STEP_DEFINED_BY, *params],
            ):
                edges.setdefault(edge["dst"], []).append(edge)
        scenarios = self._nodes_by_id(sorted({e["src"] for es in edges.values() for e in es}))
        out: dict[str, list[dict[str, Any]]] = {}
        for step_id, rows in edges.items():
            listed = [
                {
                    "id": scenarios[e["src"]]["id"], "name": scenarios[e["src"]]["name"],
                    "file": scenarios[e["src"]]["file"], "span": scenarios[e["src"]]["span"],
                    "lines": e["props"].get("lines", []),
                }
                for e in rows if e["src"] in scenarios
            ]
            listed.sort(key=lambda r: (r["file"] or "", (r["span"] or [0])[0], r["id"]))
            out[step_id] = listed
        return out

    def _linking_note(self) -> str | None:
        """Why an empty answer may mean nothing was read, or None."""
        if self.latest_snapshot().get("mode") == "tier-a":
            return None
        return (
            "this snapshot was built without tree-sitter: no function or class is "
            "extracted and no call or import binding is read, so no test link can "
            "exist; an empty answer here does not mean the code is untested"
        )

    def _tests(self, value: str) -> dict[str, Any]:
        """The tests linked to each function or class with this name or node id."""
        # See `_feature_map`: an argument that is not valid text keeps its escape.
        value = value.encode("utf-8", "backslashreplace").decode("utf-8")
        symbols = self._query_nodes(
            "SELECT * FROM nodes WHERE type IN ('function', 'class') "
            "AND (name = ? OR id = ?) ORDER BY file, id",
            [value, value],
        )
        edges: dict[str, list[dict[str, Any]]] = {}
        wanted = {row["id"] for row in symbols}
        for edge in self._query_edges(
            "SELECT * FROM edges WHERE type = ? ORDER BY src, dst", [TESTED_BY]
        ):
            if edge["src"] in wanted:
                edges.setdefault(edge["src"], []).append(edge)
        targets = sorted({e["dst"] for rows in edges.values() for e in rows})
        by_id = self._nodes_by_id(targets)
        linked = self._scenarios_of_steps([t for t in targets if by_id.get(t, {}).get("type") == "step"])
        entries = []
        for row in symbols:
            tests = []
            for edge in edges.get(row["id"], []):
                target = by_id.get(edge["dst"])
                if target is None:
                    continue
                entry = {
                    "id": target["id"], "name": target["name"], "type": target["type"],
                    "file": target["file"], "span": target["span"],
                    "edge": {
                        "type": edge["type"], "resolved": edge["resolved"],
                        "confidence": edge["confidence"], "pass_name": edge["pass_name"],
                        "span": edge["span"], "props": edge["props"],
                    },
                }
                if target["type"] == "step":
                    # A step definition is a test of the code it calls; the
                    # scenarios that use it say which behaviour that is.
                    scenarios = linked.get(target["id"], [])
                    entry["scenarios"] = scenarios[:MAX_LISTED]
                    entry["scenarios_total"] = len(scenarios)
                tests.append(entry)
            tests.sort(key=lambda t: (t["file"] or "", t["edge"]["span"] or [0, 0], t["id"]))
            entries.append({
                "id": row["id"], "name": row["name"], "type": row["type"],
                "file": row["file"], "span": row["span"], "tests": tests,
            })
        result = {
            "query": value,
            "match": "exact" if entries else "none",
            "symbols": entries,
            "caveat": TESTED_BY_CAVEAT,
        }
        note = self._linking_note()
        if note:
            result["note"] = note
        return bound_listing(result, "symbols", "tests", DEFAULT_MAX_BYTES)

    def _untested(self) -> dict[str, Any]:
        """Top-level functions and classes outside test files with no TESTED_BY edge."""
        rows = self._query_nodes(
            "SELECT * FROM nodes AS n WHERE n.type IN ('function', 'class') "
            "AND n.file IS NOT NULL AND NOT EXISTS ("
            "SELECT 1 FROM edges AS e WHERE e.type = ? AND e.src = n.id) "
            "ORDER BY n.file, COALESCE(n.span_start, 0), n.id",
            [TESTED_BY],
        )
        # Methods and nested functions cannot be linked, so listing them would
        # report every one as untested: only what a module exports is listed.
        siblings: dict[str, list[tuple[str, list[int] | None]]] = {}
        for row in self._query_nodes(
            "SELECT * FROM nodes WHERE type IN ('function', 'class') AND file IS NOT NULL", []
        ):
            siblings.setdefault(row["file"], []).append((row["id"], row["span"]))
        exported: set[str] = set()
        for items in siblings.values():
            exported |= top_level_ids(items)
        entries = [
            {
                "id": r["id"], "name": r["name"], "type": r["type"],
                "file": r["file"], "span": r["span"],
            }
            for r in rows
            if r["id"] in exported and not is_test_file(r["file"])
        ]
        entries.sort(key=lambda e: (e["file"], (e["span"] or [0])[0], e["id"]))
        result = {
            "query": "",
            "scope": (
                "top-level functions and classes outside test files; methods and "
                "nested functions are not linked and are not listed"
            ),
            "total": len(entries),
            "symbols": entries,
            "caveat": TESTED_BY_CAVEAT,
        }
        note = self._linking_note()
        if note:
            result["note"] = note
        return bound_listing(result, "symbols", None, DEFAULT_MAX_BYTES)

    def _declared_paths(self) -> dict[str, list[str]]:
        try:
            rows = self.connection.execute(
                "SELECT norm, paths_json FROM declared_features"
            ).fetchall()
        except Exception:  # a snapshot built before `features:` existed
            return {}
        return {norm: json.loads(raw) for norm, raw in rows}

    def _decision(self, value: str) -> dict[str, Any]:
        return decision_result(value, self._decision_records())

    def _query_nodes(self, sql: str, params: list[Any]) -> list[dict[str, Any]]:
        rows = self.connection.execute(sql, params).fetchall()
        columns = [
            "id", "name", "type", "service", "lang", "file", "span_start", "span_end", "props_json"
        ]
        return [_decode_node(dict(zip(columns, row))) for row in rows]

    def _query_edges(self, sql: str, params: list[Any]) -> list[dict[str, Any]]:
        rows = self.connection.execute(sql, params).fetchall()
        columns = [
            "src", "dst", "type", "resolved", "confidence", "pass_name", "span_start", "span_end", "props_json"
        ]
        return [_decode_edge(dict(zip(columns, row))) for row in rows]

    def _save_active_marker(self, extracted: ExtractedGraph, snapshot_id: str) -> None:
        marker = {
            "backend": self.backend,
            "mode": extracted.mode,
            "store": str(self.path),
            "snapshot_id": snapshot_id,
        }
        _active_marker_path(self.path).write_text(
            json.dumps(marker, sort_keys=True),
            encoding="utf-8",
        )

    def _save_state(
        self,
        extracted: ExtractedGraph,
        snapshot_id: str,
        prior: dict[str, str] | None = None,
    ) -> None:
        state_path = _state_path(self.path)
        merged: dict[str, Any] = {}
        for path, raw in (prior or {}).items():
            if path not in extracted.files and path not in extracted.removed_files:
                merged[path] = json.loads(raw)
        for path, facts in extracted.files.items():
            merged[path] = _facts_dict(facts)
        state_path.write_text(
            json.dumps(
                {
                    "git_sha": extracted.git_sha,
                    "repo_root": str(extracted.repo.resolve()),
                    "snapshot_id": snapshot_id,
                    "files": {path: merged[path] for path in sorted(merged)},
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )


def duckdb_available() -> bool:
    try:
        importlib.import_module("duckdb")
        return True
    except ImportError:
        return False


def load_state(store_path: Path) -> tuple[dict[str, FileFacts], str | None, str | None]:
    state_path = _state_path(Path(store_path))
    if not state_path.exists():
        return {}, None, None
    data = json.loads(state_path.read_text(encoding="utf-8"))
    facts: dict[str, FileFacts] = {}
    for path, raw in data.get("files", {}).items():
        nodes = tuple(
            GraphNode(
                node["id"], node["name"], node["service"], node["lang"],
                node["type"], node.get("file"), node.get("props", {}), node.get("span")
            )
            for node in raw.get("nodes", [])
        )
        edges = tuple(
            GraphEdge(
                edge["src"], edge["dst"], edge["type"], edge["resolved"],
                edge["confidence"], edge["pass_name"], edge.get("span"), edge.get("props", {})
            )
            for edge in raw.get("edges", [])
        )
        stored = raw.get("bindings")
        facts[path] = FileFacts(
            raw["lang"], raw["file_id"], nodes, edges,
            raw.get("props", {}), raw.get("digest", ""),
            None if stored is None else tuple(stored),
            int(raw.get("version", 0)),
        )
    return facts, data.get("git_sha"), data.get("snapshot_id")


#: What the step matching reads from a scenario's facts. It stays in the facts
#: of the file (``files`` table), not in the node row, so that every reader of
#: the node rows (the graph view, ``neighbors``, ``definition``) shows a
#: scenario as it did before step definitions were read.
_MATCHING_INPUTS = ("background", "examples")


def _stored_props(node: Any) -> dict[str, Any]:
    props = node.props
    if node.type == "scenario" and any(key in props for key in _MATCHING_INPUTS):
        return {k: v for k, v in props.items() if k not in _MATCHING_INPUTS}
    return props


def _facts_dict(facts: FileFacts) -> dict[str, Any]:
    return {
        "lang": facts.lang,
        "file_id": facts.file_id,
        "nodes": [
            {
                "id": node.id,
                "name": node.name,
                "service": node.service,
                "lang": node.lang,
                "type": node.type,
                "file": node.file,
                "props": node.props,
                "span": node.span,
            }
            for node in facts.nodes
        ],
        "edges": [
            {
                "src": edge.src,
                "dst": edge.dst,
                "type": edge.type,
                "resolved": edge.resolved,
                "confidence": edge.confidence,
                "pass_name": edge.pass_name,
                "span": edge.span,
                "props": edge.props,
            }
            for edge in facts.edges
        ],
        "props": facts.props,
        "digest": facts.digest,
        "bindings": None if facts.bindings is None else list(facts.bindings),
        "version": facts.version,
    }


def _relative_for(connection: Any, value: str) -> str | None:
    """The repo-relative path a node id names, or None.

    Accepts a stored node id (`file:`/`markdown:`/`<lang>:` with or without a
    `#symbol` suffix) and a bare repo-relative path, so an agent can ask about
    a symbol it just saw in a query result without a second lookup.
    """
    if not value:
        return None
    if "#" in value:
        value = value.split("#", 1)[0]
    for prefix in ("file:", "markdown:"):
        if value.startswith(prefix):
            value = value[len(prefix) :]
            break
    else:
        for lang in ("python", "typescript", "tsx", "javascript", "gherkin"):
            head = f"{lang}:"
            if value.startswith(head):
                value = value[len(head) :]
                break
    # Prefer the value as stored. Fall back to dropping the `<service>/`
    # node-id segment only when a prefix was stripped — a bare repo-relative
    # path may legitimately contain slashes (src/feature/deep/inner.py).
    if "/" in value and not value.startswith("/"):
        candidate = value
        row = connection.execute("SELECT path FROM files WHERE path = ?", [candidate]).fetchone()
        if row is not None:
            return row[0]
        known = connection.execute("SELECT file FROM nodes WHERE file = ? LIMIT 1", [candidate]).fetchone()
        if known is not None:
            return known[0]
        value = value.split("/", 1)[1]
    row = connection.execute(
        "SELECT path FROM files WHERE path = ?", [value]
    ).fetchone()
    if row is not None:
        return row[0]
    known = connection.execute(
        "SELECT file FROM nodes WHERE file = ? LIMIT 1", [value]
    ).fetchone()
    return known[0] if known is not None else None


def _stable_symbol_name(value: str) -> str | None:
    """Return the raw extraction target for a stable node ID.

    Syntactic calls currently retain their source spelling as evidence. A
    query by stable ID must also find those raw-name edges, while callers can
    still see exactly what the parser observed.
    """
    if "#" not in value:
        return None
    symbol_path = value.split("#", 1)[1]
    # TypeScript overload discriminators are graph-only; strip them before
    # comparing against the parser's raw call target.
    symbol_path = symbol_path.split("@", 1)[0]
    return symbol_path.rsplit(".", 1)[-1] or None


class _PendingRows:
    """Node and edge rows of one build, before they are written.

    `drop_node` and `drop_edges` do in memory what the per-file `DELETE` of a
    later file did to rows an earlier file had just inserted.
    """

    def __init__(self) -> None:
        self._nodes: list[list[Any] | None] = []
        self._edges: list[list[Any] | None] = []
        self._node_at: dict[str, list[int]] = {}
        self._edge_at: dict[str, list[int]] = {}
        self._by_file: dict[str, list[int]] = {}

    def add_node(self, row: list[Any]) -> None:
        self._node_at.setdefault(row[0], []).append(len(self._nodes))
        self._by_file.setdefault(row[5], []).append(len(self._nodes))
        self._nodes.append(row)

    def add_edge(self, row: list[Any]) -> None:
        self._edge_at.setdefault(row[0], []).append(len(self._edges))
        if row[1] != row[0]:
            self._edge_at.setdefault(row[1], []).append(len(self._edges))
        self._edges.append(row)

    def drop_node(self, node_id: str) -> None:
        for index in self._node_at.pop(node_id, ()):
            self._nodes[index] = None

    def drop_edges(self, node_id: str) -> None:
        for index in self._edge_at.pop(node_id, ()):
            self._edges[index] = None

    def node_ids_of_file(self, relative: str) -> list[str]:
        return [
            row[0]
            for index in self._by_file.get(relative, ())
            if (row := self._nodes[index]) is not None
        ]

    def node_rows(self) -> list[list[Any]]:
        return [row for row in self._nodes if row is not None]

    def edge_rows(self) -> list[list[Any]]:
        return [row for row in self._edges if row is not None]


def _row_order(row: tuple[Any, ...]) -> tuple[Any, ...]:
    """The order `step_results` rows are written in: scenario, line, status."""
    return (row[0], row[1], row[4])


def _storable(row: list[Any]) -> bool:
    """False if a text value cannot be stored: not valid UTF-8, or it holds a NUL."""
    for value in row:
        if isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                return False
            if "\x00" in value:
                return False
    return True


def _text_safe(value: Any) -> bool:
    """True when `_sql_literal` writes the value as SQL text the way a bound
    parameter would store it. Exact types only: a subclass or any other type
    (bytes, Decimal, numpy) is bound."""
    kind = type(value)
    if value is None or kind is bool:
        return True
    if kind is str:
        if "\x00" in value:
            return False
        if value.isascii():
            return True
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True
    if kind is int:
        return -(2**63) <= value < 2**63
    if kind is float:
        # `-0.0` as text parses to `0.0` on DuckDB; bound it keeps its sign.
        return math.isfinite(value) and (value != 0.0 or math.copysign(1.0, value) > 0)
    return False


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return repr(value)


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def _decode_node(row: dict[str, Any]) -> dict[str, Any]:
    row["props"] = json.loads(row.pop("props_json"))
    start = row.pop("span_start")
    end = row.pop("span_end")
    row["span"] = [start, end] if start is not None and end is not None else None
    return row


def _decode_edge(row: dict[str, Any]) -> dict[str, Any]:
    row["props"] = json.loads(row.pop("props_json"))
    start = row.pop("span_start")
    end = row.pop("span_end")
    row["span"] = [start, end] if start is not None and end is not None else None
    return row
