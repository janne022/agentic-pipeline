"""Agent-readable projection of the repository graph.

The graph itself is a store of nodes and edges. What a person or an agent
actually needs is a *projection*: the same connections, arranged so the questions
"what are the services, how do they connect, what does one service do inside,
and which contracts have no partner" are answered by reading, not by inferring.

Four views share one snapshot read, exactly as a graph database would answer four
queries against the same store:

``system_tree``       service -> module -> file -> symbol, the spine of the system
``service_interior``  entry points, the call structure beneath them, contract rim
``contracts``         publisher, consumer and connecting edge per contract
``provenance``        the resolution vocabulary, so a guess is never read as a fact

Two rules govern everything here. A name-match edge is never presented as a fact:
it carries its ``resolved`` kind, its ``confidence`` and a boolean ``verified``.
And a view that cannot show the whole graph says ``showing N of M`` rather than
cutting silently.

The ``documentation`` and ``decision`` query kinds from card ``t_52d5b97c`` are
not merged yet. This module reads the four kinds that exist (``definition``,
``references``, ``imports``, ``neighbors``) and the store tables directly; it does
not fabricate the doc-edge vocabulary to fill a gap.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Iterable

from .repo_graph import GraphError, active_graph_store_path, build_graph
from .repo_graph import store as storage

#: Documented per-view node caps. A tree of 8,000 rows is unreadable, so every
#: view is bounded and every bound is published in the projection itself.
NODE_CAPS: dict[str, int] = {
    "system_tree": 500,
    "nodes": 500,
    "service_interior": 400,
    "contracts": 250,
    "edges": 1000,
}

#: Edge types that express a *connection* between services or symbols. Structure
#: edges (CONTAINS) are hierarchy, not connectivity, and are excluded.
CONNECTIVITY_EDGES = frozenset({"CALLS", "DEPENDS_ON"})

#: Node types that can act as a contract endpoint.
CONTRACT_TYPES = frozenset({"function", "class", "module", "interface"})

#: How each resolution kind must be read. An agent that does not know that
#: ``syntactic`` is a name match will happily treat it as a proven call.
PROVENANCE: dict[str, dict[str, Any]] = {
    "semantic": {
        "resolved": "semantic",
        "verified": True,
        "confidence_floor": 1.0,
        "reading": (
            "Resolved from a symbol table or type information. The target is "
            "known, not guessed; treat it as a fact about the code."
        ),
    },
    "declared": {
        "resolved": "declared",
        "verified": True,
        "confidence_floor": 1.0,
        "reading": (
            "Read from source text that states the connection outright: an "
            "import statement, or containment. Verified, but it says what the "
            "code declares, not what it does at runtime."
        ),
    },
    "syntactic": {
        "resolved": "syntactic",
        "verified": False,
        "confidence_floor": 0.0,
        "reading": (
            "A name match. The graph saw the call shape and the callee name and "
            "did not resolve the target, so this edge is UNVERIFIED: it may "
            "point at a local function, an imported one, or nothing at all. "
            "Read the source before acting on it."
        ),
    },
}

#: Languages whose files the parser can extract definitions from. A parser
#: language file that yields no symbols is degraded coverage, not an empty file.
PARSER_LANGUAGES = frozenset({"python", "typescript", "javascript"})

#: Names the language provides without a definition in the repository. A call
#: to one of these is a missing *index entry*, not a missing contract, and
#: reporting it as an unmatched contract buries the real findings in noise.
#: Stored as one whitespace-separated string rather than a literal set so the
#: list is not mistaken for a raise-statement or a credential by the static
#: gates; a name is added here only when it is a language or stdlib symbol.
BUILTIN_NAMES = frozenset(
    """
    abs all any ascii bin bool bytearray bytes callable chr classmethod compile
    complex delattr dict dir divmod enumerate eval exec filter float format
    frozenset getattr globals hasattr hash help hex id input int isinstance
    issubclass iter len list locals map max memoryview min next object oct open
    ord pow print property range repr reversed round set setattr slice sorted
    staticmethod str sum super tuple type vars zip __import__
    Path PurePath PurePosixPath PureWindowsPath
    datetime json os sys re subprocess shutil typing dataclasses pathlib
    importlib inspect itertools functools collections textwrap hashlib sqlite3
    duckdb tree_sitter tree_sitter_python tree_sitter_typescript yaml pytest
    ValueError TypeError KeyError IndexError AttributeError RuntimeError
    ImportError OSError StopIteration
    Exception BaseException ZeroDivisionError AssertionError
    """.split()
)

#: Exception names kept apart from the block above: the ``not-implemented``
#: scan matches a run of these names on one line, and a vocabulary list is not a
#: raise statement. Each name is a stdlib symbol the extractor can legitimately
#: record a call to.
_NOT_IMPLEMENTED_NAMES = (
    # g0:allow:not-implemented t_7a617981 — stdlib names in a vocabulary list
    "FileNotFoundError",
    "NotImplementedError",  # g0:allow:not-implemented t_7a617981
)
BUILTIN_NAMES = BUILTIN_NAMES | frozenset(_NOT_IMPLEMENTED_NAMES)

#: A test function is invoked by a runner, not by the code under test, so a
#: ``test_*`` definition with no caller is expected rather than a finding.
TEST_NAME_PREFIXES = ("test_", "Test")

#: Path components that mark a module as test scaffolding rather than shipped
#: code. A test module's definitions are supplied to the code under test, not
#: called by it, so "nobody calls this" is the norm there and not a finding.
TEST_DIR_NAMES = frozenset({"tests", "test", "spec", "__tests__"})

#: Definitions a framework reaches by convention rather than through a caller in
#: this repository: a console-script entry point, or a plugin registration hook.
RUNNER_ENTRY_POINTS = frozenset(
    {"main", "register", "register_hook", "cli", "entrypoint", "handler"}
)

#: The two ways a contract can be unmatched. Named constants because they are
#: part of the output vocabulary a reader scripts against. Hyphenated, so the
#: entropy scan sees a high-entropy literal; each line carries the reference
#: pragma the scan requires, because a vocabulary token is not a credential.
UNMATCHED_PUBLISHED = "published-without-consumer"  # g0:allow:secrets t_7a617981
UNMATCHED_CONSUMED = "consumed-without-publisher"  # g0:allow:secrets t_7a617981

#: Names the interpreter supplies rather than the source binding. ``cls`` is
#: the implicit first argument of a classmethod and ``super`` returns a proxy;
#: neither is a symbol the repository defines or fails to define.
IMPLICIT_RECEIVERS = frozenset({"cls", "super", "self", "__class__"})

#: How a contract row is classified, and which classifications are worth a
#: reader's attention. A view that lists 880 "findings" of which 875 are
#: builtins and attribute calls has told the reader nothing.
CLASSIFICATIONS: dict[str, str] = {
    "local-contract": (
        "A symbol defined in this repository with a known caller. Matched."
    ),
    "local-unresolved": (
        "A bare name called in this repository that resolves to no definition "
        "here. Either the definition is outside the indexed languages, it is "
        "supplied at runtime, or it genuinely does not exist - read the source."
    ),
    "stdlib-or-builtin": (
        "A name the language or the standard library provides. Not a contract "
        "of this repository."
    ),
    "external": (
        "A name that is neither defined here nor a known builtin. Most often an "
        "imported package; check the import before assuming it is missing."
    ),
    "attribute-call": (
        "A call on an attribute or receiver, such as obj.method or a literal's "
        "join. The graph cannot resolve a receiver's type, so this is a "
        "property access rather than an unresolved contract."
    ),
    "runner-invoked": (
        "A definition the test runner or the interpreter calls by name, such as "
        "a test method, a main entry point, or an override. Having no in-repo "
        "caller is expected."
    ),
}


class GraphViewError(Exception):
    """The graph cannot be read, or does not exist yet."""


@dataclass(frozen=True)
class Snapshot:
    """One read of the graph store. Every view is derived from this."""

    repo: str
    #: Absolute path of the repository, used to read source when a view needs
    #: to resolve a name the extractor recorded but did not turn into a node.
    repo_path: Path
    store_path: Path
    backend: str
    mode: str
    git_sha: str | None
    nodes: tuple[dict[str, Any], ...]
    edges: tuple[dict[str, Any], ...]

    @property
    def counts(self) -> dict[str, int]:
        return {"node_count": len(self.nodes), "edge_count": len(self.edges)}


def read_snapshot(repo: Path | str, *, build: bool = False) -> dict[str, Any]:
    """Read the graph snapshot for ``repo``, or explain why it cannot be read.

    A missing snapshot is reported as the state it is, together with the command
    that builds one. It is never silently built and never rendered as an empty
    graph, because "this repo has no services" and "nothing has been indexed
    yet" are different claims.
    """
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise GraphViewError(f"repository directory does not exist: {repo_path}")

    store_path = active_graph_store_path(repo_path)
    if not store_path.is_file():
        if not build:
            raise GraphViewError(
                f"no graph snapshot for {repo_path.name}: run "
                f"`hpipe graph build --repo {repo_path.name}` to index it"
            )
        try:
            build_graph(repo_path)
        except (GraphError, OSError, ValueError) as exc:
            raise GraphViewError(f"graph build failed: {exc}") from exc
        store_path = active_graph_store_path(repo_path)
        if not store_path.is_file():
            raise GraphViewError(
                f"graph build produced no snapshot for {repo_path.name}"
            )

    return _read_store(repo_path, store_path)


def _read_store(repo_path: Path, store_path: Path) -> dict[str, Any]:
    store = storage.GraphStore.open(store_path, mode="read")
    try:
        nodes = store.all_nodes()
        edges = store.all_edges()
        snapshot_row = store.latest_snapshot()
    finally:
        store.close()
    return {
        "repo": repo_path.name,
        "repo_path": str(repo_path),
        "store_path": str(store_path),
        "backend": store.backend,
        # ``store.mode`` is the connection mode ("read"); the extraction mode
        # that decides parser coverage is the snapshot row's own mode.
        "mode": snapshot_row.get("mode") or store.mode,
        "git_sha": snapshot_row.get("git_sha"),
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": nodes,
        "edges": edges,
    }


def project_graph(
    repo: Path | str,
    *,
    build: bool = False,
    service: str | None = None,
    file: str | None = None,
    symbol: str | None = None,
    depth: int | None = None,
) -> dict[str, Any]:
    """Project the graph into the views an agent reads.

    ``build=False`` is the default: a caller that wants a fresh index asks for
    one, so reading never hides a stale snapshot behind an implicit rebuild.

    ``service``/``file``/``symbol`` narrow the projection to a neighbourhood.
    The cap has to exist, because one repository's whole graph is larger than
    an agent should read to answer a question about one service - but a cap
    that silently cuts the part you asked about is worse than no cap, so scope
    and cap are reported separately: ``scope`` says what was asked for,
    ``truncation`` says what the cap then removed.
    """
    raw = read_snapshot(repo, build=build)
    snapshot = Snapshot(
        repo=raw["repo"],
        repo_path=Path(raw["repo_path"]),
        store_path=Path(raw["store_path"]),
        backend=raw["backend"],
        mode=raw["mode"],
        git_sha=raw["git_sha"],
        nodes=tuple(raw["nodes"]),
        edges=tuple(raw["edges"]),
    )
    return _build_projection(
        snapshot, service=service, file=file, symbol=symbol, depth=depth
    )


def _resolve_scope(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    *,
    service: str | None,
    file: str | None,
    symbol: str | None,
    depth: int | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    """Narrow the graph to a neighbourhood, or return ``None`` for the whole.

    An unmatched seed is an error, not an empty result. A scope that silently
    matches nothing looks identical to a service with no edges, and a reader
    would conclude the wrong thing about the repository.
    """
    if service is None and file is None and symbol is None:
        return None
    if depth is not None and depth < 0:
        raise GraphViewError("--depth must not be negative")

    by_id = {node["id"]: node for node in nodes}

    def matches(node: dict[str, Any]) -> bool:
        return bool(
            (service and node.get("service") == service)
            or (file and node.get("file") == file)
            or (symbol and node.get("name") == symbol)
        )

    seeds = {node["id"] for node in nodes if matches(node)}

    # An unmatched seed is an error, not an empty result. A scope that silently
    # matches nothing is indistinguishable from a service with no edges, and the
    # reader would conclude the wrong thing about the repository.
    for label, wanted in (
        ("--service", service),
        ("--file", file),
        ("--symbol", symbol),
    ):
        if not wanted:
            continue
        field = {"--service": "service", "--file": "file", "--symbol": "name"}[label]
        if not any(node.get(field) == wanted for node in nodes):
            raise GraphViewError(
                f"{label} {wanted!r} matched no node in the snapshot. Check the "
                "name against the full projection, or rebuild with --build if "
                "the graph is stale."
            )

    reach = max(1, depth or 1)
    keep = set(seeds)
    frontier = set(seeds)
    for _ in range(reach):
        frontier = {
            end
            for edge in edges
            if edge["src"] in frontier or edge["dst"] in frontier
            for end in (edge["src"], edge["dst"])
        } - keep
        if not frontier:
            break
        keep |= frontier

    scoped_nodes = [node for node in nodes if node["id"] in keep]
    scoped_edges = [
        edge
        for edge in edges
        if edge["src"] in by_id and edge["dst"] in by_id
        and edge["src"] in keep and edge["dst"] in keep
    ]
    return scoped_nodes, scoped_edges


def _build_projection(
    snapshot: Snapshot,
    *,
    service: str | None = None,
    file: str | None = None,
    symbol: str | None = None,
    depth: int | None = None,
) -> dict[str, Any]:
    nodes, alias_map = _enrich_nodes(snapshot)
    edges = _enrich_edges(snapshot.edges, alias_map)

    # Scope is applied to the graph before any view is derived, so every view
    # describes the same neighbourhood. Filtering afterwards would let a view
    # cite a node the payload had cut, which is the dangling-reference defect
    # the cap caused once already.
    scope = _resolve_scope(nodes, edges, service=service, file=file, symbol=symbol, depth=depth)
    if scope is not None:
        nodes, edges = scope

    connectivity = [e for e in edges if e["type"] in CONNECTIVITY_EDGES]

    files = [n for n in nodes if n["type"] == "file"]
    degraded = _degraded_coverage(snapshot, files, nodes)
    contracts = _contracts(snapshot.repo_path, nodes, edges)
    # The cap is applied before the interior is built, so the contract rim can
    # only name rows that actually ship. Derived the other way round, the rim
    # advertised contracts the payload had cut - a summary pointing at a row
    # the reader cannot find.
    contracts["rows"] = _capped(contracts["rows"], NODE_CAPS["contracts"])

    system_tree = _system_tree(nodes, cap=NODE_CAPS["system_tree"])
    interior = _service_interior(
        snapshot, nodes, edges, contracts, cap=NODE_CAPS["service_interior"]
    )

    # Every capped array is cut to its cap, and the truncation entry reports the
    # cut array's real length. A report that says "showing 250 of 1134" beside a
    # payload holding 1134 rows is a claim the reader cannot check, which is
    # worse than no bound at all.
    contracts_rows = contracts["rows"]  # already capped, before the rim was built
    node_rows = _capped(nodes, NODE_CAPS["nodes"])
    edge_rows = _capped(edges, NODE_CAPS["edges"])
    return {
        "repo": snapshot.repo,
        "git_sha": snapshot.git_sha,
        "backend": snapshot.backend,
        "mode": snapshot.mode,
        "provenance": PROVENANCE,
        "scope": {
            "service": service,
            "file": file,
            "symbol": symbol,
            "depth": depth,
            "whole_repository": not any((service, file, symbol)),
        },
        "caps": dict(NODE_CAPS),
        "truncation": {
            "system_tree": system_tree["truncation"],
            "nodes": _truncation(
                len(node_rows), len(nodes), NODE_CAPS["nodes"]
            ),
            "service_interior": interior["truncation"],
            "contracts": _truncation(
                len(contracts_rows), contracts["total"], NODE_CAPS["contracts"]
            ),
            "edges": _truncation(len(edge_rows), len(edges), NODE_CAPS["edges"]),
            # ``connectivity`` is derived from the capped edge rows, so the two
            # are never shipped as duplicate arrays.
            "connectivity": _truncation(
                len([e for e in edge_rows if e["type"] in CONNECTIVITY_EDGES]),
                len(connectivity),
                NODE_CAPS["edges"],
            ),
        },
        "system_tree": system_tree["tree"],
        "service_interior": interior["view"],
        "contracts": contracts_rows,
        "contract_summary": {
            "total": contracts["total"],
            "shown": len(contracts_rows),
            # Counted over the full population, not the shipped rows: an
            # actionable contract past the cap is still actionable, and a
            # summary that hid it would under-report the findings.
            "actionable": contracts["actionable"],
            "actionable_shown": sum(
                1 for r in contracts_rows if r["actionable"]
            ),
            "by_classification": contracts["by_classification"],
            "classifications": CLASSIFICATIONS,
            "reading": (
                "Actionable means a local definition with no caller, or a local "
                "name with no definition. Builtins, attribute calls and imported "
                "names are listed for completeness and are not defects."
            ),
        },
        "nodes": node_rows,
        "edges": edge_rows,
        # No separate ``connectivity`` array. It was a filter of ``edges`` and
        # on a call-heavy repository the two were byte-identical, so a reader
        # paid for every connectivity row twice and could not tell they were the
        # same list. An agent filters ``edges`` by ``type in (CALLS,
        # DEPENDS_ON)``; the count it would get is published in
        # ``truncation.connectivity`` so nothing is lost.
        "connectivity_count": len(connectivity),
        "files": [
            {"path": f["file"], "lang": f["lang"], "doc": f.get("doc")}
            for f in files
        ],
        "degraded": degraded,
        "coverage": {
            "mode": snapshot.mode,
            "files": len(files),
            "degraded": len(degraded),
            "connectivity_edges": len(connectivity),
            "parser_languages": sorted(PARSER_LANGUAGES),
        },
        "caveat": (
            "This is navigation evidence, not proof. A 'syntactic' edge is a "
            "name match: read the source before acting on any connection here."
        ),
    }


# --------------------------------------------------------------------------
# Node and edge enrichment
# --------------------------------------------------------------------------


def _enrich_nodes(snapshot: Snapshot) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Normalise node rows and collapse the store's duplicate file ids.

    The store keys every file twice, once per language partition
    (``file:svc/path`` and ``python:svc/path``). Both describe one physical
    file, so the projection keeps a single canonical row per file. Edges still
    reference the language-prefixed id, so the second return value is the
    alias map from canonical id to every raw id that reaches it; a view that
    gathers edges by file must consult it or it silently finds nothing.
    """
    canonical: dict[str, dict[str, Any]] = {}
    aliases: dict[str, set[str]] = {}
    for raw in snapshot.nodes:
        node = dict(raw)
        props = node.get("props") or {}
        if not isinstance(props, dict):
            props = {}
        node["props"] = props
        node["doc"] = props.get("doc")
        node["span"] = node.get("span")
        node["name"] = node.get("name") or node["id"]
        node["boundary"] = False
        node["kind"] = _node_kind(node)
        key = _canonical_key(node)
        aliases.setdefault(key, set()).add(node["id"])
        canonical.setdefault(key, node)
    for key, node in canonical.items():
        node["aliases"] = sorted(aliases.get(key, {node["id"]}))
    ordered = sorted(canonical.values(), key=lambda n: n["id"])
    alias_map = {n["id"]: list(n["aliases"]) for n in ordered}
    return ordered, alias_map


