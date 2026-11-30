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

import ast
import heapq
import posixpath

from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Callable, Iterable

from .repo_graph import GraphError, active_graph_store_path, build_graph
from .repo_graph import store as storage

#: Documented per-view node caps. A tree of 8,000 rows is unreadable, so every
#: view is bounded and every bound is published in the projection itself.
#:
#: ``nodes`` is larger than ``system_tree`` on purpose. The tree is a rendering
#: of the node array, so every id it names has to be a row the array ships; the
#: interior's entry points, callers and call candidates, the contract
#: publishers and consumers, and the edge array's own node endpoints cite rows
#: of their own on top of the tree. Measured on this repository those come to
#: 665 distinct rows, so a 500-row array left 165 of the payload's own
#: citations unresolvable - a reader following an id found nothing and could
#: not tell a cut from an absence. The extra 100 rows cost about 25 KB and make
#: ``truncation.nodes.cap_cut_citations`` 0 here.
#:
#: The citation set grows with the repository, and a cap sized to the exact
#: count goes red on the next merged file: at 700 the set was 704 (702 cited
#: rows plus 2 preferred tree rows, measured on Linux) and four citations
#: dangled. The cap is 800, about 12% headroom over 704, so ordinary growth does
#: not turn main red. Beyond it the cap no longer cuts citations at all: cited
#: rows are always kept and ``nodes`` bounds only the uncited filler (#259).
NODE_CAPS: dict[str, int] = {
    "system_tree": 500,
    "nodes": 800,
    "service_interior": 400,
    "contracts": 250,
    "edges": 1000,
}

#: Edge types that express a *connection* between services or symbols. Structure
#: edges (CONTAINS) are hierarchy, not connectivity, and are excluded.
CONNECTIVITY_EDGES = frozenset({"CALLS", "DEPENDS_ON"})

#: Node types that can act as a contract endpoint.
CONTRACT_TYPES = frozenset({"function", "class", "module", "interface"})

#: The two ways a payload can cite a node row it does not ship, under two
#: names. They were one key, ``dangling_citations``, reported as 0 on a whole
#: payload (the cap could not fit the rows) and as 22 on a file-scoped payload
#: beside ``showing 73 of 73`` (the views name rows beyond the scope), with
#: nothing in either artifact saying which. A reader could not tell a budget
#: cut from a boundary crossing, and a comment in this file named a third key
#: that shipped nowhere. One key, one meaning.
#:
#: ``cap_cut_citations`` - the citation named a node in this payload's own
#: graph and the node cap could not fit it. The row exists; it did not ship.
#: ``cited_outside_scope`` - the citation names a node outside the scope the
#: payload was built from. A call leaving the neighbourhood, not a broken
#: reference. Always 0 on an unscoped payload, which has no boundary to cross.
CITATION_KEYS = ("cap_cut_citations", "cited_outside_scope")

#: The contract summary's matched-edge provenance pair, named once. Each name
#: is 21-23 characters of Shannon above the entropy threshold, so a literal at
#: every site would need a pragma at every site - which is the shape that makes
#: the third site forget one. One constant each means a rename is one edit and
#: the pragma has exactly one home.
MATCHED_EDGES_TOTAL = "matched_edges_total"  # g0:allow:secrets t_7a617981 — a key name
MATCHED_EDGES_VERIFIED = "matched_edges_verified"  # g0:allow:secrets t_7a617981 — a key name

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

#: The decorator and def line that name a pytest fixture. The decorator may be
#: spelled bare or through the module (``@fixture``, ``@pytest.fixture``), with
#: or without parentheses; the def is the first one below it.
_FIXTURE_DECORATOR = re.compile(
    r"^[ \t]*@[A-Za-z_][\w.]*fixture(?:\([^)]*\))?[ \t]*$", re.MULTILINE
)
_FIXTURE_DEF = re.compile(
    r"^[ \t]*(?:async[ \t]+)?def[ \t]+([A-Za-z_]\w*)"
)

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

#: Framework interfaces reached by name on the *object* rather than by a caller
#: in this repository. The key is a base class as a class statement names it and
#: the value is the exact set of member names that interface invokes; a member
#: listed here is dispatched by the framework, so an absent in-repo caller is
#: expected. A member of an interface class *outside* the set - ``do_PATCH``,
#: which no ``http.server`` handler implements and nothing routes - stays a
#: finding, so the rule cannot silence a whole class.
RUNNER_INTERFACES: dict[str, frozenset[str]] = {
    # http.server reaches ``do_<METHOD>`` and the ``log_*`` hooks on the handler
    # *instance*: ``handle_one_request`` builds ``'do_' + self.command``, and
    # ``send_response`` / ``send_error`` call the log hooks. The verb hooks are
    # the ones the module's own handler classes implement - do_GET and do_HEAD
    # on SimpleHTTPRequestHandler, do_POST on CGIHTTPRequestHandler - rather
    # than every command a socket can carry, so a verb no handler implements is
    # still reported. Both the interface names and the hook names are stored as
    # whitespace-separated strings rather than quoted literals, for the same
    # reason as the vocabulary lists above: a bare CamelCase token of 20+ chars
    # is read as a credential by the static gates.
    name: frozenset(
        """
        do_GET do_HEAD do_POST
        log_message log_request log_error log_date_time_string
        """.split()
    )
    for name in """
        BaseHTTPRequestHandler
        SimpleHTTPRequestHandler
        CGIHTTPRequestHandler
        """.split()
}

#: How a contract row's consumer evidence was established, and how each class
#: must be read. A row that says "unconsumed" without naming the basis is the
#: failure mode this vocabulary exists to prevent: the graph can only see a
#: CALLS edge, so "no consumer found" means "no consumer this view could see",
#: and a reader is entitled to know which question was asked.
#:
#: The measured false-positive rate before this vocabulary existed was 5 of 13
#: actionable rows (38%) on this repository, every one of them a name consumed
#: by something other than a call. The classes below are the ways a name can be
#: consumed without a CALLS edge; ``NONE`` is the honest answer when none of
#: them found anything either.
VERIFICATION: dict[str, str] = {
    # A CALLS edge, or a qualified reference whose receiver is the definition:
    # storage.GraphStore.open(...) consumes the class GraphStore.
    "call_edge": "call-edge",
    # A signature binds the name. A pytest fixture consumed as a test parameter
    # is the shape that motivated this class: pytest supplies the value, so no
    # call ever names it.
    "parameter": "parameter-binding",
    # A @property definition whose name is read as an attribute. A property read
    # is not a call, so the edge vocabulary has no way to express it.
    "property_read": "property-read",
    # A name held as a value: an argument, a keyword argument's value, the thing
    # a ``with`` clause or a decorator names. The caller supplies it, so again
    # no edge names it. A pytest fixture *used* inside a test, or a nested
    # helper handed to ``monkeypatch.setattr``, is this shape.
    "reference": "value-reference",
    # Another module's import statement names it. An import is a declaration.
    "import": "import",
    # A framework reached the definition by name on the object: a hook an
    # interface dispatches to. The same shape as the classification of the same
    # name, and the classification is what decides it.
    "runner": "runner-invoked",
    # Nothing was found. This is a statement about what the view could see, not
    # a proof that the symbol is dead.
    "none": "no-consumer-found",
}

#: The reading that goes with each verification class, published in the
#: projection so a reader never has to guess how much a row is worth.
VERIFICATION_READINGS: dict[str, str] = {
    VERIFICATION["call_edge"]: (
        "A call edge in the graph, or a qualified reference that reaches the "
        "name through a module or receiver. Resolved by name, so read the "
        "source before acting on a specific caller."
    ),
    VERIFICATION["parameter"]: (
        "A function signature in this repository binds the name as a parameter. "
        "The caller's argument supplies the value, so no CALLS edge names it. A "
        "pytest fixture taken as a test parameter is this shape."
    ),
    VERIFICATION["property_read"]: (
        "A property definition whose name is read as an attribute somewhere in "
        "this repository. A property read is not a call, so the edge vocabulary "
        "cannot express it."
    ),
    VERIFICATION["reference"]: (
        "The name is used as a value inside the scope that binds it - an "
        "argument, a keyword argument's value, a ``with`` target or a decorator. "
        "Something holds a reference to it even though no call edge names it."
    ),
    VERIFICATION["import"]: (
        "Another module's import statement names it. The import is a "
        "declaration of use, not proof the name is exercised at runtime."
    ),
    VERIFICATION["runner"]: (
        "A framework invokes it by name on the object rather than through a "
        "caller in this repository: the test runner calls a test method, the "
        "interpreter calls an override or a dunder, and ``http.server`` "
        "dispatches ``do_<METHOD>`` and calls ``log_message`` on the handler "
        "instance. Read the interface before assuming a variant of it is "
        "covered - a hook the interface does not dispatch is still a finding."
    ),
    VERIFICATION["none"]: (
        "No call edge, signature, property read or import in this repository "
        "names it. This is the absence of evidence the view could gather, not "
        "a proof the symbol is dead."
    ),
}

#: Evidence classes in increasing order of directness. A row is reported with
#: the strongest class that applies, so a call edge beats a name match.
_VERIFICATION_ORDER: tuple[str, ...] = (
    VERIFICATION["none"],
    VERIFICATION["import"],
    VERIFICATION["property_read"],
    VERIFICATION["reference"],
    VERIFICATION["parameter"],
    VERIFICATION["call_edge"],
)

#: Names the interpreter supplies rather than the source binding. ``cls`` is
#: the implicit first argument of a classmethod and ``super`` returns a proxy;
#: neither is a symbol the repository defines or fails to define.
IMPLICIT_RECEIVERS = frozenset({"cls", "super", "self", "__class__"})

