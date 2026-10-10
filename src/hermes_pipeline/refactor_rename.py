"""refactor_rename — scope-aware symbol rename via ``hpipe refactor rename``.

The rename knows every reference site, refuses to guess (D4.2), edits with a
**concrete-syntax** splice — only tree-sitter ``identifier`` nodes move, so a
string or comment on the same line is never touched (D4.3) — proves the
result (D4.4), and respects snapshot freshness (D4.5). Dry run is the default:
only ``--apply`` writes (D4.1).

Exit codes: 0 planned or applied (a failed verification is reported in the
payload, not as an exit code), 1 blocked refusal, 2 invocation/graph error.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterable

from .repo_graph.service import (
    GraphError,
    active_graph_store_path,
    build_graph,
    query_graph,
)

# The display cap for printed rows. The full set is still PLANNED/APPLIED;
# only the printed set is capped, and the cap is explicit (bounded output).
DISPLAY_LIMIT = 20

# Edge types that would bind a symbol to a contract boundary (D4.2 fourth
# block). The single-repo graph records ``service = repo.name`` and therefore
# records none of them today; the check is still run, and the tool says so
# loudly rather than pretending it passed (see ``_boundary_note``).
BOUNDARY_EDGE_TYPES = ("PUBLISHES_TO", "SUBSCRIBES_TO", "FETCHES", "CONSUMES")

# A call edge the extractor cannot bind to a unique definition is recorded
# syntactically below this confidence (D4.2 first block).
CONFIDENCE_FLOOR = 0.7

# Builtins whose argument a bare string-keyed reference lives in: dynamic
# access the parser cannot resolve (D4.2 second block).
_DYNAMIC_ACCESS = re.compile(r"\b(getattr|setattr|vars|globals|locals)\s*\(")

# Markdown is not parsed; a bare-name line in a document is a human decision.
_CODE_SUFFIXES = (".py", ".ts", ".tsx")

_DEFINITION_TYPES = frozenset({
    "function_definition", "class_definition",
    "function_declaration",  # g0:allow:secrets t_d8a19365
    "class_declaration",
    "method_definition", "method_signature",  # g0:allow:secrets t_d8a19365
})
_CALL_TYPES = frozenset({"call", "call_expression"})
_IDENTIFIER_TYPES = frozenset({"identifier", "property_identifier"})
_LITERAL_TYPES = frozenset({"comment", "string", "template_string"})

def _bare_text_pattern(name: str) -> re.Pattern[str]:
    """Word-boundary match for BARE-NAME TEXT (inside a string, a comment, a
    markdown doc).

    Quotes and backticks are deliberately NOT boundaries: a reference written
    as ``getattr(mod, 'delta')`` or ``` `delta` ``` is still the name. CST
    identifier selection never uses this — it matches whole nodes.
    """
    return re.compile(rf"\b{re.escape(name)}\b")


# ---------------------------------------------------------------------------
# records
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EditSite:
    """One identifier line the rename rewrites."""

    file: str          # repo-relative path
    line: int          # 1-based
    before_text: str   # whole line before the edit (no newline)
    after_text: str    # whole line after the splice


@dataclass(frozen=True)
class Occurrence:
    """A bare-name occurrence the rename reports but never rewrites."""

    file: str
    line: int
    text: str
    kind: str  # "string" | "comment" | "docstring" | "markdown"


@dataclass(frozen=True)
class Block:
    """A D4.2 refusal condition with its evidence and named next step."""

    reason: str
    symbol: str
    file: str
    detail: str
    next_step: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "symbol": self.symbol,
            "file": self.file,
            "detail": self.detail,
            "next_step": self.next_step,
        }

    def as_receipt(self) -> dict[str, Any]:
        """The compact 3-key receipt recorded for an overridden block."""
        return {"reason": self.reason, "symbol": self.symbol, "file": self.file}


@dataclass(frozen=True)
class Verification:
    """D4.4 post-apply checks over a freshly re-extracted snapshot."""

    reindexed: bool = False
    left_references: tuple[str, ...] = ()
    edited_site_failures: tuple[str, ...] = ()
    structural_delta: str | None = None

    @property
    def passed(self) -> bool:
        return (
            self.reindexed
            and not self.left_references
            and not self.edited_site_failures
            and self.structural_delta is None
        )

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "reindexed": self.reindexed,
            "left_references": list(self.left_references),
            "edited_site_failures": list(self.edited_site_failures),
            "structural_delta": self.structural_delta,
        }
        if not self.passed:
            out["passed"] = False
        return out


@dataclass
class RenamePlan:
    """Everything one rename invocation decides, before and after writing."""

    symbol_id: str
    new_name: str
    applied: bool = False
    forced: bool = False
    edits: list[EditSite] = field(default_factory=list)
    reported_only: list[Occurrence] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)
    overridden_blocks: list[Block] = field(default_factory=list)
    verification: Verification | None = None
    total_edits: int = 0
    truncated: bool = False
    truncation_note: str | None = None
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "symbol": self.symbol_id,
            "to": self.new_name,
            "applied": self.applied,
            "forced": self.forced,
            "exit": "applied" if self.applied else ("blocked" if self.blocks else "dry-run"),
            "edits": [
                {
                    "file": s.file, "line": s.line,
                    "before_text": s.before_text, "after_text": s.after_text,
                }
                for s in self.edits[:DISPLAY_LIMIT]
            ],
            "reported_only": [
                {"file": o.file, "line": o.line, "text": o.text, "kind": o.kind}
                for o in self.reported_only[:DISPLAY_LIMIT]
            ],
            "overridden_blocks": [b.as_receipt() for b in self.overridden_blocks],
            "verification": self.verification.as_dict() if self.verification else None,
            "total_edits": self.total_edits,
            "truncated": self.truncated,
            "truncation_note": self.truncation_note,
        }
        if self.notes:
            out["notes"] = self.notes
        if self.blocks:
            out["blocks"] = [b.as_dict() for b in self.blocks]
        return out


# ---------------------------------------------------------------------------
# concrete syntax (D4.3)
# ---------------------------------------------------------------------------

def _language(relative: str) -> str:
    from .repo_graph.extract import language_for

    return language_for(relative)


def _parser(lang: str):
    """A tree-sitter parser for a language Tier A already extracts."""
    if lang not in {"python", "typescript", "tsx"}:
        return None
    import tree_sitter

    if lang == "python":
        import tree_sitter_python

        return tree_sitter.Parser(tree_sitter.Language(tree_sitter_python.language()))
    import tree_sitter_typescript

    raw = (
        tree_sitter_typescript.language_typescript()
        if lang == "typescript"
        else tree_sitter_typescript.language_tsx()
    )
    return tree_sitter.Parser(tree_sitter.Language(raw))


def _walk(node: Any) -> Iterable[Any]:
    yield node
    for child in node.named_children:
        yield from _walk(child)


def _text(node: Any, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _identifiers(root: Any, source: bytes, name: str) -> list[Any]:
    """Every ``identifier`` node whose text is exactly ``name``.

    A string, comment, or docstring is a different node kind in every grammar
    Tier A parses, so it can never be selected here. That is the whole reason
    the rewrite is a concrete-syntax splice and not a line rewrite (D4.3).
    """
    return [
        n for n in _walk(root)
        if n.type in _IDENTIFIER_TYPES and _text(n, source) == name
    ]


def _at_line(root: Any, line: int, types: frozenset[str]) -> list[Any]:
    return [n for n in _walk(root)
            if n.type in types and n.start_point[0] + 1 == line]


def _definition_splices(root: Any, source: bytes, line: int, bare: str) -> list[tuple[int, int]]:
    """Byte span of the definition's own name node — never its body.

    A docstring inside the body is documentation, not a reference site.
    """
    spans: list[tuple[int, int]] = []
    for node in _at_line(root, line, _DEFINITION_TYPES):
        name = node.child_by_field_name("name")
        if name is not None and _text(name, source) == bare:
            spans.append((name.start_byte, name.end_byte))
    return spans


def _callee_splices(root: Any, source: bytes, line: int, bare: str) -> list[tuple[int, int]]:
    """Byte spans of the callee identifiers a call edge resolved to.

    Scoped to the call's ``function`` field so ``mod.add_bits(...)`` renames
    the property identifier and leaves a same-named argument alone.
    """
    spans: list[tuple[int, int]] = []
    for call in _at_line(root, line, _CALL_TYPES):
        function = call.child_by_field_name("function")
        if function is None:
            continue
        spans.extend((n.start_byte, n.end_byte)
                     for n in _identifiers(function, source, bare))
    return spans


def _literal_occurrences(
    root: Any, source: bytes, bare: str, *, skip: set[tuple[int, int]]
) -> list[Occurrence]:
    """Bare-name occurrences in strings and comments: reported, never edited.

    A literal's text is a single leaf node — it has no ``identifier`` child —
    so the name is matched against the literal's own bytes. That is safe
    because the result is only ever REPORTED: nothing here is edited, and
    the edit path selects identifier nodes instead.

    A literal that already contains a planned splice is skipped: that is the
    line the rename legitimately rewrites elsewhere on the same line.
    """
    pattern = _bare_text_pattern(bare)
    out: list[Occurrence] = []
    for node in _walk(root):
        if node.type not in _LITERAL_TYPES:
            continue
        text = _text(node, source)
        if not pattern.search(text):
            continue
        if any(s <= node.start_byte and node.end_byte <= e for s, e in skip):
            continue
        parent_type = node.parent.type if node.parent is not None else ""
        if node.type == "string" and parent_type == "expression_statement":
            kind = "docstring"
        elif node.type == "comment":
            kind = "comment"
        else:
            kind = "string"
        out.append(Occurrence(
            file="", line=node.start_point[0] + 1, text=text.strip(), kind=kind
        ))
    return out


def _markdown_occurrences(relative: str, source: str, bare: str) -> list[Occurrence]:
    pattern = _bare_text_pattern(bare)
    return [
        Occurrence(relative, lineno, line.strip(), "markdown")
        for lineno, line in enumerate(source.splitlines(), start=1)
        if pattern.search(line)
    ]


# ---------------------------------------------------------------------------
# edit sites
# ---------------------------------------------------------------------------

@dataclass
class _FileSpans:
    """Byte splices planned for one repository file."""

    relative: str
    source: bytes
    splices: list[tuple[int, int]] = field(default_factory=list)
    new_name: str = ""


def _text_from(source: bytes, start: int, end: int) -> str:
    return source[start:end].decode("utf-8", "replace")


def _line_of(source: bytes, offset: int) -> int:
    return source.count(b"\n", 0, offset) + 1


def _line_bounds(source: bytes, line: int) -> tuple[int, int]:
    """Byte range of a 1-based line, excluding its terminator."""
    start = 0
    for _ in range(line - 1):
        nxt = source.find(b"\n", start)
        if nxt == -1:
            return start, len(source)
        start = nxt + 1
    end = source.find(b"\n", start)
    if end == -1:
        end = len(source)
    while end > start and source[end - 1:end] == b"\r":
        end -= 1
    return start, end


def _apply_splices(source: bytes, splices: Iterable[tuple[int, int]], new_name: str) -> bytes:
    """Rewrite the given byte spans, leaving every other byte identical."""
    out = source
    for start, end in sorted(set(splices), reverse=True):
        out = out[:start] + new_name.encode("utf-8") + out[end:]
    return out


def _relative(node_or_file_id: str) -> str:
    """``<lang>:<service>/<rel>#<sym>`` or ``file:<service>/<rel>`` -> ``<rel>``."""
    text = str(node_or_file_id or "")
    parts = text.split(":", 1)
    if len(parts) == 2 and "/" in parts[1]:
        return parts[1].split("/", 1)[1].split("#", 1)[0]
    return text


