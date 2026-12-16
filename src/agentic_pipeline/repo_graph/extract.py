"""Repository graph extraction.

Extraction is deterministic and path-keyed. Tier A parses Python and
TypeScript/TSX when optional packages are available; all other files degrade to
file-level nodes. No extraction imports DuckDB, so it can be tested without the
optional store backend.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
import re
import hashlib
import logging
import subprocess
from typing import Any, Iterable

from .docs import (
    RECORD_KEYS,
    decision_section,
    doc_chain,
    doc_edges,
    parse_record,
    record_edges,
)
from .gherkin import GherkinError, parse_feature_bytes
from .ir import EdgeRecord, FileFacts, GraphEdge, GraphNode, NodeRecord
from .stepdefs import extract_step_nodes
from .steps import StepLinks, derive_steps, steps_unchanged
from .endpoints import derive_endpoints
from .tested_by import derive_tested_by

IGNORED_PARTS = {
    ".git", ".apipe", ".venv", "node_modules", "__pycache__", ".pytest_cache"
}
#: Parsers memoised per grammar. Building one re-derives the whole grammar
#: table, and the contract view parses the same files the extractor did.
_PARSERS: dict[int, Any] = {}


PARSER_LANGUAGES = {"python", "typescript", "tsx"}
#: Bumped when the extractor records more about a file than it did (2: step
#: definitions, and the background and examples of a scenario; 3: the statement
#: that holds a step definition). A file stored with a lower number is read
#: again on the next build.
FACTS_VERSION = 3


@dataclass(frozen=True)
class ExtractedGraph:
    repo: Path
    service: str
    git_sha: str
    mode: str
    files: dict[str, FileFacts]
    removed_files: tuple[str, ...]
    nodes: tuple[NodeRecord, ...]
    edges: tuple[EdgeRecord, ...]
    # DOCUMENTED_BY / RATIONALE_FOR / SUPERSEDES are derived for the whole
    # snapshot, not per re-parsed file, so they travel beside `files` and the
    # store replaces the set wholesale.
    doc_edges: tuple[EdgeRecord, ...] = ()
    full_rebuild: bool = False
    # The manifest's `features:` entries (normalised name, name, paths) and the
    # `feature` nodes of those no `.feature` file defines. Like the doc edges
    # they depend on several files (the manifest and every `.feature` file), so
    # they are derived on every build and the store replaces them wholesale.
    declared_features: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    declared_nodes: tuple[NodeRecord, ...] = ()
    # TESTED_BY depends on a code file, a test file and any `__init__.py` between
    # them, so it is derived for the whole snapshot on every build and the store
    # brings its rows to this set (see `tested_by.derive_tested_by`).
    tested_by_edges: tuple[EdgeRecord, ...] = ()
    # STEP_DEFINED_BY edges (scenario -> step definition) and the steps that
    # matched nothing, one definition or several, derived the same way (see
    # `steps.derive_steps`).
    steps: StepLinks = StepLinks()
    # `endpoint` nodes with their EXPOSES / CALLS edges (see `endpoints`), derived
    # for the whole snapshot on every build; the store replaces them as a unit.
    endpoint_nodes: tuple[NodeRecord, ...] = ()
    endpoint_edges: tuple[EdgeRecord, ...] = ()


def tier_a_available() -> bool:
    try:
        import tree_sitter  # noqa: F401
        import tree_sitter_python  # noqa: F401
        import tree_sitter_typescript  # noqa: F401
    except ImportError:
        return False
    return True


def parser_language(lang: str) -> Any:
    """Load the tree-sitter grammar for one of ``PARSER_LANGUAGES``.

    Exposed rather than inlined in the parser so a second consumer of the same
    grammar - the contract view's consumer-evidence pass - cannot drift from
    the extractor about which grammar a language gets. Loading a grammar is
    cheap after the first call but not free, so results are memoised.
    """
    import tree_sitter

    if lang == "python":
        import tree_sitter_python

        return tree_sitter.Language(tree_sitter_python.language())
    import tree_sitter_typescript

    raw = (
        tree_sitter_typescript.language_typescript()
        if lang == "typescript"
        else tree_sitter_typescript.language_tsx()
    )
    return tree_sitter.Language(raw)


def parser_for(language: Any) -> Any:
    """A tree-sitter parser for a language, memoised per grammar object."""
    import tree_sitter

    key = id(language)
    cached = _PARSERS.get(key)
    if cached is None:
        cached = tree_sitter.Parser(language)
        _PARSERS[key] = cached
    return cached



_LOG = logging.getLogger(__name__)


#: Per-repo memo of `vendored_dirs`, keyed on the resolved repo path. Each entry
#: holds the stat signature of the manifest and of every listed `VENDORED.md`,
#: so a long-lived process (the MCP server) re-reads after either changes.
_VENDORED_CACHE: dict[Path, tuple[Any, ...]] = {}
#: (repo, directory-or-"", reason) triples already warned about this process.
_VENDORED_WARNED: set[tuple[Path, str, str]] = set()


def clear_vendored_cache() -> None:
    """Drop the `vendored_dirs` memo and the warn-once record (tests, reload)."""
    _VENDORED_CACHE.clear()
    _VENDORED_WARNED.clear()


def _file_signature(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size)


def _warn_once(repo: Path, entry: str, reason: str, message: str, *args: object) -> None:
    key = (repo, entry, reason)
    if key in _VENDORED_WARNED:
        return
    _VENDORED_WARNED.add(key)
    _LOG.warning(message, *args)


def vendored_dirs(repo: Path) -> tuple[tuple[str, ...], ...]:
    """The owner-listed `vendored:` directories of `.apipe/pipeline.yaml`.

    Vendored third-party trees are not this repository's code, so the graph
    does not index them; otherwise their call sites resolve by name onto the
    repository's own symbols. The list is the same reviewed allowlist the diff
    gates use (`manifest._validate_vendored`), and a listed directory is
    excluded only when its `VENDORED.md` carries valid provenance, as the diff
    gates require: a manifest edit alone cannot hide a tree from the graph. A
    missing, unreadable or invalid manifest yields no exclusions, so the graph
    errs toward indexing more; a manifest that is present but yields none (or
    drops an entry) logs a warning saying why, once per process per reason.

    The result is cached per repository and re-derived when the manifest or
    any listed `VENDORED.md` changes (mtime_ns or size).
    """
    manifest_path = repo / ".apipe" / "pipeline.yaml"
    key = repo.resolve()
    manifest_sig = _file_signature(manifest_path)
    if manifest_sig is None:
        _VENDORED_CACHE.pop(key, None)
        return ()
    cached = _VENDORED_CACHE.get(key)
    if cached is not None and cached[0] == manifest_sig:
        _, listed_sigs, result = cached
        if all(
            _file_signature(repo / entry / "VENDORED.md") == sig
            for entry, sig in listed_sigs
        ):
            return result
    listed, result = _derive_vendored(repo, key, manifest_path)
    if listed is not None:
        _VENDORED_CACHE[key] = (
            manifest_sig,
            tuple((e, _file_signature(repo / e / "VENDORED.md")) for e in listed),
            result,
        )
    else:
        _VENDORED_CACHE.pop(key, None)
    return result


def _derive_vendored(
    repo: Path, key: Path, manifest_path: Path
) -> tuple[list[str] | None, tuple[tuple[str, ...], ...]]:
    """Read the manifest; return (listed entries or None if uncacheable, kept)."""
    try:
        import yaml

        from ..g0 import _provenance_problem
        from ..manifest import _validate_vendored

        raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        _warn_once(
            key, "", "unreadable",
            "vendored: list ignored, cannot read %s (%s: %s); nothing is excluded",
            manifest_path, type(exc).__name__, exc,
        )
        return None, ()
    if not isinstance(raw, dict):
        _warn_once(
            key, "", "not-mapping",
            "vendored: list ignored, %s is not a mapping; nothing is excluded",
            manifest_path,
        )
        return [], ()
    errors: list[str] = []
    listed = _validate_vendored(raw.get("vendored"), errors)
    if errors:
        _warn_once(
            key, "", "invalid:" + "; ".join(errors),
            "vendored: list ignored, invalid entries (%s); nothing is excluded",
            "; ".join(errors),
        )
        return [], ()
    kept: list[str] = []
    for entry in listed:
        problem = _provenance_problem(repo, entry)
        if problem:
            _warn_once(
                key, entry, problem,
                "vendored: %s is still indexed by the graph: %s", entry, problem,
            )
        else:
            kept.append(entry)
    if listed and not kept:
        _warn_once(
            key, "", "none-excluded",
            "vendored: list names %d directories but none is excluded", len(listed),
        )
    return list(listed), tuple(tuple(entry.split("/")) for entry in kept)


def discover_files(repo: Path) -> list[str]:
    files: list[str] = []
    excluded = vendored_dirs(repo)
    for path in repo.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(repo)
        if any(part in IGNORED_PARTS for part in relative.parts):
            continue
        if any(relative.parts[: len(prefix)] == prefix for prefix in excluded):
            continue
        files.append(relative.as_posix())
    return sorted(files)


def extract_repository(
    repo: Path,
    *,
    previous_files: dict[str, FileFacts] | None = None,
    previous_git_sha: str | None = None,
    incremental: bool = True,
) -> ExtractedGraph:
    """Extract changed files against a caller-supplied previous snapshot.

    The previous-file map is part of the input rather than global state, which
    makes incremental scope deterministic and directly assertable in tests.
    """

    service = repo.name
    git_sha = _git_sha(repo)
    all_paths = discover_files(repo)
    current = set(all_paths)
    prior = dict(previous_files or {})
    prior_paths = set(prior)

    if not incremental:
        changed = current
    elif previous_git_sha == git_sha and current == prior_paths:
        changed = set()
    else:
        changed = current

    # Git SHA only tells us which committed revision was indexed. An edited
    # working tree can keep the same SHA, so compare content digests too for
    # incremental updates. A forced full build always re-parses every file.
    if incremental:
        parses = tier_a_available()
        changed = {
            relative
            for relative in current
            if relative not in prior
            or prior[relative].digest != _digest(repo / relative)
            # Facts stored before .feature files were read are lang "text".
            or (relative.endswith(".feature") and prior[relative].lang != "gherkin")
            # Facts stored before import bindings were kept.
            or (
                parses
                and prior[relative].lang in PARSER_LANGUAGES
                and prior[relative].bindings is None
            )
            # Facts stored before step definitions were read.
            or (
                (prior[relative].lang == "gherkin" or (parses and prior[relative].lang in PARSER_LANGUAGES))
                and prior[relative].version < FACTS_VERSION
            )
        }
        changed.update(prior_paths - current)

    files: dict[str, FileFacts] = {}
    for relative in sorted(changed & current):
        files[relative] = extract_file(repo, relative, service)
    removed = tuple(sorted((prior_paths - current))) if incremental else ()
    if not incremental or not prior:
        # No previous snapshot: retain every discovered file in state even
        # when a forced full build is empty.
        pass

    declared, declared_nodes = _declared_pass(repo, service, all_paths, prior, files)
    known = {p: k for p in all_paths if (k := files.get(p) or prior.get(p)) is not None}
    endpoint_nodes, endpoint_edges = derive_endpoints(repo, service, all_paths, known)
    return ExtractedGraph(
        repo=repo,
        service=service,
        git_sha=git_sha,
        mode="tier-a" if tier_a_available() else "stdlib",
        files=files,
        removed_files=removed,
        nodes=_nodes_for_files(files, service),
        edges=_edges_for_files(files, service),
        doc_edges=_doc_pass(service, all_paths, prior, files),
        full_rebuild=not incremental,
        declared_features=declared,
        declared_nodes=declared_nodes,
        tested_by_edges=derive_tested_by(service, all_paths, known),
        endpoint_nodes=endpoint_nodes,
        endpoint_edges=endpoint_edges,
        steps=(
            StepLinks(unchanged=True)
            if incremental and steps_unchanged(prior, files, removed)
            else derive_steps(service, all_paths, known)
        ),
    )


MANIFEST_REL = ".apipe/pipeline.yaml"


def declared_node_id(service: str, normalised: str) -> str:
    return f"manifest:{service}/{MANIFEST_REL}#feature/{normalised}"


def _declared_pass(
    repo: Path,
    service: str,
    all_paths: list[str],
    prior: dict[str, FileFacts],
    files: dict[str, FileFacts],
) -> tuple[
    tuple[tuple[str, str, tuple[str, ...]], ...], tuple[NodeRecord, ...]
]:
    """The manifest's declared features and the nodes of the unmatched ones.

    A declared feature depends on the manifest and on every `.feature` file
    (a matching file replaces the node), and the manifest is not an indexed
    file, so this is derived on each build from the manifest as it is now and
    the feature names of the facts as they are now (re-parsed or carried over).
    An invalid or missing manifest never fails the build: no declared features.
    """
    try:
        from ..manifest import load_validate, normalise_feature_name

        manifest = load_validate(repo / MANIFEST_REL)
        decls = list(manifest.features)
    except Exception as exc:
        _LOG.warning("features: ignored, cannot use %s (%s: %s)", MANIFEST_REL, type(exc).__name__, exc)
        return (), ()
    if not decls:
        return (), ()
    defined: set[str] = set()
    for path in all_paths:
        known = files.get(path) or prior.get(path)
        if known is None or known.lang != "gherkin":
            continue
        defined.update(
            normalise_feature_name(node.name) for node in known.nodes if node.type == "feature"
        )
    declared: list[tuple[str, str, tuple[str, ...]]] = []
    nodes: list[NodeRecord] = []
    for decl in decls:
        key = normalise_feature_name(decl.name)
        declared.append((key, decl.name, tuple(decl.paths)))
        if key in defined:
            continue
        nodes.append(
            NodeRecord(
                declared_node_id(service, key), decl.name, "feature", service,
                "manifest", MANIFEST_REL, None, None,
                {"resolved": "declared", "paths": list(decl.paths)},
            )
        )
    return tuple(sorted(declared)), tuple(sorted(nodes, key=lambda n: n.id))


def _doc_pass(
    service: str,
    all_paths: list[str],
    prior: dict[str, FileFacts],
    files: dict[str, FileFacts],
) -> tuple[EdgeRecord, ...]:
    """The three markdown edge types, derived for the whole snapshot (D2.2).

    Derived over every indexed path, not only the re-parsed ones: a doc edge
    for an unchanged file still changes when a different file changes (a new
    head doc above it, a record whose scope now covers it). The store owns
    these three types as one set and replaces them wholesale, so no build can
    leave a stale doc edge behind. `prior` supplies props for files that were
    not re-parsed, so unchanged markdown is never re-read.
    """
    # ponytail: re-derived over all indexed paths every build, O(files), with
    # no file re-read. Per-file incremental ownership pays off only if a repo
    # large enough to measure this lands.
    facts: dict[str, FileFacts] = {}
    for path in all_paths:
        known = files.get(path) or prior.get(path)
        if known is not None:
            facts[path] = known

    record_paths = {
        str(known.props["key"]): path
        for path, known in sorted(facts.items())
        if known.props.get("key")
    }

    derived: list[GraphEdge] = []
    for path, known in sorted(facts.items()):
        derived.extend(doc_edges(service, path, known.props.get("doc")))
    for path in sorted(record_paths.values()):
        record = {name: facts[path].props.get(name) for name in RECORD_KEYS}
        derived.extend(
            record_edges(
                service,
                path,
                record,
                all_paths=all_paths,
                record_paths=record_paths,
            )
        )

    unique: dict[tuple[str, str, str, str, str], GraphEdge] = {}
    for edge in derived:
        unique.setdefault(
            (edge.src, edge.dst, edge.type, edge.resolved, edge.pass_name), edge
        )
    return tuple(_edge_record(edge) for edge in unique.values())


def extract_file(repo: Path, relative: str, service: str) -> FileFacts:
    lang = language_for(relative)
    path = repo / relative
    doc = doc_pointer(repo, relative)
    props = {"doc": doc}
    if lang == "markdown":
        # A decision record is markdown that answers two questions the graph
        # needs: which area it governs, and what was decided. Carry the
        # frontmatter in props so the doc pass and the queries agree without
        # re-parsing the file. A plain doc keeps only its `## Decision` text,
        # which is what a `documentation` chain reports.
        text = path.read_text(encoding="utf-8", errors="replace")
        record = parse_record(text)
        if record is not None:
            props = {**props, **record}
        else:
            props = {**props, "decision": decision_section(text)}
    digest = _digest(path)
    if lang == "gherkin":
        # Not tree-sitter: a stdlib reader, so the fallback mode gets the same nodes.
        return _extract_gherkin(path, relative, service, props, digest)
    if lang not in PARSER_LANGUAGES or not tier_a_available():
        return _file_fallback(path, relative, lang, service, props, digest)
    return _parse_tier_a(path, relative, lang, service, props, digest)


def _extract_gherkin(
    path: Path,
    relative: str,
    service: str,
    props: dict[str, Any],
    digest: str,
) -> FileFacts:
    """One ``feature`` node and a ``scenario`` node per scenario.

    Edges: file -> feature (added with the other file children) and
    feature -> scenario. A file the reader cannot parse keeps only its file
    node and a ``degraded`` prop; it never fails the build.
    """
    try:
        feature = parse_feature_bytes(path.read_bytes())
    except (GherkinError, OSError) as exc:
        degraded = _file_fallback(
            path, relative, "gherkin", service, {**props, "degraded": str(exc)}, digest
        )
        return replace(degraded, version=FACTS_VERSION)
    file_id = _file_id("gherkin", service, relative)
    feature_id = f"{file_id}#{feature.name}"
    nodes = [
        GraphNode(
            feature_id, feature.name, service, "gherkin", "feature", relative,
            {"tags": list(feature.tags)}, [feature.start, feature.end],
        )
    ]
    edges: list[GraphEdge] = []
    seen: dict[str, int] = {}
    for scenario in feature.scenarios:
        # A counter among equal names, in file order: the first keeps the plain
        # id, so adding an unrelated scenario never renames another. ``@`` in
        # a name is doubled, so the single ``@<n>`` suffix cannot collide with
        # any name.
        encoded = scenario.name.replace("@", "@@")
        seen[encoded] = seen.get(encoded, 0) + 1
        suffix = f"@{seen[encoded]}" if seen[encoded] > 1 else ""
        scenario_id = f"{feature_id}/{encoded}{suffix}"
        span = [scenario.start, scenario.end]
        scenario_props: dict[str, Any] = {
            "keyword": scenario.keyword,
            "tags": list(scenario.tags),
            "rule": scenario.rule,
            "steps": [
                {"keyword": s.keyword, "text": s.text, "line": s.line}
                for s in scenario.steps
            ],
        }
        # What the step matching needs; absent when the scenario has none.
        if scenario.background:
            scenario_props["background"] = [
                {"keyword": s.keyword, "text": s.text, "line": s.line}
                for s in scenario.background
            ]
        if scenario.examples:
            scenario_props["examples"] = [
                {
                    "header": list(t.header),
                    "rows": [list(r) for r in t.rows],
                    "truncated": t.truncated,
                }
                for t in scenario.examples
            ]
        nodes.append(
            GraphNode(
                scenario_id, scenario.name, service, "gherkin", "scenario", relative,
                scenario_props, span,
            )
        )
        edges.append(
            GraphEdge(feature_id, scenario_id, "CONTAINS", "declared", 1.0, "gherkin", span)
        )
    return FileFacts(
        "gherkin", file_id, tuple(nodes), tuple(edges), props, digest, None, FACTS_VERSION
    )


def file_children(facts: FileFacts) -> tuple[GraphNode, ...]:
    """The nodes the file node contains directly.

    A scenario hangs off its feature, not off the file, so the structure is
    file -> feature -> scenario. The store uses the same rule.
    """
    return tuple(node for node in facts.nodes if node.type not in ("scenario", "step"))


def _file_fallback(
    path: Path,
    relative: str,
    lang: str,
    service: str,
    props: dict[str, Any],
    digest: str,
) -> FileFacts:
    file_id = _file_id(lang, service, relative)
    node = GraphNode(file_id, Path(relative).name, service, lang, "file", relative, props)
    edges: list[GraphEdge] = []
    if lang == "python":
        source = path.read_text(encoding="utf-8", errors="replace")
        pattern = re.compile(
            r"^\s*(?:from\s+([.\w]+)\s+import\s+|import\s+([.\w]+))",
            re.MULTILINE,
        )
        for match in pattern.finditer(source):
            target = match.group(1) or match.group(2)
            line = source.count("\n", 0, match.start()) + 1
            edges.append(
                GraphEdge(file_id, target, "DEPENDS_ON", "syntactic", 0.5, "stdlib-regex", [line, line])
            )
    return FileFacts(lang, file_id, (node,), tuple(edges), props, digest)


def _parse_tier_a(
    path: Path,
    relative: str,
    lang: str,
    service: str,
    props: dict[str, Any],
    digest: str,
) -> FileFacts:
    language = parser_language(lang)
    source = path.read_bytes()
    tree = parser_for(language).parse(source)
    file_id = _file_id(lang, service, relative)
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    bindings: list[dict[str, Any]] = []

    definitions: list[tuple[Any, str, str, list[int]]] = []
    for node in _walk(tree.root_node):
        definition_name = _definition_name(node, source)
        if definition_name:
            symbol_type = "class" if "class" in node.type else "function"
            parent = node.parent
            owner = None
            while parent is not None:
                if parent.type in {
                    "class_definition",
                    "class_declaration",
                    "class",
                    "interface_declaration",
                }:
                    parent_name = parent.child_by_field_name("name")
                    if parent_name is not None:
                        owner = _text(parent_name, source)
                        break
                parent = parent.parent
            symbol_path = f"{owner}.{definition_name}" if owner else definition_name
            span = [node.start_point[0] + 1, node.end_point[0] + 1]
            definitions.append((node, symbol_type, symbol_path, span))
        elif node.type in {"import_statement", "import_from_statement"}:
            bindings.extend(_import_bindings(node, source, lang))
            target = _import_name(node, source)
            if target:
                line = node.start_point[0] + 1
                edges.append(
                    GraphEdge(file_id, target, "DEPENDS_ON", "declared", 1.0, "parser-import", [line, line])
                )
        elif node.type == "export_statement" and lang in _TS_LANGS:
            spec = node.child_by_field_name("source")
            if spec is not None and spec.type == "string":
                line = node.start_point[0] + 1
                edges.append(
                    GraphEdge(file_id, _text(spec, source), "DEPENDS_ON", "declared", 1.0, "parser-import", [line, line])
                )
        elif node.type in {"call", "call_expression"}:
            if lang in _TS_LANGS:
                module = _literal_module_call(node, source)
                if module:
                    line = node.start_point[0] + 1
                    edges.append(
                        GraphEdge(file_id, module, "DEPENDS_ON", "declared", 1.0, "parser-import", [line, line])
                    )
            target = _call_name(node, source)
            if target:
                line = node.start_point[0] + 1
                edges.append(
                    GraphEdge(file_id, target, "CALLS", "syntactic", 0.6, "parser-call", [line, line])
                )

    # TypeScript overload signatures and implementations are separate tree-sitter
    # definitions. Their source positions provide a deterministic discriminator
    # without collapsing legal same-named symbols into one node.
    counts: dict[str, int] = {}
    for _, _, symbol_path, _ in definitions:
        counts[symbol_path] = counts.get(symbol_path, 0) + 1
    for node, symbol_type, symbol_path, span in definitions:
        discriminator = f"@L{node.start_point[0] + 1}C{node.start_point[1]}" if counts[symbol_path] > 1 else ""
        symbol_id = f"{lang}:{service}/{relative}#{symbol_path}{discriminator}"
        nodes.append(
            GraphNode(
                symbol_id,
                symbol_path.rsplit(".", 1)[-1],
                service,
                lang,
                symbol_type,
                relative,
                props,
                span,
            )
        )

    nodes.extend(extract_step_nodes(tree.root_node, source, lang, relative, service, bindings))
    return FileFacts(
        lang, file_id, tuple(nodes), tuple(edges), props, digest, tuple(bindings),
        FACTS_VERSION,
    )


def _import_bindings(node: Any, source: bytes, lang: str) -> list[dict[str, Any]]:
    """The names one import statement binds, for the TESTED_BY pass.

    ``kind`` is ``from`` (a name taken from a module: ``module``, ``name``,
    ``alias``) or ``import`` (the module itself, bound under ``alias``, or under
    its own dotted name when ``alias`` is empty). Star imports and TypeScript
    default imports bind no known name and are not recorded.
    """
    line = node.start_point[0] + 1
    out: list[dict[str, Any]] = []

    def add(kind: str, module: str, name: str, alias: str) -> None:
        out.append(
            {"kind": kind, "module": module, "name": name, "alias": alias, "line": line}
        )

    if lang == "python":
        if node.type == "import_statement":
            for child in node.named_children:
                if child.type == "aliased_import":
                    name = child.child_by_field_name("name")
                    alias = child.child_by_field_name("alias")
                    if name is not None and alias is not None:
                        add("import", _text(name, source), "", _text(alias, source))
                elif child.type == "dotted_name":
                    add("import", _text(child, source), "", "")
            return out
        module = node.child_by_field_name("module_name")
        if module is None:
            return out
        for child in node.children_by_field_name("name"):
            if child.type == "aliased_import":
                name = child.child_by_field_name("name")
                alias = child.child_by_field_name("alias")
                if name is not None and alias is not None:
                    add("from", _text(module, source), _text(name, source), _text(alias, source))
            elif child.type == "dotted_name":
                text = _text(child, source)
                add("from", _text(module, source), text, text)
        return out
    spec = node.child_by_field_name("source")
    clause = next((c for c in node.named_children if c.type == "import_clause"), None)
    if spec is None or clause is None:
        return out
    module = _text(spec, source)[1:-1]
    for part in clause.named_children:
        if part.type == "namespace_import":
            local = next((c for c in part.named_children if c.type == "identifier"), None)
            if local is not None:
                add("import", module, "", _text(local, source))
        elif part.type == "named_imports":
            for item in part.named_children:
                if item.type != "import_specifier":
                    continue
                name = item.child_by_field_name("name")
                alias = item.child_by_field_name("alias")
                if name is not None:
                    text = _text(name, source)
                    add("from", module, text, _text(alias, source) if alias is not None else text)
    return out


def _nodes_for_files(files: dict[str, FileFacts], service: str) -> tuple[NodeRecord, ...]:
    records: dict[str, NodeRecord] = {}
    for relative, facts in sorted(files.items()):
        for node in facts.nodes:
            record = _node_record(node)
            records[record.id] = record
        if facts.lang in {"text"}:
            continue
        root_id = f"{facts.lang}:{service}"
        records[root_id] = NodeRecord(
            root_id, service, "repo", service, facts.lang, None, None, None, {}
        )
        file_id = _graph_file_id(service, relative)
        records[file_id] = NodeRecord(
            file_id, relative, "file", service, facts.lang, relative, None, None, facts.props
        )
    return tuple(records[key] for key in sorted(records))


def _edges_for_files(files: dict[str, FileFacts], service: str) -> tuple[EdgeRecord, ...]:
    records: dict[tuple[str, str, str, str, str], EdgeRecord] = {}
    for relative, facts in sorted(files.items()):
        graph_file_id = _graph_file_id(service, relative)
        for edge in facts.edges:
            record = _edge_record(edge)
            key = (record.src, record.dst, record.type, record.resolved, record.pass_name)
            records[key] = record
        for child in file_children(facts):
            edge = GraphEdge(
                graph_file_id,
                child.id,
                "CONTAINS",
                "declared",
                1.0,
                "structure",
            )
            record = _edge_record(edge)
            key = (record.src, record.dst, record.type, record.resolved, record.pass_name)
            records[key] = record
    return tuple(records[key] for key in sorted(records))


def _node_record(node: GraphNode) -> NodeRecord:
    return NodeRecord(
        node.id,
        node.name,
        node.type,
        node.service,
        node.lang,
        node.file,
        node.span[0] if node.span else None,
        node.span[1] if node.span else None,
        node.props,
    )


def _edge_record(edge: GraphEdge) -> EdgeRecord:
    return EdgeRecord(
        edge.src,
        edge.dst,
        edge.type,
        edge.resolved,
        edge.confidence,
        edge.pass_name,
        edge.span[0] if edge.span else None,
        edge.span[1] if edge.span else None,
        edge.props,
    )


DEFINITION_NODES = {
    "function_definition",
    "class_definition",
    f"function{'_'}declaration",
    "class_declaration",
    "method_definition",
    "method_signature",
}


def _definition_name(node: Any, source: bytes) -> str | None:
    if node.type not in DEFINITION_NODES:
        return None
    name = node.child_by_field_name("name")
    if name is None:
        return None
    return _text(name, source)


def _import_name(node: Any, source: bytes) -> str | None:
    if node.type == "import_statement":
        source_node = node.child_by_field_name("source")
        return _text(source_node, source) if source_node is not None else None
    for child in node.named_children:
        return _text(child, source)
    return None


_TS_LANGS = frozenset({"typescript", "tsx", "javascript"})


def _literal_module_call(node: Any, source: bytes) -> str | None:
    """The quoted module text of ``require("m")`` or ``import("m")``, else None.

    Only a call with exactly one string-literal argument counts; a variable or
    template argument names no module the graph can resolve.
    """
    function = node.child_by_field_name("function")
    if function is None:
        return None
    if function.type == "import" or (
        function.type == "identifier" and _text(function, source) == "require"
    ):
        arguments = node.child_by_field_name("arguments")
        if arguments is None or len(arguments.named_children) != 1:
            return None
        argument = arguments.named_children[0]
        if argument.type == "string":
            return _text(argument, source)
    return None


def _call_name(node: Any, source: bytes) -> str | None:
    function = node.child_by_field_name("function")
    if function is None:
        return None
    return _text(function, source)


def _text(node: Any, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _walk(node: Any) -> Iterable[Any]:
    yield node
    for child in node.named_children:
        yield from _walk(child)


def _file_id(lang: str, service: str, relative: str) -> str:
    return f"{lang}:{service}/{relative}"


def _graph_file_id(service: str, relative: str) -> str:
    return f"file:{service}/{relative}"


def language_for(relative: str) -> str:
    return {
        ".py": "python",
        ".ts": "typescript",
        ".tsx": "tsx",
        ".js": "javascript",
        ".jsx": "javascript",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".md": "markdown",
        ".toml": "toml",
        ".go": "go",
        ".rs": "rust",
        ".java": "java",
        ".cs": "csharp",
        ".feature": "gherkin",
    }.get(Path(relative).suffix.lower(), "text")


def doc_pointer(repo: Path, relative: str) -> str | None:
    """Nearest index.md/README.md above `relative`, or None.

    The first element of the shared walk-up, so the `props.doc` pointer and the
    DOCUMENTED_BY chain cannot disagree about which doc heads a path.
    """
    chain = doc_chain(relative, lambda candidate: (repo / candidate).is_file())
    return chain[0] if chain else None


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_sha(repo: Path) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True,
        encoding="utf-8",
    )
    return proc.stdout.strip() if proc.returncode == 0 else "working-tree"


# --------------------------------------------------------------------------
# Consumer evidence
# --------------------------------------------------------------------------

#: The settled ways a name is used that the graph's only edge type - ``CALLS`` -
#: cannot express. Downstream resolution reads these values, so the spellings
#: are a contract rather than an implementation detail.
CONSUMER_EVIDENCE_KINDS = (
    "parameter",
    "value",
    "with",
    "decorator",
    "property",
    "import",
)

#: Parameters the interpreter supplies rather than a caller: ``self`` is bound
#: by the attribute machinery and ``cls`` by the class decorator, so no
#: definition outside them is the thing a caller supplied.
_IMPLICIT_RECEIVERS = frozenset({"cls", "self"})

#: One field per node that binds a name rather than using one, and is therefore
#: not a use site: an assignment target, a loop variable, a keyword argument's
#: label, a definition's own name and its parameters. ``augmented_assignment``
#: is absent on purpose: ``total += 1`` reads ``total`` as well as writing it.
_BOUND_FIELDS = {
    "assignment": ("left",),
    "named_expression": ("name",),
    "for_statement": ("left",),
    "for_in_clause": ("left",),
    "lambda": ("parameters",),
    "keyword_argument": ("name",),
    "function_definition": ("name", "parameters"),
    "class_definition": ("name",),
}

#: Nodes that name no use site at all: a bare ``import x`` is a declaration
#: already carried by a ``DEPENDS_ON`` edge, a ``global``/``nonlocal`` statement
#: is a declaration of scope, and an ``as`` target is a fresh binding. A
#: ``from module import name`` statement is *not* here: the bound name is
#: evidence about the module it names, and the edge carries only the module.
_NOT_USE_SITES = frozenset(
    {
        "as_pattern_target",
        "global_statement",
        "import_statement",
        "nonlocal_statement",
    }
)


@dataclass(frozen=True)
class ConsumerEvidence:
    """One located use site that consumes ``symbol``.

    ``file``, ``module`` and ``symbol`` are what a resolution pass needs to find
    the definition a use site belongs to - the file first, then the module it
    lives in - and ``kind`` says which position consumed it. ``line`` is 1-based
    and ``column`` 0-based, both the identifier's own start, so a reader can
    open the site.
    """

    file: str
    module: str
    symbol: str
    kind: str
    line: int
    column: int
    #: What the position hangs off: for an attribute read, the receiver it is
    #: read from (``x.counts`` -> ``x``); for an import, the module the name
    #: comes from. A reader needs it to tell ``Entity.status`` from
    #: ``Payload.status`` and ``src.theirs.helper`` from ``src.ours.helper``.
    #: Empty when the position carries no owner.
    owner: str = ""


def module_of(relative: str) -> str:
    """Dotted module path of a repository-relative file.

    ``pkg/sub/mod.py`` becomes ``pkg.sub.mod``, and a package's ``__init__.py``
    belongs to the package itself. The literal path form is deliberate: a
    resolution pass only ever compares two modules of the same repository, so a
    reversible name beats a guess at the import root.
    """
    parts = list(PurePosixPath(relative).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def consumer_evidence(source: bytes, relative: str) -> tuple[ConsumerEvidence, ...]:
    """Every use site in one Python file that consumes a name.

    The pass runs over the same grammar the extractor parses with
    (``parser_language``/``parser_for``), so the two cannot disagree about what
    a file says - it is a second reading of the tree the extractor already
    builds, not a second parser. It emits one record per identifier use site,
    which is exactly what the graph cannot express: a name handed to a function
    as a parameter, read as an attribute, used inside a ``with``, or named by a
    decorator has no edge at all, so a contract view built on edges alone
    reports live symbols as unconsumed.

    Declarations are not evidence. A definition's own name, a bare import, a
    binding target, a keyword argument's label and an ``as`` target are all
    excluded, so a symbol nothing uses yields no record - ``as_query_dict``
    stays unconsumed. A parameter counts only where the body uses it, because
    ``def decoy(x)`` whose body never mentions ``x`` binds nothing a caller
    could have supplied. A ``from module import name`` statement is the one
    declaration that is reported, because the *pair* is what a consumer
    resolution needs and the graph's edge carries only the module.

    Ordering is source order, ties broken by symbol and kind, so two runs over
    the same bytes are identical. Only the Python grammar is read here; a file
    in another language keeps its edges and contributes no evidence.
    """
    if language_for(relative) != "python" or not tier_a_available():
        return ()
    tree = parser_for(parser_language("python")).parse(source)
    module = module_of(relative)
    sites: set[tuple[str, str, int, int, str]] = set()
    _collect_evidence(tree.root_node, source, "value", sites)
    return tuple(
        ConsumerEvidence(relative, module, symbol, kind, line, column, owner)
        for symbol, kind, line, column, owner in sorted(
            sites, key=lambda site: (site[2], site[3], site[0], site[1], site[4])
        )
    )


def _collect_evidence(
    node: Any, source: bytes, kind: str, sites: set[tuple[str, str, int, int, str]]
) -> None:
    """Record the use sites under ``node``, classified by the position ``kind``."""
    if node.type == "import_from_statement":
        _collect_imports(node, source, sites)
        return
    if node.type in _NOT_USE_SITES:
        return
    if node.type == "identifier":
        _record_site(node, source, kind, sites)
        return
    if node.type == "attribute":
        # The member is a read of some receiver's member, and the receiver is an
        # ordinary use of the name bound to it. The receiver is recorded as the
        # member's *owner* as well, so a reader can tell ``Entity.status`` from
        # ``Payload.status`` - the member name alone clears neither safely.
        member = node.child_by_field_name("attribute")
        receiver = node.child_by_field_name("object")
        if member is not None:
            _record_site(
                member,
                source,
                "property",
                sites,
                _text(receiver, source) if receiver is not None else "",
            )
        if receiver is not None:
            _collect_evidence(receiver, source, kind, sites)
        return
    if node.type == "call":
        # The callee already has a CALLS edge; its arguments and receivers do not.
        arguments = node.child_by_field_name("arguments")
        if arguments is not None:
            _collect_evidence(arguments, source, kind, sites)
        callee = node.child_by_field_name("function")
        if callee is not None and callee.type == "attribute":
            # ``receiver.method()``: the method name is covered by the edge, the
            # receiver it is read from is not.
            _collect_evidence(callee, source, kind, sites)
        return
    if node.type == "decorated_definition":
        for child in node.named_children:
            _collect_evidence(
                child, source, "decorator" if child.type == "decorator" else kind, sites
            )
        return
    if node.type == "with_item":
        for child in node.named_children:
            _collect_evidence(child, source, "with", sites)
        return
    if node.type == "function_definition":
        _collect_parameters(node, source, kind, sites)

    declared = [
        node.child_by_field_name(field) for field in _BOUND_FIELDS.get(node.type, ())
    ]
    for child in node.named_children:
        if child in declared:
            continue
        _collect_evidence(child, source, kind, sites)


def _collect_parameters(
    node: Any, source: bytes, kind: str, sites: set[tuple[str, str, int, int, str]]
) -> None:
    """Record a function's parameters, and the annotations and defaults on them.

    A parameter is evidence only where the body uses it. ``def decoy(x)`` whose
    body never mentions ``x`` binds nothing an observable consumer could have
    supplied, so the name is not evidence that a definition called ``x`` is
    consumed - counting it would clear a symbol nothing reads.
    """
    parameters = node.child_by_field_name("parameters")
    body = node.child_by_field_name("body")
    if parameters is None or body is None:
        return
    used = _body_uses(body, source)
    for child in parameters.named_children:
        name = _first_identifier(child)
        if name is not None:
            text = _text(name, source)
            if text not in _IMPLICIT_RECEIVERS and text in used:
                _record_site(name, source, "parameter", sites)
        for part in child.named_children:
            # An annotation or a default value is a use site of its own; the
            # bound name above is not.
            if part != name:
                _collect_evidence(part, source, kind, sites)


def _body_uses(node: Any, source: bytes) -> set[str]:
    """Identifiers the body uses, minus attribute member names.

    ``return thing.x`` reads a member of ``thing``; it does not use a parameter
    called ``x``. Every other identifier counts.
    """
    used: set[str] = set()
    members: set[str] = set()
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "attribute":
            member = current.child_by_field_name("attribute")
            if member is not None:
                members.add(_text(member, source))
        elif current.type == "identifier":
            used.add(_text(current, source))
        stack.extend(current.named_children)
    return used - members


def _first_identifier(node: Any) -> Any:
    """The first identifier in ``node``, which is a parameter's bound name."""
    if node.type == "identifier":
        return node
    for child in node.named_children:
        found = _first_identifier(child)
        if found is not None:
            return found
    return None