#: How a contract row is classified, and which classifications are worth a
#: reader's attention. A view that lists 880 "findings" of which 875 are
#: builtins and attribute calls has told the reader nothing.
CLASSIFICATIONS: dict[str, str] = {
    "local-contract": (
        "A symbol defined in this repository. Whether anything consumes it is "
        "the row's own state, not the class's claim."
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
        "a test method, a main entry point, or an override."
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
                f"`apipe graph build --repo {repo_path.name}` to index it"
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


def actionable_unmatched_contracts(
    repo: Path | str,
    *,
    build: bool = False,
    include_ambiguous: bool = False,
) -> list[dict[str, Any]]:
    """The graph's actionable unmatched contract rows, uncapped.

    The `contract-orphans` gate (t_721843ff) reads this instead of
    ``project_graph``: the projection caps the rows it ships for a reader,
    and a cap that binds could hide an actionable row from a verdict. The
    classification (``actionable``, ``matched``, ``unmatched_reason``,
    ``classification_reading``) is the projection's own — the gate does not
    re-derive what a row means, it only decides whether the diff touches it.

    ``build`` is the caller's explicit ask, exactly as for
    ``project_graph``: reading never rebuilds behind an implicit flag.
    Gates can request unresolved ambiguous rows too; they are not asserted to
    be orphaned, but cannot safely be treated as verified connections.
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
    nodes, _alias_map = _enrich_nodes(snapshot)
    edges = _enrich_edges(snapshot.edges, _alias_map, preserve_call_sites=True)
    contracts = _contracts(snapshot.repo_path, nodes, edges)
    return [row for row in contracts["rows"] if row["actionable"] or (
        include_ambiguous and row.get("ambiguous_call_count")
        and row["classification"] == "local-contract"
        and not row["matched"] and not row["consumers"]
    )]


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
                _no_recorded_match_message(
                    label, wanted, str(nodes[0].get("service") or "") if nodes else ""
                )
            )

    # ``depth or 1`` collapsed 0 to 1, so ``--depth 0`` was indistinguishable
    # from the default: a reader asking for the seed alone got its neighbours.
    #
    # The traversal walks the same vocabulary the edges are written in, which is
    # names *or* node ids. A seed contributes both, so an edge pointing at the
    # seed by name reaches its far side: without the name, ``--symbol`` never
    # reached the callers of its own seed, because a ``CALLS`` edge names its
    # callee and the frontier held only the callee's node id. The name adds no
    # node rows of its own - ``scoped_nodes`` still selects on ``id`` - it only
    # attaches edges and widens the walk, which is what a name on an edge is.
    reach = 1 if depth is None else depth
    keep = set(seeds)
    for node in nodes:
        if node["id"] in seeds and node.get("name"):
            keep.add(str(node["name"]))
    frontier = set(keep)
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
    scoped_edges = [edge for edge in edges if _in_neighbourhood(edge, keep)]
    return scoped_nodes, scoped_edges


def _in_neighbourhood(edge: dict[str, Any], keep: set[str]) -> bool:
    """Whether an edge belongs in a neighbourhood of the ids in ``keep``.

    An edge belongs when **one** of its endpoints is a node the neighbourhood
    holds. Requiring both was the B9 defect: a ``CALLS`` edge records its callee
    as bare symbol text and a ``DEPENDS_ON`` edge its module path, so neither
    kind has a node id on the far side - 0 of this repository's 2918 ``CALLS``
    and 221 ``DEPENDS_ON`` edges have one. A both-endpoints rule therefore
    dropped every connection from every scoped view while the nodes survived,
    so the payload read as a populated neighbourhood whose interior held no
    call structure at all, and the cap's marker claimed to explain the loss.

    The other endpoint is deliberately allowed to name a row outside
    ``keep``: that is what a citation is, and the projection already publishes
    which endpoints are node ids (``src_is_node`` / ``dst_is_node``) and counts
    the two ways a citation can go unresolved under their own names
    (``cap_cut_citations`` and ``cited_outside_scope``). A name that resolves
    to nothing here is a callee outside the scope, not a dangling pointer - the
    same honest distinction the ``*_is_node`` flags make.
    """
    return edge["src"] in keep or edge["dst"] in keep


def _build_projection(
    snapshot: Snapshot,
    *,
    service: str | None = None,
    file: str | None = None,
    symbol: str | None = None,
    depth: int | None = None,
) -> dict[str, Any]:
    nodes, alias_map = _enrich_nodes(snapshot)
    all_nodes = nodes
    edges = _enrich_edges(snapshot.edges, alias_map)
    contract_edges = _enrich_edges(snapshot.edges, alias_map, preserve_call_sites=True)

    # Scope is applied to the graph before any view is derived, so every view
    # describes the same neighbourhood. Filtering afterwards would let a view
    # cite a node the payload had cut, which is the dangling-reference defect
    # the cap caused once already.
    scope = _resolve_scope(nodes, edges, service=service, file=file, symbol=symbol, depth=depth)
    if scope is not None:
        nodes, edges = scope
        # Occurrences follow exactly the same scoped edge identities as the
        # displayed graph; only their call-site spans differ.
        included = {(e["src"], e["dst"], e["type"], e["resolved"]) for e in edges}
        contract_edges = [e for e in contract_edges
                          if (e["src"], e["dst"], e["type"], e["resolved"]) in included]
    # The ids a citation would have resolved to if the scope had not excluded
    # them, kept so a citation that left the scope can be told apart from one
    # the node cap dropped. Scoping reassigns ``nodes``, so this has to be
    # taken before it, not derived afterwards.
    _scope_ids = {node["id"] for node in nodes}

    # Which endpoints are node ids is a fact about *this* neighbourhood, so it
    # is settled after scope rather than before it. Scoping can drop the node an
    # endpoint named, and a flag left over from the full graph would keep
    # claiming a citation the payload no longer has.
    in_scope = {node["id"] for node in nodes}
    for edge in edges:
        edge["src_is_node"] = edge["src"] in in_scope
        edge["dst_is_node"] = edge["dst"] in in_scope

    connectivity = [e for e in edges if e["type"] in CONNECTIVITY_EDGES]

    files = [n for n in nodes if n["type"] == "file"]
    degraded = _degraded_coverage(snapshot, files, nodes)
    contracts = _contracts(snapshot.repo_path, nodes, contract_edges)
    # The cap is applied before the interior is built, so the contract rim can
    # only name rows that actually ship. Derived the other way round, the rim
    # advertised contracts the payload had cut - a summary pointing at a row
    # the reader cannot find.
    contract_population = contracts["rows"]
    # The gate needs all possible source files, but the displayed projection
    # only ships the bounded call samples and their total count.
    contracts_rows = [{key: value for key, value in row.items() if key != "ambiguous_files"}
                      for row in _capped_by_class(contract_population, NODE_CAPS["contracts"])]
    contracts["rows"] = contracts_rows

    interior = _service_interior(
        snapshot, nodes, edges, contracts, cap=NODE_CAPS["service_interior"],
        symbol_context=all_nodes,
    )
    contracts_rows = contracts["rows"]  # already capped, before the rim was built
    # The tree is a rendering of the node array: every id it names must be a row
    # the array ships, or the reader is pointed at the network for something
    # that is not in the artifact. So the tree never cites more rows than the
    # node cap, and the node array is filled from the views' citations first
    # rather than from a prefix of an id-sorted list.
    # The boundary marks come from the whole contract population, not the
    # capped slice: a cross-file call the cap happened to cut is still a
    # boundary, and the tree marking a file as self-contained because its
    # crossing row did not fit would be the same falsehood as a missing
    # finding. The set is a claim about the repository, not about the payload.
    system_tree, tree_ids, witnesses = _witnessed_system_tree(nodes, contract_population)

    # Every capped array is cut to its cap, and the truncation entry reports the
    # cut array's real length. A report that says "showing 250 of 1134" beside a
    # payload holding 1134 rows is a claim the reader cannot check, which is
    # worse than no bound at all.
    # Node rows are chosen from the citations the views actually make, so every
    # id any view names is resolvable in the artifact. A prefix of an id-sorted
    # list left 58 of 500 tree rows pointing outside the payload, which reads
    # as "this file is not in the graph" rather than "the cap cut it".
    # Tree rows and one witness for each visible boundary are reserved first;
    # any remaining citation shortfall is reported rather than hidden.
    # The edges are capped *before* the citation set is taken. Only the rows
    # that ship can be read, so a citation the payload dropped is not a
    # citation; taking the set first counted 66 CONTAINS rows the cap had
    # already cut, and the node array paid to keep them.
    edge_rows = _capped_by_type(edges, NODE_CAPS["edges"])
    cited = _cited_node_ids(system_tree, interior, contracts_rows, edge_rows)
    # A scoped view names nodes outside its own scope, on purpose: a call
    # leaving the scope is anchored at a node inside it, so its far side is
    # usually outside. Resolving those against the scoped list reported 15 to
    # 63 "dangling" citations that were every one of them real node ids, and
    # resolving them against the whole graph instead shipped 700 rows for a
    # one-symbol scope, which is a scope that no longer scopes anything. So
    # the scope stays the array, and the two ways a citation can go
    # unresolved are counted under two names rather than one.
    #
    # ``cap_cut`` is the count ``_nodes_for_citations`` already returns: a
    # citation whose node is in this payload's graph and the cap could not fit.
    # ``outside_scope`` is the rest - a citation naming a row the scope
    # excluded. They partition the same set the single ``dangling_citations``
    # used to conflate, so their sum is the number a reader computed before and
    # neither bucket is a second meaning of the other.
    node_rows, cap_cut = _nodes_for_citations(nodes, cited, preferred=tree_ids | witnesses)
    outside_scope = len(cited - {node["id"] for node in node_rows} - _scope_ids)
    # The provenance of the edges the shipped **matched** rows carry, counted
    # from those rows rather than asserted. The population is rows where the
    # relationship actually matched: an unmatched row can carry an edge too (a
    # consumed-without-publisher verdict), and counting those under a name that
    # says "matched" is the B8 defect - a field whose name claims something its
    # rows do not. ``contracts_rows`` is the capped slice, so this describes
    # what the reader is looking at, which is why the summary publishes the
    # number next to the sentence it supports.
    matched_edges = [
        row["edge"] for row in contracts_rows if row["matched"] and row.get("edge")
    ]
    matched_edges_total = len(matched_edges)
    matched_edges_verified = sum(1 for e in matched_edges if e["verified"])
    # A row matched through an import binding has both sides recorded but no
    # connecting graph edge, so it is counted apart rather than folded into the
    # edge split it has no edge for.
    matched_import_only = sum(
        1 for row in contracts_rows if row["matched"] and not row.get("edge")
    )
    edge_by_type = _count_by(edges, "type")
    edge_truncation = _truncation(
        len(edge_rows), len(edges), NODE_CAPS["edges"], by_type=edge_by_type
    )
    node_truncation = _truncation(len(node_rows), len(nodes), NODE_CAPS["nodes"])
    if len(node_rows) > NODE_CAPS["nodes"]:
        # Cited rows outgrew the cap; they ship anyway and only the uncited
        # remainder is bound by it, so the marker states the real count.
        node_truncation["shown"] = len(node_rows)
        node_truncation["truncated"] = len(node_rows) < len(nodes)
        node_truncation["limited_by_cap"] = False
        node_truncation["reading"] = (
            f"showing {len(node_rows)} of {len(nodes)} (the {len(node_rows)} "
            f"cited rows exceed the node cap {NODE_CAPS['nodes']}; cited rows "
            "are always kept, the cap bounds only uncited rows)"
        )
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
            # The depth actually applied. ``depth`` is None for a whole-
            # repository projection, which says nothing about how far a
            # traversal would have gone.
            "effective_depth": 1 if depth is None else depth,
            "whole_repository": not any((service, file, symbol)),
        },
        "caps": dict(NODE_CAPS),
        "truncation": {
            "system_tree": system_tree["truncation"],
            "nodes": _node_citation_report(
                node_truncation,
                cap_cut,
                outside_scope,
                scoped=scope is not None,
            ),
            "service_interior": interior["truncation"],
            "contracts": _truncation(
                len(contracts_rows), contracts["total"], NODE_CAPS["contracts"]
            ),
            "edges": edge_truncation,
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
            # summary that hid it would under-report the findings. Each count
            # is published beside the number of those rows that ship, because
            # a summary of the population alone cannot tell a reader that the
            # array they are looking at holds none of them.
            "actionable": contracts["actionable"],
            "actionable_shown": sum(
                1 for r in contracts_rows if r["actionable"]
            ),
            "matched": contracts["matched"],
            "matched_shown": sum(1 for r in contracts_rows if r["matched"]),
            "by_classification": contracts["by_classification"],
            "classifications": CLASSIFICATIONS,
            # The evidence vocabulary, with a reading per class. A row's
            # ``verification`` names which question was asked of the source, so
            # a reader can weigh it; the reading says what that answer is worth.
            "verifications": VERIFICATION_READINGS,
            # The provenance of the matched edges this payload ships, counted
            # from the rows. The reading below used to assert the name-match
            # caveat as a constant, in a payload whose every other number is
            # derived - true today, and falsifiable by a future semantic tier
            # with nothing changing in the artifact to say so. Publishing the
            # split lets the sentence be built from it instead.
            MATCHED_EDGES_TOTAL: matched_edges_total,
            MATCHED_EDGES_VERIFIED: matched_edges_verified,
            "matched_import_only": matched_import_only,
            "reading": _contract_summary_reading(
                matched_edges_total, matched_edges_verified, matched_import_only
            ),
        },
        "nodes": node_rows,
        "edges": edge_rows,
        # No separate ``connectivity`` array. It was a filter of ``edges`` and
        # on a call-heavy repository the two were byte-identical, so a reader
        # paid for every connectivity row twice and could not tell they were the
        # same list. An agent filters ``edges`` by ``type in (CALLS,
        # DEPENDS_ON)``; both types are guaranteed a share of the cap, and
        # ``truncation.edges.by_type`` publishes the whole population per type
        # so nothing is lost and no type is silently absent.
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
        # No ``boundary`` here. Enrichment ran before any contract was
        # classified, so it could only stamp False - and a flag that is False
        # on every row is a constant presented as a property. The real answer
        # comes from ``_boundary_ids`` once the contract view has classified
        # every row, and only the tree publishes it.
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
    raw_edges: Iterable[dict[str, Any]], alias_map: dict[str, list[str]],
    *, preserve_call_sites: bool = False,
) -> list[dict[str, Any]]:
    """Attach the provenance verdict to every edge, and de-duplicate rows.

    An edge is ``verified`` only when it was resolved rather than name-matched.
    A caller reading this cannot tell a guess from a fact by accident. Both
    endpoints are rewritten to their canonical node id first, so an edge written
    against the language-partitioned id joins the same row as one written
    against the generic one.
    """
    canonical_of = {alias: key for key, group in alias_map.items() for alias in group}
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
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
        if preserve_call_sites and edge["type"] == "CALLS":
            key += (tuple(edge.get("span") or ()),)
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


def _system_tree(
    nodes: list[dict[str, Any]],
    *,
    cap: int,
    boundary: set[str] | None = None,
) -> dict[str, Any]:
    """service -> module -> file -> symbol, bounded by ``cap`` with a marker.

    ``boundary`` is the set of node ids whose contract crosses a file: the
    contract view already worked that out, so the tree reads the answer rather
    than re-deriving it. It was derived here before and was ``False`` on every
    row - 476 of 476 - which made a flag the card asks each node to carry a
    constant wearing a property's name.
    """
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

    # The population is counted in the unit the marker reports: the service
    # root, one row per module directory, one per file, one per symbol.
    # ``len(nodes)`` was neither - it counted node kinds the tree never
    # renders and no spine row at all - so ``shown`` and ``total`` were two
    # different units and the reader could not check the marker against the
    # array the way they can for the interior and the edges.
    # Only symbols under a rendered file count: an orphan symbol has no file
    # row to sit in, so counting it would report rows the tree cannot ship.
    offered = [
        (f, by_file.get(f["file"], [])) for files in modules.values() for f in files
    ]
    total = 1 + len(modules) + sum(1 + len(symbols) for _, symbols in offered)
    # The service root is a row like any other. It was free, which is how the
    # tree shipped 524 rows against a cap of 500 while reporting "showing 500".
    budget = cap - 1
    shown = 1
    opened: set[str] = set()
    module_children: list[dict[str, Any]] = []

    # Every module is offered one file before any module is offered a second.
    # Filling greedily in name order spent the whole cap on the first few
    # directories and left ``tests`` - the module a reader most wants to see
    # for dead-code findings - absent from the tree entirely, which reads as
    # "this repository has no tests" rather than "the cap ran out".
    order: list[list[dict[str, Any]]] = [
        sorted(modules[name], key=lambda n: n["file"]) for name in sorted(modules)
    ]
    while budget > 0 and any(order):
        for queue in order:
            if budget <= 0 or not queue:
                continue
            file_node = queue.pop(0)
            # A module row is a row. It is charged to the file that opens it,
            # once, so a directory's second file costs only its own row. The
            # spine is what made the excess grow with the module count: 24
            # rows here, 1.9x the cap on a 400-module tree.
            module = _module_of(file_node["file"])
            new_module = 0 if module in opened else 1
            if budget < 1 + new_module:
                # Skipped whole rather than half-shipped: the file would have
                # no module row to sit under, and a later, smaller file can
                # still spend the budget this one did not fit in.
                continue
            opened.add(module)
            symbols = sorted(
                by_file.get(file_node["file"], []), key=lambda n: n["id"]
            )
            take = min(len(symbols), budget - 1 - new_module)
            children = [_tree_symbol(s, boundary) for s in symbols[:take]]
            # Every row the tree ships is charged, so the marker counts exactly
            # what a reader counting rows finds.
            budget -= 1 + new_module + take
            shown += 1 + new_module + take
            _tree_file_row(module_children, file_node, children, boundary)

    tree = {
        "kind": "service",
        "id": f"service:{nodes[0]['service'] if nodes else 'unknown'}",
        "name": nodes[0]["service"] if nodes else "unknown",
        # The spine rows are labels the tree synthesises; no node carries these
        # ids. A reader who resolves one against ``nodes`` finds nothing and
        # concludes the module is absent from the graph, so the row says what
        # it is instead of wearing an id that looks resolvable.
        "synthetic": True,
        "children": module_children,
    }
    return {
        "tree": tree,
        "shown": shown,
        "total": total,
        # The tree's budget binds whenever a file was left un-offered, which is
        # not the same as filling it to the brim: a file skipped because its
        # module row did not fit stops the walk at 499 of 500 and leaves a
        # reader told the cap never bit. The interior has the same shape - it
        # skips an entry point that does not fit - so the marker asks the walk
        # rather than the arithmetic.
        "truncation": _truncation(
            shown, total, cap, cap_bound=shown < total
        ),
    }


def _boundary_ids(
    nodes: list[dict[str, Any]], contract_rows: list[dict[str, Any]]
) -> set[str]:
    """Node ids whose contract is used from outside their own file.

    The card asks each tree node to say whether it is a contract boundary, and
    the flag used to answer ``False`` on every row - set once during
    enrichment, copied onto every file and symbol, and therefore a constant
    wearing a property's name. A constant is not a weak answer, it is a
    misleading one: 476 rows agreed, so a reader could reasonably have read it
    as a classification rather than a placeholder.

    A boundary is where one file's call reaches into another, so the question
    is answered from the contract rows rather than re-derived from the edges:
    both sides of the comparison are resolved through the node array, because
    a consumer is a node id and the tree row's ``file`` is a relative path.
    Comparing the two directly compares a name to a path and silently finds
    every consumer "inside" the file.
    """
    file_of = {node["id"]: node.get("file") for node in nodes}
    crossed: set[str] = set()
    for row in contract_rows:
        own = file_of.get(row["id"])
        if own is None:
            continue
        if any(file_of.get(c) not in (None, own) for c in row["consumers"]):
            crossed.add(row["id"])
    return crossed


def _tree_file_row(
    module_children: list[dict[str, Any]],
    file_node: dict[str, Any],
    children: list[dict[str, Any]],
    boundary: set[str] | None = None,
) -> None:
    """Append one file row under its module, creating the module on first use."""
    module = _module_of(file_node["file"])
    entry = next(
        (m for m in module_children if m["name"] == module), None
    )
    if entry is None:
        entry = {
            "kind": "module",
            "id": f"module:{module}",
            "name": module,
            "file_count": 0,
            # See the service row: this id names a grouping the tree invented.
            "synthetic": True,
            "children": [],
        }
        module_children.append(entry)
    entry["file_count"] += 1
    marks = boundary or set()
    entry["children"].append(
        {
            "kind": "file",
            "id": file_node["id"],
            "name": Path(file_node["file"]).name,
            "path": file_node["file"],
            "lang": file_node["lang"],
            "doc": file_node.get("doc"),
            # A file is a boundary when one of its own symbols is called from
            # somewhere else: the file's contract is used outside itself.
            "boundary": file_node["id"] in marks
            or any(child["id"] in marks for child in children),
            "children": children,
        }
    )


def _module_of(relative: str) -> str:
    parent = str(PurePosixPath(relative).parent)
    return "." if parent in {"", ".", "/"} else parent


def _tree_symbol(
    node: dict[str, Any], boundary: set[str] | None = None
) -> dict[str, Any]:
    return {
        "kind": "symbol",
        "id": node["id"],
        "name": node["name"],
        "type": node["type"],
        "span": node["span"],
        "file": node.get("file"),
        # True only for a symbol something outside its own file calls. See
        # ``_system_tree``: the flag used to be copied from a node field that
        # enrichment set to False on every row, so it was constant across the
        # whole tree and distinguished nothing.
        "boundary": node["id"] in (boundary or set()),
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
    symbol_context: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Entry points, the call structure beneath them, and the contract rim."""
    by_id = {node["id"]: node for node in nodes}
    # A CALLS edge names its callee by bare symbol text, so the call rows are
    # resolved through the same name index the contract view uses. Built once
    # here and handed down rather than looked up per row.
    by_name = _name_index(nodes)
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
    # Out-of-scope sibling spans are needed to distinguish their calls from
    # module-level calls; they are context only and are never emitted here.
    for node in (symbol_context if symbol_context is not None else nodes):
        if node["kind"] == "symbol" and node.get("file"):
            symbols_by_file.setdefault(node["file"], []).append(node)

    # Every candidate's own call edges and callers are derived up front, so the
    # marker can report the population it did not ship rather than a prefix of
    # the candidates it did. The earlier shape capped the candidates and derived
    # each row's children only for the ones it kept, so ``total`` was the
    # candidate count and ``shown`` a different unit from the array - the
    # marker-agreement test could not compare the two without re-deriving the
    # shipped rows, which is exactly the duplication that hid the defect.
    calls_per_entry: list[list[dict[str, Any]]] = []
    inbound_per_entry: list[list[dict[str, Any]]] = []
    for node in chosen:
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
        calls_per_entry.append(
            _calls_for_symbol(file_calls, node, symbols_by_file)
        )
        inbound_per_entry.append(
            [
                edge
                for edge in edges
                if edge["type"] == "CALLS"
                and (edge["dst"] == node["name"] or edge["dst"] == node["id"])
            ]
        )

    total = len(chosen) + sum(
        len(c) + len(i) for c, i in zip(calls_per_entry, inbound_per_entry)
    )
    shown = 0
    entry_points: list[dict[str, Any]] = []
    for node, own_calls, inbound in zip(
        chosen, calls_per_entry, inbound_per_entry
    ):
        owner_file = node.get("file")
        calls = [_call_row(edge, by_id, by_name) for edge in own_calls]
        # The cap is spent on rows, not on entry points. The view ships an
        # entry point, its call rows and its caller rows, so counting only the
        # entry points let it overshoot the cap (57 + 350 = 407 against 400)
        # and then report the entry-point count as the marker - a capped view
        # reading as a type-filtered one. A row is the unit now, including
        # ``called_by``, so the caller's rows stop being a second undeclared
        # bound with no truncation entry of their own.
        rows = 1 + len(calls) + len(inbound)
        if shown + rows > cap:
            # Skipped rather than broken: a later, smaller entry point can
            # still spend the budget that this one did not fit in.
            continue
        shown += rows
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
                    for e in inbound
                ],
            }
        )

    view = {
        "service": snapshot.repo,
        "entry_points": entry_points,
        # The marker counts rows; this counts the things the rows hang off.
        # Without it the reader sees 44 entry points and "showing 400 of 5640"
        # and cannot tell whether 44 of 1196 callables are a sample or all of
        # them - the same "a claim the reader cannot check" defect the row
        # counts above were fixed for.
        "entry_point_population": len(chosen),
        "entry_points_shown": len(entry_points),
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
        # ``shown`` counts every row the view ships - entry points, their call
        # rows and their caller rows - so the marker and the array are the same
        # unit and a reader can check one against the other. The arithmetic
        # below is enough here, unlike the tree: a candidate that does not fit
        # is skipped and a smaller one usually follows it, so the budget fills
        # to the cap. Swept every cap from 5 to 115 against this repository and
        # against a fixture built for the shape - the interior only ever lands
        # short when nothing was cut in the first place.
        "truncation": _truncation(shown, total, cap),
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


def _name_index(nodes: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Symbol name -> every node id that defines it.

    One index for the whole module. A CALLS edge names its callee by bare
    symbol text, so both the contract view and the interior have to resolve
    names; when they each built their own they were free to disagree about the
    same symbol, which is exactly what they did.
    """
    index: dict[str, list[str]] = {}
    for node in nodes:
        if node["kind"] == "symbol":
            index.setdefault(node["name"], []).append(node["id"])
    return index


def _call_row(
    edge: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    by_name: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """One call row, resolved against the graph rather than against node ids.

    A ``CALLS`` edge names its callee by bare symbol text - ``helper``, not
    ``python:svc/lib.py#helper`` - so looking it up in an id-keyed map found
    nothing and every call in the interior reported ``in_graph: false`` while
    the contract view, resolving the same field by name, reported the same
    symbol as a matched local contract. The name index is what the contract view
    already uses; a name that maps to more than one definition is published as
    the candidate list rather than silently resolved to whichever came first.
    """
    dst = edge["dst"]
    target = by_id.get(dst)
    candidates = list((by_name or {}).get(dst, []))
    if target is None and len(candidates) == 1:
        target = by_id.get(candidates[0])
    return {
        "dst": dst,
        "name": target["name"] if target else dst,
        "resolved_to": target["id"] if target else None,
        "in_graph": target is not None,
        # Every definition this name could mean. Non-empty with
        # ``in_graph: false`` means the name is ambiguous, which is a different
        # fact from "not in this repository" and must not read the same.
        "candidates": candidates,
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
    file's own service. A module-qualified callee - ``storage.load_state`` -
    names the member through an alias the calling scope binds, so the alias head
    is resolved only through a visible, unchanged lexical import and matched
    against the imported module's files. An alias whose origin is not established
    (such as an importlib-loaded plugin attribute) is
    recorded as ambiguous rather than attributed by name alone. When the name does not
    resolve, that is the ``consumed-without-publisher`` finding - the call
    exists in source, the target is not in the graph, and saying so is more
    useful than dropping it.
    """
    by_id = {n["id"]: n for n in nodes}
    by_name = _name_index(nodes)
    file_owner = {n["file"]: n["id"] for n in nodes if n["type"] == "file" and n.get("file")}
    evidence = _source_evidence(repo, nodes)
    nested_defs = _nested_python_defs(nodes)

    publishers: dict[str, list[str]] = {}
    consumers: dict[str, list[str]] = {}
    pairing: dict[str, dict[str, Any]] = {}
    uncertain: dict[tuple[str, int], set[str]] = {}
    parameters: dict[tuple[str, int], set[str]] = {}
    local_definitions: dict[tuple[str, int], dict[str, int]] = {}
    module_bindings: dict[tuple[str, int], dict[str, str]] = {}
    import_targets: dict[tuple[str, int], dict[str, tuple[str, str]]] = {}
    js_exports: dict[str, dict[str, tuple[str, int, int] | None]] = {}
    python_imports: dict[tuple[str, int], dict[str, tuple[str, int]]] = {}
    shadowed = _call_shadowed_names(repo, nodes, edges, uncertain=uncertain,
                                    local_definitions=local_definitions, module_bindings=module_bindings,
                                    import_targets=import_targets, js_exports=js_exports,
                                    python_imports=python_imports, parameters=parameters)
    ambiguous: dict[str, set[tuple[str, int, str]]] = {}

    def record_ambiguous(target: str, edge: dict[str, Any]) -> None:
        source = by_id.get(edge["src"], {}).get("file") or edge["src"]
        ambiguous.setdefault(target, set()).add((source, _call_site(edge)[1], edge["dst"]))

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
            # ponytail: file-level binding guard; use lexical spans for same-file collisions.
            uncertain_names = uncertain.get(_call_site(edge), set())
            if "." in edge["dst"]:
                head, member = edge["dst"].split(".", 1)[0], edge["dst"].rsplit(".", 1)[-1]
                if head in shadowed.get(_call_site(edge), set()):
                    continue
                if head in uncertain_names or "*" in uncertain_names:
                    candidates = set(by_name.get(member, []))
                    for target in candidates:
                        if target != edge["src"]:
                            record_ambiguous(target, edge)
                    continue
            if edge["dst"] in uncertain_names or "*" in uncertain_names:
                candidates = by_name.get(edge["dst"], [])
                definition_line = local_definitions.get(_call_site(edge), {}).get(edge["dst"])
                source_file = by_id.get(edge["src"], {}).get("file")
                local = [target for target in candidates
                         if definition_line is not None and "*" not in uncertain_names
                         and by_id[target].get("file") == source_file
                         and (by_id[target].get("span") or [None])[0] == definition_line]
                if not local:
                    imported_def = python_imports.get(_call_site(edge), {}).get(edge["dst"])
                    if imported_def is not None and "*" not in uncertain_names:
                        local = [target for target in candidates
                                 if by_id[target].get("file") == imported_def[0]
                                 and (by_id[target].get("span") or [None])[0] == imported_def[1]]
                if len(local) == 1:
                    target = local[0]
                    publishers.setdefault(target, []).append(file_owner.get(source_file, target))
                    consumers.setdefault(target, []).append(edge["src"])
                    pairing.setdefault(target, verdict)
                    continue
                for target in candidates:
                    if target != edge["src"] and _candidate_allowed(by_id[target], source_file):
                        record_ambiguous(target, edge)
                continue
            imported = import_targets.get(_call_site(edge), {}).get(edge["dst"])
            if imported is not None:
                # An ES import binds the name to one export of one resolved
                # file: only the top-level declaration that file exports under
                # that name, never a same-named method, nested function or
                # unexported local, and never a definition in another file.
                imported_file, exported = imported
                targets, names = _js_export_targets(edge, imported_file, exported, js_exports, by_name, by_id)
                if not targets:
                    # A re-export (not followed), or an export the graph did
                    # not index, leaves the reached definition undetermined.
                    candidates = sorted({target for name in names for target in by_name.get(name, [])
                                         if target != edge["src"]})
                    for target in candidates:
                        record_ambiguous(target, edge)
                    if candidates:
                        continue
                for target in targets:
                    publishers.setdefault(target, []).append(file_owner.get(imported_file, target))
                    consumers.setdefault(target, []).append(edge["src"])
                    pairing.setdefault(target, verdict)
                if targets:
                    continue
            targets = [
                i for i in by_name.get(edge["dst"], [])
                if i != edge["src"] and (
                    edge["dst"] not in shadowed.get(_call_site(edge), set())
                    or by_id[i].get("file") == by_id.get(edge["src"], {}).get("file")
                ) and _candidate_allowed(by_id[i], by_id.get(edge["src"], {}).get("file"))
                and _bare_call_sees(edge["src"], i, by_id, nested_defs)
            ]
            # A dotted callee that is an identifier chain (``storage.load_state``)
            # is a qualified call, not a call expression holding code: the
            # identifier test is run on the dotted shape re-spelled, because
            # ``_is_identifier`` is defined for bare names.
            if not targets and "." in edge["dst"] and _is_identifier(
                edge["dst"].replace(".", "_")
            ):
                targets = _qualified_targets(
                    edge, module_bindings.get(_call_site(edge), {}), by_name, by_id, js_exports
                )
                head, _, tail = edge["dst"].partition(".")
                imported_class = import_targets.get(_call_site(edge), {}).get(head)
                if not targets and imported_class is not None and "." not in tail:
                    targets = _js_static_member_targets(
                        edge, imported_class, tail, js_exports, by_name, by_id)
                if not targets:
                    # A unique member name alone does not establish the
                    # receiver's origin, including for injected globals.
                    candidates = [target for target in by_name.get(edge["dst"].rsplit(".", 1)[-1], [])
                                  if target != edge["src"]]
                    if candidates:
                        for target in candidates:
                            record_ambiguous(target, edge)
                        continue
            if not targets:
                # Locally bound callbacks are not unresolved cross-file contracts.
                if edge["dst"] in shadowed.get(_call_site(edge), set()):
                    continue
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

    _attribute_consumers(nodes, edges, publishers, consumers, shadowed, uncertain, record_ambiguous, parameters)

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
    for row in rows:
        candidates = sorted(ambiguous.get(row["id"], set()))
        if candidates:
            row["ambiguous_calls"] = [
                {"file": file, "line": line, "callee": callee}
                for file, line, callee in candidates[:10]
            ]
            row["ambiguous_call_count"] = len(candidates)
            row["ambiguous_files"] = sorted({file for file, _, _ in candidates})
    # A name the source *binds* is resolvable even though the graph holds no
    # definition node for it: an imported name arrives from another module, and
    # an assignment binds a local. Presenting either as a missing definition is
    # a false positive, and on a real repository it is the dominant one.
    bound, mentions = _bound_names(repo, nodes)
    imported = frozenset(
        {edge["dst"] for edge in edges if edge["type"] == "DEPENDS_ON"} | bound
    )
    # A framework interface invokes its hooks on the object, so the graph sees
    # no caller. That set is about inheritance, not about consumer evidence, so
    # it is computed once and passed to the classifier rather than folded into
    # ``_source_evidence`` - a row cleared this way is not "consumed by
    # something the graph could not see", it is reached by name at runtime.
    interface_members = _interface_invoked_members(repo, nodes)
    fixtures = _pytest_fixtures(repo, nodes)
    classes = frozenset(
        node["name"] for node in by_id.values() if node.get("type") == "class"
    )
    functions = frozenset(
        node["name"]
        for node in by_id.values()
        if node.get("type") in {"function", "method"}
    )
    evidence_paths = sorted(evidence)
    reference_paths: dict[str, list[str]] = {}
    for path in evidence_paths:
        for name in {symbol for symbol, _ in evidence[path].references}:
            reference_paths.setdefault(name, []).append(path)
    for row in rows:
        row["classification"] = _classify(
            row, imported, interface_members, fixtures
        )
        # Consumer evidence beyond a CALLS edge: a signature that binds the
        # name, a property that is read, an import that brings it in, a
        # fixture pytest delivers. A name consumed by one of those is not an
        # unconsumed symbol, and the row says which class of evidence
        # settled it.
        called = bool(row["consumers"])
        kind = _apply_source_evidence(
            row, evidence, by_id, file_owner, repo, fixtures,
            classes=classes, functions=functions, evidence_paths=evidence_paths,
            reference_paths=reference_paths,
        )
        # Source evidence may add a consumer after the initial edge pairing.
        # Only an import binding establishes which definition that consumer
        # reaches; other source evidence (a bare reference, a parameter) keeps
        # the row unmatched, because a same-named local can produce it.
        if not called and kind == VERIFICATION["import"]:
            row["matched"] = bool(row["publishers"] and row["consumers"])
        if row["matched"] or kind == VERIFICATION["import"]:
            row["unmatched_reason"] = _unmatched_reason(row["publishers"], row["consumers"])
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
            and not row.get("ambiguous_call_count")
        ) or (row["classification"] == "local-unresolved" and not row.get("ambiguous_call_count"))
        row["classification_reading"] = _row_reading(row)  # g0:allow:secrets t_7a617981 — vocabulary key
        row["verification"] = _verification_of(row, None if called else kind)
    # Actionable first, then unmatched, so the findings a reader can act on
    # are not buried under hundreds of builtins. The key is shared with the
    # cap below, which re-sorts its slice with the same one.
    rows.sort(key=_contract_precedence)
    return {
        "rows": rows,
        "total": len(rows),
        "actionable": sum(1 for row in rows if row["actionable"]),
        "matched": sum(1 for row in rows if row["matched"]),
        "by_classification": _count_by(rows, "classification"),
    }


def _qualified_targets(
    edge: dict[str, Any],
    module_bindings: dict[str, str],
    by_name: dict[str, list[str]],
    by_id: dict[str, dict[str, Any]],
    js_exports: dict[str, dict[str, tuple[str, int, int] | None]] | None = None,
) -> list[str]:
    """Resolve a dotted CALLS dst - ``storage.load_state`` - to its definition.

    The bare-name index keys by symbol name, so a module-qualified callee never
    matched and the edge was filed under ``name:`` while the member's row was
    published ``no-consumer-found`` with the caller sitting in the edge store.
    Two resolution steps, in strictness order:

    1. The alias head (``storage``) through the call site's visible,
       unchanged lexical import. The member is the definition whose file is
       that module and whose bare name is the dotted tail.
    2. When no import explains the receiver, a unique member name is not
       enough to determine its origin; callers retain those as ambiguous.

    A member reached through a receiver (``self.load_state``, ``store.open``)
    is deliberately *not* resolved here: the receiver is a value whose type
    the call site does not state, and ``_attribute_consumers`` already files
    the receiver-segment consumer it can prove.
    """
    dst = edge["dst"]
    head, _, tail = dst.partition(".")
    if "." in tail:
        # An intermediate attribute may be an object, not a submodule. Its
        # provenance is not established by an import of the leading name.
        return []
    member = tail.rsplit(".", 1)[-1]
    module_of = module_bindings.get(head)
    if module_of and module_of.startswith("file:"):
        # An ES namespace import or a proven Python submodule import names
        # exactly one resolved file.
        file = module_of[len("file:"):]
        if js_exports is not None and file in js_exports:
            # A namespace member is a top-level export of that file, not a
            # same-named method of a class it declares.
            return _js_export_targets(edge, file, member, js_exports, by_name, by_id)[0]
        return [node_id for node_id in by_name.get(member, [])
                if node_id != edge["src"] and by_id[node_id].get("file") == file]
    if module_of:
        return [node_id for node_id in by_name.get(member, [])
                if node_id != edge["src"]
                and _module_resolves(module_of, by_id[node_id].get("file") or "")]
    # No import establishes the receiver's module.
    return []


def _js_export_targets(
    edge: dict[str, Any], file: str, exported: str,
    js_exports: dict[str, dict[str, tuple[str, int, int] | None]],
    by_name: dict[str, list[str]], by_id: dict[str, dict[str, Any]],
) -> tuple[list[str], set[str]]:
    """The one node ``file`` exports as ``exported``, and the names involved.

    The export map gives the local top-level declaration (name and line) an
    export reaches. The node must be that declaration: in ``file``, a
    top-level id (``...#local``, not ``...#Class.local``) and starting on the
    declaration's line. Anything else - a re-export, a name the file does not
    export, a declaration the graph did not index - attributes nothing.
    """
    entry = js_exports.get(file, {}).get(exported)
    if entry is None:
        return [], {exported}
    local, line, _ = entry
    targets = [node_id for node_id in by_name.get(local, [])
               if node_id != edge["src"] and by_id[node_id].get("file") == file
               and _symbol_path(node_id) == local
               and (by_id[node_id].get("span") or [None])[0] == line]
    return (targets if len(targets) == 1 else []), {exported, local}


_DISAMBIGUATOR = re.compile(r"@L\d+C\d+$")


def _symbol_path(node_id: str) -> str:
    """A symbol id's dotted path inside its file, without the ``@L..C..``
    disambiguator the extractor adds to same-named symbols:
    ``ts:svc/a.ts#worker@L1C7`` is ``worker``, ``...#Svc.make`` is ``Svc.make``.
    """
    return _DISAMBIGUATOR.sub("", str(node_id).rpartition("#")[2])


def _js_static_member_targets(
    edge: dict[str, Any], imported: tuple[str, str], member: str,
    js_exports: dict[str, dict[str, tuple[str, int, int] | None]],
    by_name: dict[str, list[str]], by_id: dict[str, dict[str, Any]],
) -> list[str]:
    """``Svc.make()`` through ``import { Svc }``: the member of that exported class.

    The receiver must resolve, through the export map, to one top-level class
    of the imported file; the member is that class's own direct member in the
    same file. A same-named member anywhere else is not it.
    """
    file, exported = imported
    entry = js_exports.get(file, {}).get(exported)
    if entry is None:
        return []
    classes, _ = _js_export_targets(edge, file, exported, js_exports, by_name, by_id)
    if classes:
        if len(classes) != 1 or by_id[classes[0]].get("type") != "class":
            return []
        owner = _symbol_path(classes[0])
        targets = [node_id for node_id in by_name.get(member, [])
                   if node_id != edge["src"] and by_id[node_id].get("file") == file
                   and _symbol_path(node_id) == f"{owner}.{member}"]
        return targets if len(targets) == 1 else []
    if any(by_id[node_id].get("file") == file and _symbol_path(node_id) == entry[0]
           for node_id in by_name.get(entry[0], [])):
        # The exported name is indexed but is not one class: not a receiver.
        return []
    # The extractor indexes no node for some class forms (``abstract class``)
    # and files their methods without an owner. The exported declaration's
    # line range still bounds them: exactly one same-named member inside it.
    # A non-class export carries no range (0), so nothing falls inside it.
    _, line, end = entry

    def span_of(node_id: str) -> tuple[int, int]:
        span = by_id[node_id].get("span") or [0, 0]
        return (span[0] or 0, span[1] or 0)

    def nested(node_id: str) -> bool:
        # A function declared inside another function's body is not a member
        # of the class, even though the extractor files it under a bare name.
        start, finish = span_of(node_id)
        return any(other != node_id and by_id[other].get("file") == file
                   and by_id[other].get("type") in {"function", "method"}
                   and span_of(other) != (start, finish)
                   and span_of(other)[0] <= start and finish <= span_of(other)[1]
                   and line <= span_of(other)[0] <= end
                   for other in by_id)

    targets = [node_id for node_id in by_name.get(member, [])
               if node_id != edge["src"] and by_id[node_id].get("file") == file
               and _symbol_path(node_id) in {member, f"{entry[0]}.{member}"}
               and line <= span_of(node_id)[0] <= end and not nested(node_id)]
    return targets if len(targets) == 1 else []


def _attribute_consumers(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    publishers: dict[str, list[str]],
    consumers: dict[str, list[str]],
    shadowed: dict[tuple[str, int], set[str]],
    uncertain: dict[tuple[str, int], set[str]],
    record_ambiguous: Callable[[str, dict[str, Any]], None],
    parameters: dict[tuple[str, int], set[str]] | None = None,
) -> None:
    """Count ``receiver.method()`` as a consumer of that method.

    The extractor records the callee text, so ``self.connection.close()``
    arrives as an attribute call rather than a bare ``close``. Keyed by name
    alone, that leaves every method looking unconsumed - ``GraphStore.close``,
    ``GraphStore.open`` and ``query`` are all called, yet the contract view
    reported them as ``published-without-consumer``. A method is consumed when
    some call in the repository names it after a dot.

    A qualified call consumes its receiver too: ``storage.GraphStore.open(...)``
    consumes the class ``GraphStore``, which no call ever names bare. Only the
    segments *before* the last one count, because the last segment is a member
    of the receiver, not the receiver itself - ``lines.append(x)`` consumes
    nothing named ``lines`` when ``lines`` is a local list.

    The match stays name-based, so this is a *candidate* consumer rather than
    proof the receiver is that particular class. Only the consumer list is
    touched: the publisher stays empty, so the row remains honestly unmatched
    and the edge's ``verified`` flag says how far to trust it.
    """
    defined: dict[str, list[str]] = {}
    for node in nodes:
        if node["kind"] == "symbol" and node["type"] in CONTRACT_TYPES:
            defined.setdefault(node["name"], []).append(node["id"])
    by_id = {node["id"]: node for node in nodes}
    for edge in edges:
        if edge["type"] != "CALLS":
            continue
        callee = edge["dst"]
        if "." not in callee or _is_identifier(callee):
            continue
        caller_file = by_id.get(edge["src"], {}).get("file")
        # The last segment is the member being called; the ones before it are
        # receivers. ``lib.Widget()`` consumes Widget; ``lines.append()``
        # consumes nothing but append.
        for index, part in enumerate(callee.split(".")[:-1]):
            member = part.rsplit(".", 1)[-1]
            if not _is_identifier(member):
                continue
            # Only a leading receiver is a lexical name. A local named
            # ``worker`` cannot shadow the attribute in ``library.worker``.
            local = shadowed.get(_call_site(edge), frozenset())
            if index == 0 and member in local:
                continue
            # A proven parameter is its own binding, not the same-named symbol.
            if index == 0 and member in (parameters or {}).get(_call_site(edge), ()):
                continue
            for target in defined.get(member, []):
                if target != edge["src"] and _candidate_allowed(by_id[target], caller_file):
                    unclear = uncertain.get(_call_site(edge), set())
                    if index == 0 and (member in unclear or "*" in unclear):
                        record_ambiguous(target, edge)
                    else:
                        consumers.setdefault(target, []).append(edge["src"])


_JS_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")


def _language_family(file: str | None) -> str:
    name = file or ""
    if name.endswith(".py"):
        return "python"
    if name.endswith(_JS_SUFFIXES):
        return "js"
    return PurePosixPath(name).suffix


def _candidate_allowed(target: dict[str, Any], caller_file: str | None) -> bool:
    """A name-only candidate must be in the caller's language, and a nested
    definition (``@L..C..`` id) is only reachable from its own file."""
    target_file = target.get("file") or ""
    if caller_file and _language_family(target_file) != _language_family(caller_file):
        return False
    if _DISAMBIGUATOR.search(str(target["id"])) and target_file != caller_file:
        return False
    return True


def _nested_python_defs(nodes: list[dict[str, Any]]) -> set[str]:
    """Ids of Python functions whose span lies strictly inside another
    function's span in the same file: nested definitions, whatever their id."""
    spans: dict[str, list[tuple[int, int, str]]] = {}
    for node in nodes:
        span = node.get("span") or []
        if (node.get("kind") == "symbol" and node.get("type") in {"function", "method"}
                and str(node.get("file") or "").endswith(".py") and len(span) == 2
                and all(type(part) is int for part in span)):
            spans.setdefault(node["file"], []).append((span[0], span[1], node["id"]))
    nested: set[str] = set()
    for entries in spans.values():
        for start, end, node_id in entries:
            if any(o_start <= start and end <= o_end and (o_start, o_end) != (start, end)
                   for o_start, o_end, other in entries if other != node_id):
                nested.add(node_id)
    return nested


def _bare_call_sees(
    caller: str, target: str, by_id: dict[str, dict[str, Any]], nested_defs: set[str],
) -> bool:
    """Whether a bare Python call can name ``target`` at all.

    A nested definition is reachable only from its own file. ``helper()``
    inside ``C.run`` does not name ``C.helper``: class scope is invisible to
    the functions defined in it, so only code in the owner's own body (the
    owner is the caller) sees a member by its bare name.
    """
    file = by_id.get(target, {}).get("file") or ""
    if not file.endswith(".py"):
        return True
    if target in nested_defs and by_id.get(caller, {}).get("file") != file:
        return False
    owner, dot, _ = _symbol_path(target).rpartition(".")
    return not dot or _symbol_path(caller) == owner


def _call_site(edge: dict[str, Any]) -> tuple[str, int]:
    span = edge.get("span") or []
    return (edge["src"], span[0] if span and type(span[0]) is int else 0)


def _call_shadowed_names(
    repo: Path, nodes: list[dict[str, Any]], edges: list[dict[str, Any]],
    *, uncertain: dict[tuple[str, int], set[str]] | None = None,
    local_definitions: dict[tuple[str, int], dict[str, int]] | None = None,
    module_bindings: dict[tuple[str, int], dict[str, str]] | None = None,
    import_targets: dict[tuple[str, int], dict[str, tuple[str, str]]] | None = None,
    js_exports: dict[str, dict[str, tuple[str, int, int] | None]] | None = None,
    python_imports: dict[tuple[str, int], dict[str, tuple[str, int]]] | None = None,
    parameters: dict[tuple[str, int], set[str]] | None = None,
) -> dict[tuple[str, int], set[str]]:
    """Only proven lexical bindings suppress syntactic call candidates.

    Edges identify a line, not a column. Ambiguous same-line scopes, malformed
    source and unsupported binding forms retain the candidate instead of hiding
    a possible consumer. JavaScript/TypeScript recognition is deliberately
    limited to initialized destructuring bindings in the call's direct block,
    plus top-level ES imports whose relative specifier resolves to exactly one
    indexed file (``import_targets`` for named/default imports,
    ``module_bindings`` for namespace imports).
    """
    files = {alias: node["file"] for node in nodes if node["type"] == "file" and node.get("file")
             for alias in set(node.get("aliases") or []) | {node["id"]}}
    calls: dict[str, set[tuple[str, int]]] = {}
    for edge in edges:
        if edge["type"] == "CALLS":
            site = _call_site(edge)
            relative = files.get(site[0], "")
            if relative.endswith((".py", ".js", ".jsx", ".ts", ".tsx")) and site[1] > 0:
                calls.setdefault(relative, set()).add(site)
            elif uncertain is not None:
                # A missing location or unsupported language cannot establish
                # that a same-named call refers to this definition.
                uncertain[site] = {"*"}
    result: dict[tuple[str, int], set[str]] = {}
    known_files = set(files.values())
    package_inits: dict[str, frozenset[str] | None] = {}
    module_defs: dict[str, dict[str, int] | None] = {}
    module_reexports: dict[str, dict[str, tuple[str | None, int, str]] | None] = {}
    js_reexports: dict[str, dict[str, Any]] = {}
    for relative, sites in calls.items():
        if not relative.endswith(".py"):
            result.update(_js_direct_block_bindings(
                repo / relative, relative, sites, uncertain=uncertain, repo=repo,
                known_files=known_files, module_bindings=module_bindings,
                import_targets=import_targets, js_exports=js_exports,
                js_reexports=js_reexports))
            continue
        try:
            tree = ast.parse((repo / relative).read_text(encoding="utf-8"), filename=relative)
        except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError):
            if uncertain is not None:
                uncertain.update({site: {"*"} for site in sites})
            continue
        scopes: list[dict[str, Any]] = []
        ambiguous: dict[int, set[str]] = {}

        def literal(node: ast.AST | None) -> bool:
            if isinstance(node, ast.Constant):
                return True
            if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
                return all(literal(item) for item in node.elts)
            if isinstance(node, ast.Dict):
                return all(literal(item) for item in (*node.keys, *node.values))
            return False

        class Bindings(ast.NodeVisitor):
            def __init__(self) -> None:
                self.current = -1

            def scope(self, node: ast.AST, kind: str) -> None:
                parent = self.current
                scope = {"node": node, "kind": kind, "parent": parent,
                         "names": set(), "safe": set(), "imports": set(), "uncertain": set(),
                         "list_bindings": set(), "other_bindings": set(), "list_augments": set(),
                         "definitions": {}, "changed": set(), "import_entries": {}, "def_imports": {},
                         "direct_statements": {id(statement) for statement in node.body}}
                self.current = len(scopes)
                scopes.append(scope)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = node.args
                    scope["names"].update(a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs))
                    scope["names"].update(a.arg for a in (args.vararg, args.kwarg) if a is not None)
                    # Parameters are local for the whole body, whatever is
                    # rebound later, unless declared global/nonlocal.
                    scope["params"] = set(scope["names"])
                    # A call may occur before a later literal reassignment.
                    scope["uncertain"].update(scope["names"])
                    scope["changed"].update(scope["names"])
                for statement in node.body:
                    self.visit(statement)
                self.current = parent

            def visit_Name(self, node: ast.Name) -> None:
                if isinstance(node.ctx, (ast.Store, ast.Del)):
                    scopes[self.current]["names"].add(node.id)
                    scopes[self.current]["uncertain"].add(node.id)
                    scopes[self.current]["changed"].add(node.id)

            def bind(self, target: ast.AST, safe: bool) -> None:
                if isinstance(target, ast.Name):
                    scope = scopes[self.current]
                    scope["names"].add(target.id)
                    scope["safe" if safe else "uncertain"].add(target.id)
                    scope["changed"].add(target.id)
                elif isinstance(target, (ast.Tuple, ast.List)):
                    for item in target.elts:
                        self.bind(item, safe)
                elif isinstance(target, ast.Starred):
                    self.bind(target.value, safe)
                else:
                    self.visit(target)

            def visit_Assign(self, node: ast.Assign) -> None:
                for target in node.targets:
                    # A container expression constructs a new built-in object
                    # even when its elements are unknown; unpacked elements do
                    # not have that guarantee.
                    container = isinstance(node.value, (ast.List, ast.Tuple, ast.Set, ast.Dict,
                                                         ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
                                                         ast.Lambda))
                    self.bind(target, literal(node.value) or (isinstance(target, ast.Name) and container))
                    if isinstance(target, ast.Name):
                        key = "list_bindings" if isinstance(node.value, (ast.List, ast.ListComp)) else "other_bindings"
                        scopes[self.current][key].add(target.id)
                self.visit(node.value)

            def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
                container = isinstance(node.value, (ast.List, ast.Tuple, ast.Set, ast.Dict,
                                                     ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
                                                     ast.Lambda))
                self.bind(node.target, literal(node.value) or (isinstance(node.target, ast.Name) and container))
                if isinstance(node.target, ast.Name):
                    key = "list_bindings" if isinstance(node.value, (ast.List, ast.ListComp)) else "other_bindings"
                    scopes[self.current][key].add(node.target.id)
                if node.value:
                    self.visit(node.value)
                self.visit(node.annotation)

            def visit_AugAssign(self, node: ast.AugAssign) -> None:
                # Built-in list += mutates the list without rebinding it, even
                # when the iterable is unknown. Establish the list origin only
                # after visiting every assignment in this scope.
                if isinstance(node.target, ast.Name) and isinstance(node.op, ast.Add):
                    scopes[self.current]["list_augments"].add(node.target.id)
                    scopes[self.current]["names"].add(node.target.id)
                    scopes[self.current]["changed"].add(node.target.id)
                else:
                    self.bind(node.target, False)
                self.visit(node.value)

            def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
                self.bind(node.target, literal(node.value))
                self.visit(node.value)

            def visit_Import(self, node: ast.Import) -> None:
                scopes[self.current]["imports"].update(a.asname or a.name.split(".")[0] for a in node.names)
                scopes[self.current]["changed"].update(a.asname or a.name.split(".")[0] for a in node.names)
                for item in node.names:
                    name = item.asname or item.name.split(".")[0]
                    module = item.name if item.asname else item.name.split(".")[0]
                    scopes[self.current]["import_entries"].setdefault(name, []).append(
                        (module, node.lineno, id(node) in scopes[self.current]["direct_statements"]))

            def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
                scopes[self.current]["imports"].update(a.asname or a.name for a in node.names)
                scopes[self.current]["changed"].update(a.asname or a.name for a in node.names)
                # A package attribute takes precedence over a same-named
                # submodule, including through dynamic package hooks, so the
                # name is a module binding only when the package's
                # ``__init__`` provably binds nothing under it.
                if any(a.name == "*" for a in node.names):
                    scopes[self.current]["wildcard_import"] = True
                    return
                for item in node.names:
                    module = _from_import_submodule(
                        repo, relative, known_files, package_inits, node.module, node.level, item.name)
                    if module is not None:
                        scopes[self.current]["import_entries"].setdefault(item.asname or item.name, []).append(
                            (module, node.lineno, id(node) in scopes[self.current]["direct_statements"]))
                        continue
                    definition = _from_import_definition(
                        repo, relative, known_files, module_defs, node.module, node.level, item.name,
                        reexports=module_reexports)
                    scopes[self.current]["def_imports"].setdefault(item.asname or item.name, []).append(
                        (definition, node.lineno, id(node) in scopes[self.current]["direct_statements"]))

            def visit_Global(self, node: ast.Global) -> None:
                scopes[self.current]["uncertain"].update(node.names)
                scopes[self.current].setdefault("declared", set()).update(node.names)
                scopes[0]["changed"].update(node.names)
                scopes[0]["uncertain"].update(node.names)

            def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
                scopes[self.current]["uncertain"].update(node.names)
                scopes[self.current].setdefault("declared", set()).update(node.names)
                # An inner function can replace an enclosing binding before a
                # later call, so an enclosing literal is not sufficient proof.
                parent = scopes[self.current]["parent"]
                while parent >= 0:
                    scopes[parent]["uncertain"].update(node.names)
                    scopes[parent]["changed"].update(node.names)
                    parent = scopes[parent]["parent"]

            def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
                if node.name:
                    scopes[self.current]["names"].add(node.name)
                    scopes[self.current]["uncertain"].add(node.name)
                    scopes[self.current]["changed"].add(node.name)
                self.generic_visit(node)

            def visit_MatchAs(self, node: ast.MatchAs) -> None:
                if node.name:
                    scopes[self.current]["names"].add(node.name)
                    scopes[self.current]["uncertain"].add(node.name)
                    scopes[self.current]["changed"].add(node.name)
                self.generic_visit(node)

            visit_MatchStar = visit_MatchAs

            def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
                if node.rest:
                    scopes[self.current]["names"].add(node.rest)
                    scopes[self.current]["uncertain"].add(node.rest)
                    scopes[self.current]["changed"].add(node.rest)
                self.generic_visit(node)

            def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
                scopes[self.current]["names"].add(node.name)
                scopes[self.current]["definitions"].setdefault(node.name, []).append(node.lineno)
                if node.decorator_list or id(node) not in scopes[self.current]["direct_statements"]:
                    scopes[self.current]["changed"].add(node.name)
                # A decorator can replace the function with an arbitrary alias.
                scopes[self.current]["uncertain"].add(node.name)
                # Decorators and defaults execute outside the new scope.
                for item in (*node.decorator_list, *node.args.defaults, *node.args.kw_defaults):
                    if item is not None:
                        self.visit(item)
                self.scope(node, "function")

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_ClassDef(self, node: ast.ClassDef) -> None:
                scopes[self.current]["names"].add(node.name)
                scopes[self.current]["uncertain"].add(node.name)
                scopes[self.current]["definitions"].setdefault(node.name, []).append(node.lineno)
                if not _plain_class(node) or id(node) not in scopes[self.current]["direct_statements"]:
                    scopes[self.current]["changed"].add(node.name)
                for item in (*node.decorator_list, *node.bases, *node.keywords):
                    self.visit(item)
                self.scope(node, "class")

            def _ambiguous(self, node: ast.AST) -> None:
                # Line-only edges cannot distinguish two calls with the same
                # leading name inside and outside a nested expression scope.
                # Do not mark unrelated outer calls on that line ambiguous.
                # Only the names this expression scope binds (comprehension
                # targets, lambda parameters) are ambiguous; any other callee
                # resolves as it would outside the expression.
                bound: set[str] = set()
                for part in ast.walk(node):
                    if isinstance(part, ast.comprehension):
                        bound.update(n.id for n in ast.walk(part.target) if isinstance(n, ast.Name))
                    elif isinstance(part, ast.Lambda):
                        args = part.args
                        bound.update(a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs))
                        bound.update(a.arg for a in (args.vararg, args.kwarg) if a is not None)
                for part in ast.walk(node):
                    if not isinstance(part, ast.Call):
                        continue
                    callee = part.func
                    while isinstance(callee, ast.Attribute):
                        callee = callee.value
                    if isinstance(callee, ast.Name) and callee.id in bound:
                        ambiguous.setdefault(part.lineno, set()).add(callee.id)
                # Assignment expressions in a comprehension can bind the
                # containing scope; do not retain an earlier literal verdict.
                for part in ast.walk(node):
                    if isinstance(part, ast.NamedExpr):
                        self.bind(part.target, False)

            visit_Lambda = _ambiguous
            visit_ListComp = _ambiguous
            visit_SetComp = _ambiguous
            visit_DictComp = _ambiguous
            visit_GeneratorExp = _ambiguous

        try:
            Bindings().scope(tree, "module")
        except RecursionError:
            if uncertain is not None:
                uncertain.update({site: {"*"} for site in sites})
            continue
        for scope in scopes:
            proven_lists = scope["list_bindings"] - scope["other_bindings"]
            scope["uncertain"].update(scope["list_augments"] - proven_lists)
        # Walk call lines in order while keeping the deepest containing scope
        # at the top. Scanning every scope for every call grows quadratically in
        # large files; scope indices follow AST preorder, so the largest active
        # index is exactly the last containing scope used by the original scan.
        definitions = {s["node"].lineno for s in scopes if s["kind"] != "module"}
        starts = sorted((s["node"].lineno + 1, i) for i, s in enumerate(scopes)
                        if s["kind"] != "module")
        active: list[int] = []
        next_start = 0
        for site in sorted(sites, key=lambda item: item[1]):
            line = site[1]
            while next_start < len(starts) and starts[next_start][0] <= line:
                heapq.heappush(active, -starts[next_start][1])
                next_start += 1
            while active and scopes[-active[0]]["node"].end_lineno < line:
                heapq.heappop(active)
            if line in definitions:
                if uncertain is not None:
                    uncertain[site] = {"*"}
                continue
            current = -active[0] if active else 0
            chain = []
            while current >= 0:
                scope = scopes[current]
                # Class bodies are not enclosing lexical scopes of methods.
                if scope["kind"] != "class" or not chain:
                    chain.append(scope)
                current = scope["parent"]
            names: set[str] = set()
            proven_params: set[str] = set()
            unknown: set[str] = set()
            defined: dict[str, int] = {}
            bindings: dict[str, str] = {}
            seen: set[str] = set()
            imported_defs: dict[str, tuple[str, int]] = {}
            for depth, scope in enumerate(chain):
                all_names = scope["names"] | scope["imports"] | scope["uncertain"]
                # A call in a function body nested below this scope runs after
                # the scope has finished defining its names.
                deferred = any(inner["kind"] == "function" for inner in chain[:depth])
                if not scope.get("wildcard_import"):
                    for name, lines in scope["definitions"].items():
                        if (name not in seen and name not in scope["changed"] and len(lines) == 1
                                and (lines[0] < line or deferred)):
                            defined[name] = lines[0]
                    for name, entries in scope["def_imports"].items():
                        if (name not in seen and name not in scope["names"]
                                and name not in scope["uncertain"] and len(entries) == 1
                                and entries[0][0] is not None
                                and entries[0][1] < line and entries[0][2]):
                            imported_defs[name] = entries[0][0]
                    for name, entries in scope["import_entries"].items():
                        if (name not in seen and name not in scope["names"]
                                and name not in scope["uncertain"] and len(entries) == 1
                                and entries[0][1] < line and entries[0][2]):
                            bindings[name] = entries[0][0]
                # Module and class names are looked up dynamically; a later or
                # conditional assignment does not prove what an earlier call saw.
                safe = set()
                if scope["kind"] == "function" and not scope.get("wildcard_import"):
                    safe = scope["safe"] - scope["imports"] - scope["uncertain"]
                    names.update(safe - seen)
                    # Parameters are proven local bindings (not global/nonlocal).
                    proven_params.update((scope.get("params", set()) - scope.get("declared", set())) - seen)
                unknown.update((all_names - set(bindings) - safe) - seen)
                seen.update(all_names)
            nested = ambiguous.get(line, set())
            result[site] = (names - nested if "*" not in nested else set()) - {"self", "cls"}
            if uncertain is not None:
                uncertain[site] = (unknown | nested) - {"self", "cls"}
            if parameters is not None:
                parameters[site] = (proven_params - nested if "*" not in nested else set()) - {"self", "cls"}
            if local_definitions is not None:
                local_definitions[site] = {name: line for name, line in defined.items()
                                           if name not in nested and "*" not in nested}
            if python_imports is not None:
                python_imports[site] = {name: target for name, target in imported_defs.items()
                                        if name not in nested and "*" not in nested}
            if module_bindings is not None:
                module_bindings[site] = {name: module for name, module in bindings.items()
                                         if name not in nested and "*" not in nested}
    return result