def _build_sites(
    repo_path: Path,
    definition: dict[str, Any],
    edges: list[dict[str, Any]],
    bare: str,
    new_name: str,
) -> list[_FileSpans]:
    """Group every planned byte splice per file."""
    per_file: dict[str, _FileSpans] = {}

    def _file(relative: str | None) -> _FileSpans | None:
        if not relative:
            return None
        path = repo_path / relative
        if not path.is_file():
            return None
        if relative not in per_file:
            per_file[relative] = _FileSpans(relative, path.read_bytes(), [], new_name)
        return per_file[relative]

    def_file = definition.get("file")
    if def_file:
        target = _file(def_file)
        parser = _parser(str(definition.get("lang") or _language(def_file)))
        span = definition.get("span") or [1]
        if target is not None and parser is not None and span:
            root = parser.parse(target.source).root_node
            target.splices += _definition_splices(root, target.source, int(span[0]), bare)

    for edge in edges:
        if edge.get("type") != "CALLS":
            continue
        span = edge.get("span") or []
        if len(span) < 2:
            continue
        target = _file(_relative(str(edge.get("src") or "")))
        parser = _parser(_language(target.relative)) if target else None
        if target is None or parser is None:
            continue
        root = parser.parse(target.source).root_node
        for lineno in range(int(span[0]), int(span[1]) + 1):
            target.splices += _callee_splices(root, target.source, lineno, bare)

    return [v for v in per_file.values() if v.splices]