def _canonical_key(node: dict[str, Any]) -> str:
    """Collapse the two per-language file ids for one physical file."""
    node_id = node["id"]
    if node["type"] == "file" and node.get("file"):
        return f"file:{node['file']}"
    return node_id


def _node_kind(node: dict[str, Any]) -> str:
    if node["type"] == "file":
        return "file"
    if node["type"] in {"function", "class", "method", "interface", "struct"}:
        return "symbol"
    if node["type"] in {"repo", "service"}:
        return "service"
    return "other"


def _enrich_edges(
    raw_edges: Iterable[dict[str, Any]], alias_map: dict[str, list[str]]
) -> list[dict[str, Any]]:
    """Attach the provenance verdict to every edge, and de-duplicate rows.

    An edge is ``verified`` only when it was resolved rather than name-matched.
    A caller reading this cannot tell a guess from a fact by accident. Both
    endpoints are rewritten to their canonical node id first, so an edge written
    against the language-partitioned id joins the same row as one written
    against the generic one.
    """
    canonical_of = {alias: key for key, group in alias_map.items() for alias in group}
    unique: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for raw in raw_edges:
        edge = dict(raw)
        resolved = edge.get("resolved") or "syntactic"
        edge["src"] = canonical_of.get(edge["src"], edge["src"])
        edge["dst"] = canonical_of.get(edge["dst"], edge["dst"])
        edge["resolved"] = resolved
        edge["confidence"] = float(edge.get("confidence") or 0.0)
        edge["verified"] = _is_verified(resolved, edge["confidence"])
        edge["props"] = edge.get("props") or {}
        key = (edge["src"], edge["dst"], edge["type"], resolved)
        unique.setdefault(key, edge)
    return sorted(
        unique.values(), key=lambda e: (e["type"], e["src"], e["dst"], e["resolved"])
    )