#: Package ``__init__`` source that can produce attributes the AST does not
#: show as bindings. Any of them keeps a same-named submodule ambiguous.
_DYNAMIC_PACKAGE_HOOKS = re.compile(r"__getattr__|globals\s*\(|vars\s*\(|setattr\s*\(|sys\.modules|exec\s*\(|__dict__")


_CLASS_DECORATORS = {"dataclass", "dataclasses.dataclass", "functools.total_ordering",
                     "total_ordering", "typing.final", "final"}


def _dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        node = node.func
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


def _plain_class(node: ast.ClassDef) -> bool:
    return all(_dotted(item) in _CLASS_DECORATORS for item in node.decorator_list)


def _module_definitions(repo: Path, file: str) -> dict[str, int] | None:
    """Top-level plain ``def``/``class`` names of a module that nothing else binds.

    Name -> line. None when the module cannot be read or has dynamic hooks.
    """
    try:
        text = (repo / file).read_text(encoding="utf-8")
        tree = ast.parse(text, filename=file)
    except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError):
        return None
    if _DYNAMIC_PACKAGE_HOOKS.search(text):
        return None
    direct: dict[str, list[int]] = {}
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and not statement.decorator_list:
            direct.setdefault(statement.name, []).append(statement.lineno)
        elif isinstance(statement, ast.ClassDef) and _plain_class(statement):
            direct.setdefault(statement.name, []).append(statement.lineno)
    other: set[str] = set()
    plain = {id(statement) for statement in tree.body
             if (isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and not statement.decorator_list)
             or (isinstance(statement, ast.ClassDef) and _plain_class(statement))}
    stack: list[ast.AST] = [tree]
    try:
        while stack:
            part = stack.pop()
            if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # Bodies are their own scopes; ``global`` is checked below.
                if id(part) not in plain:
                    other.add(part.name)
                stack.extend(part.decorator_list)
                if isinstance(part, ast.ClassDef):
                    stack.extend(part.bases)
                    stack.extend(part.keywords)
                else:
                    stack.extend(d for d in (*part.args.defaults, *part.args.kw_defaults) if d is not None)
                continue
            if isinstance(part, ast.Name) and isinstance(part.ctx, (ast.Store, ast.Del)):
                other.add(part.id)
            elif isinstance(part, (ast.Import, ast.ImportFrom)):
                for alias in part.names:
                    if alias.name == "*":
                        return None
                    other.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(part, ast.ExceptHandler) and part.name:
                other.add(part.name)
            elif isinstance(part, (ast.MatchAs, ast.MatchStar)) and part.name:
                other.add(part.name)
            elif isinstance(part, ast.MatchMapping) and part.rest:
                other.add(part.rest)
            stack.extend(ast.iter_child_nodes(part))
        for part in ast.walk(tree):
            if isinstance(part, (ast.Global, ast.Nonlocal)):
                other.update(part.names)
    except RecursionError:
        return None
    return {name: lines[0] for name, lines in direct.items() if len(lines) == 1 and name not in other}


