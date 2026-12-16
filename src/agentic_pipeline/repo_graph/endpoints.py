"""Route identity: the one reader of server route declarations and client call sites.

`impact` read these at query time; the graph build now derives `endpoint`
nodes from the same functions (#422), so there is no second parser. The
identity is the IR v2 rule `route:<VERB> <path>`: GET only when the call states
no method key, `?` when a method key exists but is unreadable, and a `?` verb
joins nothing.

Derived for the whole snapshot on every build, like the doc edges: an endpoint
depends on a server file, a client file and the `include_router` mount, so no
one file owns it, and the store replaces the set as a unit.

Not covered (the same limits `impact` states): routes the reader cannot read
literally (a computed path, a variable verb), servers other than a
`@app.<verb>("...")` decorator, and any client line that does not open a
quoted `/path` literal.
"""

from __future__ import annotations

from pathlib import PurePosixPath
import re
from typing import Iterable

from .ir import EdgeRecord, FileFacts, NodeRecord

ENDPOINT = "endpoint"
EXPOSES = "EXPOSES"
CALLS = "CALLS"
PASS_NAME = "literal-route-join"
TS_SUFFIXES = {".ts", ".tsx", ".js", ".jsx"}

ROUTE_VERB = re.compile(r"@\w+\.(get|post|put|patch|delete)\(\s*['\"]([^'\"]+)['\"]")
MOUNT = re.compile(r"include_router\(\s*(\w+)\s*,\s*prefix=\s*['\"]([^'\"]*)['\"]")
ALIAS = re.compile(r"from\s+([\w.]+)\s+import\s+\S+\s+as\s+(\w+)")
METHOD = re.compile(r"""method:\s*['"](\w+)['"]""")
#: A method key at the head of its own line: how a client wraps the options
#: object of a call whose route literal opens on the line above it.
LEADING_METHOD = re.compile(r"""^\s*method\s*:""")
#: A quoted literal whose first character is `/`: a client route, or a path.
#: The character after the slash rules out the display templates that also
#: start this way (`/ ${count}` in a JSX label), which are never routes.
CLIENT_START = re.compile(r"""['"`]/[^\s'"`]""")
#: The declaration that owns a route literal: a module-level const/let/
#: function, or an object member written `<name>: (`.
MEMBER_HEAD = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:const|let|function)\s+([A-Za-z_$][\w$]*)"
    r"|^\s*([A-Za-z_$][\w$]*)\s*:\s*\("
)
#: How far above a route literal its enclosing declaration may start.
MEMBER_BACK = 40


def client_path(line: str) -> str | None:
    """The route a client line names, read literally; None when unreadable.

    Reads the template shapes a TS client actually writes. The path runs to
    its closing quote, to the first `?` (the query begins), or to a template
    interpolation: one glued to a static segment
    (`/api/prices/popular${limit ? `?limit=${limit}` : ""}`) appends a query
    and contributes nothing, while one that follows a `/` is a dynamic
    segment (`/api/recipes/${id}`) and becomes `*` — the same segment `norm`
    gives the server's `{id}`. Anything else — a space outside an
    interpolation, an interpolation left open, a literal that runs past the
    line — is unreadable: it yields None, and `impact_closure` names it in
    `unread_client_lines` instead of letting the line look independent.
    """
    match = CLIENT_START.search(line)
    if not match:
        return None
    delimiter = line[match.start()]
    out: list[str] = []
    depth, i = 0, match.start() + 1
    closed = False
    while i < len(line):
        char = line[i]
        if depth:
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    i += 1
                    continue
            i += 1
            continue
        if char == "$" and line[i + 1:i + 2] == "{":
            if out and out[-1] == "/":
                out.append("*")  # a dynamic segment, not a query tail
            depth = 1
            i += 2
            continue
        if char == "?":
            closed = True  # the query begins; `norm` drops it anyway
            break
        if char in "\"'`":
            closed = True  # the literal ends
            break
        if char.isspace():
            return None
        out.append(char)
        i += 1
    if not closed or depth:
        return None
    path = "".join(out)
    return path if path.startswith("/") else None


def member_names(lines: list[str], index: int) -> list[str]:
    """The declared member name owning route line `lines[index]`: the
    identifier a caller uses (`getShopping: (`, `const x =`, `function x(`).

    A route literal can sit well below its declaration — a parameter type
    that spans lines, a call wrapped onto its own line — so the scan goes
    back to the enclosing declaration rather than one line. An empty list
    means no declaration owns the literal; `_route_joins` names that case
    instead of letting the join look independent.

    ponytail: nearest declaration within `MEMBER_BACK` lines, same line
    first. A function-typed property written on its own line above the
    literal would shadow the member name; no real client does that."""
    for offset in range(min(index, MEMBER_BACK - 1) + 1):
        match = MEMBER_HEAD.match(lines[index - offset])
        if match:
            return [next(g for g in match.groups() if g)]
    return []


def verb_of(lines: list[str], lineno: int) -> str | None:
    """The call's verb, read off the route line and off the line after it when
    that line *begins* with the method key: a client writes `method: "POST"`
    on the line its route literal opens, and the verb belongs to the call —
    but the next line of the neighbouring member is not this call's verb.

    None when a method key is present but its value is not a literal — a
    variable verb joins nothing, and is named rather than guessed."""
    following = lines[lineno] if lineno < len(lines) else ""
    text = f"{lines[lineno - 1]}\n{following}" if LEADING_METHOD.match(following) else lines[lineno - 1]
    match = METHOD.search(text)
    if match:
        return match.group(1).upper()
    return None if "method" in text else "GET"


