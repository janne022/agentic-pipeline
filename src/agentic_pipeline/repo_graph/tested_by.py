"""TESTED_BY edges: which tests import and call a function or class (part of #421).

The pass is derived for the whole snapshot on every build, like the doc edges:
an edge depends on two files (the code file and the test file) and on every
``__init__.py`` a name is re-exported through, so no one file owns it. The
store replaces the set as a unit (see ``GraphStore._replace_tested_by``).

What links: a test file (``is_test_file``) binds a name with an import and
calls it. The binding is followed to the module file that defines the symbol,
so the same bare name in an unrelated module gives no edge. Standard library
only; it reads the import bindings the extractor recorded on each file's facts
and the existing ``CALLS`` edges, and never re-reads a file.

Not linked (the PR and the README say the same): methods and calls through an
instance; star imports; ``__all__``; TypeScript ``new C()`` (the extractor
records no call for it); imports inside functions or ``if`` blocks count
wherever they stand (the pass ignores scope); a test that shadows an
imported name with its own definition; Python roots other than the repository
root, ``src/`` and the importing file's own directory; TypeScript default
imports, path aliases (``@/x``), bare package specifiers and re-exports
(``export ... from``); a TypeScript test whose callback is an arrow function
(the edge then targets the test file); and any language the extractor does not
parse. A step definition (``step`` node, any file) is a holder like a test
function: a call inside its span links to the innermost step definition, also
when its callback is an arrow function; a step file that is no test file gets
no edge to the file node. Calls carry a line, not a column, so a call on a line
that more than one step definition could own (two definitions on one line, or
one that ends on the line where the next begins) gets no edge. Code reached only through a helper function gets no
edge, as for tests. Without tree-sitter the extractor records no symbols, bindings or
calls, so the pass yields nothing.
"""

from __future__ import annotations

from pathlib import PurePosixPath
import posixpath
from typing import Any, Iterable

from .ir import EdgeRecord, FileFacts, GraphNode

TESTED_BY = "TESTED_BY"
PASS_NAME = "tested-by-import-call"
SYMBOL_TYPES = ("function", "class")
STEP_TYPE = "step"
CONFIDENCE_DIRECT = 0.8
CONFIDENCE_REEXPORT = 0.7
_REEXPORT_DEPTH = 5
_TS_SUFFIXES = (".ts", ".tsx", ".js", ".jsx")

#: The caveat of `impact` and of the graph's isolation queries, in one place.
CAVEAT = (
    "static trace: reflection, generated code, dynamic dispatch, plugins and "
    "unsupported languages are invisible here; a missing edge is not proof "
    "of independence"
)


def is_test_file(rel: str) -> bool:
    """The graph's one definition of a test file.

    It is the rule `impact` always used: a file under a ``tests`` directory, or
    one named ``test_*``. `g0.is_test_path` (diff gates) and the graph view's
    own rule answer other questions and keep their own results. A TypeScript
    ``x.test.ts`` outside a ``tests`` directory is therefore not a test file
    here.
    """
    parts = PurePosixPath(rel).parts
    return "tests" in parts[:-1] or parts[-1].startswith("test_")


def symbol_path(node_id: str) -> str:
    """The dotted symbol path of a node id, without a TypeScript discriminator."""
    return node_id.rsplit("#", 1)[-1].split("@", 1)[0]


def top_level_ids(items: Iterable[tuple[str, list[int] | None]]) -> set[str]:
    """Ids of the symbols a module exports: no owner, not nested in another symbol.

    A method has an owner in its symbol path. A function defined inside another
    function has none, but its span lies inside the outer span, and no import
    can reach it.
    """
    ordered = sorted(
        (item for item in items if item[1] is not None),
        key=lambda item: (item[1][0], -item[1][1], item[0]),
    )
    open_ends: list[int] = []
    out: set[str] = set()
    for node_id, span in ordered:
        while open_ends and open_ends[-1] < span[0]:
            open_ends.pop()
        if not open_ends and "." not in symbol_path(node_id):
            out.add(node_id)
        open_ends.append(span[1])
    return out


# --------------------------------------------------------------------------
# Module resolution
# --------------------------------------------------------------------------


def _py_dotted(path: str) -> str:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