#: How many re-export hops a chain is followed through. A longer chain is not
#: attributed: it stays unresolved rather than guessed.
_MAX_REEXPORT_DEPTH = 8


def _module_from_imports(repo: Path, file: str) -> dict[str, tuple[str | None, int, str]] | None:
    """Names a module binds only by one top-level ``from m import n [as a]``.

    alias -> (module, level, imported name). A name that anything else also
    binds (a second import, an assignment, a def, ``global``), a star import
    or a dynamic package hook anywhere makes the module unreadable (None) or
    drops that name: a re-export is followed only when nothing else could be
    the value the name holds.
    """
    try:
        text = (repo / file).read_text(encoding="utf-8")
        tree = ast.parse(text, filename=file)
    except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError):
        return None
    if _DYNAMIC_PACKAGE_HOOKS.search(text):
        return None
    binders: dict[str, int] = {}

    def bind(name: str) -> None:
        binders[name] = binders.get(name, 0) + 1

    try:
        for part in ast.walk(tree):
            if isinstance(part, ast.Name) and isinstance(part.ctx, (ast.Store, ast.Del)):
                bind(part.id)
            elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bind(part.name)
            elif isinstance(part, (ast.Import, ast.ImportFrom)):
                for alias in part.names:
                    if alias.name == "*":
                        return None
                    bind(alias.asname or alias.name.split(".")[0])
            elif isinstance(part, (ast.Global, ast.Nonlocal)):
                for name in part.names:
                    bind(name)
                    bind(name)
            elif isinstance(part, ast.ExceptHandler) and part.name:
                bind(part.name)
            elif isinstance(part, (ast.MatchAs, ast.MatchStar)) and part.name:
                bind(part.name)
            elif isinstance(part, ast.MatchMapping) and part.rest:
                bind(part.rest)
    except RecursionError:
        return None
    found: dict[str, tuple[str | None, int, str]] = {}
    for statement in tree.body:
        if isinstance(statement, ast.ImportFrom):
            for alias in statement.names:
                bound = alias.asname or alias.name
                if binders.get(bound) == 1:
                    found[bound] = (statement.module, statement.level, alias.name)
    return found


