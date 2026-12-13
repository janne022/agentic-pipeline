"""Step definition nodes from a parsed file (part of #421).

Runs in the extractor's own tree-sitter pass: ``extract_step_nodes`` gets the
tree the extractor already parsed and the import bindings it recorded, and
returns ``step`` nodes. The import decides, not the bare name: ``Given`` counts
only if the file imports it from ``@cucumber/cucumber``, and ``given`` only if
it comes from ``pytest_bdd`` or ``behave``. Import aliases and namespace
imports (``import * as cucumber``) work; ``require`` does not, and neither do
plain ``.js`` files, which the extractor does not parse.

A step node keeps the pattern as written, its kind and evaluated value, and
whether the pattern is evaluated, with the reason if it is not
(``stepmatch.compile_pattern`` decides). Standard library plus the tree-sitter
nodes passed in.
"""

from __future__ import annotations

from typing import Any, Iterable

from .ir import GraphNode
from .stepmatch import (
    BEHAVE,
    CUCUMBER,
    MAX_FILE_WORK,
    NOT_EVALUATED_LIMIT,
    PYTEST_BDD,
    Meter,
    compile_pattern,
)

STEP_TYPE = "step"
_CUCUMBER_MODULE = "@cucumber/cucumber"
#: The keyword does not matter in Cucumber, so none is kept.
_CUCUMBER_NAMES = {"Given": None, "When": None, "Then": None, "defineStep": None}
_PY_NAMES = {"given": "given", "when": "when", "then": "then", "step": None}
_PY_MODULES = {"pytest_bdd": PYTEST_BDD, "behave": BEHAVE}
_MAX_RAW = 300
_JS_ESCAPES = {"n": "\n", "t": "\t", "r": "\r"}
_PY_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"'}