class _Index:
    """Dotted Python module names and TypeScript paths of the indexed files."""

    def __init__(self, paths: Iterable[str]) -> None:
        self.literal: dict[str, str] = {}
        rooted: dict[str, str] = {}
        self.paths = set(paths)
        for path in sorted(self.paths):
            if not path.endswith(".py"):
                continue
            dotted = _py_dotted(path)
            self.literal.setdefault(dotted, path)
            parts = path.split("/")
            if "src" in parts[:-1]:
                stripped = _py_dotted("/".join(parts[parts.index("src") + 1:]))
                if stripped:
                    rooted.setdefault(stripped, path)
        # The repository root wins over the `src/` root on a clash.
        self.rooted = {**rooted, **self.literal}

    def python(self, module: str, importer: str) -> str | None:
        """The file a ``module`` named in ``importer`` stands for, or None."""
        level = len(module) - len(module.lstrip("."))
        name = module[level:]
        directory = list(PurePosixPath(importer).parts[:-1])
        if level:
            keep = len(directory) - (level - 1)
            if keep < 0:
                return None
            base = directory[:keep]
            key = ".".join([*base, *([name] if name else [])])
            return self.literal.get(key) if key else None
        if not name:
            return None
        found = self.rooted.get(name)
        if found is not None:
            return found
        # pytest puts a test file's own directory on the import path.
        return self.literal.get(".".join([*directory, name]))

    def typescript(self, specifier: str, importer: str) -> str | None:
        if not specifier.startswith(("./", "../")):
            return None
        base = posixpath.normpath(posixpath.join(posixpath.dirname(importer), specifier))
        stem = base
        for ext in (".js", ".jsx", ".mjs"):
            if base.endswith(ext):
                stem = base[: -len(ext)]
        candidates = [base] if base in self.paths else []
        candidates += [f"{stem}{s}" for s in _TS_SUFFIXES]
        candidates += [f"{base}/index{s}" for s in _TS_SUFFIXES]
        return next((c for c in candidates if c in self.paths), None)


# --------------------------------------------------------------------------
# The pass
# --------------------------------------------------------------------------


class _Code:
    """What the pass needs about the code side, per file, read once."""

    def __init__(self, facts: dict[str, FileFacts]) -> None:
        self.facts = facts
        self._symbols: dict[str, dict[str, list[GraphNode]]] = {}

    def exported(self, path: str) -> dict[str, list[GraphNode]]:
        cached = self._symbols.get(path)
        if cached is None:
            known = self.facts.get(path)
            nodes = [n for n in (known.nodes if known else ()) if n.type in SYMBOL_TYPES]
            keep = top_level_ids((n.id, n.span) for n in nodes)
            cached = {}
            for node in nodes:
                if node.id in keep:
                    cached.setdefault(node.name, []).append(node)
            self._symbols[path] = cached
        return cached


def _bindings_of(known: FileFacts | None) -> tuple[dict[str, Any], ...]:
    return tuple(known.bindings or ()) if known is not None else ()


def derive_tested_by(
    service: str, all_paths: list[str], facts: dict[str, FileFacts]
) -> tuple[EdgeRecord, ...]:
    """The ``TESTED_BY`` edges of the snapshot, sorted, one per (symbol, target).

    ``facts`` holds the facts of every indexed path (re-parsed or carried over).
    The target is the test function that holds the call when the call lies in
    one (innermost enclosing function named ``test*``), otherwise the test file
    node. The edge carries the span of the first call and the callee text.
    """
    index = _Index(all_paths)
    code = _Code(facts)
    best: dict[tuple[str, str], tuple[tuple[Any, ...], EdgeRecord]] = {}
    for test_path in sorted(all_paths):
        known = facts.get(test_path)
        if known is None or known.bindings is None:
            continue
        steps = [n for n in known.nodes if n.type == STEP_TYPE and n.span]
        is_test = is_test_file(test_path)
        # A step definition calls code like a test does, wherever its file is.
        if not is_test and not steps:
            continue
        calls = [e for e in known.edges if e.type == "CALLS" and e.span]
        if not calls:
            continue
        python = known.lang == "python"
        symbols, modules = _local_names(test_path, python, known, index, code)
        if not symbols and not modules:
            continue
        functions = [
            n for n in known.nodes
            if is_test and n.type == "function" and n.span and n.name.startswith("test")
        ]
        holders = _Holders([*functions, *steps])
        file_node = f"file:{service}/{test_path}"
        for edge in sorted(calls, key=lambda e: e.span[0]):
            hits = _resolve_call(edge.dst, symbols, modules, code, index)
            if not hits:
                continue
            line = edge.span[0]
            owners = holders.at(line)
            if owners is None:
                continue  # more than one step definition could own the call
            targets = owners or ([file_node] if is_test else [])
            for node, via in hits:
                if is_test_file(node.file or ""):
                    continue
                confidence = CONFIDENCE_REEXPORT if via == "reexport" else CONFIDENCE_DIRECT
                for target in targets:
                    record = EdgeRecord(
                        node.id, target, TESTED_BY, "syntactic", confidence, PASS_NAME,
                        edge.span[0], edge.span[1],
                        {"call": edge.dst, "via": via},
                    )
                    rank = (line, -confidence, edge.dst, via)
                    key = (node.id, target)
                    if key not in best or rank < best[key][0]:
                        best[key] = (rank, record)
    return tuple(best[key][1] for key in sorted(best))


class _Holders:
    """The test function or step definition that holds a line, for lines in ascending order.

    A sweep over the holders sorted by their first line, so a file with many
    step definitions costs its number of holders plus the calls, not their
    product. ``at`` gives the ids of the innermost holder, ``[]`` when none
    holds the line, and ``None`` when it cannot be told which step definition
    owns it (see ``_innermost``).
    """

    def __init__(self, nodes: list[GraphNode]) -> None:
        self._pending = sorted(nodes, key=lambda n: (n.span[0], n.id))
        self._next = 0
        self._active: list[GraphNode] = []
        self._line = -1
        self._answer: list[str] | None = []

    def at(self, line: int) -> list[str] | None:
        if line == self._line:
            return self._answer
        while self._next < len(self._pending) and self._pending[self._next].span[0] <= line:
            self._active.append(self._pending[self._next])
            self._next += 1
        self._active = [n for n in self._active if n.span[1] >= line]
        self._line = line
        self._answer = _innermost(self._active)
        return self._answer