def _edit_sites(files: list[_FileSpans]) -> list[EditSite]:
    """One display row per edited line, before/after for the whole line."""
    sites: list[EditSite] = []
    for entry in sorted(files, key=lambda e: e.relative):
        by_line: dict[int, list[tuple[int, int]]] = {}
        for start, end in entry.splices:
            by_line.setdefault(_line_of(entry.source, start), []).append((start, end))
        for line, spans in sorted(by_line.items()):
            lo, hi = _line_bounds(entry.source, line)
            before = entry.source[lo:hi]
            after = _apply_splices(before, [(s - lo, e - lo) for s, e in spans],
                                   entry.new_name)
            sites.append(EditSite(
                entry.relative, line,
                before.decode("utf-8", "replace"),
                after.decode("utf-8", "replace"),
            ))
    return sites


def _write_files(repo_path: Path, files: list[_FileSpans]) -> int:
    for entry in files:
        (repo_path / entry.relative).write_bytes(
            _apply_splices(entry.source, entry.splices, entry.new_name)
        )
    return len(files)


# ---------------------------------------------------------------------------
# graph helpers
# ---------------------------------------------------------------------------

def _bare_name(symbol_id: str) -> str:
    if "#" not in symbol_id:
        return symbol_id.rsplit(".", 1)[-1]
    return symbol_id.split("#", 1)[1].split("@", 1)[0].rsplit(".", 1)[-1]