def norm(path: str) -> str:
    path = path.split("?")[0]
    return "/".join(
        "*" if seg.startswith(("{", "$")) else seg for seg in path.split("/")
    )


def python_module_map(files: Iterable[str]) -> dict[str, str]:
    """Dotted module path -> the .py file the snapshot has for it."""
    mapping: dict[str, str] = {}
    for f in sorted({f for f in files if (f or "").endswith(".py")}):
        parts = PurePosixPath(f).parts
        root = next((i for i, p in enumerate(parts) if p == "src"), 0)
        dotted = ".".join(parts[root + (1 if parts[root] == "src" else 0):-1])
        if f.endswith("/__init__.py"):
            mapping.setdefault(dotted, f)
        else:
            mapping.setdefault(dotted + ("." if dotted else "") + PurePosixPath(f).stem, f)
    return mapping


def server_endpoints(repo, files: Iterable[str]) -> list[dict]:
    """Every (verb, mounted path, file, line) the snapshot's python files
    declare; `include_router(prefix=...)` supplies the mount, matched through
    the `import ... as alias` line — both literal text, both with a line."""
    py_files = sorted({f for f in files if (f or "").endswith(".py")})
    modules = python_module_map(py_files)
    routes: list[dict] = []
    prefixes: dict[str, str] = {}
    texts: dict[str, str] = {}
    for rel in py_files:
        try:
            texts[rel] = (repo / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(texts[rel].splitlines(), start=1):
            match = ROUTE_VERB.search(line)
            if match:
                routes.append({
                    "verb": match.group(1).upper(),
                    "path": match.group(2),
                    "file": rel,
                    "line": lineno,
                })
            mount = MOUNT.search(line)
            if mount:
                for mod, alias in ALIAS.findall(texts[rel]):
                    if alias == mount.group(1):
                        target = modules.get(mod)
                        if target:
                            prefixes[target] = mount.group(2)
    for route in routes:
        route["mounted"] = (prefixes.get(route["file"], "") + route["path"]).rstrip("/") or "/"
    return routes


# --------------------------------------------------------------------------
# The graph pass
# --------------------------------------------------------------------------


def route_id(verb: str | None, path: str) -> str:
    return f"route:{verb or '?'} {norm(path)}"


def _holder(known: FileFacts | None, line: int, file_id: str, after: bool) -> str:
    """The function or class node that holds `line` (innermost), else the file node.

    `after`: a server decorator sits above its `def`, so when no symbol holds
    the line, the first one starting within a few lines below it owns it."""
    nodes = [n for n in (known.nodes if known else ()) if n.type in ("function", "class") and n.span]
    inside = [n for n in nodes if n.span[0] <= line <= n.span[1]]
    if inside:
        return min(inside, key=lambda n: (n.span[1] - n.span[0], n.id)).id
    if after:
        below = [n for n in nodes if 0 < n.span[0] - line <= 5]
        if below:
            return min(below, key=lambda n: (n.span[0], n.id)).id
    return file_id


def derive_endpoints(
    repo, service: str, all_paths: list[str], facts: dict[str, FileFacts]
) -> tuple[tuple[NodeRecord, ...], tuple[EdgeRecord, ...]]:
    """`endpoint` nodes, `EXPOSES` edges (server declaration -> endpoint) and
    `CALLS` edges (client call site -> endpoint), sorted.

    One node per route identity. A route whose verb cannot be read is
    `route:? <path>`: it gets the client's `CALLS` edge and never an `EXPOSES`
    edge, so it joins nothing. Edges carry the line of the declaration or call.
    """
    nodes: dict[str, NodeRecord] = {}
    edges: dict[tuple[str, str, str], EdgeRecord] = {}

    def add(src: str, dst_id: str, verb: str | None, path: str, kind: str, line: int,
            resolved: str, confidence: float, note: str) -> None:
        if dst_id not in nodes:
            nodes[dst_id] = NodeRecord(
                dst_id, dst_id[len("route:"):], ENDPOINT, service, "route", None, None, None,
                {"verb": verb or "?", "path": norm(path)},
            )
        edges.setdefault((src, dst_id, kind), EdgeRecord(
            src, dst_id, kind, resolved, confidence, PASS_NAME, line, line,
            {"verb": verb or "?", "path": norm(path), "note": note},
        ))

    for route in server_endpoints(repo, all_paths):
        rel = route["file"]
        src = _holder(facts.get(rel), route["line"], f"file:{service}/{rel}", True)
        add(src, route_id(route["verb"], route["mounted"]), route["verb"], route["mounted"],
            EXPOSES, route["line"], "declared", 1.0,
            "route string read literally from the declaration")
    for rel in sorted(p for p in all_paths if PurePosixPath(p).suffix in TS_SUFFIXES):
        try:
            lines = (repo / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for lineno, line in enumerate(lines, start=1):
            if not CLIENT_START.search(line):
                continue
            path = client_path(line)
            if path is None:
                continue
            verb = verb_of(lines, lineno)
            src = _holder(facts.get(rel), lineno, f"file:{service}/{rel}", False)
            add(src, route_id(verb, path), verb, path, CALLS, lineno,
                "declared" if verb else "syntactic", 1.0 if verb else 0.3,
                "route string read literally from the call site" if verb
                else "method key present but not a literal: joins nothing")
    return (
        tuple(nodes[k] for k in sorted(nodes)),
        tuple(edges[k] for k in sorted(edges)),
    )