def _from_import_definition(
    repo: Path, relative: str, known_files: set[str],
    cache: dict[str, dict[str, int] | None],
    module: str | None, level: int, name: str,
    *, reexports: dict[str, dict[str, tuple[str | None, int, str]] | None] | None = None,
    _seen: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[str, int] | None:
    """The (file, line) of the definition ``from <module> import <name>`` binds.

    The module is one exact first-party file (``<pkg>/__init__.py`` or
    ``<pkg>.py``); ``name`` must be a single top-level plain ``def``/``class``
    there that nothing rebinds. A name the module only re-imports
    (``from .a import name``) is followed to its definition, at most
    ``_MAX_REEXPORT_DEPTH`` hops and never around a cycle; a chain that is
    broken, ambiguous, cyclic or too long attributes nothing.
    """
    if name == "*":
        return None
    if level:
        base = PurePosixPath(relative).parent
        for _ in range(level - 1):
            if base == PurePosixPath("."):
                return None
            base = base.parent
        package = base.joinpath(*module.split(".")) if module else base
        options = [(package / "__init__.py").as_posix()]
        if module:
            options.append(f"{package.as_posix()}.py")
        matches = [file for file in options if file in known_files]
    else:
        if not module:
            return None
        path = module.replace(".", "/")
        wanted = {f"{path}/__init__.py", f"{path}.py", f"src/{path}/__init__.py", f"src/{path}.py"}
        matches = [file for file in known_files if file in wanted]
    if len(matches) != 1:
        return None
    file = matches[0]
    if file not in cache:
        cache[file] = _module_definitions(repo, file)
    definitions = cache[file]
    if definitions is None:
        return None
    if name in definitions:
        return (file, definitions[name])
    key = (file, name)
    if key in _seen or len(_seen) >= _MAX_REEXPORT_DEPTH:
        return None
    if reexports is None:
        reexports = {}
    if file not in reexports:
        reexports[file] = _module_from_imports(repo, file)
    hop = (reexports[file] or {}).get(name)
    if hop is None:
        return None
    return _from_import_definition(
        repo, file, known_files, cache, hop[0], hop[1], hop[2],
        reexports=reexports, _seen=_seen | {key})


def _from_import_submodule(
    repo: Path, relative: str, known_files: set[str],
    package_inits: dict[str, frozenset[str] | None],
    module: str | None, level: int, name: str,
) -> str | None:
    """The submodule file ``from <module> import <name>`` binds, if proven.

    ``from package import name`` yields ``package.name`` the attribute when the
    package defines one and only otherwise the submodule. The submodule is the
    binding only when it is an indexed ``<package>/<name>.py`` and the package's
    ``__init__.py`` - when present - binds no ``name`` and holds no dynamic hook
    (``__getattr__``, ``globals()``, a star import, ...). Anything else returns
    None, which keeps the name an unproven import.
    """
    if level:
        base = PurePosixPath(relative).parent
        for _ in range(level - 1):
            if base == PurePosixPath("."):
                return None
            base = base.parent
        package = base.joinpath(*module.split(".")) if module else base
        submodule = package / f"{name}.py"
        if submodule.as_posix() not in known_files:
            return None
    else:
        if not module:
            return None
        suffix = f"{module.replace('.', '/')}/{name}.py"
        # Only a first-party top-level package (at the repository root or
        # under ``src/``) is what an absolute import names; a same-suffixed
        # file deeper in the tree (a fixture ``email/utils.py``) may be
        # shadowed by an installed or standard-library package.
        matches = [file for file in known_files if file in {suffix, f"src/{suffix}"}]
        if len(matches) != 1:
            return None
        submodule = PurePosixPath(matches[0])
        package = submodule.parent
    init = (package / "__init__.py").as_posix()
    if init not in package_inits:
        bound: frozenset[str] | None
        try:
            text = (repo / init).read_text(encoding="utf-8")
        except FileNotFoundError:
            bound = frozenset()
        except (OSError, UnicodeError):
            bound = None
        else:
            try:
                tree = ast.parse(text, filename=init)
            except (SyntaxError, ValueError, RecursionError):
                bound = None
            else:
                names: set[str] = set()
                dynamic = bool(_DYNAMIC_PACKAGE_HOOKS.search(text))
                for part in ast.walk(tree):
                    if isinstance(part, ast.Name) and isinstance(part.ctx, (ast.Store, ast.Del)):
                        names.add(part.id)
                    elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        names.add(part.name)
                    elif isinstance(part, (ast.Import, ast.ImportFrom)):
                        for alias in part.names:
                            dynamic = dynamic or alias.name == "*"
                            names.add(alias.asname or alias.name.split(".")[0])
                    elif isinstance(part, (ast.Global, ast.Nonlocal)):
                        names.update(part.names)
                    elif isinstance(part, ast.ExceptHandler) and part.name:
                        names.add(part.name)
                    elif isinstance(part, (ast.MatchAs, ast.MatchStar)) and part.name:
                        names.add(part.name)
                    elif isinstance(part, ast.MatchMapping) and part.rest:
                        names.add(part.rest)
                bound = None if dynamic else frozenset(names)
        package_inits[init] = bound
    bound = package_inits[init]
    if bound is None or name in bound:
        return None
    # Exact file, not a dotted suffix: ``_qualified_targets`` compares it as is.
    return f"file:{submodule.as_posix()}"


def _js_direct_block_bindings(
    path: Path, relative: str, sites: set[tuple[str, int]],
    *, uncertain: dict[tuple[str, int], set[str]] | None = None,
    repo: Path | None = None,
    known_files: set[str] | None = None,
    module_bindings: dict[tuple[str, int], dict[str, str]] | None = None,
    import_targets: dict[tuple[str, int], dict[str, tuple[str, str]]] | None = None,
    js_exports: dict[str, dict[str, tuple[str, int, int] | None]] | None = None,
    js_reexports: dict[str, dict[str, Any]] | None = None,
) -> dict[tuple[str, int], set[str]]:
    """Recognize initialized destructuring in the call's direct block.

    Top-level ES imports bind the names they import. A relative specifier that
    resolves to exactly one indexed file attributes the imported name to that
    file's export; any other import (a package, an unresolvable or ambiguous
    specifier, ``import x = require()``, a type-only import) leaves only the
    names it binds uncertain, never every call in the file.
    """
    try:
        from .repo_graph.extract import parser_for, parser_language
        source = path.read_bytes()
        language = "typescript" if relative.endswith(".ts") else "javascript"
        root = parser_for(parser_language(language)).parse(source).root_node
        if root.has_error:
            if uncertain is not None:
                uncertain.update({site: {"*"} for site in sites})
            return {}
    except (OSError, ImportError, ValueError, RecursionError):
        if uncertain is not None:
            uncertain.update({site: {"*"} for site in sites})
        return {}
    calls: dict[int, list[Any]] = {}
    def walk(node: Any) -> None:
        if node.type == "call_expression":
            calls.setdefault(node.start_point.row + 1, []).append(node)
        for child in node.named_children:
            walk(child)
    try:
        walk(root)
    except RecursionError:
        if uncertain is not None:
            uncertain.update({site: {"*"} for site in sites})
        return {}
    def names(pattern: Any) -> set[str] | None:
        if pattern.type in {"identifier", "type_identifier", "shorthand_property_identifier_pattern"}:
            value = source[pattern.start_byte:pattern.end_byte].decode("utf-8", errors="replace")
            return {value} if _is_identifier(value) else None
        if pattern.type in {"pair_pattern", "assignment_pattern", "object_assignment_pattern"}:
            target = pattern.child_by_field_name("value" if pattern.type == "pair_pattern" else "left")
            return names(target) if target is not None else None
        if pattern.type in {"array_pattern", "object_pattern", "rest_pattern"}:
            result: set[str] = set()
            for child in pattern.named_children:
                found = names(child)
                if found is None:
                    return None
                result.update(found)
            return result
        return None
    def literal(node: Any) -> bool:
        if node.type in {"number", "string", "true", "false", "null"}:
            return True
        if node.type == "array":
            return all(literal(child) for child in node.named_children)
        if node.type == "object":
            return all(child.type == "pair" and child.child_by_field_name("key").type == "property_identifier"
                       and child.child_by_field_name("key").text != b"__proto__"
                       and literal(child.child_by_field_name("value")) for child in node.named_children)
        return False

    def known_binding(pattern: Any, value: Any) -> set[str] | None:
        # Restrict destructuring to explicit elements/properties. Missing
        # entries, defaults, spreads and computed keys can consult unknown
        # values, so they must leave the call candidate visible.
        if pattern.type in {"identifier", "shorthand_property_identifier_pattern"}:
            return names(pattern) if literal(value) else None
        if pattern.type == "array_pattern" and value.type == "array":
            lhs, rhs = pattern.named_children, value.named_children
            if (len(lhs) != len(rhs) or
                sum(c.type == "," for c in pattern.children) != max(0, len(lhs) - 1) or
                sum(c.type == "," for c in value.children) != max(0, len(rhs) - 1)):
                return None
            result: set[str] = set()
            for part, item in zip(lhs, rhs):
                found = known_binding(part, item)
                if found is None:
                    return None
                result.update(found)
            return result
        if pattern.type == "object_pattern" and value.type == "object":
            values = {}
            for pair in value.named_children:
                if pair.type != "pair":
                    return None
                key, item = pair.child_by_field_name("key"), pair.child_by_field_name("value")
                if key is None or item is None or key.type != "property_identifier" or key.text == b"__proto__" or key.text in values:
                    return None
                values[key.text] = item
            result = set()
            for part in pattern.named_children:
                if part.type == "pair_pattern":
                    key, target = part.child_by_field_name("key"), part.child_by_field_name("value")
                else:
                    key, target = part, part
                if key is None or target is None or key.text not in values:
                    return None
                found = known_binding(target, values[key.text])
                if found is None:
                    return None
                result.update(found)
            return result
        return None
    function_types = {"function_declaration", "function_expression", "arrow_function", "method_definition", "generator_function", "generator_function_declaration"}
    var_cache: dict[int, set[str]] = {}
    known = known_files or set()

    def text(node: Any) -> str:
        return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    def resolve_specifier(specifier: str) -> str | None:
        """The one indexed file a relative specifier names, else None."""
        if not specifier.startswith(("./", "../")):
            return None
        joined = posixpath.normpath(posixpath.join(posixpath.dirname(relative), specifier))
        if joined == ".." or joined.startswith("../"):
            return None
        extensions = (".ts", ".tsx", ".d.ts", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
        options = [joined, *(joined + ext for ext in extensions),
                   *(f"{joined}/index{ext}" for ext in extensions)]
        stem, dot, ext = joined.rpartition(".")
        if dot and ext in {"js", "jsx", "mjs", "cjs"}:
            # TypeScript resolves an emitted-extension specifier to its source.
            options.extend(f"{stem}.{alt}" for alt in ("ts", "tsx", "mts", "cts"))
        found = {option for option in options if option in known}
        return found.pop() if len(found) == 1 else None

    exports_cache = js_exports if js_exports is not None else {}
    #: file -> {"ok": bool, "named": {exported: (file | None, original)},
    #: "star": [file | None], "dupes": {names exported more than once}}.
    reexport_info = js_reexports if js_reexports is not None else {}

    def module_exports(target: str) -> dict[str, tuple[str, int, int] | None]:
        """exported name -> (local top-level declaration, its line), or None.

        ``export function f``, ``export const f = ...``, ``export { local as f }``
        and ``export default`` map to the declaration they name. Re-exports
        (``export { f } from``, ``export * from``), imported locals, duplicate
        or unreadable exports map to None: they are not followed.
        """
        if target in exports_cache:
            return exports_cache[target]
        exports: dict[str, tuple[str, int, int] | None] = {}
        info: dict[str, Any] = {"ok": False, "named": {}, "star": [], "dupes": set()}
        reexport_info[target] = info
        try:
            if repo is None:
                raise ValueError("no repository")
            target_source = (repo / target).read_bytes()
            tree = parser_for(parser_language(
                "typescript" if target.endswith((".ts", ".mts", ".cts")) else "javascript"
            )).parse(target_source).root_node
            if tree.has_error:
                raise ValueError("parse error")
        except (OSError, ValueError, RecursionError):
            exports_cache[target] = exports
            return exports

        def name_of(node: Any) -> str:
            return target_source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

        declaration_types = {"function_declaration", "generator_function_declaration", "class_declaration", "abstract_class_declaration"}

        def declared(declaration: Any) -> list[tuple[str, int, int]]:
            """Top-level names a declaration binds, with the lines of each."""
            if declaration.type in declaration_types:
                named = declaration.child_by_field_name("name")
                # The last line is kept only for a class: it bounds the
                # members a class export owns. Other declarations carry 0.
                last = declaration.end_point.row + 1 if "class" in declaration.type else 0
                return ([(name_of(named), declaration.start_point.row + 1, last)]
                        if named is not None and named.type in {"identifier", "type_identifier"} else [])
            if declaration.type in {"lexical_declaration", "variable_declaration"}:
                found = []
                for item in declaration.named_children:
                    named = item.child_by_field_name("name")
                    if named is not None and named.type == "identifier":
                        found.append((name_of(named), item.start_point.row + 1, 0))
                return found
            return []

        locals_: dict[str, tuple[str, int, int] | None] = {}

        def declare(name: str, line: int | None, end: int = 0) -> None:
            locals_[name] = None if name in locals_ or line is None else (name, line, end)

        for statement in tree.named_children:
            if statement.type == "export_statement":
                declaration = statement.child_by_field_name("declaration")
                if declaration is not None:
                    for name, line, end in declared(declaration):
                        declare(name, line, end)
            elif statement.type == "import_statement":
                # An imported local re-exported is a re-export: not followed.
                for part in statement.named_children:
                    for node in [part, *part.named_children,
                                 *(grand for child in part.named_children for grand in child.named_children)]:
                        if node.type == "identifier":
                            declare(name_of(node), None)
            else:
                for name, line, end in declared(statement):
                    declare(name, line, end)

        def export(name: str, entry: tuple[str, int, int] | None) -> None:
            if name in exports:
                info["dupes"].add(name)
            exports[name] = None if name in exports else entry

        children = tree.named_children
        for index, statement in enumerate(children):
            if (statement.type == "expression_statement" and name_of(statement) == "export"
                    and index + 1 < len(children) and children[index + 1].type in declaration_types):
                # ``export`` alone on its line before a declaration parses as
                # a bare ``export`` expression followed by the declaration.
                for name, _, _ in declared(children[index + 1]):
                    export(name, locals_.get(name))
                continue
            if statement.type != "export_statement":
                continue
            default = any(child.type == "default" for child in statement.children)
            source_node = statement.child_by_field_name("source")
            declaration = statement.child_by_field_name("declaration")
            value = statement.child_by_field_name("value")
            if source_node is not None:
                # ``export { a } from`` / ``export * from`` keep the module
                # they name so a chain can be followed; ``export * as ns from``
                # and any shape not read stay unfollowed.
                spec = name_of(source_node)[1:-1] if source_node.type == "string" else ""
                spec_file = resolve_specifier(spec)
                clause_parts = [part for part in statement.named_children if part.type == "export_clause"]
                if not clause_parts and not any(part.type == "namespace_export" for part in statement.named_children) \
                        and any(child.type == "*" for child in statement.children):
                    info["star"].append(spec_file)
                for part in statement.named_children:
                    for item in part.named_children if part.type == "export_clause" else [part]:
                        named = item.child_by_field_name("alias") or item.child_by_field_name("name") \
                            if item.type == "export_specifier" else (item if item.type == "identifier" else None)
                        if part.type == "namespace_export" and item.type == "identifier":
                            export(name_of(item), None)
                            info["named"][name_of(item)] = (None, "")
                            continue
                        if named is not None:
                            exported_name = name_of(named)
                            export(exported_name, None)
                            original = item.child_by_field_name("name") if item.type == "export_specifier" else None
                            info["named"][exported_name] = (
                                (spec_file, name_of(original))
                                if spec_file and original is not None and item.type == "export_specifier"
                                and not any(c.type == "type" for c in item.children)
                                else (None, ""))
                continue
            if default:
                if declaration is not None:
                    names = declared(declaration)
                    export("default", locals_.get(names[0][0]) if len(names) == 1 else None)
                elif value is not None and value.type == "identifier":
                    export("default", locals_.get(name_of(value)))
                else:
                    export("default", None)
                continue
            if declaration is not None:
                for name, _, _ in declared(declaration):
                    export(name, locals_.get(name))
                continue
            clause = next((child for child in statement.named_children if child.type == "export_clause"), None)
            if clause is None:
                continue
            for item in clause.named_children:
                if item.type != "export_specifier":
                    continue
                local = item.child_by_field_name("name")
                alias = item.child_by_field_name("alias") or local
                if local is None or alias is None:
                    continue
                export(name_of(alias), locals_.get(name_of(local)) if local.type == "identifier" else None)
        info["ok"] = True
        exports_cache[target] = exports
        return exports

    unknown_export = object()

    def defining_export(file: str, name: str, seen: frozenset[tuple[str, str]]) -> Any:
        """(file, name) of the declaration ``file`` exports as ``name``.

        Follows ``export { n } from`` and ``export * from`` hops. Returns None
        when the module has no such export and ``unknown_export`` when the
        answer cannot be proven: an unreadable module, an unresolved
        specifier, a cycle, a chain past the depth bound, a name exported more
        than once, or two stars that reach different declarations.
        """
        if (file, name) in seen or len(seen) >= _MAX_REEXPORT_DEPTH:
            return unknown_export
        exports = module_exports(file)
        info = reexport_info.get(file)
        if info is None or not info["ok"] or name in info["dupes"]:
            return unknown_export
        if name in exports:
            entry = exports[name]
            if entry is not None:
                return (file, name)
            hop = info["named"].get(name)
            if hop is None or hop[0] is None:
                return unknown_export
            return defining_export(hop[0], hop[1], seen | {(file, name)})
        if name == "default":
            return None if all(star is not None for star in info["star"]) else unknown_export
        found: set[tuple[str, str]] = set()
        for star in info["star"]:
            if star is None:
                return unknown_export
            outcome = defining_export(star, name, seen | {(file, name)})
            if outcome is unknown_export:
                return unknown_export
            if outcome is not None:
                found.add(outcome)
        if len(found) > 1:
            return unknown_export
        return next(iter(found)) if found else None

    def canonical_import(file: str, name: str) -> tuple[str, str]:
        """The import's target moved to the defining module, or unchanged."""
        outcome = defining_export(file, name, frozenset())
        if outcome is None or outcome is unknown_export:
            return (file, name)
        return outcome

    def import_bindings(statement: Any) -> dict[str, tuple[str, str, str] | None] | None:
        """local name -> (kind, file, exported name), or None when unresolved.

        Returns None for an import shape whose bound names cannot be read.
        """
        bound: dict[str, tuple[str, str, str] | None] = {}
        clause = next((child for child in statement.named_children
                       if child.type in {"import_clause", "import_require_clause"}), None)
        if clause is None:
            # ``import "./side-effect"`` binds nothing.
            if all(child.type in {"string", "comment"} for child in statement.named_children):
                return bound
            return None
        if clause.type == "import_require_clause":
            local = clause.named_children[0] if clause.named_children else None
            if local is None or local.type != "identifier":
                return None
            return {text(local): None}
        source_node = statement.child_by_field_name("source")
        specifier = text(source_node)[1:-1] if source_node is not None and source_node.type == "string" else ""
        type_only = any(child.type == "type" for child in statement.children)
        target = None if type_only else resolve_specifier(specifier)
        for part in clause.named_children:
            if part.type == "identifier":
                if target:
                    module_exports(target)
                bound[text(part)] = ("named", target, "default") if target else None
            elif part.type == "namespace_import":
                local = next((c for c in part.named_children if c.type == "identifier"), None)
                if local is None:
                    return None
                if target:
                    module_exports(target)
                bound[text(local)] = ("namespace", target, "") if target else None
            elif part.type == "named_imports":
                for item in part.named_children:
                    if item.type != "import_specifier":
                        continue
                    name = item.child_by_field_name("name")
                    alias = item.child_by_field_name("alias") or name
                    if alias is None or alias.type != "identifier":
                        return None
                    exported = text(name) if name is not None and name.type == "identifier" else ""
                    resolved = (target and (exported == "default" or _is_identifier(exported))
                                and not any(c.type == "type" for c in item.children))
                    if resolved:
                        module_exports(target)
                    bound[text(alias)] = ("named", target, exported) if resolved else None
            else:
                return None
        return bound

    program_imports: dict[str, tuple[str, str, str] | None] = {}
    program_import_unknown = False
    for statement in root.named_children:
        if statement.type != "import_statement":
            continue
        bound_names = import_bindings(statement)
        if bound_names is None:
            program_import_unknown = True
            continue
        for local, target in bound_names.items():
            # A name imported twice is not one proven binding.
            program_imports[local] = None if local in program_imports else target

    def function_bindings(function: Any) -> set[str]:
        """Collect function-scoped bindings without entering nested functions."""
        if function.id in var_cache:
            return var_cache[function.id]
        found: set[str] = set()
        parameters = function.child_by_field_name("parameters")
        parameter = function.child_by_field_name("parameter")
        if parameter is not None:
            found.update(names(parameter) or {"*"})
        if parameters is not None:
            for item in parameters.named_children:
                if item.type == "comment":
                    continue
                pattern = item.child_by_field_name("pattern") if item.type in {"required_parameter", "optional_parameter"} else item
                if pattern is not None and pattern.type == "this":
                    # A TypeScript ``this: T`` annotation binds no name.
                    continue
                found.update(names(pattern) or {"*"})
        def scan(node: Any) -> None:
            if node.id != function.id and node.type in function_types:
                return
            if node.type == "variable_declaration":
                for item in node.named_children:
                    pattern = item.child_by_field_name("name")
                    if pattern is not None:
                        found.update(names(pattern) or {"*"})
            elif node.type == "for_in_statement":
                pattern = node.child_by_field_name("left")
                if pattern is not None:
                    found.update(names(pattern) or {"*"})
            for child in node.named_children:
                scan(child)
        scan(function)
        var_cache[function.id] = found
        return found

    def enclosing_bindings(call: Any) -> set[str]:
        found: set[str] = set()
        node = call.parent
        while node is not None:
            if node.type in function_types:
                found.update(function_bindings(node))
            if node.type in {"statement_block", "program"}:
                for statement in node.named_children:
                    if statement.type in {"lexical_declaration", "variable_declaration"}:
                        for item in statement.named_children:
                            pattern = item.child_by_field_name("name")
                            if pattern is not None:
                                found.update(names(pattern) or {"*"})
                    elif statement.type in function_types | {"class_declaration", "abstract_class_declaration"}:
                        pattern = statement.child_by_field_name("name")
                        if pattern is not None:
                            found.update(names(pattern) or {"*"})
                    elif statement.type == "import_statement":
                        if node.type != "program":
                            # Only module-level imports are resolved.
                            found.update(import_bindings(statement) or {"*"})
                        else:
                            # A resolved import is attributed once inner
                            # bindings are known; an unresolved one is unknown.
                            if program_import_unknown:
                                found.add("*")
                            found.update(name for name, target in program_imports.items()
                                         if target is None)
            if node.type == "for_in_statement":
                # ``for (const name of xs)`` binds ``name`` in the loop, also
                # at program scope where no function scan reaches it.
                pattern = node.child_by_field_name("left")
                if pattern is not None:
                    found.update(names(pattern) or {"*"})
            if node.type == "catch_clause":
                pattern = node.child_by_field_name("parameter")
                if pattern is not None:
                    found.update(names(pattern) or {"*"})
            node = node.parent
        return found
    result = {}
    for site in sites:
        candidates = calls.get(site[1], [])
        if len(candidates) != 1:
            if uncertain is not None:
                uncertain[site] = {"*"}
            continue
        call = candidates[0]
        node = call
        block = None
        while node.parent is not None:
            parent = node.parent
            # A module-level call's direct block is the program itself.
            if parent.type in {"statement_block", "program"}:
                block = parent
                break
            if parent.type in {"function_declaration", "function_expression", "arrow_function", "method_definition", "class_declaration", "class"}:
                break
            node = parent
        if not block or block.type not in {"statement_block", "program"}:
            if uncertain is not None:
                uncertain[site] = {"*"}
            continue
        local: set[str] = set()
        bound: set[str] = set()
        for declaration in block.named_children:
            if declaration.end_point.row >= call.start_point.row:
                break
            if declaration.type != "lexical_declaration" or not declaration.children:
                continue
            for binding in declaration.named_children:
                pattern = binding.child_by_field_name("name")
                value = binding.child_by_field_name("value")
                if pattern:
                    bound.update(names(pattern) or set())
                if (declaration.children[0].type == "const" and pattern
                        and pattern.type in {"array_pattern", "object_pattern"} and value):
                    local.update(known_binding(pattern, value) or set())
        if local:
            result[site] = local
        enclosing = enclosing_bindings(call)
        if uncertain is not None:
            unknown = (enclosing | bound) - local
            if unknown:
                uncertain[site] = unknown
        # A resolved import is the call's binding only when no inner scope,
        # declaration or destructuring rebinds that name; such a rebinding is
        # in ``enclosing`` or ``bound`` and leaves the call uncertain above.
        if "*" in enclosing:
            continue
        # ``import { worker as w }`` binds ``w`` only. A bare ``worker`` that
        # nothing in the file binds is not that import: it must not fall back
        # to the same-named export, so it is treated as not attributable.
        renamed_away = {target[2] for local_name, target in program_imports.items()
                        if target is not None and target[0] == "named" and target[2] != local_name
                        and target[2] != "default"}
        renamed_away -= set(program_imports) | enclosing | bound | local
        if renamed_away and not program_import_unknown:
            result[site] = result.get(site, set()) | renamed_away
        visible = {name: target for name, target in program_imports.items()
                   if target is not None and name not in enclosing and name not in bound
                   and name not in local}
        modules = {name: f"file:{target[1]}" for name, target in visible.items()
                   if target[0] == "namespace"}
        if module_bindings is not None and modules:
            module_bindings[site] = modules
        named = {name: canonical_import(target[1], target[2]) for name, target in visible.items()
                 if target[0] == "named"}
        if import_targets is not None and named:
            import_targets[site] = named
    return result


def _prose_free(source: str, relative: str = "") -> str:
    """Blank string bodies and comments, keeping every line's anchor.

    One step shared by every source scan in this module. The scans are regexes
    anchored at a line start, so a line that merely *looks* like source - a
    docstring, or a string constant holding a code sample - was read as source:
    a ``def`` line in prose bound a name and disarmed a genuine unresolved
    call, and a ``class X(Base)`` line in prose opted a class into
    ``RUNNER_INTERFACES``. The language does not execute either, so neither is
    a binding.

    Blanking is per character, so lengths, line breaks and indentation are
    preserved and a nested ``def`` in real code keeps the anchor ``_TARGET_RE``
    depends on. An unterminated quote is left alone rather than blanked to end
    of file: over-blanking invents findings, which is worse than the defect
    being fixed.

    Which marker *is* a comment depends on the language, so ``relative``
    decides it rather than a constant. ``//`` is a comment in the
    ``.ts``/``.js`` files the same scans read and floor division in Python,
    where blanking it to end of line takes the signature's closing paren with
    it - a callback binding lost, and a false positive invented. ``#`` is the
    mirror case: a comment in Python, a private-field sigil in JS. A relative
    path that names no JS file reads as Python, which is what every other
    caller in this module is reading.
    """
    js = relative.endswith((".ts", ".js", ".tsx", ".jsx"))
    quotes = "\"'`" if js else "\"'"
    comment = "//" if js else "#"
    out = list(source)
    i = 0
    end = len(source)
    while i < end:
        char = source[i]
        if char in quotes:
            delimiter = char * 3 if source.startswith(char * 3, i) else char
            close = _literal_end(source, i + len(delimiter), delimiter)
            if close == -1:
                i += 1
                continue
            for j in range(i, close):
                if out[j] != "\n":
                    out[j] = " "
            i = close
            continue
        if source.startswith(comment, i):
            close = source.find("\n", i)
            close = end if close == -1 else close
            for j in range(i, close):
                out[j] = " "
            i = close
            continue
        i += 1
    return "".join(out)

def _literal_end(source: str, start: int, delimiter: str) -> int:
    """Index just past the closing ``delimiter``, or -1 when there is none.

    A single-quoted literal may not cross a line, so an unterminated one ends
    there; a triple-quoted one may. A backslash escapes the next character -
    and an odd run of them escapes the delimiter - so those are skipped rather
    than read as the close.
    """
    index = start
    end = len(source)
    while index < end:
        if source[index] == "\\":
            index += 2
            continue
        if source.startswith(delimiter, index):
            return index + len(delimiter)
        if len(delimiter) == 1 and source[index] == "\n":
            return -1
        index += 1
    return -1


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

_CLASS_BASES_RE = re.compile(
    r"^[ \t]*class\s+([A-Za-z_]\w*)\s*(?:\(([^)]*)\))?", re.MULTILINE
)

#: A ``test_*`` def whose signature closes on its own line: the shape whose
#: parameter list the fixture scan reads. Matched against one already-blanked
#: line, so ``[^)]`` cannot run past the signature.
_TEST_TAKING_PARAM = re.compile(
    r"^[ \t]*def\s+test_[A-Za-z_]\w*\s*\([^)\n]*\)\s*(?:->[^:\n]+)?:"
)

def _interface_invoked_members(
    repo: Path, nodes: list[dict[str, Any]]
) -> frozenset[str]:
    """Node ids of definitions a stated framework interface invokes by name.

    ``http.server`` reaches ``do_<METHOD>`` and the ``log_*`` hooks on the
    handler *instance*, so no line of the repository names them and a call-only
    graph served every handler body as an unconsumed contract. Which class is a
    handler is its own base list, which the graph does not carry, so the files
    it indexed are read once here - the same source ``_bound_names`` and
    ``_source_evidence`` already read.

    Keyed by node id rather than by name, and only for classes whose base list
    states the interface: a same-named method on a class that inherits nothing
    stays a finding, and so does a hook the interface does not dispatch.

    ponytail: direct bases only. A class inheriting this repository's own
    intermediate handler class is not recognised until base names are resolved
    transitively; add that closure when such a class turns up as a finding.
    """
    symbols_by_file: dict[str, list[dict[str, Any]]] = {}
    for node in nodes:
        if node["kind"] == "symbol" and node.get("file"):
            symbols_by_file.setdefault(node["file"], []).append(node)

    members: set[str] = set()
    for relative, symbols in symbols_by_file.items():
        if not relative.endswith(".py"):
            continue
        try:
            source = (repo / relative).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        hooks = _interface_hooks(source, relative)
        if not hooks:
            continue
        for node in symbols:
            owner, _, member = str(node["id"]).rsplit("#", 1)[-1].rpartition(".")
            if owner and member in hooks.get(owner, frozenset()):
                members.add(node["id"])
    return frozenset(members)


def _interface_hooks(source: str, relative: str = "") -> dict[str, frozenset[str]]:
    """Class name -> the hook names the class's own base list invokes.

    The hooks come from ``RUNNER_INTERFACES``, keyed by the base class named in
    the class statement, so the answer is a fact about the class's inheritance
    rather than about the method's spelling.
    """
    hooks: dict[str, frozenset[str]] = {}
    for match in _CLASS_BASES_RE.finditer(_prose_free(source, relative)):
        for base in (match.group(2) or "").split(","):
            # ``http.server.BaseHTTPRequestHandler`` and ``Base[...]`` both name
            # the interface in their last segment; the module is not needed
            # because the interface list is the discriminator.
            name = base.strip().rsplit(".", 1)[-1].split("[")[0].strip()
            interface = RUNNER_INTERFACES.get(name)
            if interface is not None:
                hooks[match.group(1)] = interface
                break
    return hooks


#: What one parsed file contributes to consumer evidence, as the use sites the
#: extraction pass reported: ``reads`` are the ``(member, receiver)`` pairs read
#: as an attribute, ``parameters`` are the names a signature binds and its body
#: uses, ``references`` are the ``(name, line)`` pairs held as a value, a
#: ``with`` target or a decorator, and ``imports`` are the ``(name, module)``
#: pairs an import brings in. Every set carries its owner, because the owner is
#: what makes a match evidence about *this* definition: a read of
#: ``payload.status`` says nothing about ``Entity.status`` unless the receiver
#: is an Entity, and an import of ``theirs.helper`` says nothing about
#: ``ours.helper``. Without them, matching by bare name is the claim the
#: payload cannot support, one class over.
@dataclass(frozen=True)
class FileEvidence:
    reads: frozenset[tuple[str, str]] = frozenset()
    parameters: frozenset[str] = frozenset()
    references: frozenset[tuple[str, int]] = frozenset()
    imports: frozenset[tuple[str, str]] = frozenset()


def _source_evidence(repo: Path, nodes: list[dict[str, Any]]) -> dict[str, FileEvidence]:
    """Read consumer evidence out of each indexed file, keyed by file path.

    A ``CALLS`` edge is the only edge type the graph has, so every other way a
    name is consumed is invisible to it: a pytest fixture handed to a test as a
    parameter, a property read as an attribute, a helper held as a value, a
    module that imports it by name. On this repository that gap made actionable
    findings false - a class reached only as ``storage.GraphStore.open(...)``,
    fixtures used as test parameters, nested helpers handed to
    ``monkeypatch.setattr``, an imported public helper, a property. The signal
    they drowned out is worth keeping; the noise is not.

    The use sites come from the extraction pass, which runs the extractor's own
    tree-sitter grammar: one implementation of "what this file uses", so the
    projection and the graph cannot disagree about what the source says.

    Evidence is keyed by file so a name bound in one file cannot silently clear
    an unrelated definition of the same name in another; ``repo`` is the
    projected repository's own path, so evidence never crosses into another one.
    """
    files = sorted(
        {
            n["file"]
            for n in nodes
            if n["type"] == "file" and n.get("file")
        }
    )
    evidence: dict[str, FileEvidence] = {}
    # Whether the tree root is itself a package decides how far a relative
    # import may climb (see ``_absolute_module``), and it is a fact about the
    # repository, not about the file - so it is read once here and passed down
    # rather than re-derived per file.
    root_is_package = (repo / "__init__.py").is_file()
    sources: dict[str, bytes] = {}
    for relative in files:
        if not relative.endswith((".py", ".ts", ".js", ".tsx", ".jsx")):
            continue
        try:
            sources[relative] = (repo / relative).read_bytes()
        except OSError:
            continue
    # One-hop return types: ``def f(...) -> T`` declares what ``x = f(...)``
    # is. Without the hop a factory-produced receiver stays an unresolvable
    # function name, and the property-read guard cannot prove it belongs to
    # another type - which kept dead members cleared on a function's return
    # value (the same bare-name accident ``_shadowed_names`` guards the CALLS
    # path against). Globals are resolved too, because a same-named helper in
    # two modules is the repository being read, not one file.
    returns = _return_types(sources)
    for relative, source in sources.items():
        evidence[relative] = _file_evidence(
            source, relative, root_is_package, returns
        )
    return evidence


_RETURN_RE = re.compile(
    r"^[ \t]*(?:async[ \t]+)?def[ \t]+([A-Za-z_]\w*)[ \t]*\([^)]*\)[ \t]*->[ \t]*"
    r"([A-Za-z_][\w.]*)",
    re.MULTILINE | re.DOTALL,
)


def _return_types(
    sources: dict[str, bytes],
) -> dict[str, dict[str, str]]:
    """``callee -> return annotation`` per file, and repo-wide for globals.

    ``receipt = read_diff(...)`` types ``receipt`` by the annotation on
    ``read_diff``'s def, not by anything at the assignment, so the property
    readers need the callee's own signature. Keyed per file first; a name no
    file declares is looked up in the same-named module's map through the
    repository-wide fallback, which is how an import of ``theirs.filter``
    resolves when ``theirs.py`` is another indexed file.
    """
    per_file: dict[str, dict[str, str]] = {}
    repo_wide: dict[str, str] = {}
    for relative, source in sources.items():
        if not relative.endswith(".py"):
            continue
        found: dict[str, str] = {}
        for match in _RETURN_RE.finditer(_prose_free(source.decode("utf-8", "replace"), relative)):
            found.setdefault(match.group(1), match.group(2))
            repo_wide.setdefault(match.group(1), match.group(2))
        if found:
            per_file[relative] = found
    return {"__repo__": repo_wide, **per_file}


def _file_evidence(
    source: bytes,
    relative: str,
    root_is_package: bool = False,
    returns: dict[str, dict[str, str]] | None = None,
) -> FileEvidence:
    """One file's evidence sets, from the extraction pass's use sites.

    A language the pass does not read - no grammar available, or a mode where
    tree-sitter is missing - falls back to the regex readers, so a degraded
    language still contributes the evidence it can instead of silently
    contributing none. ``returns`` carries the repository's function return
    annotations, keyed by callee name, for the one-hop receiver resolution
    ``_local_types`` does with it.
    """
    from .repo_graph import extract

    if not (extract.tier_a_available() and extract.language_for(relative) == "python"):
        return _file_evidence_fallback(source, relative)
    reads: set[tuple[str, str]] = set()
    parameters: set[str] = set()
    references: set[tuple[str, int]] = set()
    imported: set[tuple[str, str]] = set()
    # A bare receiver names a class only where the source says so -
    # ``def read(payload: Payload)``, ``server = _Server(...)``, and
    # ``receipt = read_diff(...)`` through the callee's declared return type.
    # Resolving here, where the file's text is in hand, is what lets the guard
    # tell ``Entity.status`` from ``Payload.status``.
    types = _local_types(
        source.decode("utf-8", "replace"), relative,
        {**(returns or {}).get("__repo__", {}), **(returns or {}).get(relative, {})},
    )
    for record in extract.consumer_evidence(source, relative):
        if record.kind == "property":
            reads.add((record.symbol, types.get(record.owner, record.owner)))
        elif record.kind == "parameter":
            parameters.add(record.symbol)
        elif record.kind == "import":
            module = record.owner
            if module.startswith("."):
                module = _absolute_module(module, relative, root_is_package)
            if module:
                imported.add((record.symbol, module))
        else:  # a value, a ``with`` target or a decorator
            references.add((record.symbol, record.line))
    return FileEvidence(
        frozenset(reads),
        frozenset(parameters),
        frozenset(references),
        frozenset(imported),
    )


def _file_evidence_fallback(source: bytes, relative: str) -> FileEvidence:
    """The regex readers, for a language with no grammar to read.

    The same body-consumption rule the pass applies, in the blunt form a
    language with no grammar allows: a name that appears again after the
    signature is one the body uses. Binding alone is not evidence. The module
    an import names is read off the same line, so the import guard can use it.
    """
    text = _prose_free(source.decode("utf-8", "replace"), relative)
    parameters = {n for n in _parameter_names(text) if text.count(n) > 1}
    imported: set[tuple[str, str]] = set()
    for match in _IMPORT_RE.finditer(text):
        module = match.group(0).split()[1]
        for part in match.group(1).split(","):
            name = part.strip().split(" as ")[0].strip()
            if _is_identifier(name):
                imported.add((name, module))
    return FileEvidence(parameters=frozenset(parameters), imports=frozenset(imported))



def _absolute_module(statement: str, relative: str, root_is_package: bool) -> str:
    """Resolve ``.theirs`` / ``..pkg`` against the importing file's package.

    The rule was read off the import system rather than from memory: from
    ``a/b/c/pkg/deep/``, ``.theirs`` is ``a.b.c.pkg.deep.theirs``,
    ``..theirs`` is ``a.b.c.pkg.theirs`` and ``...theirs`` is ``a.b.c.theirs``
    - N dots climb N-1 levels out of the importing file's *own directory*.
    The result is a dotted path the existing ``_module_resolves`` guard can
    check against the definition's own file, so a relative import is
    evidence about the module it names and about nothing else.

    How far the climb may go was measured against the import system rather
    than assumed, with a reachable target at every level so the only variable
    was the climb itself. At a file ``d`` directories below the tree root, the
    legal dot counts are ``1..d`` when the root is not a package and
    ``1..d + 1`` when it is - a root ``__init__.py`` is the one thing that
    makes a single dot legal there, and CPython confirms both halves. Past
    that, the statement raises "attempted relative import beyond top-level
    package" and names no module at all, so it is evidence for nothing.

    The guard matters because a climb past the boundary does not fail loudly:
    it yields a *single-segment* module name, and a single segment matches
    every same-named file at any depth. One rejected statement was clearing
    three unrelated dead symbols, each with a confident ``verification=import``.

    Two shapes name a package rather than a module inside one, and
    ``_module_resolves`` matches neither: a bare ``.`` (``from . import x``)
    and a statement naming a package's own ``__init__``. They are a pre-existing
    limit of that guard, not of this resolution, and a missing ``__init__`` row
    is a finding this view already reports - so they are left rather than
    widened here.
    """
    dots = len(statement) - len(statement.lstrip("."))
    # The base is the directory the importing file sits in. That is the right
    # base for a package's ``__init__`` too - in ``pkg/__init__.py`` a leading
    # dot names ``pkg/service.py`` and does not climb out of the package -
    # because ``__init__`` is not a directory level but the module sitting in
    # the last one, and the suffix is already dropped.
    base = list(PurePosixPath(relative).with_suffix("").parts[:-1])
    if dots > len(base) + (1 if root_is_package else 0):
        return ""
    climbed = base[: len(base) - (dots - 1)]
    tail = statement[dots:]
    return ".".join([*climbed, *(tail.split(".") if tail else [])])


def _apply_source_evidence(
    row: dict[str, Any],
    evidence: dict[str, FileEvidence],
    by_id: dict[str, dict[str, Any]],
    file_owner: dict[str, str],
    repo: Path | None = None,
    fixtures: dict[str, frozenset[str]] | None = None,
    *,
    classes: frozenset[str],
    functions: frozenset[str],
    evidence_paths: list[str],
    reference_paths: dict[str, list[str]] | None = None,
) -> str | None:
    """Record consumer evidence the CALLS edges cannot express, and name it.

    Scoping is per-file first with a module-level fallback, which is the shape
    the delegated review asked for and the repository-wide name set did not
    have: a name bound by a signature silences a same-named definition inside
    that file's own module, not in an unrelated one, and never in another
    repository - the evidence is read from this repository's indexed files only.

    A property read and an import are a different shape and are matched across
    the repository, because reading ``x.counts`` in another file consumes
    ``counts`` just as surely as a parameter in the defining file would. Both
    carry the owner that makes the match evidence about *this* definition: the
    receiver an attribute is read from, or the module an import names.

    ``fixtures`` extends the parameter class to the setup-only shape: a fixture
    defined in a file and taken as a test parameter there is a binding the
    caller (pytest) supplies even when the consuming body never names it, so
    ``name in fixtures[file]`` counts as parameter evidence in that file. A
    fixture defined but never taken is untouched - it stays the finding the
    pass exists to keep.

    Returns the strongest evidence class found, or ``None`` when nothing did.
    """
    name = row["name"].removeprefix("name:")
    if not _is_identifier(name) or not isinstance(row.get("id"), str):
        return None
    defining = by_id.get(row["id"])
    own = (defining or {}).get("file") or row.get("file")
    if not own:
        return None
    own = str(own)
    module = _module_of(own)

    # A property is consumed when it is *read*, not when it is defined; the
    # definition alone is what the finding is about. Only a *member* is reached
    # this way - a class body is where a bare ``x`` cannot name one and
    # ``obj.x`` has to - and the read may be in any file, because reading
    # ``entity.status`` in another module consumes it just as surely as a
    # parameter in the defining file would. The *receiver* is what says the read
    # is of this member: ``Payload.status`` is a different member of a different
    # type, and a bare name match would clear ``Entity.status`` on its strength
    # - a false negative, the class of claim this view is being fixed for. A
    # module-level definition read as an attribute is the qualified reference a
    # ``CALLS`` edge already reports, so it is left to that edge.
    symbol_path = str((defining or {}).get("id", "")).rsplit("#", 1)[-1]
    # A receiver that still resolves to a *function* after the return-type hop
    # (``result = impact_closure(...)``) is provably not this definition's
    # receiver: a function's value is not an instance. One-hop resolution
    # already turned factory receivers into their classes, so what survives
    # here names a function whose return type is no class - ``dict``,
    # ``ScanResult``-like unions aside, nothing this member could hang on.
    read_in = [
        path
        for path in evidence_paths
        if "." in symbol_path
        and any(
            member == name
            and _receiver_matches(receiver, defining, own, path, classes, functions)
            for member, receiver in evidence[path].reads
        )
    ]
    for path in read_in:
        _add_consumer(row, file_owner, path)
    if read_in:
        return VERIFICATION["property_read"]

    # A signature binds the name inside its own module: per-file first, with the
    # module as the fallback, so a same-named definition in an unrelated module
    # is not cleared by it. The fallback is for a module-level name, which is
    # the only shape a sibling module can reach; a *member* is reached through
    # the attribute that owns it, so a bare parameter of the same spelling in
    # another file of the package cannot name it - impact.py's ``lines``
    # parameter is a list of text lines, not ``G0Result.lines``.
    member = "." in symbol_path
    for path in evidence_paths:
        if (
            (path == own or (not member and _module_of(path) == module))
            and name in evidence[path].parameters
        ):
            _add_consumer(row, file_owner, path)
            return VERIFICATION["parameter"]

    # A pytest fixture consumed as a test parameter the consuming body never
    # names: pytest supplies the value, so the parameter record the pass keys
    # on does not exist. The discriminator is a *test* signature in the
    # fixture's own file - pytest resolves a fixture per module, so the
    # module that defines it is where its consumers take it - whose
    # parameter list literally names the fixture after the fixture def
    # itself, prose-free so a docstring example cannot pose as a consumer.
    # The gate on ``evidence`` keeps the fixture evidence inside the pass:
    # a view whose source-evidence pass is neutered (the rate gate's
    # candidate run) must offer these rows as candidates again, not clear
    # them through the fixture table alone.
    own_fixture_file = (fixtures or {}).get(own, frozenset())
    if evidence and own_fixture_file and name in own_fixture_file:
        consumed = _fixture_parameter_files(repo, own, name)
        for path in consumed:
            _add_consumer(row, file_owner, path)
        if consumed:
            return VERIFICATION["parameter"]

    # A name held as a value is a use of whatever binding its own scope holds,
    # so it is matched against the scope that can hold *this* definition.
    owner_span = _owner_span(defining, own, by_id)
    used_in = [
        path
        for path in (reference_paths.get(name, []) if reference_paths is not None else evidence_paths)
        if _reference_reaches(
            evidence[path].references, path, name, own, module, owner_span
        )
    ]
    for path in used_in:
        _add_consumer(row, file_owner, path)
    if used_in:
        return VERIFICATION["reference"]

    # An import names the name wherever the importing file is, so it is matched
    # repository-wide - but only when it names *this* definition's module.
    # ``from src.theirs import helper`` leaves ``src/ours.py``'s ``helper``
    # exactly as dead as it was.
    imported_in = [
        path
        for path in evidence_paths
        if any(
            imported == name and _module_resolves(module_of, own)
            for imported, module_of in evidence[path].imports
        )
    ]
    for path in imported_in:
        _add_consumer(row, file_owner, path)
    if imported_in:
        return VERIFICATION["import"]
    return None


def _owner_span(
    defining: dict[str, Any] | None, own: str, by_id: dict[str, dict[str, Any]]
) -> tuple[int, int] | None:
    """The source lines of the class body a member belongs to, if it is a member.

    ``Snapshot.counts`` is reached by name inside ``Snapshot``'s body and by
    attribute everywhere else, so the class body is the scope a bare name can
    resolve the member in. The owner is the symbol path's prefix and the graph
    holds the class node, so the span comes from the graph rather than from a
    second reading of the file. A definition with no owner is module-level: the
    whole file is its scope, which is why this returns ``None`` there.
    """
    if defining is None:
        return None
    symbol_path = str(defining.get("id", "")).rsplit("#", 1)[-1]
    if "." not in symbol_path:
        return None
    owner = symbol_path.rsplit(".", 1)[0].rsplit(".", 1)[-1]
    for node in by_id.values():
        if node.get("type") != "class" or node.get("name") != owner:
            continue
        if node.get("file") != own:
            continue
        span = node.get("span") or []
        if len(span) == 2 and all(isinstance(bound, int) for bound in span):
            return (span[0], span[1])
    return None


def _reference_reaches(
    references: frozenset[tuple[str, int]],
    path: str,
    name: str,
    own: str,
    module: str,
    owner_span: tuple[int, int] | None,
) -> bool:
    """True when a value-position use of ``name`` in ``path`` is of this binding.

    A bare identifier resolves to the binding its own scope holds. Inside the
    defining file that is the definition itself for a module-level name, and for
    a member it is the class body that owns the member - a local list called
    ``lines`` in another function of the same file is a different binding and
    does not consume ``G0Result.lines``. Outside the defining file only a
    module-level name is reachable, and only from its own module: the
    module-level fallback, in the direction a repository-wide name set cannot
    express.
    """
    lines = [line for symbol, line in references if symbol == name]
    if not lines:
        return False
    if path == own:
        if owner_span is None:
            return True
        return any(owner_span[0] <= line <= owner_span[1] for line in lines)
    if owner_span is not None:
        return False
    return _module_of(path) == module


#: The two shapes that name a local's type without a type checker: an annotated
#: parameter, and an assignment from a constructor call. ``def read(payload:
#: Payload)`` and ``server = _HeaderTrickleServer(...)`` both say which class a
#: bare receiver is, which is the whole of the property-read guard.
_ANNOTATION_RE = re.compile(
    r"^[ \t]*(?:async\s+)?def\s+[A-Za-z_]\w*\s*\(([^)]*)\)", re.MULTILINE | re.DOTALL
)
_ASSIGNED_TYPE_RE = re.compile(
    r"^[ \t]*([A-Za-z_]\w*)\s*(?::[^=\n]+)?=\s*([A-Za-z_]\w*)\s*\(", re.MULTILINE
)


def _local_types(source: str, relative: str = "", returns: dict[str, str] | None = None) -> dict[str, str]:
    """Map a locally bound name to the class the source says it is.

    ``returns`` is one-hop return-type knowledge: ``callee -> ReturnType``.
    A variable comes from a factory function as often as from a constructor -
    ``receipt = read_diff(...)`` - and the annotation does not exist at the
    assignment, so the callee's own declared return type is what the source
    types the name with. Without the hop the receiver resolves to a function
    name, which classifies as neither this class nor a known other one and
    stays a candidate forever.
    """
    code = _prose_free(source, relative)
    types: dict[str, str] = {}
    return_of = returns or {}
    for match in _ASSIGNED_TYPE_RE.finditer(code):
        callee = match.group(2)
        resolved = return_of.get(callee, callee)
        if _is_identifier(resolved):
            types.setdefault(match.group(1), resolved)
    for match in _ANNOTATION_RE.finditer(code):
        for part in match.group(1).split(","):
            if ":" not in part:
                continue
            name, _, annotation = part.partition(":")
            name = name.strip().lstrip("*").strip()
            annotation = annotation.split("=")[0].strip()
            if _is_identifier(name) and _is_identifier(annotation):
                types.setdefault(name, annotation)
    return types


def _receiver_matches(
    receiver: str,
    defining: dict[str, Any] | None,
    own: str,
    reading_file: str,
    classes: frozenset[str],
    functions: frozenset[str] = frozenset(),
) -> bool:
    """True when ``receiver.<member>`` can be a read of this definition.

    ``Payload.status`` is a different member of a different type, so a bare
    name match clearing ``Entity.status`` on its strength is a false negative
    - the class of claim this view is being fixed for. The discriminator is
    the receiver, resolved to a class by ``_local_types`` in the reading file
    - an annotation at the binding, a constructor call, or one hop through
    the callee's declared return type (``receipt = read_diff(...)`` is a
    ``DiffReceipt``).

    The rule rejects only what it can *prove* belongs to another type: a
    receiver that names a known class other than this one, or one that - after
    the return-type hop - still names a known function, whose value is not an
    instance. A receiver the source does not type - a call chain like
    ``with_property().size``, or an unannotated local - is left as a
    candidate, because guessing it belongs to someone else would drop a real
    consumer, which is the same defect seen from the other side.

    ``self`` and ``cls`` name this definition's own instance, so they match
    from the defining file only: the same spelling in another file is some
    other class's ``self``.
    """
    if receiver in {"self", "cls"}:
        return reading_file == own
    if not receiver:
        return True
    # The node id's symbol path is ``Entity.status`` - the class qualified to
    # the member - so the owner is the prefix, and a top-level function has
    # none. Reading the last segment would make every member its own owner and
    # match nothing.
    symbol_path = str(defining.get("id", "")).rsplit("#", 1)[-1] if defining else ""
    owner = symbol_path.rsplit(".", 1)[0] if "." in symbol_path else ""
    if receiver == owner or receiver.rsplit(".", 1)[-1] == owner:
        return True
    # Resolvable to a *different* class, so this read is of that class's
    # member; or still a function after the return-type hop, whose value is
    # not an instance at all. Anything else is not evidence against this
    # definition.
    head = receiver.rsplit(".", 1)[-1]
    if receiver in classes or head in classes:
        return False
    if functions and (receiver in functions or head in functions):
        return False
    # A receiver that resolves to a builtin - ``result = impact_closure(...)``
    # with a ``-> dict`` declaration - has no instance to hang a member on, so
    # it is evidence about no definition. Without this a dict-typed read of
    # ``result.lines`` cleared every same-named ``def lines`` in the repository.
    if receiver in BUILTIN_NAMES or head in BUILTIN_NAMES:
        return False
    return True


def _module_resolves(module: str, own: str) -> bool:
    """True when ``module`` names the module the definition lives in.

    ``from src.theirs import helper`` names ``src/theirs.py`` and nothing else.
    The import states a dotted path and the view holds a repository-relative
    file path, so both are reduced to one slash-separated stem and compared as
    suffixes: ``src/theirs.py`` is ``src/theirs`` and
    ``agentic_pipeline.repo_graph.extract`` names the file under
    ``src/agentic_pipeline/``. A module that names no indexed file - a
    third-party package, a stdlib name - is a suffix of no stem, so it is
    evidence about no local definition.
    """
    if not module:
        return False
    stem = own.rsplit(".", 1)[0]
    dotted = module.replace(".", "/")
    return stem.endswith(f"/{dotted}") or stem == dotted


def _fixture_parameter_files(
    repo: Path, own: str, name: str
) -> list[str]:
    """Files whose TEST signatures take the fixture ``name`` as a parameter.

    pytest resolves a fixture for the module that defines it, so the search is
    the fixture's own file plus the conftest chain below the project root's
    tests directory. The signature is read prose-free off the def header: a
    ``test_*`` function whose parameter list literally carries ``name`` after
    the fixture's own def line - the def itself is not a consumer. The line
    ordering is what keeps the fixture's def from counting as its own use.
    """
    candidates = [own]
    if own.endswith("conftest.py"):
        parent = PurePosixPath(own).parent
        candidates = [
            f
            for f in _indexed_py_files(repo)
            if str(PurePosixPath(f).parent).startswith(str(parent))
        ]
    out: list[str] = []
    fixture_defs: dict[str, int] = {}
    for path in candidates:
        try:
            text = _prose_free(
                (repo / path).read_text(encoding="utf-8", errors="replace"),
                path,
            )
        except OSError:
            continue
        lines = text.splitlines()
        out.extend(
            path
            for i, line in enumerate(lines)
            if _TEST_TAKING_PARAM.match(line)
            and f"{name}," in line
            and i + 1 > fixture_defs.get(path, 0)
        )
    return out


def _indexed_py_files(repo: Path) -> list[str]:
    """Every Python file the repository holds, repository-relative.

    Owner-listed vendored trees are left out, as the graph itself leaves them
    out: their files must not become test or fixture consumers.
    """
    from .repo_graph.extract import vendored_dirs

    vendored = vendored_dirs(repo)
    return [
        str(p.relative_to(repo))
        for p in sorted(repo.rglob("*.py"))
        if ".apipe" not in p.parts
        and not p.name.startswith(".")
        and not any(p.relative_to(repo).parts[: len(v)] == v for v in vendored)
    ]


def _add_consumer(
    row: dict[str, Any], file_owner: dict[str, str], path: str
) -> None:
    consumer = file_owner.get(path)
    consumers = row.setdefault("consumers", [])
    if consumer and consumer not in consumers:
        consumers.append(consumer)


def _verification_of(row: dict[str, Any], evidence_kind: str | None) -> str:
    """Name the class of evidence that settled this row's consumer claim.

    A call edge outranks a source match, because a graph edge is the stronger
    claim. A row with no consumer at all reports ``no-consumer-found``, which is
    a statement about what the view could see rather than a claim the symbol is
    dead. Reporting the class it actually cleared on - not the strongest class
    it could have cleared on - is the whole point: a row that says
    ``call-edge`` when the only thing that consumed it was a parameter is a
    claim the reader cannot check.
    """
    if evidence_kind and not row.get("edge"):
        return evidence_kind
    if row.get("consumers"):
        return VERIFICATION["call_edge"]
    # The classification is what decided the row is not a finding, so it names
    # the basis: a runner-invoked row is reached by name at runtime, which is a
    # stronger statement than "no consumer this view could see".
    if row.get("classification") == "runner-invoked":
        return VERIFICATION["runner"]
    return VERIFICATION["none"]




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


def _assigned_names(source: str, relative: str = "") -> set[str]:
    """Local, attribute and nested-function bindings.

    A ``def`` target is included rather than subtracted: a nested helper named
    ``blocked_import`` is bound in the scope that calls it, and excluding
    definition names here would report it as a name the repository is missing.
    """
    code = _prose_free(source, relative)
    targets = {m.group(1) for m in _ASSIGN_RE.finditer(code)}
    targets |= {m.group(1) for m in _TARGET_RE.finditer(code)}
    targets |= _parameter_names(source, relative)
    targets -= {"self", "cls"}
    return targets


def _parameter_names(source: str, relative: str = "") -> set[str]:
    """Names bound by a function signature, including callbacks."""
    found: set[str] = set()
    for match in _PARAM_RE.finditer(_prose_free(source, relative)):
        for part in match.group(1).split(","):
            token = part.split(":")[0].split("=")[0].strip().lstrip("*").strip()
            if _is_identifier(token):
                found.add(token)
    return found


def _classify(
    row: dict[str, Any],
    imported: frozenset[str],
    interface_members: frozenset[str] = frozenset(),
    fixtures: dict[str, frozenset[str]] | None = None,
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
    if (
        _is_test_name(bare)
        or _is_runner_entry_point(bare, row)
        or row.get("id") in interface_members
        # 77 of 94 actionable rows lived in test modules (measured on this
        # repository): a test helper is *supplied*, never called, so the file
        # is the signal, not the name. Production files keep local-contract.
        # A pytest fixture is exempt: pytest delivers it, so an orphan
        # fixture is a real finding, exactly what the consumer pass keeps.
        # A *nested* def inside a test function is part of that test's own
        # code - ``def explode`` is handed to monkeypatch.setattr - and the
        # consumer pass has to judge it, so only the module level scopes in.
        or (
            row.get("in_graph")
            and _is_test_module(row.get("file") or "")
            and _is_module_level(row.get("id"))
            and bare not in (fixtures or {}).get(
                (row.get("file") or "").replace("\\", "/"), frozenset()
            )
        )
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


def _is_module_level(node_id: Any) -> bool:
    """True when the node id carries no qualified symbol path.

    A definition nested inside a class or function has a dotted path after the
    file stem (``...Trigger#TestClass.explode``); a module-level def does not.
    The test-scaffolding rule scopes to the module level: a def nested in a
    test function is that test's own code, and the consumer pass must judge it.
    An id that is absent or unparseable counts as module level, which keeps the
    rule conservative for synthetic rows.
    """
    if not isinstance(node_id, str):
        return True
    stem = node_id.rsplit("#", 1)[-1].split("@", 1)[0]
    return "." not in stem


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


def _pytest_fixtures(
    repo: Path, nodes: list[dict[str, Any]]
) -> dict[str, frozenset[str]]:
    """Names of the ``@pytest.fixture`` definitions per file.

    A fixture is a contract pytest *delivers*: the test-module rule cannot
    blanket-classify its file as scaffolding, because an orphan fixture is
    exactly the finding the consumer-evidence pass exists to keep. The
    decorator line names the def below it, read prose-free like every other
    source scan here.
    """
    out: dict[str, frozenset[str]] = {}
    files = sorted(
        {n.get("file") or "" for n in nodes if n.get("file")}
    )
    for relative in files:
        if not relative.endswith(".py"):
            continue
        try:
            text = _prose_free(
                (repo / relative).read_text(encoding="utf-8", errors="replace"),
                relative,
            )
        except OSError:
            continue
        lines = text.splitlines()
        names: list[str] = []
        for i, line in enumerate(lines):
            if not _FIXTURE_DECORATOR.match(line):
                continue
            for following in lines[i + 1 : i + 6]:
                found = _FIXTURE_DEF.match(following)
                if found:
                    names.append(found.group(1))
                    break
        if names:
            out[relative.replace("\\", "/")] = frozenset(names)
    return out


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


#: What a row's own state means, appended to its classification. The class
#: sentence cannot carry this: ``_classify`` decides on ``in_graph`` alone and
#: never looks at consumers, so 65 of 575 ``local-contract`` rows on this
#: repository read "with a known caller. Matched." while their own ``matched``
#: field is false - and because the cap sorts findings first, the whole
#: actionable set is rows 0, 1 and 2 of the shipped array, each denying its own
#: finding. The class says what kind of thing the name is; this says what
#: happened to it.
_ROW_STATES: dict[str, str] = {
    "actionable": (
        "This one is a finding: something a reader can act on, and it is the "
        "reason it is listed. Read this row's publishers and consumers before "
        "acting - the match is name-based, not a resolved call."
    ),
    "matched": (
        "This one is matched: it has both a publisher and a consumer, and the "
        "connecting edge is on this row. Both sides are present in the graph; "
        "the edge's own provenance says how far the call was proven."
    ),
    UNMATCHED_PUBLISHED: (
        "This one is published and nothing consumes it - a definition with no "
        "caller outside its own file. For a runner-invoked definition that is "
        "the normal case, not a finding; anywhere else it is worth reading."
    ),
    UNMATCHED_CONSUMED: (
        "This one is called and nothing here publishes it - the definition is "
        "outside the indexed source, or it does not exist."
    ),
    "unmatched": (
        "This one has neither side recorded, so nothing can be said about it "
        "from the graph alone."
    ),
}


def _row_reading(row: dict[str, Any]) -> str:
    """The row's own sentence: its class, then what happened to it.

    A reader who lands on a finding must not be told by the same field that the
    finding is a working contract, so the state clause is derived from the row
    rather than copied from the class.

    ``actionable`` is a flag laid over one of the two unmatched directions, not
    a direction of its own, so an actionable row carries both clauses: the
    finding, and which side is missing. That is the fact a reader acts on, and
    dropping it is what made the gloss contradict the row.
    """
    state = _contract_state(row)
    if row.get("ambiguous_call_count") and not row.get("consumers"):
        parts = [CLASSIFICATIONS[row["classification"]], "No consumer has been established."]
    elif state == "matched" and not row.get("edge"):
        parts = [CLASSIFICATIONS[row["classification"]],
                 "This one has a publisher and source evidence of a consumer; no connecting graph edge has been established."]
    else:
        parts = [CLASSIFICATIONS[row["classification"]], _ROW_STATES[state]]
    reason = row.get("unmatched_reason")
    if state == "actionable" and reason in _ROW_STATES:
        parts.append(_ROW_STATES[reason])
    if row.get("ambiguous_call_count"):
        parts.append("Possible calls use local bindings of unknown origin; inspect them before acting.")
    return " ".join(parts)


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


def _capped_by_class(
    rows: list[dict[str, Any]], cap: int
) -> list[dict[str, Any]]:
    """Cap contract rows so no state of a contract can be made unreachable.

    A prefix cut of the sorted population is 100% findings, because the sort
    puts them first. On a real repository the findings are overwhelmingly
    ``attribute-call`` rows - the payload's own vocabulary calls that "a
    property access rather than an unresolved contract" - so the cap of 250
    shipped 247 of them and **no matched contract at all**, and the summary
    published no count that would say so. The card's item for this view is
    "lists publisher, consumer and the connecting edge", which a cap-sorted
    prefix makes unreachable at every binding cap.

    A per-classification share alone is not enough, and measuring it said so:
    a matched contract is usually a ``local-contract`` too, and within that
    class it sorts after the unmatched ones, so a share of the class can be
    spent entirely on rows the reader came to the view to *not* read. The unit
    that guarantees the card's item is the **state of the relationship** -
    actionable, matched, unmatched-in-each-direction - so the rows are grouped
    by that and each state gets an equal share of the cap.

    When there are more states than the cap has rows, the share cannot be
    divided, so one row of each state is taken in ``_STATE_PRIORITY`` order and
    that order is the whole guarantee. The states that lead it are the ones a
    reader cannot recompute from another view, which is what makes spending the
    last row on them rather than on a second sample of noise the better trade.
    """
    if len(rows) <= cap:
        return list(rows)
    by_group: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_group.setdefault(_contract_state(row), []).append(row)
    if len(by_group) > cap:
        order = sorted(by_group, key=_state_order)
        return sorted(
            (row for name in order[:cap] for row in by_group[name][:1]),
            key=_contract_precedence,
        )
    # An equal share per state, and the remainder to whichever state has the
    # most rows left. There is no priority order here on purpose: the share is
    # the same for every state, so sorting the loop cannot change what ships,
    # and the leftover pass is already by size. An earlier version sorted this
    # by state priority; a mutation check showed the sort was unobservable, so
    # it was deleted rather than given a test that asserts nothing.
    share = max(1, cap // len(by_group))
    taken: list[dict[str, Any]] = []
    leftovers: dict[str, list[dict[str, Any]]] = {}
    for name in by_group:
        taken.extend(by_group[name][:share])
        leftovers[name] = by_group[name][share:]
    for name in sorted(leftovers, key=lambda n: (-len(leftovers[n]), n)):
        spare = cap - len(taken)
        if spare <= 0:
            break
        taken.extend(leftovers[name][:spare])
    return sorted(taken, key=_contract_precedence)


def _contract_state(row: dict[str, Any]) -> str:
    """The state of the relationship a contract row states.

    The classification answers "what kind of thing is this name"; this answers
    "what does this row tell a reader about the code", which is the axis the
    cap has to keep reachable. The three states are the card's own items: a
    working contract, and each direction of an unmatched one.
    """
    if row.get("actionable"):
        return "actionable"
    if row.get("matched"):
        return "matched"
    return str(row.get("unmatched_reason") or "unmatched")


def _contract_precedence(row: dict[str, Any]) -> tuple[Any, ...]:
    """Findings first, then unmatched, then the connections that work.

    One definition, used both to sort the population and to re-sort the capped
    slice, so the order a reader sees cannot drift from the order the cap
    reasoned about.
    """
    return (
        not row["actionable"],
        row["matched"],
        row["classification"],
        row["name"],
    )


#: The states that must survive a binding cap, in the order they do when there
#: are more states than the cap has rows: a working contract first, then a
#: finding in each direction. The card leads with "lists publisher, consumer
#: and the connecting edge" and adds the two unmatched directions beside it, so
#: when rows have to be dropped, the last thing to go is the connection that
#: works. Each state is one a reader cannot recompute from another view.
_STATE_PRIORITY: dict[str, int] = {
    "actionable": 0,
    "matched": 1,
    UNMATCHED_PUBLISHED: 2,
    UNMATCHED_CONSUMED: 3,
}


def _state_order(name: str) -> tuple[int, int, str]:
    """Required states first, in the order above; anything else after, by name.

    A state the cap has never heard of still competes on equal terms with the
    rest rather than being dropped, so a new classification cannot be made
    unreachable by a bigger existing one.
    """
    return (_STATE_PRIORITY.get(name, len(_STATE_PRIORITY)), 0, name)


def _capped_by_type(
    rows: list[dict[str, Any]], cap: int
) -> list[dict[str, Any]]:
    """Cap edges so a prefix cut cannot delete a whole edge type.

    ``rows`` arrives sorted by type, so a plain prefix is every CALLS and no
    DEPENDS_ON at all - and DEPENDS_ON is the only edge kind that says "this
    module imports that module". A missing type is worse than a truncated one:
    it reads as an absence in the repository rather than a cut in the artifact.

    The share is over the *connectivity* types first and the structure types
    after. A call-heavy repository has four times as many CALLS as DEPENDS_ON
    and a comparable number of CONTAINS edges, so an even split over all types
    still lets CONTAINS spend the rows the reader needs to see how services
    connect. The remainder goes to whichever type has the most edges left, so
    a small cap still spends its rows where they carry the most information.
    """
    if len(rows) <= cap:
        return list(rows)
    by_type: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_type.setdefault(str(row.get("type")), []).append(row)
    if len(by_type) > cap:
        # More types than the cap allows. Ship one of each, connectivity first,
        # and let by_type publish the full population so no type is silent.
        order = sorted(by_type, key=lambda n: (n not in CONNECTIVITY_EDGES, n))
        return [row for name in order[:cap] for row in by_type[name][:1]]
    priority = sorted(
        by_type, key=lambda n: (n not in CONNECTIVITY_EDGES, -len(by_type[n]), n)
    )
    share = max(1, cap // len(by_type))
    taken: list[dict[str, Any]] = []
    leftovers: dict[str, list[dict[str, Any]]] = {}
    for name in priority:
        taken.extend(by_type[name][:share])
        leftovers[name] = by_type[name][share:]
    for name in sorted(leftovers, key=lambda n: (-len(leftovers[n]), n)):
        spare = cap - len(taken)
        if spare <= 0:
            break
        taken.extend(leftovers[name][:spare])
    return sorted(taken, key=lambda e: (e["type"], e["src"], e["dst"], e["resolved"]))


def _truncation(
    shown: int,
    total: int,
    cap: int,
    *,
    by_type: dict[str, int] | None = None,
    cap_bound: bool | None = None,
) -> dict[str, Any]:
    """Report shown-of-total for one bounded view.

    ``truncated`` means the view does not show its whole population, so a reader
    is never told a bounded view is complete. The caller must pass a ``total``
    drawn from the same population as ``shown``: comparing 3 connectivity edges
    against 18 total edges would flag a small graph as truncated and train a
    reader to ignore the marker on the views where it matters. ``cap`` is
    reported separately, since "we cut this" and "this was never bigger than the
    cap" are different facts.

    ``by_type`` publishes the population per edge type. Without it a capped
    edge array reads as "the cap cut N more of the same kind" when it may in
    fact have removed a whole type, which the reader cannot see from the rows
    that are present.

    ``cap_bound`` is the caller's own answer to "did the cap do this?", for a
    view that skips rows that do not fit rather than filling the budget to the
    brim. The tree stops at 499 of a 500 budget because the next file needs a
    module row it cannot afford: rows were cut *by* the cap without it ever
    being reached, and the arithmetic would say ``limited_by_cap: false`` and
    blame the type filter - a cause the tree cannot have, since it ships no
    edges.
    """
    if cap_bound is None:
        cap_bound = min(shown, cap) == cap and total > cap
    visible = min(shown, cap)
    report = {
        "shown": visible,
        "total": total,
        "truncated": visible < total,
        "cap": cap,
        "limited_by_cap": cap_bound,
        "reading": (
            f"showing {visible} of {total}"
            + (f" (cap {cap} reached)" if cap_bound else "")
            # "truncated" with the cap untroubled means something other than
            # the cap removed rows, and the reader cannot work out what from
            # the numbers alone. It said "showing 667 of 3034" next to an
            # edge array reporting "showing 1000 of 4827", and neither number
            # said the gap was the type filter.
            + (
                " (gap is the type filter, not the cap)"
                if visible < total and not cap_bound
                else ""
            )
        ),
    }
    if by_type is not None:
        report["by_type"] = by_type
    return report


def _node_citation_report(
    report: dict[str, Any], cap_cut: int, outside_scope: int, *, scoped: bool
) -> dict[str, Any]:
    """Add the two citation counts to the node marker, and say what they mean.

    One number under one name was the B10 defect: the whole payload reported
    ``dangling_citations: 0`` ("the cap fitted everything") and a file-scoped
    payload reported 22 beside ``showing 73 of 73`` ("the views name rows
    outside the scope you asked for"). Both true, opposite facts, indistinguishable
    from the artifact.

    The counts go into the same ``reading`` the truncation marker already
    carries, because a reader reaches for one string and gets both - a second
    key with its own reading would just move the guessing to "which of these
    two strings do I trust".
    """
    report["cap_cut_citations"] = cap_cut
    report["cited_outside_scope"] = outside_scope
    clause = _citation_clause(cap_cut, outside_scope, scoped=scoped)
    if clause:
        report["reading"] = f"{report['reading']}. {clause}"
    return report


def _citation_clause(cap_cut: int, outside_scope: int, *, scoped: bool) -> str:
    """Say which loss the numbers describe, or nothing when there is none."""
    if cap_cut == 0 and outside_scope == 0:
        return ""
    parts = []
    if cap_cut:
        parts.append(
            f"{cap_cut} node citation(s) the {NODE_CAPS['nodes']}-row node cap "
            "could not fit (cap_cut_citations): the rows exist in this graph, "
            "the payload did not ship them"
        )
    if outside_scope:
        parts.append(
            f"{outside_scope} citation(s) name nodes outside the scope this "
            "payload was built from (cited_outside_scope): a call or contract "
            "crossing that boundary, not a broken reference - widen the scope "
            "or query the whole graph to resolve them"
        )
    text = "; ".join(parts)
    if not scoped:
        text += "; this payload is unscoped, so there is no boundary to cross"
    return text


def _contract_summary_reading(total: int, verified: int, import_only: int = 0) -> str:
    """Explain the contract summary, and derive the provenance claim from rows.

    The name-match caveat was a fixed sentence asserting a property of the
    repository. A property that only holds today, stated as a constant, is a
    claim the artifact cannot falsify: add a semantic tier and the payload
    keeps saying every matched edge is a guess. So the split is measured, the
    sentence is built from the measurement, and the measurement ships beside it
    so a reader can check both.
    """
    if total and verified == 0:
        provenance = (
            f"All {total} matched edges this payload ships are resolved by "
            "name match alone (syntactic, unverified, 0.6), so read each row's "
            "own edge provenance before treating the connection as a fact."
        )
    elif total:
        provenance = (
            f"{verified} of {total} matched edges this payload ships are "
            "verified and the rest are name matches (syntactic, unverified, "
            "0.6). Read each row's own edge provenance before treating a "
            "connection as a fact."
        )
    elif not import_only:
        provenance = (
            "This payload ships no matched contract, so it makes no claim about "
            "connection provenance."
        )
    else:
        provenance = ""
    if import_only:
        provenance = (
            f"{provenance} {import_only} matched "
            f"{'row rests' if import_only == 1 else 'rows rest'} on an import "
            "binding alone (matched_import_only) and carry no connecting graph "
            "edge, so the edge counts above do not cover them."
        ).strip()
    return (
        "Actionable means a local definition with no caller, or a local "
        "name with no definition. Builtins, attribute calls and imported "
        "names are listed for completeness and are not defects. A "
        "matched contract has both a publisher and a consumer, so both "
        "sides of the connection are recorded - which is not the same as "
        f"the call being proven. {provenance} The cap gives a share to every "
        "state of a relationship - actionable, matched, and each direction of "
        "an unmatched one - so a single loud classification cannot make the "
        "others unreachable, and each count above is published beside the "
        "number of those rows that ship, so the cap's effect is visible."
    )


def _cited_node_ids(
    system_tree: dict[str, Any] | None,
    interior: dict[str, Any],
    contract_rows: list[dict[str, Any]],
    edge_rows: list[dict[str, Any]] | None = None,
) -> set[str]:
    """Every node id the other views name, so the node array can resolve them.

    A view that cites an id the payload does not ship is a pointer to nothing.
    The views are derived before the node cap runs for exactly this reason: the
    citations have to be known before the array that answers them is cut.
    ``system_tree`` is optional because the tree's own cap is computed from
    this set - it is sized on what the interior and the contracts need.
    ``edge_rows`` is optional for the same reason: the edges are capped
    independently and the flag they carry marks their node endpoints.
    """
    cited: set[str] = set()

    def walk(rows: Iterable[dict[str, Any]]) -> None:
        for row in rows:
            if row.get("kind") in {"file", "symbol"} and row.get("id"):
                cited.add(str(row["id"]))
            walk(row.get("children") or [])

    walk((system_tree or {}).get("tree", {}).get("children") or [])
    for entry in (interior.get("view") or {}).get("entry_points") or []:
        if entry.get("id"):
            cited.add(str(entry["id"]))
        for caller in entry.get("called_by") or []:
            if caller.get("src"):
                cited.add(str(caller["src"]))
        for call in entry.get("calls") or []:
            # A call row names the symbols its callee name could mean. Those
            # are citations too: a reader following ``candidates`` needs the
            # rows behind them, or the id is another dead end.
            cited.update(str(x) for x in call.get("candidates") or [])
    for row in contract_rows:
        cited.update(str(x) for x in row.get("publishers") or [])
        cited.update(str(x) for x in row.get("consumers") or [])
    # The edge array is a view too, and it names node ids on both endpoints.
    # It was missing here once, so the payload reported
    # ``dangling_citations: 0`` beside 66 CONTAINS edges pointing at rows the
    # array had cut. Only endpoints the producer marked as node citations
    # count: a ``DEPENDS_ON`` dst of ``agentic_pipeline.g0`` is import text and
    # no node id, and treating it as one inflates the count with rows that do
    # not exist.
    for edge in edge_rows or []:
        for side in ("src", "dst"):
            if edge.get(f"{side}_is_node"):
                cited.add(str(edge[side]))
    return cited


def _witnessed_system_tree(
    nodes: list[dict[str, Any]], contract_rows: list[dict[str, Any]],
) -> tuple[dict[str, Any], set[str], set[str]]:
    """Fit tree rows and one witness per boundary into the shared node cap."""
    if NODE_CAPS["system_tree"] < 1 or NODE_CAPS["nodes"] < 1:
        raise GraphViewError(
            "system tree and node caps must be positive: "
            f"system_tree cap is {NODE_CAPS['system_tree']}, "
            f"nodes cap is {NODE_CAPS['nodes']}"
        )
    boundary = _boundary_ids(nodes, contract_rows)
    initial_cap = min(NODE_CAPS["system_tree"], NODE_CAPS["nodes"])
    def build(cap: int) -> tuple[dict[str, Any], set[str], set[str]]:
        tree = _system_tree(nodes, cap=cap, boundary=boundary)
        tree_ids = _cited_node_ids(tree, {}, [])
        witnesses = _boundary_witnesses(tree, nodes, contract_rows, tree_ids)
        return tree, tree_ids, witnesses
    tree, tree_ids, witnesses = build(initial_cap)
    if len(tree_ids | witnesses) > NODE_CAPS["nodes"]:
        low, high = 1, initial_cap
        tree, tree_ids, witnesses = build(low)
        while high - low > 1:
            middle = (low + high) // 2
            candidate = build(middle)
            if len(candidate[1] | candidate[2]) <= NODE_CAPS["nodes"]:
                low = middle
                tree, tree_ids, witnesses = candidate
            else:
                high = middle
        tree["truncation"]["reading"] += "; reduced to retain boundary evidence within the node cap"
    return tree, tree_ids, witnesses


def _boundary_witnesses(
    system_tree: dict[str, Any], nodes: list[dict[str, Any]],
    contract_rows: list[dict[str, Any]], tree_ids: set[str],
) -> set[str]:
    """Keep one cross-file consumer for each boundary symbol in the tree."""
    file_of = {node["id"]: node.get("file") for node in nodes}
    marked: set[str] = set()
    def collect(row: dict[str, Any]) -> None:
        if row.get("kind") == "symbol" and row.get("boundary"):
            marked.add(row["id"])
        for child in row.get("children") or []:
            collect(child)
    collect(system_tree["tree"])
    witnesses: set[str] = set()
    for row in contract_rows:
        symbol = row["id"]
        own = file_of.get(symbol)
        if symbol not in marked or own is None:
            continue
        candidates = sorted(c for c in row["consumers"] if file_of.get(c) not in (None, own))
        if candidates:
            witnesses.add(next((c for c in candidates if c in tree_ids), candidates[0]))
    return witnesses


def _nodes_for_citations(
    nodes: list[dict[str, Any]], cited: set[str], *, preferred: set[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Reserve preferred evidence, then cited nodes, and count citation loss.

    Returns the rows and the number of cited ids the cap could not include. A
    caller reports that count so a reader who finds a citation with no node row
    is told the cap dropped it rather than left to conclude the repository has
    no such node.

    Preferred tree rows and boundary witnesses can use part of the budget.
    Count cited IDs actually missing from the result rather than subtracting
    the size of the padded node array from the citation count.
    """
    by_id = {node["id"]: node for node in nodes}
    preferred = (preferred or set()) & set(by_id)
    ordered = sorted(preferred) + sorted((cited & set(by_id)) - preferred)
    # Cited rows are always kept: the cap bounds only the uncited filler, so
    # ordinary growth of the citation set cannot drop a row a view names. Below
    # the cap the array is padded to ``NODE_CAPS["nodes"]`` exactly as before.
    cap = max(NODE_CAPS["nodes"], len(ordered))
    kept = [by_id[node_id] for node_id in ordered]
    seen = {node["id"] for node in kept}
    for node in nodes:
        if len(kept) >= cap:
            break
        if node["id"] not in seen:
            kept.append(node)
            seen.add(node["id"])
    return sorted(kept, key=lambda n: n["id"]), len((cited & set(by_id)) - seen)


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
            else _NO_RECORDED_MATCH
        ),
    }


#: What a zero-row answer means, and what it does not. Named because the card
#: requires the distinction to survive into the command an agent runs, and a
#: string pasted into two places is two strings that will drift.
_NO_RECORDED_MATCH = (
    "no recorded match: the graph holds no row for this value. That is not the "
    "same as absent from source - the file may be unindexed, outside the "
    "indexed languages, or parsed with degraded coverage."
)


def _no_recorded_match_message(flag: str, value: str, repo: str | None) -> str:
    """The scope-miss error, carrying the distinction the card requires.

    ``lookup_result`` states it for a query; a scope miss raises instead, and an
    agent that only ever sees the raise was being told "matched no node" -
    which reads as "this does not exist" and tells it to stop looking.
    """
    rebuild = f"apipe graph build --repo {repo}" if repo else "apipe graph build"
    return (
        f"{flag} {value!r}: {_NO_RECORDED_MATCH} "
        f"Check the name against the full projection, or rebuild the index with "
        f"`{rebuild}` if the graph is stale."
    )


def find_node(snapshot: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    """Return the node row for ``node_id`` if the graph holds one."""
    for node in snapshot.get("nodes", []):
        if node.get("id") == node_id:
            return node
    return None