def _definition_row(graph_path: Any, symbol_id: str) -> dict[str, Any] | None:
    rows = query_graph(graph_path, "definition", symbol_id)
    if rows:
        return rows[0]
    bare = _bare_name(symbol_id)
    if bare and bare != symbol_id:
        candidates = query_graph(graph_path, "definition", bare)
        if candidates:
            return candidates[0]
    return None


def _reference_edges(graph_path: Any, target_id: str) -> list[dict[str, Any]]:
    rows = query_graph(graph_path, "references", target_id)
    bare = _bare_name(target_id)
    if bare and bare != target_id:
        rows.extend(query_graph(graph_path, "references", bare))
    seen: set[tuple] = set()
    out: list[dict[str, Any]] = []
    for edge in rows:
        key = (edge.get("src"), edge.get("dst"), edge.get("type"),
               edge.get("confidence"), tuple(edge.get("span") or ()),
               edge.get("pass_name"))
        if key not in seen:
            seen.add(key)
            out.append(edge)
    return out


def _ambiguous_other_files(
    graph_path: Any, definition: dict[str, Any], bare: str
) -> list[dict[str, Any]]:
    """Same-name definitions in OTHER files of the same language."""
    return [
        n for n in query_graph(graph_path, "definition", bare)
        if n.get("id") != definition.get("id") and n.get("lang") == definition.get("lang")
    ]