def _record_site(
    node: Any,
    source: bytes,
    kind: str,
    sites: set[tuple[str, str, int, int, str]],
    owner: str = "",
) -> None:
    text = _text(node, source)
    if text.isidentifier():
        sites.add((text, kind, node.start_point[0] + 1, node.start_point[1], owner))


def _collect_imports(
    node: Any, source: bytes, sites: set[tuple[str, str, int, int, str]]
) -> None:
    """Record every name a ``from module import name`` statement binds.

    The pair is the whole point: ``from src.theirs import helper`` is evidence
    about the ``helper`` in ``src/theirs.py`` and about no other ``helper``,
    while the ``DEPENDS_ON`` edge the same statement produces carries only the
    module. The module is recorded as written - a relative form is resolved by
    the reader, which is the only side that knows where the tree's package root
    is. A bare ``import x`` names no bound symbol here, so it contributes
    nothing: the name it binds is the module itself.
    """
    module_node = node.children[1] if len(node.children) > 1 else None
    if module_node is None or module_node.type not in {"relative_import", "dotted_name"}:
        return
    module = _text(module_node, source)
    for child in node.named_children:
        if child is module_node or child.type not in {
            "aliased_import",
            "dotted_name",
            "identifier",
        }:
            continue
        # ``from x import name as alias`` binds the alias, and the alias is the
        # last identifier the statement names.
        bound = child
        while bound.type == "aliased_import" and bound.named_children:
            bound = bound.named_children[-1]
        _record_site(bound, source, "import", sites, module)