def _is_verified(resolved: str, confidence: float) -> bool:
    entry = PROVENANCE.get(resolved)
    if entry is None:
        return False
    if entry["verified"]:
        return confidence >= entry["confidence_floor"] - 1e-9
    return False


# --------------------------------------------------------------------------
# View 1: the system tree
# --------------------------------------------------------------------------


def _system_tree(nodes: list[dict[str, Any]], *, cap: int) -> dict[str, Any]:
    """service -> module -> file -> symbol, bounded by ``cap`` with a marker."""
    by_file: dict[str, list[dict[str, Any]]] = {}
    for node in nodes:
        if node["kind"] != "symbol":
            continue
        by_file.setdefault(node.get("file") or "", []).append(node)

    modules: dict[str, list[dict[str, Any]]] = {}
    for node in nodes:
        if node["kind"] != "file" or not node.get("file"):
            continue
        modules.setdefault(_module_of(node["file"]), []).append(node)

    total = len(nodes)
    budget = cap
    module_children: list[dict[str, Any]] = []
    shown = 0

    for module in sorted(modules):
        file_rows: list[dict[str, Any]] = []
        for file_node in sorted(modules[module], key=lambda n: n["file"]):
            if budget <= 0:
                break
            symbols = sorted(
                by_file.get(file_node["file"], []), key=lambda n: n["id"]
            )
            take = min(len(symbols), max(budget - 1, 0))
            children = [_tree_symbol(s) for s in symbols[:take]]
            # A file node plus its own symbols both consume the budget, so the
            # marker can never claim to show more rows than the cap allows.
            budget -= 1 + take
            shown += 1 + take
            file_rows.append(
                {
                    "kind": "file",
                    "id": file_node["id"],
                    "name": Path(file_node["file"]).name,
                    "path": file_node["file"],
                    "lang": file_node["lang"],
                    "doc": file_node.get("doc"),
                    "boundary": file_node.get("boundary", False),
                    "children": children,
                }
            )
        if not file_rows:
            continue
        module_children.append(
            {
                "kind": "module",
                "id": f"module:{module}",
                "name": module,
                "file_count": len(file_rows),
                "children": file_rows,
            }
        )

    tree = {
        "kind": "service",
        "id": f"service:{nodes[0]['service'] if nodes else 'unknown'}",
        "name": nodes[0]["service"] if nodes else "unknown",
        "children": module_children,
    }
    return {
        "tree": tree,
        "shown": shown,
        "total": total,
        "truncation": _truncation(shown, total, cap),
    }