def _boundary_edges(graph_path: Any, node_id: str) -> list[dict[str, Any]]:
    return [e for e in query_graph(graph_path, "neighbors", node_id)
            if e["type"] in BOUNDARY_EDGE_TYPES]


def _store_records_boundaries(store_path: str) -> bool:
    """Whether the snapshot holds ANY contract-boundary edge at all."""
    from .repo_graph.store import GraphStore

    if not Path(store_path).exists():
        return False
    store = GraphStore.open(Path(store_path), mode="read")
    try:
        placeholders = ", ".join("?" for _ in BOUNDARY_EDGE_TYPES)
        row = store.connection.execute(
            f"SELECT 1 FROM edges WHERE type IN ({placeholders}) LIMIT 1",
            list(BOUNDARY_EDGE_TYPES),
        ).fetchone()
        return row is not None
    finally:
        store.close()


def _boundary_note(store_path: str) -> str | None:
    """Degrade loudly when the graph records no contract boundary at all.

    The card's measured state is explicit: ``service = repo.name``, so there
    is no service topology to bind against. Rather than invent a proxy, the
    tool says the cross-boundary check is inactive and why.
    """
    if _store_records_boundaries(store_path):
        return None
    return (
        "cross-boundary check inactive: this snapshot records no "
        f"{'/'.join(BOUNDARY_EDGE_TYPES)} edge, so no symbol can be proven to "
        "cross a service boundary (single-repo graph, service=repo.name)"
    )


# ---------------------------------------------------------------------------
# D4.2 block conditions
# ---------------------------------------------------------------------------

def _low_confidence_blocks(
    graph_path: Any,
    definition: dict[str, Any],
    bare: str,
    edges: list[dict[str, Any]],
) -> list[Block]:
    """A reference the graph cannot bind to this symbol (D4.2 first block).

    Every call edge Tier A records is ``syntactic`` at 0.6. That is only
    *unsafe* when the bare name does not identify a single definition — then
    the edge is a name match that may or may not be this symbol, and renaming
    it would be a guess.
    """
    ambiguous = _ambiguous_other_files(graph_path, definition, bare)
    weak = [
        e for e in edges
        if e.get("type") == "CALLS"
        and e.get("resolved") == "syntactic"
        and float(e.get("confidence") or 0.0) < CONFIDENCE_FLOOR
    ]
    if not ambiguous or not weak:
        return []
    return [
        Block(
            "low_confidence", bare, str(other.get("file", "")),
            f"the bare name {bare!r} resolves to more than one definition and "
            f"the call edge is {weak[0].get('resolved')} at confidence "
            f"{weak[0].get('confidence')}, below {CONFIDENCE_FLOOR}: it may or "
            "may not name this symbol",
            f"qualify the call site (module.path.{bare}) so the graph resolves "
            f"it uniquely, or rename the definition in "
            f"{other.get('file')} first",
        )
        for other in ambiguous
    ]


def _dynamic_reference_blocks(
    repo_path: Path,
    candidate_files: Iterable[str],
    bare: str,
    definition_file: str | None,
    edge_files: set[str],
) -> list[Block]:
    """A bare-name reference the parser cannot see (D4.2 second block).

    Detected as a file that names the symbol next to a dynamic-access builtin
    (``getattr``, a dispatch key) and carries no resolvable edge to it.
    """
    hits: list[str] = []
    pattern = _bare_text_pattern(bare)
    for relative in candidate_files:
        if relative == definition_file or relative in edge_files:
            continue
        if not relative.endswith(_CODE_SUFFIXES):
            continue
        path = repo_path / relative
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if pattern.search(line) and _DYNAMIC_ACCESS.search(line):
                hits.append(relative)
                break
    return [
        Block(
            "dynamic_reference", bare, relative,
            "file names the symbol inside a dynamic/string access the parser "
            "cannot resolve, and the graph records no edge binding it here",
            "replace the dynamic access with a direct reference so the graph "
            "can resolve it, then retry the rename",
        )
        for relative in hits
    ]