def _innermost(inside: list[GraphNode]) -> list[str] | None:
    """The innermost test function or step definition among those that hold a line.

    Step definitions of one statement (stacked decorators of one function) all
    hold it; for test functions a tie gives the lowest id, as it always did.
    Calls carry a line and no column, so two step definitions that share a
    line cannot be told apart: when more than one statement could own the call
    (two on one line, or an outer one whose last line is the inner one's) no
    definition gets it, and the answer is ``None``. Only a definition that
    encloses the innermost one on whole lines on both sides is passed over.
    """
    if not inside:
        return []
    least = min(n.span[1] - n.span[0] for n in inside)
    tied = sorted((n for n in inside if n.span[1] - n.span[0] == least), key=lambda n: n.id)
    if not all(n.type == STEP_TYPE for n in tied):
        return [tied[0].id]

    def statement(n: GraphNode) -> Any:
        return n.props.get("holder") or ("span", tuple(n.span))

    if len({statement(n) for n in tied}) > 1:
        return None
    first, last = tied[0].span
    for n in inside:
        if n.type == STEP_TYPE and statement(n) != statement(tied[0]):
            if not (n.span[0] < first and n.span[1] > last):
                return None
    return [n.id for n in tied]


def _local_names(
    test_path: str, python: bool, known: FileFacts, index: _Index, code: _Code
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """``local name -> (file, symbol)`` and ``local prefix -> module file``."""
    symbols: dict[str, tuple[str, str]] = {}
    modules: dict[str, str] = {}
    resolve = index.python if python else index.typescript
    for binding in _bindings_of(known):
        module = str(binding.get("module", ""))
        name = str(binding.get("name", ""))
        alias = str(binding.get("alias", ""))
        if binding.get("kind") == "from":
            target = resolve(module, test_path)
            local = alias or name
            if not local:
                continue
            if python:
                sub = _submodule(module, name, test_path, index)
                if target is not None and (
                    _lookup(target, name, code, index, python)
                    or sub is None
                ):
                    symbols[local] = (target, name)
                elif sub is not None:
                    modules[local] = sub
            elif target is not None:
                symbols[local] = (target, name)
        elif binding.get("kind") == "import":
            target = resolve(module, test_path)
            if target is None:
                continue
            if alias:
                modules[alias] = target
            elif python:
                modules[module] = target
                # `import a.b` also binds `a`, the package.
                head = module.split(".", 1)[0]
                package = index.python(head, test_path)
                if package is not None:
                    modules.setdefault(head, package)
    return symbols, modules


def _submodule(module: str, name: str, importer: str, index: _Index) -> str | None:
    """``from pkg import sub`` where ``sub`` is a module file."""
    joined = f"{module}.{name}" if module.strip(".") else f"{module}{name}"
    return index.python(joined, importer)


def _lookup(
    path: str, name: str, code: _Code, index: _Index, python: bool, depth: int = 0
) -> list[tuple[GraphNode, str]]:
    """Nodes named ``name`` that module file ``path`` exports, with how found."""
    found = code.exported(path).get(name)
    if found:
        return [(n, "reexport" if depth else "import") for n in found]
    # A name an `__init__.py` imports is part of the package's surface.
    is_package = path == "__init__.py" or path.endswith("/__init__.py")
    if not python or not is_package or depth >= _REEXPORT_DEPTH:
        return []
    known = code.facts.get(path)
    # The last binding of the name wins, as in Python: a later `from .b import
    # run` replaces an earlier `from .a import run` in the package namespace.
    matching = [
        binding for binding in _bindings_of(known)
        if binding.get("kind") == "from"
        and (binding.get("alias") or binding.get("name")) == name
    ]
    if not matching:
        return []
    binding = matching[-1]
    target = index.python(str(binding.get("module", "")), path)
    if target is None or target == path:
        return []
    return [
        (n, "reexport")
        for n, _ in _lookup(target, str(binding.get("name", "")), code, index, python, depth + 1)
    ]


def _resolve_call(
    callee: str,
    symbols: dict[str, tuple[str, str]],
    modules: dict[str, str],
    code: _Code,
    index: _Index,
) -> list[tuple[GraphNode, str]]:
    text = callee.strip()
    if text.isidentifier():
        hit = symbols.get(text)
        if hit is None:
            return []
        return _lookup(hit[0], hit[1], code, index, hit[0].endswith(".py"))
    head, _, name = text.rpartition(".")
    if not head or not name.isidentifier():
        return []
    target = modules.get(head)
    if target is None:
        return []
    return _lookup(target, name, code, index, target.endswith(".py"))