def _text(node: Any, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _walk(node: Any) -> Iterable[Any]:
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


class _Names:
    """What the file's imports make a step keyword, a namespace or ``parsers``."""

    def __init__(self, bindings: Iterable[dict[str, Any]], lang: str) -> None:
        #: local name -> (flavor, imported name, keyword or None)
        self.keywords: dict[str, tuple[str, str, str | None]] = {}
        #: local namespace name -> flavor
        self.namespaces: dict[str, str] = {}
        self.parsers: set[str] = set()
        self.re_module = False
        for binding in bindings:
            module = str(binding.get("module", ""))
            name = str(binding.get("name", ""))
            local = str(binding.get("alias") or name)
            kind = binding.get("kind")
            if lang == "python":
                flavor = _PY_MODULES.get(module)
                if kind == "from" and flavor and name in _PY_NAMES:
                    self.keywords[local] = (flavor, name, _PY_NAMES[name])
                elif kind == "from" and module == "pytest_bdd" and name == "parsers":
                    self.parsers.add(local)
                elif kind == "import" and module in _PY_MODULES:
                    self.namespaces[local or module] = _PY_MODULES[module]
                elif kind == "import" and module == "re" and not binding.get("alias"):
                    self.re_module = True
            elif module == _CUCUMBER_MODULE:
                if kind == "from" and name in _CUCUMBER_NAMES:
                    self.keywords[local] = (CUCUMBER, name, _CUCUMBER_NAMES[name])
                elif kind == "import" and local:
                    self.namespaces[local] = CUCUMBER

    def any(self) -> bool:
        return bool(self.keywords or self.namespaces)

    def keyword_of(self, callee: str) -> tuple[str, str, str | None] | None:
        """``(flavor, imported name, keyword)`` of a callee text, or None."""
        if callee in self.keywords:
            return self.keywords[callee]
        head, _, attr = callee.rpartition(".")
        flavor = self.namespaces.get(head)
        if flavor is None:
            return None
        names = _CUCUMBER_NAMES if flavor == CUCUMBER else _PY_NAMES
        return (flavor, attr, names[attr]) if attr in names else None

    def parser_of(self, callee: str) -> str | None:
        """``parse``, ``cfparse``, ``re`` or ``string`` for ``parsers.parse(...)`` and the like."""
        head, _, attr = callee.rpartition(".")
        if attr not in ("parse", "cfparse", "re", "string"):
            return None
        if head in self.parsers:
            return attr
        outer, _, tail = head.rpartition(".")
        if tail == "parsers" and self.namespaces.get(outer) == PYTEST_BDD:
            return attr
        return None


def extract_step_nodes(
    root: Any,
    source: bytes,
    lang: str,
    relative: str,
    service: str,
    bindings: Iterable[dict[str, Any]],
) -> list[GraphNode]:
    """The ``step`` nodes of one parsed file, in source order."""
    names = _Names(bindings, lang)
    if not names.any():
        return []
    found: list[tuple[Any, Any, tuple[str, str, str | None], Any]] = []
    changed_matcher = False
    for node in _walk(root):
        if lang == "python":
            if node.type == "call":
                function = node.child_by_field_name("function")
                if function is not None and _text(function, source).endswith("use_step_matcher"):
                    changed_matcher = True
            if node.type != "decorated_definition":
                continue
            for decorator in (c for c in node.children if c.type == "decorator"):
                call = next((c for c in decorator.named_children), None)
                if call is None or call.type != "call":
                    continue
                function = call.child_by_field_name("function")
                hit = names.keyword_of(_text(function, source)) if function is not None else None
                if hit is not None:
                    found.append((node, call, hit, decorator))
        elif node.type == "call_expression":
            function = node.child_by_field_name("function")
            hit = names.keyword_of(_text(function, source)) if function is not None else None
            if hit is not None:
                found.append((node, node, hit, node))
    out: list[GraphNode] = []
    # Compiling is charged to a budget of the file (a quarter of the build's,
    # which the matcher charges again for what it compiles): a file past it
    # keeps the rest of its definitions as not evaluated ("limit"), in source
    # order.
    budget = Meter(MAX_FILE_WORK)
    for holder, call, (flavor, imported, keyword), anchor in found:
        arguments = call.child_by_field_name("arguments")
        args = [
            a for a in (arguments.named_children if arguments is not None else ())
            if a.type not in ("keyword_argument", "comment")
        ]
        if not args:
            continue
        pattern = _pattern(args[0], source, lang, flavor, names)
        raw = _text(args[0], source)
        if len(raw) > _MAX_RAW:
            raw = raw[:_MAX_RAW] + "..."
        props: dict[str, Any] = {
            "flavor": flavor,
            "keyword": imported,
            "step_keyword": keyword,
            "pattern": raw,
            **pattern,
        }
        if flavor == BEHAVE and changed_matcher:
            props["matcher_changed"] = True
        if budget.spent:
            compiled = None
            props["reason"] = NOT_EVALUATED_LIMIT
            props["limit"] = True
        else:
            compiled = compile_pattern(
                flavor, props["kind"], props.get("value"), props.get("flags", ""),
                props.get("reason"),
            )
            budget.work += compiled.cost
            if props.get("matcher_changed") and compiled.reason is None:
                compiled = None
                props["reason"] = "use_step_matcher changes how behave reads patterns"
            elif compiled.reason is not None:
                props["reason"] = compiled.reason
        props["evaluated"] = compiled is not None and compiled.reason is None
        props["placeholders"] = bool(compiled and compiled.placeholders)
        # Where the statement that holds the definition starts: stacked
        # decorators of one function share it, two definitions on one line do not.
        props["holder"] = f"L{holder.start_point[0] + 1}C{holder.start_point[1]}"
        line = anchor.start_point[0] + 1
        column = anchor.start_point[1]
        span = [holder.start_point[0] + 1, holder.end_point[0] + 1]
        node_id = f"{lang}:{service}/{relative}#step@L{line}C{column}"
        out.append(GraphNode(node_id, raw, service, lang, STEP_TYPE, relative, props, span))
    return out


def _pattern(
    arg: Any, source: bytes, lang: str, flavor: str, names: _Names
) -> dict[str, Any]:
    """``kind`` and ``value`` (and ``flags`` or ``reason``) of the first argument."""
    if lang == "python":
        return _python_pattern(arg, source, flavor, names)
    return _typescript_pattern(arg, source)


def _computed(why: str) -> dict[str, Any]:
    return {"kind": "unknown", "value": None, "reason": why}


def _typescript_pattern(arg: Any, source: bytes) -> dict[str, Any]:
    if arg.type == "string":
        value, why = _js_unescape(_text(arg, source)[1:-1])
        return {"kind": "expression", "value": value} if why is None else _computed(why)
    if arg.type == "template_string":
        if any(c.type == "template_substitution" for c in arg.children):
            return _computed("computed pattern (template string with a substitution)")
        value, why = _js_unescape(_text(arg, source)[1:-1])
        return {"kind": "expression", "value": value} if why is None else _computed(why)
    if arg.type == "regex":
        body = next((c for c in arg.children if c.type == "regex_pattern"), None)
        flags = next((c for c in arg.children if c.type == "regex_flags"), None)
        return {
            "kind": "regex",
            "value": _text(body, source) if body is not None else "",
            "flags": _text(flags, source) if flags is not None else "",
        }
    return _computed(f"computed pattern ({arg.type})")


def _js_unescape(body: str) -> tuple[str, str | None]:
    out: list[str] = []
    i = 0
    while i < len(body):
        char = body[i]
        if char != "\\":
            out.append(char)
            i += 1
            continue
        nxt = body[i + 1:i + 2]
        if nxt in _JS_ESCAPES:
            out.append(_JS_ESCAPES[nxt])
        elif nxt and not nxt.isalnum() and nxt not in "\r\n":
            out.append(nxt)
        else:
            return "", f"string escape \\{nxt} is not evaluated"
        i += 2
    return "".join(out), None


def _python_pattern(arg: Any, source: bytes, flavor: str, names: _Names) -> dict[str, Any]:
    if arg.type == "string":
        value, why = _py_string(arg, source)
        if why is not None:
            return _computed(why)
        return {"kind": "literal" if flavor == PYTEST_BDD else "parse", "value": value}
    if arg.type == "call":
        function = arg.child_by_field_name("function")
        callee = _text(function, source) if function is not None else ""
        arguments = arg.child_by_field_name("arguments")
        inner = [
            a for a in (arguments.named_children if arguments is not None else ())
            if a.type != "comment"
        ]
        parser = names.parser_of(callee)
        is_compile = callee == "re.compile" and names.re_module
        if parser is None and not is_compile:
            return _computed("computed pattern (a call)")
        if len(inner) != 1 or inner[0].type != "string":
            return _computed(
                "regular expression with flags or a computed pattern" if is_compile or parser == "re"
                else "computed pattern"
            )
        value, why = _py_string(inner[0], source)
        if why is not None:
            return _computed(why)
        kind = "regex" if is_compile or parser == "re" else (
            "literal" if parser == "string" else parser
        )
        return {"kind": kind, "value": value}
    return _computed(f"computed pattern ({arg.type})")


def _py_string(node: Any, source: bytes) -> tuple[str, str | None]:
    start = next((c for c in node.children if c.type == "string_start"), None)
    end = next((c for c in node.children if c.type == "string_end"), None)
    if start is None or end is None:
        return "", "computed pattern (string)"
    if any(c.type == "interpolation" for c in node.children):
        return "", "computed pattern (f-string)"
    prefix = _text(start, source).rstrip("\"'").lower()
    if "b" in prefix:
        return "", "computed pattern (bytes)"
    body = source[start.end_byte:end.start_byte].decode("utf-8", errors="replace")
    if "r" in prefix:
        return body, None
    out: list[str] = []
    i = 0
    while i < len(body):
        char = body[i]
        if char != "\\":
            out.append(char)
            i += 1
            continue
        nxt = body[i + 1:i + 2]
        if nxt in _PY_ESCAPES:
            out.append(_PY_ESCAPES[nxt])
        elif nxt and (nxt.isalnum() and nxt in "xuUN01234567abfv" or nxt in "\r\n"):
            return "", f"string escape \\{nxt} is not evaluated"
        else:
            out.append("\\" + nxt)
        i += 2
    return "".join(out), None