def _collision_blocks(
    graph_path: Any, new_name: str, lang: str, target_id: str
) -> list[Block]:
    return [
        Block(
            "name_collision", str(n.get("id", new_name)), str(n.get("file", "")),
            f"an existing definition named {new_name!r} already occupies that "
            f"name in {n.get('file')} (same language: {lang})",
            "pass a different --to name, or rename the colliding definition "
            "first",
        )
        for n in query_graph(graph_path, "definition", new_name)
        if n.get("lang") == lang and n.get("id") != target_id
    ]


def _boundary_block(
    graph_path: Any, symbol_id: str, definition_file: str | None
) -> Block | None:
    """A symbol bound to a contract boundary (D4.2 fourth block)."""
    crossing = _boundary_edges(graph_path, symbol_id)
    if not crossing:
        return None
    return Block(
        "public_symbol", symbol_id, definition_file or "",
        "the symbol is bound by "
        f"{sorted({e['type'] for e in crossing})} contract edge(s); renaming it "
        "breaks a published message, subscription, or fetch contract",
        "rename the symbol on both sides of the boundary in one change, or "
        "pass --force to record the override",
    )


# ---------------------------------------------------------------------------
# D4.5 snapshot discipline
# ---------------------------------------------------------------------------

def _snapshot_digests(graph_path: str) -> dict[str, str]:
    store_path = Path(graph_path)
    state_path = store_path.with_name(store_path.name + ".state.json")
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {p: f.get("digest", "") for p, f in data.get("files", {}).items()}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stale_files(
    repo_path: Path, recorded: dict[str, str], affected: set[str]
) -> list[str]:
    """D4.5: an affected file whose content diverged from the snapshot.

    Only files this rename would edit can corrupt it; an unrelated dirty file
    is not this rename's business.
    """
    stale: list[str] = []
    for relative in sorted(affected):
        if relative not in recorded:
            continue
        path = repo_path / relative
        if not path.is_file() or recorded[relative] != _sha256(path):
            stale.append(relative)
    return stale


# ---------------------------------------------------------------------------
# D4.4 verification
# ---------------------------------------------------------------------------

def _affected_counts(store_path: str, files: Iterable[str]) -> dict[str, tuple[int, int]]:
    """(node, edge) counts per file — a rename must change neither."""
    from .repo_graph.store import GraphStore

    files = sorted(files)
    if not Path(store_path).exists():
        return {}
    store = GraphStore.open(Path(store_path), mode="read")
    try:
        counts: dict[str, tuple[int, int]] = {}
        for relative in files:
            row = store.connection.execute(
                "SELECT service, lang FROM nodes WHERE file = ? LIMIT 1", [relative]
            ).fetchone()
            ids: list[str] = []
            if row:
                service, lang = row[0], row[1]
                ids = [f"file:{service}/{relative}", f"{lang}:{service}/{relative}"]
            placeholders = ", ".join("?" for _ in ids) or "NULL"
            nodes = store.connection.execute(
                "SELECT COUNT(*) FROM nodes WHERE file = ?", [relative]
            ).fetchone()[0]
            edges = store.connection.execute(
                f"SELECT COUNT(*) FROM edges WHERE src IN ({placeholders})", ids
            ).fetchone()[0]
            counts[relative] = (int(nodes), int(edges))
        return counts
    finally:
        store.close()


def _structural_delta(
    before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]
) -> str | None:
    """Name every file whose node or edge count moved — a failed rename."""
    parts: list[str] = []
    for relative in sorted(set(before) | set(after)):
        bn, be = before.get(relative, (0, 0))
        an, ae = after.get(relative, (0, 0))
        if (bn, be) == (an, ae):
            continue
        detail = []
        if an != bn:
            detail.append(f"nodes {bn}->{an}")
        if ae != be:
            detail.append(f"edges {be}->{ae}")
        parts.append(f"{relative}: {', '.join(detail)}")
    return "; ".join(parts) if parts else None