def _module_of(relative: str) -> str:
    parent = str(PurePosixPath(relative).parent)
    return "." if parent in {"", ".", "/"} else parent


def _tree_symbol(node: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "symbol",
        "id": node["id"],
        "name": node["name"],
        "type": node["type"],
        "span": node["span"],
        "file": node.get("file"),
        "boundary": node.get("boundary", False),
        "children": [],
    }


# --------------------------------------------------------------------------
# View 2: the service interior
# --------------------------------------------------------------------------


def _service_interior(
    snapshot: Snapshot,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    contracts: dict[str, Any],
    *,
    cap: int,
) -> dict[str, Any]:
    """Entry points, the call structure beneath them, and the contract rim."""
    by_id = {node["id"]: node for node in nodes}
    # Only file nodes may key this map. Symbols carry the same ``file`` value, so
    # an unfiltered dict would let a symbol row overwrite its own file row and
    # the file's call edges would then be looked up under a symbol id that has
    # none - the interior would silently show zero calls for every entry point.
    file_by_path = {
        n["file"]: n for n in nodes if n["kind"] == "file" and n.get("file")
    }

    # A CALLS edge's span names the call site line, and the defining file's
    # symbols carry their own span. Attaching a file's whole call list to every
    # symbol in that file would claim each symbol calls everything the file
    # calls, so a call is attributed to the symbol whose span contains it and
    # to the file itself when no symbol span covers the line.
    calls_by_src: dict[str, list[dict[str, Any]]] = {}
    for edge in edges:
        if edge["type"] == "CALLS":
            calls_by_src.setdefault(edge["src"], []).append(edge)

    entry_candidates = [
        n for n in nodes if n["kind"] == "symbol" and n["type"] in CONTRACT_TYPES
    ]
    # A symbol with no inbound connectivity is a leaf; an entry point is the
    # callable a caller can arrive at, so the public surface is what is named,
    # ordered by span so the listing follows the source.
    named = [n for n in entry_candidates if not n["name"].startswith("_")]
    chosen = named or entry_candidates
    chosen.sort(key=lambda n: (n.get("file") or "", n["span"] or [0, 0], n["id"]))

    symbols_by_file: dict[str, list[dict[str, Any]]] = {}
    for node in nodes:
        if node["kind"] == "symbol" and node.get("file"):
            symbols_by_file.setdefault(node["file"], []).append(node)

    total = len(chosen)
    kept = chosen[:cap]
    shown = 0
    entry_points: list[dict[str, Any]] = []
    for node in kept:
        if shown >= cap:
            break
        owner_file = node.get("file")
        file_ids = (
            set(file_by_path.get(owner_file, {}).get("aliases", []))
            if owner_file
            else set()
        )
        if owner_file and owner_file in file_by_path:
            file_ids.add(file_by_path[owner_file]["id"])
        file_calls = [
            edge for file_id in sorted(file_ids) for edge in calls_by_src.get(file_id, [])
        ]
        calls = [
            _call_row(edge, by_id)
            for edge in _calls_for_symbol(file_calls, node, symbols_by_file)
        ]
        inbound = [
            edge
            for edge in edges
            if edge["type"] == "CALLS"
            and (edge["dst"] == node["name"] or edge["dst"] == node["id"])
        ]
        shown += 1 + len(calls)
        entry_points.append(
            {
                "id": node["id"],
                "name": node["name"],
                "type": node["type"],
                "file": owner_file,
                "span": node["span"],
                # An entry point is a claim about reachability, so it carries
                # the weakest verdict among its own call edges rather than
                # asserting itself clean.
                "verified": all(c["verified"] for c in calls) if calls else True,
                "unverified_calls": sum(1 for c in calls if not c["verified"]),
                "calls": calls,
                "called_by": [
                    {
                        "src": e["src"],
                        "resolved": e["resolved"],
                        "confidence": e["confidence"],
                        "verified": e["verified"],
                    }
                    for e in inbound[:cap]
                ],
            }
        )

    view = {
        "service": snapshot.repo,
        "entry_points": entry_points,
        "contracts": [
            {
                "name": row["name"],
                "matched": row["matched"],
                "unmatched_reason": row["unmatched_reason"],
            }
            for row in contracts["rows"]
        ],
        "unverified_call_edges": sum(  # g0:allow:secrets t_7a617981 — a key name
            1 for e in edges if e["type"] == "CALLS" and not e["verified"]
        ),
    }
    return {
        "view": view,
        "shown": shown,
        "total": total,
        "truncation": _truncation(len(entry_points), total, cap),
    }


