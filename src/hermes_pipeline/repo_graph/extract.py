"""Repository graph extraction.

Extraction is deterministic and path-keyed. Tier A parses Python and
TypeScript/TSX when optional packages are available; all other files degrade to
file-level nodes. No extraction imports DuckDB, so it can be tested without the
optional store backend.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import hashlib
import subprocess
from typing import Any, Iterable

from .ir import EdgeRecord, FileFacts, GraphEdge, GraphNode, NodeRecord

IGNORED_PARTS = {
    ".git", ".hermes", ".venv", "node_modules", "__pycache__", ".pytest_cache"
}
PARSER_LANGUAGES = {"python", "typescript", "tsx"}

#: Parsers memoised per grammar. Building one re-derives the whole grammar
#: table, and the contract view parses the same files the extractor did.
_PARSERS: dict[int, Any] = {}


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
    full_rebuild: bool = False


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


def discover_files(repo: Path) -> list[str]:
    files: list[str] = []
    for path in repo.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(repo)
        if any(part in IGNORED_PARTS for part in relative.parts):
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
        changed = {
            relative
            for relative in current
            if relative not in prior
            or prior[relative].digest != _digest(repo / relative)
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

    return ExtractedGraph(
        repo=repo,
        service=service,
        git_sha=git_sha,
        mode="tier-a" if tier_a_available() else "stdlib",
        files=files,
        removed_files=removed,
        nodes=_nodes_for_files(files, service),
        edges=_edges_for_files(files, service),
        full_rebuild=not incremental,
    )


def extract_file(repo: Path, relative: str, service: str) -> FileFacts:
    lang = language_for(relative)
    path = repo / relative
    doc = doc_pointer(repo, relative)
    props = {"doc": doc}
    digest = _digest(path)
    if lang not in PARSER_LANGUAGES or not tier_a_available():
        return _file_fallback(path, relative, lang, service, props, digest)
    return _parse_tier_a(path, relative, lang, service, props, digest)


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
            target = _import_name(node, source)
            if target:
                line = node.start_point[0] + 1
                edges.append(
                    GraphEdge(file_id, target, "DEPENDS_ON", "declared", 1.0, "parser-import", [line, line])
                )
        elif node.type in {"call", "call_expression"}:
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

    return FileFacts(lang, file_id, tuple(nodes), tuple(edges), props, digest)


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
        for child in facts.nodes:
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
    }.get(Path(relative).suffix.lower(), "text")


def doc_pointer(repo: Path, relative: str) -> str | None:
    current = (repo / relative).parent
    while True:
        for name in ("index.md", "README.md"):
            candidate = current / name
            if candidate.is_file():
                return candidate.relative_to(repo).as_posix()
        if current == repo:
            return None
        current = current.parent


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_sha(repo: Path) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    )
    return proc.stdout.strip() if proc.returncode == 0 else "working-tree"