def _verify(
    old_bare: str,
    new_name: str,
    affected: list[str],
    before: dict[str, tuple[int, int]],
    repo_path: Path,
) -> Verification:
    """D4.4: re-extract and assert the rename changed nothing but the name."""
    try:
        build_graph(repo_path, incremental=True)
    except GraphError as exc:
        return Verification(reindexed=True, left_references=(f"reindex failed: {exc}",))

    store = str(active_graph_store_path(repo_path))

    left: list[str] = []
    for edge in query_graph(store, "references", old_bare):
        if edge.get("dst") == old_bare:
            left.append(f"{edge.get('src')} -> {edge.get('dst')}")
    for node in query_graph(store, "definition", old_bare):
        left.append(str(node.get("id")))
    if left:
        return Verification(reindexed=True, left_references=tuple(left))

    site_failures: list[str] = []
    if not query_graph(store, "definition", new_name):
        site_failures.append(
            f"no definition resolves {new_name!r} after re-extraction"
        )

    return Verification(
        reindexed=True,
        left_references=(),
        edited_site_failures=tuple(site_failures),
        structural_delta=_structural_delta(
            before, _affected_counts(store, affected)
        ),
    )


# ---------------------------------------------------------------------------
# orchestrator
# ---------------------------------------------------------------------------

def rename_symbol(
    repo: Path | str,
    *,
    symbol: str,
    to: str,
    store: str | None = None,
    apply: bool = False,
    forced: bool = False,
) -> tuple[int, RenamePlan]:
    """Plan-or-apply a rename; returns ``(exit_code, plan)``.

    Exit 1 is a D4.2/D4.5 refusal; 0 is a clean planned or applied rename. A
    failed verification stays exit 0 and is reported through
    ``plan.verification`` — the edits landed, the proof is what failed.
    """
    repo_path = Path(repo).resolve()
    try:
        graph_path = _resolve_store(repo_path, store)
    except (GraphError, FileNotFoundError) as exc:
        return 2, RenamePlan(symbol, to, blocks=[Block(
            "graph_error", to, "", str(exc), "run `hpipe graph build` first",
        )])

    definition = _definition_row(graph_path, symbol)
    if definition is None:
        return 1, RenamePlan(symbol, to, blocks=[Block(
            "unknown_symbol", symbol, "",
            f"no definition resolves {symbol!r}",
            "list symbol ids with `hpipe graph query definition <name>` and "
            "pass one of them",
        )])

    plan = RenamePlan(symbol, to)
    note = _boundary_note(graph_path)
    if note:
        plan.notes.append(note)

    bare = str(definition["name"])
    lang = str(definition.get("lang", ""))
    def_file = definition.get("file")
    target_id = str(definition.get("id", ""))
    edges = _reference_edges(graph_path, symbol)
    edge_files = {_relative(str(e.get("src") or "")) for e in edges}
    affected = sorted({def_file, *edge_files} - {None})
    recorded = _snapshot_digests(graph_path)

    # D4.5 first: a rename against a stale snapshot corrupts the graph.
    stale = _stale_files(repo_path, recorded, set(affected))
    if stale:
        plan.blocks = [
            Block(
                "stale_snapshot", symbol, relative,
                "the file changed on disk since the snapshot recorded its "
                "content digest, so its recorded edges are stale",
                "run `hpipe graph build` to reindex, then retry the rename",
            )
            for relative in stale
        ]
        return 1, plan

    blocks = _low_confidence_blocks(graph_path, definition, bare, edges)
    blocks += _dynamic_reference_blocks(
        repo_path, recorded, bare, def_file, edge_files
    )
    blocks += _collision_blocks(graph_path, to, lang, target_id)
    if not blocks:
        boundary = _boundary_block(graph_path, symbol, def_file)
        if boundary is not None:
            blocks.append(boundary)

    if blocks:
        plan.blocks = blocks
        if not forced:
            return 1, plan
        plan.forced = True
        plan.overridden_blocks = list(blocks)
    elif forced:
        # A forced rename is an auditable act, so the receipt is never empty.
        # With no recorded block the override is exactly the evidence the
        # graph could NOT produce: the cross-boundary check above is inactive
        # on a single-repo graph, so nothing certifies the symbol as internal.
        plan.forced = True
        plan.overridden_blocks = [Block(
            "public_symbol", symbol, str(def_file or ""),
            "no "
            f"{'/'.join(BOUNDARY_EDGE_TYPES)} edge records the symbol as "
            "public/exported, so the graph cannot certify it as internal; "
            "--force records that absent evidence as the override",
            "record the contract binding as a boundary edge to make the "
            "refusal check active",
        )]

    files = _build_sites(repo_path, definition, edges, bare, to)
    plan.edits = _edit_sites(files)
    plan.total_edits = len(plan.edits)
    plan.truncated = plan.total_edits > DISPLAY_LIMIT
    if plan.truncated:
        plan.truncation_note = (
            f"… {plan.total_edits - DISPLAY_LIMIT} more edit(s) not shown"
        )
    plan.reported_only = _report_occurrences(
        repo_path, recorded, bare, files
    )

    if not apply:
        return 0, plan

    before = _affected_counts(graph_path, affected)
    _write_files(repo_path, files)
    plan.applied = True
    plan.verification = _verify(bare, to, affected, before, repo_path)
    return 0, plan