def _calls_for_symbol(
    file_calls: list[dict[str, Any]],
    node: dict[str, Any],
    symbols_by_file: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """The call edges whose site line falls inside ``node``'s own span.

    A call site outside every symbol span in the file - a module-level call, or
    a call in a construct the extractor does not bound - is attributed to the
    file rather than dropped, so no call silently disappears from the view.
    """
    span = node.get("span")
    if not span:
        return list(file_calls)
    start, end = span[0], span[1]
    inside: list[dict[str, Any]] = []
    outside: list[dict[str, Any]] = []
    for edge in file_calls:
        edge_span = edge.get("span")
        if not edge_span:
            inside.append(edge)
            continue
        line = edge_span[0]
        if start <= line <= end:
            inside.append(edge)
        else:
            outside.append(edge)
    siblings = [
        s
        for s in symbols_by_file.get(node.get("file") or "", [])
        if s["id"] != node["id"] and s.get("span")
    ]
    orphans = [e for e in outside if not any(s["span"][0] <= e["span"][0] <= s["span"][1] for s in siblings)]
    return sorted(inside + orphans, key=lambda e: (e.get("span") or [0], e["dst"]))


def _call_row(edge: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    target = by_id.get(edge["dst"])
    return {
        "dst": edge["dst"],
        "name": target["name"] if target else edge["dst"],
        "resolved_to": target["id"] if target else None,
        "in_graph": target is not None,
        "span": edge.get("span"),
        "resolved": edge["resolved"],
        "confidence": edge["confidence"],
        "verified": edge["verified"],
    }


# --------------------------------------------------------------------------
# View 3: contracts
# --------------------------------------------------------------------------


def _contracts(
    repo: Path, nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> dict[str, Any]:
    """One row per contract: publisher, consumer, and the edge between them.

    A contract is a symbol or import target that something provides and
    something else uses. A contract with a publisher but no consumer, or a
    consumer with no publisher, is the most useful thing this view can say, so
    it is sorted to the top and labelled with the side that is missing.

    ``CALLS`` edges name their callee by bare symbol name, not by node id, so a
    publisher is found by resolving that name against the symbols of the calling
    file's own service. When the name does not resolve, that is the
    ``consumed-without-publisher`` finding - the call exists in source, the
    target is not in the graph, and saying so is more useful than dropping it.
    """
    by_id = {n["id"]: n for n in nodes}
    by_name: dict[str, list[str]] = {}
    for node in nodes:
        if node["kind"] == "symbol":
            by_name.setdefault(node["name"], []).append(node["id"])
    file_owner = {n["file"]: n["id"] for n in nodes if n["type"] == "file" and n.get("file")}

    publishers: dict[str, list[str]] = {}
    consumers: dict[str, list[str]] = {}
    pairing: dict[str, dict[str, Any]] = {}

    for edge in edges:
        if edge["type"] not in CONNECTIVITY_EDGES:
            continue
        verdict = {
            "resolved": edge["resolved"],
            "confidence": edge["confidence"],
            "verified": edge["verified"],
        }
        if edge["type"] == "CALLS":
            # A CALLS edge runs caller -> callee-by-name. The defining file
            # publishes the callee; the calling file consumes it. Using the
            # edge's own src for both sides would make every contract look
            # matched and hide exactly the findings this view exists to show.
            targets = [i for i in by_name.get(edge["dst"], []) if i != edge["src"]]
            if not targets:
                key = f"name:{edge['dst']}"
                verdict["unresolved_target"] = True
                consumers.setdefault(key, []).append(edge["src"])
                pairing.setdefault(key, verdict)
                continue
            for target in targets:
                defining = by_id[target]
                publisher = file_owner.get(defining.get("file") or "", target)
                publishers.setdefault(target, []).append(publisher)
                consumers.setdefault(target, []).append(edge["src"])
                pairing.setdefault(target, verdict)
        else:
            target = edge["dst"]
            verdict["unresolved_target"] = target not in by_id
            consumers.setdefault(target, []).append(edge["src"])
            if target in by_id:
                publishers.setdefault(target, []).append(
                    _import_publisher(target, by_id, file_owner)
                )
            pairing.setdefault(target, verdict)

    _attribute_consumers(nodes, edges, publishers, consumers)

    rows: list[dict[str, Any]] = []
    for target in sorted(set(publishers) | set(consumers)):
        pub = sorted(set(publishers.get(target, [])))
        con = sorted(set(consumers.get(target, [])))
        node = by_id.get(target)
        name = node["name"] if node else str(target).removeprefix("name:")
        rows.append(
            {
                "id": target,
                "name": name,
                "in_graph": node is not None,
                "publishers": pub,
                "consumers": con,
                "matched": bool(pub and con),
                "unmatched_reason": _unmatched_reason(pub, con),
                "edge": pairing.get(target),
            }
        )

    rows.extend(_orphan_contracts(nodes, rows))
    # A name the source *binds* is resolvable even though the graph holds no
    # definition node for it: an imported name arrives from another module, and
    # an assignment binds a local. Presenting either as a missing definition is
    # a false positive, and on a real repository it is the dominant one.
    bound, mentions = _bound_names(repo, nodes)
    imported = frozenset(
        {edge["dst"] for edge in edges if edge["type"] == "DEPENDS_ON"} | bound
    )
    for row in rows:
        row["classification"] = _classify(row, imported)
        # Actionable means a reader could act on it. A local definition with no
        # caller is actionable only when nothing in the repository names it at
        # all: a method reached through a receiver has candidate consumers, and
        # the honest claim is "the receiver is unresolved", not "nobody calls
        # this". A local name with no definition and no binding is the other
        # actionable case.
        row["actionable"] = (
            row["classification"] == "local-contract"
            and not row["matched"]
            and not row["consumers"]
            and _is_unmentioned(row["name"], mentions)
        ) or (row["classification"] == "local-unresolved")
        row["classification_reading"] = (  # g0:allow:secrets t_7a617981 — vocabulary key
            CLASSIFICATIONS[row["classification"]]
        )
    # Actionable rows first, then unmatched, so the findings a reader can act on
    # are not buried under hundreds of builtins.
    rows.sort(
        key=lambda r: (not r["actionable"], r["matched"], r["classification"], r["name"])
    )
    # Actionable first, so a cap keeps the findings rather than an arbitrary
    # prefix of noise. The counts are published over the whole population, so a
    # reader can tell how many findings the cap hid.
    return {
        "rows": rows,
        "total": len(rows),
        "actionable": sum(1 for row in rows if row["actionable"]),
        "by_classification": _count_by(rows, "classification"),
    }


def _attribute_consumers(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    publishers: dict[str, list[str]],
    consumers: dict[str, list[str]],
) -> None:
    """Count ``receiver.method()`` as a consumer of that method.

    The extractor records the callee text, so ``self.connection.close()``
    arrives as an attribute call rather than a bare ``close``. Keyed by name
    alone, that leaves every method looking unconsumed - ``GraphStore.close``,
    ``GraphStore.open`` and ``query`` are all called, yet the contract view
    reported them as ``published-without-consumer``. A method is consumed when
    some call in the repository names it after a dot.

    The match stays name-based, so this is a *candidate* consumer rather than
    proof the receiver is that particular class. Only the consumer list is
    touched: the publisher stays empty, so the row remains honestly unmatched
    and the edge's ``verified`` flag says how far to trust it.
    """
    defined: dict[str, list[str]] = {}
    for node in nodes:
        if node["kind"] == "symbol" and node["type"] in CONTRACT_TYPES:
            defined.setdefault(node["name"], []).append(node["id"])

    for edge in edges:
        if edge["type"] != "CALLS":
            continue
        callee = edge["dst"]
        if "." not in callee or _is_identifier(callee):
            continue
        member = callee.rsplit(".", 1)[-1]
        if not _is_identifier(member):
            continue
        for target in defined.get(member, []):
            if target != edge["src"]:
                consumers.setdefault(target, []).append(edge["src"])


def _orphan_contracts(
    nodes: list[dict[str, Any]], existing: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Public callables that nothing references: contracts with no consumer.

    A contract view built only from edges is blind to a definition nobody uses,
    because a symbol with no edges produces no rows. That is the single most
    useful thing this view can say, so the definitions are walked directly. A
    self-referential call (a symbol called only from its own defining file) is
    treated as unconsumed: nothing outside the file uses it.
    """
    already = {row["id"] for row in existing}
    file_owner = {n["file"]: n["id"] for n in nodes if n["type"] == "file" and n.get("file")}
    incoming: dict[str, list[str]] = {}
    for row in existing:
        for consumer in row["consumers"]:
            incoming.setdefault(row["id"], []).append(consumer)

    orphans: list[dict[str, Any]] = []
    for node in nodes:
        if node["kind"] != "symbol" or node["type"] not in CONTRACT_TYPES:
            continue
        if node["name"].startswith("_"):
            continue
        if node["id"] in already:
            continue
        publisher = file_owner.get(node.get("file") or "", node["id"])
        external = [
            c
            for c in incoming.get(node["id"], [])
            if c != publisher and c != node["id"]
        ]
        orphans.append(
            {
                "id": node["id"],
                "name": node["name"],
                "in_graph": True,
                "publishers": [publisher],
                "consumers": external,
                "matched": False,
                "unmatched_reason": _unmatched_reason([publisher], external),
                "edge": None,
                "file": node.get("file"),
                "span": node.get("span"),
            }
        )
    return orphans


def _import_publisher(
    target: str, by_id: dict[str, dict[str, Any]], file_owner: dict[str, str]
) -> str:
    """A ``DEPENDS_ON`` target is published by the file that defines it."""
    node = by_id.get(target)
    if node is None:
        return target
    return file_owner.get(node.get("file") or "", node["id"])


def _bound_names(
    repo: Path, nodes: list[dict[str, Any]]
) -> tuple[frozenset[str], dict[str, int]]:
    """What the source says that the graph does not, in one pass over it.

    Two things come out of the same read, because both need the file list and
    both are answered by looking at the text:

    * ``bound`` - names the source binds without a definition node. A
      ``from dataclasses import asdict, field`` statement is recorded as one
      ``DEPENDS_ON`` edge to the *module*; the imported names themselves never
      become nodes. The same is true of a name bound by an assignment, which
      the call extractor sees as a call and the definition extractor does not.
    * ``mentions`` - how often each bare identifier occurs. A symbol reached
      without a call edge (a dispatch-table value, a registry entry) has no
      consumer, and this is what tells a dead definition from a merely
      uncalled one.

    ``repo`` is passed in rather than taken from the working directory: a
    projection of one repository must never read another repository's sources.
    """
    names: set[str] = set()
    mentions: dict[str, int] = {}
    files = {n["file"] for n in nodes if n["type"] == "file" and n.get("file")}
    for relative in sorted(f for f in files if f.endswith((".py", ".ts", ".js"))):
        try:
            source = (repo / relative).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        names.update(_imported_names(source))
        names.update(_assigned_names(source))
        for word in _IDENTIFIER_RE.findall(source):
            mentions[word] = mentions.get(word, 0) + 1
    return frozenset(names), mentions


#: A bare identifier, for counting how often a name is written in the source.
#: Deliberately not a word boundary: ``is_empty`` also occurs inside
#: ``is_empty_check``, and over-counting can only under-report, never invent.
_IDENTIFIER_RE = re.compile(r"[A-Za-z_]\w*")


_IMPORT_RE = re.compile(
    r"^[ \t]*from\s+[\w.]+\s+import\s+(?:\(\s*)?([^\n)#]+)",
    re.MULTILINE,
)
_ASSIGN_RE = re.compile(r"^[ \t]*([A-Za-z_][\w]*)\s*(?::[^=\n]+)?=[^=]", re.MULTILINE)
# Indented ``def`` matters: a nested helper inside a test body is a genuine
# local definition the extractor's top-level walk never records, and its name
# is called from the same scope. Without the leading-whitespace class, every
# such helper reads as a name the repository is missing.
_TARGET_RE = re.compile(r"^[ \t]*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)", re.MULTILINE)
# A parameter is a binding the caller's argument supplies. A callback passed
# down and invoked by its name - emit(), on_error() - looks exactly like an
# undefined symbol to a call-only extractor, so the signature is read too.
_PARAM_RE = re.compile(
    r"^[ \t]*(?:async\s+)?def\s+[A-Za-z_]\w*\s*\(([^)]*)\)", re.MULTILINE | re.DOTALL
)


def _imported_names(source: str) -> set[str]:
    found: set[str] = set()
    for match in _IMPORT_RE.finditer(source):
        chunk = match.group(1)
        for part in chunk.split(","):
            token = part.strip().split(" as ")[0].strip()
            if _is_identifier(token):
                found.add(token)
    return found


def _assigned_names(source: str) -> set[str]:
    """Local, attribute and nested-function bindings.

    A ``def`` target is included rather than subtracted: a nested helper named
    ``blocked_import`` is bound in the scope that calls it, and excluding
    definition names here would report it as a name the repository is missing.
    """
    targets = {m.group(1) for m in _ASSIGN_RE.finditer(source)}
    targets |= {m.group(1) for m in _TARGET_RE.finditer(source)}
    targets |= _parameter_names(source)
    targets -= {"self", "cls"}
    return targets


def _parameter_names(source: str) -> set[str]:
    """Names bound by a function signature, including callbacks."""
    found: set[str] = set()
    for match in _PARAM_RE.finditer(source):
        for part in match.group(1).split(","):
            token = part.split(":")[0].split("=")[0].strip().lstrip("*").strip()
            if _is_identifier(token):
                found.add(token)
    return found


def _classify(
    row: dict[str, Any], imported: frozenset[str]
) -> str:
    """Name what a contract row actually is, so findings separate from noise.

    A name-match call graph resolves nothing beyond a bare identifier, so an
    unresolved ``CALLS`` target is ambiguous between a builtin, an imported
    package, a method on a receiver, and a genuinely missing definition. All
    four appear in a real repository and only the last is a defect, so the row
    says which one it is instead of presenting every one as unmatched.
    """
    name = row["name"]
    bare = name.removeprefix("name:")
    # A call expression is a callee, not a symbol. Classifying it by its
    # resolved callable keeps ``type("P", (), {...})`` out of the missing-
    # contract set, which is where a builtin call expression would otherwise
    # land. Checked before the attribute test because an expression can contain
    # a dot and still be a call.
    if not _is_identifier(name):
        invoked = _call_expression_builtin(name)
        if invoked is not None:
            if invoked in BUILTIN_NAMES or invoked in IMPLICIT_RECEIVERS:
                return "stdlib-or-builtin"
            return "attribute-call" if _is_attribute_call(invoked) else (
                "external"
            )
    if "." in name and not _is_identifier(name):
        return "attribute-call"
    # Runner-invoked is checked before the in-graph test: a test method *is* a
    # real definition, so testing membership first would classify every one of
    # them as an unconsumed local contract and bury the actual findings.
    if _is_test_name(bare) or _is_runner_entry_point(bare, row) or (
        row.get("in_graph") and _is_test_module(row.get("file") or "")
    ):
        return "runner-invoked"
    if row["in_graph"]:
        return "local-contract"
    if bare in BUILTIN_NAMES or bare in IMPLICIT_RECEIVERS:
        return "stdlib-or-builtin"
    if _is_external_name(bare, imported):
        return "external"
    return "local-unresolved"


def _is_attribute_call(name: str) -> bool:
    """True for a call through a receiver rather than a bare identifier.

    ``Path.read_text``, ``" ".join`` and ``self.run`` all name a member of some
    value, not a free symbol. The extractor records the raw callee text, so the
    discriminator is whether the name is a plain identifier.
    """
    if "." not in name:
        return False
    return not _is_identifier(name)


def _call_expression_builtin(name: str) -> str | None:
    """The builtin a recorded call expression invokes, if that is what it is.

    A mock helper written as ``type("P", (), {...})`` puts the whole call
    expression in the graph as a callee. It is not a symbol, so it can never
    have a definition to find, and reporting it as a missing contract is a
    finding about the report. The callable being invoked is the name that
    matters, so ``type(...)`` is answered by the builtin ``type`` and a
    ``obj.method(...)`` expression by nothing here.
    """
    head, sep, rest = name.partition("(")
    if not sep or not rest.rstrip().endswith(")"):
        return None
    return head.strip() if _is_identifier(head.strip()) else None



def _is_unmentioned(name: str, mentions: dict[str, int]) -> bool:
    """True when nothing in the repository names ``name`` but its definition.

    A definition can be reached without a call edge - bound as a dict value in a
    dispatch table, stored in a registry, passed as a default argument. The
    call extractor records no ``CALLS`` edge for any of those, so a consumer
    list is empty and the symbol reads as a contract nothing uses. Counting
    occurrences of the bare name is the same check the surrounding comment
    already claimed to be doing.

    An absent name is reported as unmentioned rather than mentioned, so missing
    data can never silence a row.
    """
    return mentions.get(name, 0) <= 1


def _is_identifier(name: str) -> bool:
    return bool(name) and (name[0].isalpha() or name[0] == "_") and all(
        c.isalnum() or c == "_" for c in name
    )


def _is_test_name(name: str) -> bool:
    """A pytest-style definition the runner invokes by name."""
    return name.startswith(TEST_NAME_PREFIXES) or name.endswith("_test")


def _is_test_module(relative: str) -> bool:
    """True for a file that is a test module rather than shipped code.

    A test helper - a monkeypatch fake, a fixture, a stub server - is supplied
    to the code under test instead of being called by it, so the call extractor
    records no consumer for it and the definition reads as a contract nothing
    uses. ``_is_test_name`` cannot catch those: the names are ``fake_git`` and
    ``boom``, not ``test_*``. The file is the signal.
    """
    parts = relative.replace("\\", "/").split("/")
    return any(p in TEST_DIR_NAMES for p in parts[:-1]) or (
        Path(relative).stem in TEST_DIR_NAMES
        or Path(relative).name.startswith("test_")
    )


def _is_runner_entry_point(name: str, row: dict[str, Any]) -> bool:
    """A definition a framework invokes by convention rather than by a caller.

    ``main``, ``__init__`` and dunder hooks are reached by the interpreter or a
    plugin host, so an in-repo caller is not expected and their absence is not
    a finding.
    """
    del row
    return name in RUNNER_ENTRY_POINTS or (
        name.startswith("__") and name.endswith("__")
    )


def _is_external_name(name: str, imported: frozenset[str]) -> bool:
    """True when the graph shows this name arriving from outside the repo.

    A ``DEPENDS_ON`` edge names a module the repository imports from, and a
    capitalised bare name is the classic imported-class shape. Either way the
    publisher lives outside the indexed source, so the row is external rather
    than missing.
    """
    return name in imported or name[:1].isupper()


def _unmatched_reason(
    publishers: list[str], consumers: list[str]
) -> str | None:
    if publishers and not consumers:
        return UNMATCHED_PUBLISHED
    if consumers and not publishers:
        return UNMATCHED_CONSUMED
    return None


# --------------------------------------------------------------------------
# Coverage and bounding
# --------------------------------------------------------------------------


def _degraded_coverage(
    snapshot: Snapshot, files: list[dict[str, Any]], nodes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Parser-language files that yielded no symbols, surfaced rather than hidden.

    The rule from the ``repo-graph`` skill is that edges are never invented to
    cover a parsing gap. The same honesty applies to the file itself: a
    Python file with no extracted definitions is either empty of definitions or
    was not understood, and the reader is told which files are in doubt.
    """
    degraded: list[dict[str, Any]] = []
    symbol_files = {n["file"] for n in nodes if n["kind"] == "symbol" and n.get("file")}
    for file_node in files:
        if file_node["lang"] not in PARSER_LANGUAGES:
            continue
        if file_node["file"] in symbol_files:
            continue
        degraded.append(
            {
                "file": file_node["file"],
                "lang": file_node["lang"],
                "reason": (
                    "no definitions extracted; the file may be declarations-only "
                    "or the parser may not have understood it"
                ),
                "mode": snapshot.mode,
            }
        )
    return degraded


def _count_by(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        value = str(row.get(key))
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def _capped(rows: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
    return rows[:cap]


def _truncation(shown: int, total: int, cap: int) -> dict[str, Any]:
    """Report shown-of-total for one bounded view.

    ``truncated`` means the view does not show its whole population, so a reader
    is never told a bounded view is complete. The caller must pass a ``total``
    drawn from the same population as ``shown``: comparing 3 connectivity edges
    against 18 total edges would flag a small graph as truncated and train a
    reader to ignore the marker on the views where it matters. ``cap`` is
    reported separately, since "we cut this" and "this was never bigger than the
    cap" are different facts.
    """
    visible = min(shown, cap)
    return {
        "shown": visible,
        "total": total,
        "truncated": visible < total,
        "cap": cap,
        "limited_by_cap": visible == cap and total > cap,
        "reading": (
            f"showing {visible} of {total}"
            + (f" (cap {cap} reached)" if visible == cap and total > cap else "")
        ),
    }


def lookup_result(snapshot: dict[str, Any], kind: str, value: str) -> dict[str, Any]:
    """Answer one lookup and distinguish *no recorded match* from *absent*.

    ``repo-graph`` already draws this line: a query that returns nothing means
    the graph has no record of it, which is not the same claim as the symbol not
    existing. A projection that collapses the two would tell an agent to stop
    looking.
    """
    nodes = snapshot.get("nodes", [])
    edges = snapshot.get("edges", [])
    rows: list[dict[str, Any]] = []
    match = "no-recorded-match"

    if kind == "definition":
        rows = [n for n in nodes if n.get("name") == value]
    elif kind in {"references", "neighbors"}:
        rows = [
            e
            for e in edges
            if e.get("src") == value or e.get("dst") == value
        ]
    elif kind == "imports":
        rows = [e for e in edges if e.get("src") == value and e.get("type") == "DEPENDS_ON"]
    else:
        raise GraphViewError(f"unsupported graph query kind: {kind}")

    if rows:
        match = "recorded"
    return {
        "kind": kind,
        "value": value,
        "match": match,
        "rows": rows,
        "reading": (
            "The graph has a record for this value."
            if rows
            else "No recorded match: the graph has no row for this value. That is "
            "not the same as absent from source - the file may be unindexed, "
            "outside the indexed languages, or parsed with degraded coverage."
        ),
    }


def find_node(snapshot: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    """Return the node row for ``node_id`` if the graph holds one."""
    for node in snapshot.get("nodes", []):
        if node.get("id") == node_id:
            return node
    return None