def _report_occurrences(
    repo_path: Path,
    candidate_files: Iterable[str],
    bare: str,
    files: list[_FileSpans],
) -> list[Occurrence]:
    """String, comment, docstring, and markdown occurrences — never rewritten."""
    edited = {e.relative: set(e.splices) for e in files}
    out: list[Occurrence] = []
    for relative in sorted(candidate_files):
        path = repo_path / relative
        if not path.is_file():
            continue
        if relative.endswith(".md"):
            out.extend(_markdown_occurrences(
                relative, path.read_text(encoding="utf-8"), bare
            ))
        elif relative.endswith(_CODE_SUFFIXES):
            parser = _parser(_language(relative))
            if parser is None:
                continue
            root = parser.parse(path.read_bytes()).root_node
            for found in _literal_occurrences(
                root, path.read_bytes(), bare, skip=edited.get(relative, set())
            ):
                out.append(Occurrence(relative, found.line, found.text, found.kind))
    return sorted(out, key=lambda o: (o.file, o.line, o.kind, o.text))


def _resolve_store(repo_path: Path, store: str | None) -> str:
    path = Path(store) if store else Path(active_graph_store_path(repo_path))
    if not path.is_file():
        raise GraphError(f"graph store not found: {path}; run `hpipe graph build` first")
    try:
        state = json.loads(path.with_name(path.name + ".state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GraphError(f"graph repository identity unavailable: {path}; rebuild the requested repository") from exc
    if not isinstance(state, dict) or state.get("repo_root") != str(repo_path):
        raise GraphError(f"graph snapshot does not belong to repository {repo_path}: {path}; rebuild the requested repository")
    return str(path)


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------

def _arg_parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="hpipe refactor rename",
        description="scope-aware symbol rename (dry-run by default)",
    )
    parser.add_argument("--repo", default=".", type=Path)
    parser.add_argument("--store", default=None)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--to", required=True)
    parser.add_argument("--apply", action="store_true",
                        help="write the planned edits (default: dry run)")
    parser.add_argument("--dry-run", action="store_true",
                        help="explicitly refuse to write; wins over --apply")
    parser.add_argument("--force", action="store_true",
                        help="override a blocked refusal; the overridden "
                             "blocks are recorded in the output receipt")
    parser.add_argument("--json", dest="as_json", action="store_true",
                        help="explicit JSON output (the only format today)")
    return parser


def rename_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``hpipe refactor rename``."""
    args = _arg_parser().parse_args(argv)
    exit_code, plan = rename_symbol(
        repo=args.repo,
        symbol=args.symbol,
        to=args.to,
        store=args.store,
        apply=args.apply and not args.dry_run,
        forced=args.force,
    )
    print(json.dumps(plan.as_dict(), sort_keys=True))
    return exit_code
