"""impact — bounded blast-radius closure for a changed file or symbol.

Answers one question mechanically: given what changed, what is the review
surface? The trace runs frontend ownership -> the API contract -> the owning
backend slice, over the snapshot `apipe graph build` already wrote. Nothing
here guesses: graph edges carry their provenance, and the frontend<->backend
crossing is a literal join — the route text is read from the source line on
both sides with the IR v2 route-identity rule (`route:<VERB> <path>`): GET
only when the call states no method key, `?` when a method key exists but is
unreadable, and `?` joins nothing. The client path is read out of the template
shapes a TS client writes (`/api/x?q=${y}${limit ? `&limit=${z}` : ""}`),
the verb off the call the literal belongs to (a `method:` on the line after
it counts), and the member off the declaration that owns the literal (a
parameter type that spans lines still names it). A line the reader cannot
read, and a join with no readable member, is named, never quietly dropped.

Two rules from repo-graph carry over verbatim: a low-provenance edge is
labeled, never presented as certain, and a missing edge is never presented
as independence — every payload ships the caveat. `verified` on an edge row
is true only for `resolved: semantic` (a resolver used symbol or type
information); `declared` and `syntactic` rows are labeled, not verified.

Fields, so no reader has to intersect two lists:

- `closure_files` — the review surface: every file the trace reached.
- `contracts_crossed` — the contracts this change actually crosses: one entry
  per (route, client declaration line, member, server file + line) with the
  in-closure callers that make the call. This is the crossing set.
- `contracts_in_scope` — the SUPERSET of every contract declared by a client
  or server file the closure reached. A route file in scope brings its
  uncalled siblings here; only `contracts_crossed` is evidence of a crossing.
- `unread_client_lines` — route-looking client lines in the closure that
  the reader could not read (a space outside an interpolation, a literal that
  runs past its line, an unterminated interpolation), whose verb is not a
  literal, or that back a join with no readable member name, each with the
  reason (`path`, `verb`, `member`). They join nothing and are named here
  rather than left looking independent: fail closed, and loud.
- `edges_used` — the edge that first pulled each file in (inclusion
  provenance), one row per file. Not a crossing list.
- `frontend_owners` — the parent directories of the closure's own (non-shared)
  frontend files: which frontend folders the change owns.
- `shared_kernel` — files under lib/shared/common/types/kernel, with the
  import edge that pulled each one in.
- `backend_slices` — VSA ownership: each touched `features/<slice>/`, with all
  its snapshot files and an `in_closure` flag.
- `isolated` — true when nothing but the seeds was reached: a result, not an
  error.

The payload is advisory input at review start, not a gate.
"""

from __future__ import annotations

from collections import deque
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any

from .repo_graph import GraphError, active_graph_store_path, graph_facts

#: Edge types that connect code. CONTAINS is hierarchy, not connectivity.
CONNECTIVITY = frozenset({"CALLS", "DEPENDS_ON"})

#: A directory one level above a closure file that names it shared kernel.
SHARED_DIRS = frozenset({"lib", "shared", "common", "types", "kernel"})

#: A missing edge is navigation silence, not a fact about the code.
CAVEAT = (
    "static trace: reflection, generated code, dynamic dispatch, plugins and "
    "unsupported languages are invisible here; a missing edge is not proof "
    "of independence"
)

ADVISORY = "advisory bound: criteria outside the closure are still fair game for the reviewer"

_ROUTE_VERB = re.compile(r"@\w+\.(get|post|put|patch|delete)\(\s*['\"]([^'\"]+)['\"]")
_MOUNT = re.compile(r"include_router\(\s*(\w+)\s*,\s*prefix=\s*['\"]([^'\"]*)['\"]")
_ALIAS = re.compile(r"from\s+([\w.]+)\s+import\s+\S+\s+as\s+(\w+)")
_METHOD = re.compile(r"""method:\s*['"](\w+)['"]""")
#: A method key at the head of its own line: how a client wraps the options
#: object of a call whose route literal opens on the line above it.
_LEADING_METHOD = re.compile(r"""^\s*method\s*:""")
#: A quoted literal whose first character is `/`: a client route, or a path.
#: The character after the slash rules out the display templates that also
#: start this way (`/ ${count}` in a JSX label), which are never routes.
_CLIENT_START = re.compile(r"""['"`]/[^\s'"`]""")
#: The declaration that owns a route literal: a module-level const/let/
#: function, or an object member written `<name>: (`.
_MEMBER_HEAD = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:const|let|function)\s+([A-Za-z_$][\w$]*)"
    r"|^\s*([A-Za-z_$][\w$]*)\s*:\s*\("
)
#: How far above a route literal its enclosing declaration may start.
_MEMBER_BACK = 40


def _client_path(line: str) -> str | None:
    """The route a client line names, read literally; None when unreadable.

    Reads the template shapes a TS client actually writes. The path runs to
    its closing quote, to the first `?` (the query begins), or to a template
    interpolation: one glued to a static segment
    (`/api/prices/popular${limit ? `?limit=${limit}` : ""}`) appends a query
    and contributes nothing, while one that follows a `/` is a dynamic
    segment (`/api/recipes/${id}`) and becomes `*` — the same segment `_norm`
    gives the server's `{id}`. Anything else — a space outside an
    interpolation, an interpolation left open, a literal that runs past the
    line — is unreadable: it yields None, and `impact_closure` names it in
    `unread_client_lines` instead of letting the line look independent.
    """
    match = _CLIENT_START.search(line)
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
            closed = True  # the query begins; `_norm` drops it anyway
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


def impact_closure(repo: Path | str, targets: list[str]) -> dict[str, Any]:
    """Breadth-first closure from `targets` over graph edges and literal
    contract joins; both directions cross the frontend<->backend boundary.

    Propagation is directional to stay bounded: a file always expands its
    own outgoing edges (what it depends on), while consumers (incoming
    edges) are pulled exactly one hop, from seeds and from contract-joined
    files — never transitively. That keeps a shared API client or the app
    composition root from collapsing the whole service into every closure.
    Consumer-of-consumer breadth is co-change history, a separate card."""

    repo = Path(repo).resolve()
    store = active_graph_store_path(repo)
    if not Path(store).is_file():
        raise GraphError(
            f"no graph snapshot at {store}; run `apipe graph build --repo {repo}` first"
        )
    facts = graph_facts(store)
    nodes, raw_edges = facts["nodes"], facts["edges"]

    seeds = _resolve_targets(repo, targets, nodes)
    outgoing, incoming = _file_adjacency(repo, nodes, raw_edges)
    all_joins, unreadable = _route_joins(repo, nodes)

    texts: dict[str, str] = {}

    def text_of(rel: str) -> str:
        """The file's own source, read once. A contract is crossed on the
        text a reader can see, never on a bare-name CALLS edge."""
        if rel not in texts:
            try:
                texts[rel] = (repo / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                texts[rel] = ""
        return texts[rel]

    def uses(rel: str, pair: dict) -> bool:
        return any(_calls_member(text_of(rel), name) for name in pair["members"])

    reached: dict[str, Any] = {seed: None for seed in seeds}
    modes: dict[str, str] = {seed: "seed" for seed in seeds}
    queue = deque((seed, "seed") for seed in seeds)
    crossed: list[dict] = []
    while True:
        while queue:
            current, mode = queue.popleft()
            if mode != "in":  # a pulled consumer is terminal, not a new root
                for other, edge in outgoing.get(current, []):
                    if other not in reached:
                        reached[other] = edge
                        modes[other] = "out"
                        queue.append((other, "out"))
            if mode in {"seed", "join"}:
                # Consumers (one hop, never transitive): for a seed, all of
                # them — "who calls what you changed" is the review question.
                # For a contract-joined API client, only the consumers that
                # literally call an already-crossed member: reaching the
                # client must not drag in every screen that imports it.
                crossed_members = set().union(*(set(p["members"]) for p in crossed), set())
                for other, edge in incoming.get(current, []):
                    if other in reached:
                        continue
                    if mode == "seed" or any(
                        _calls_member(text_of(other), m) for m in crossed_members
                    ):
                        reached[other] = edge
                        modes[other] = "in"
                        queue.append((other, "in"))
        # A contract join is itself an edge. Server side: a route file in
        # scope brings its client, and with it every contract that file
        # declares — one pair per pass would make the answer depend on line
        # order. Client side: a route file comes in only when a file already
        # in scope *calls* the contract's member. The client that declares
        # the member is not evidence for itself (an app's whole api.ts is
        # never one change's blast radius), a consumer reached as 'in' is
        # terminal and never a new root, and a word in a comment is not a
        # call.
        grew = False
        for pair in all_joins:
            if pair in crossed:
                continue
            client, server = pair["client"]["file"], pair["server"]["file"]
            if server in reached and modes.get(server) != "in":
                crossed.append(pair)
                if client not in reached:
                    reached[client] = pair
                    modes[client] = "join"
                    queue.append((client, "join"))
                grew = True
            elif client in reached and server not in reached and (
                client in seeds
                or any(uses(other, pair)
                       for other, _edge in incoming.get(client, [])
                       if modes.get(other) not in {None, "in"})
            ):
                crossed.append(pair)
                reached[server] = pair
                # Land 'out': the route file expands its own slice (router
                # -> service -> domain), never the composition root — that
                # fan-out belongs to whoever changed main.py, not to a screen.
                modes[server] = "out"
                queue.append((server, "out"))
                grew = True
        if not grew:
            break
    contracts_in_scope = [
        pair for pair in all_joins
        if pair in crossed
        or (pair["client"]["file"] in reached and pair["server"]["file"] in reached)
    ]
    contracts_crossed = _crossings(all_joins, reached, incoming, text_of)
    files = sorted(reached)

    return {
        "seeds": sorted(seeds),
        "closure_files": files,
        "frontend_owners": sorted(
            {str(PurePosixPath(f).parent) for f in files
             if PurePosixPath(f).suffix in {".ts", ".tsx", ".js", ".jsx"}
             and not _is_shared(f)}
        ),
        "shared_kernel": [
            {"file": f, "import_edge": _edge_view(reached[f])}
            for f in files if _is_shared(f) and reached.get(f) is not None
        ],
        "contracts_crossed": contracts_crossed,
        "contracts_in_scope": contracts_in_scope,
        "unread_client_lines": [u for u in unreadable if u["file"] in reached],
        "backend_slices": _slices(nodes, files),
        "edges_used": [
            _edge_view(reached[f]) for f in files if reached.get(f) is not None
        ],
        "isolated": files == sorted(set(seeds)) and not contracts_crossed,
        "advisory": ADVISORY,
        "caveat": CAVEAT,
    }


def _crossings(joins: list[dict], reached: dict, incoming: dict, text_of) -> list[dict]:
    """The contracts the closure actually crosses — one entry per join whose
    declared member is called by an in-closure file that reaches the client
    through a graph edge.

    Reaching a route file is not crossing it: a route file in scope brings
    every contract it declares, so its uncalled siblings must not be reported
    as crossed. A name in a comment is not a call, and a file that never
    imports the client cannot be calling its members (`re.search(` is not
    `api.search(`)."""
    out = []
    for pair in joins:
        client = pair["client"]["file"]
        if client not in reached:
            continue
        importers = {f for f, _edge in incoming.get(client, [])}
        member, callers = None, []
        for name in pair["members"]:
            for other in sorted(reached):
                if other == client or other not in importers:
                    continue
                lines = _call_lines(text_of(other), name)
                if lines:
                    member = member or name
                    callers.append({"file": other, "lines": lines})
        if not callers:
            continue
        out.append({
            "route": f"{pair['verb']} {pair['path']}",
            "verb": pair["verb"],
            "path": pair["path"],
            "member": member,
            "client": pair["client"],
            "server": pair["server"],
            "callers": callers,
            "provenance": pair["provenance"],
        })
    return out


def _inside_repo(repo: Path, target: str) -> str | None:
    """The repo-relative POSIX path `target` names, or None if it resolves
    outside `repo` (`..`, an absolute path elsewhere, a symlink out). Decided
    from the path alone, before any file-existence check, so an outside target
    behaves the same whether or not the file exists. `repo` is resolved."""
    try:
        candidate = Path(target)
        if not candidate.is_absolute():
            candidate = repo / candidate
        return candidate.resolve().relative_to(repo).as_posix()
    except (ValueError, OSError, RuntimeError):
        return None


def _resolve_targets(repo: Path, targets: list[str], nodes: list[dict]) -> list[str]:
    files = {n["file"] for n in nodes if n.get("file")}
    by_name: dict[str, list[str]] = {}
    for n in nodes:
        if n.get("file"):
            by_name.setdefault(n["name"], []).append(n["file"])
    seeds: list[str] = []
    for target in targets:
        rel = str(target).replace(str(repo) + "/", "").strip("/")
        inside = _inside_repo(repo, str(target))
        if inside is not None:
            # An absolute path is reported repo-relative; a relative one keeps
            # the form the caller wrote, as it always has.
            if os.path.isabs(str(target)):
                rel = inside
            if rel in files or (repo / rel).is_file():
                seeds.append(rel)
                continue
        node = next((n for n in nodes if n["id"] == target), None)
        if node is not None and node.get("file"):
            seeds.append(node["file"])
            continue
        if by_name.get(rel):
            seeds.extend(sorted(set(by_name[rel])))
            continue
        raise GraphError(
            f"no snapshot match for {target!r}: a missing row is 'no recorded "
            f"match', not absence from source; build with `apipe graph build`"
        )
    return seeds


def _edge_src_file(node_id: str, files: set[str], services: set[str]) -> str | None:
    """Snapshot ids are `<scheme>:<service>/<relpath>[#name]`. Strip the
    scheme, the service prefix the snapshot itself records, and the anchor;
    the remainder must be a snapshot file or it is nothing."""
    after = node_id.split(":", 1)[1] if ":" in node_id else node_id
    after = after.split("#", 1)[0]
    for svc in services:
        if after.startswith(f"{svc}/") and after[len(svc) + 1:] in files:
            return after[len(svc) + 1:]
    return None


def _file_adjacency(repo: Path, nodes: list[dict], edges: list[dict]) -> tuple[dict, dict]:
    """(outgoing, incoming) file-level adjacency. An edge joins two files
    only when its target text names them: a DEPENDS_ON module path resolves
    through the tree, a CALLS name resolves through a unique definition node
    in a module the caller imports. Unresolvable target text stays dangling —
    never connected by a guess."""
    defined: dict[str, set[str]] = {}
    for n in nodes:
        if n["type"] in {"function", "class"} and n.get("file") and not _is_test(n["file"]):
            # A name defined in a test file is not a production call target:
            # `foo(x)` in service.py naming a same-named test helper is a
            # name collision, and following it drags tests — and, through
            # them, the app assembly point and the whole service — into every
            # closure. Tests seeing production code stay valid, below.
            defined.setdefault(n["name"], set()).add(n["file"])
    files = {n["file"] for n in nodes if n.get("file")}
    services = {n["service"] for n in nodes if n.get("service")}
    lang_of: dict[str, str] = {}
    for n in nodes:
        if n.get("file") and n.get("lang"):
            lang_of.setdefault(n["file"], n["lang"])
    modules = _python_module_map(nodes)
    outgoing: dict[str, list] = {}
    incoming: dict[str, list] = {}

    def link(src_file: str, dst_file: str, edge: dict) -> None:
        outgoing.setdefault(src_file, []).append((dst_file, edge))
        incoming.setdefault(dst_file, []).append((src_file, edge))

    imported: dict[str, set[str]] = {}
    calls: list[tuple[str, dict]] = []
    for edge in edges:
        if edge["type"] not in CONNECTIVITY:
            continue
        src = _edge_src_file(edge["src"], files, services)
        if src is None:
            continue
        if edge["type"] == "DEPENDS_ON":
            dst = _module_target(edge["dst"], src, modules, nodes)
            if dst:
                link(src, dst, edge)
                imported.setdefault(src, set()).add(dst)
        else:
            calls.append((src, edge))
    # A call is only a file-level edge when the caller's own import lines
    # name the module the callee lives in, or the callee is a sibling module.
    # `subprocess.run(...)` in one file and `def run()` in an unrelated one
    # are a name collision, not a call: following it walks the closure into
    # an unrelated module, and on from there.
    for src, edge in calls:
        called = edge["dst"].split(".")[-1]
        targets_for_name = defined.get(called, ())
        # A name defined in several files is an unresolved symbol, not
        # evidence that the call reaches every definition, and a name
        # may only link within its language family — `Promise.resolve`
        # in TS is not python's resolve().
        src_family = _lang_family(edge["src"].split(":", 1)[0])
        if src_family and len(targets_for_name) == 1:
            dst = next(iter(targets_for_name))
            declared = (dst in imported.get(src, set())
                        or PurePosixPath(dst).parent == PurePosixPath(src).parent)
            if dst != src and _lang_family(lang_of.get(dst, "")) == src_family and declared:
                link(src, dst, edge)
    return outgoing, incoming


def _lang_family(scheme_or_lang: str) -> str:
    if scheme_or_lang.startswith("py"):
        return "py"
    if scheme_or_lang in {"ts", "tsx", "typescript", "javascript", "js", "jsx"}:
        return "ts"
    return ""


def _python_module_map(nodes: list[dict]) -> dict[str, str]:
    """Dotted module path -> the .py file the snapshot has for it."""
    mapping: dict[str, str] = {}
    for f in sorted({n["file"] for n in nodes if (n.get("file") or "").endswith(".py")}):
        parts = PurePosixPath(f).parts
        root = next((i for i, p in enumerate(parts) if p == "src"), 0)
        dotted = ".".join(parts[root + (1 if parts[root] == "src" else 0):-1])
        if f.endswith("/__init__.py"):
            mapping.setdefault(dotted, f)
        else:
            stem = f[: -len(".py")]
            mapping.setdefault(dotted + ("." if dotted else "") + PurePosixPath(f).stem, f)
    return mapping


def _module_target(dst: str, src_file: str, modules: dict[str, str], nodes: list[dict]) -> str | None:
    """Resolve an import edge's target text to a snapshot file, by the
    importing file's language. Unresolvable stays unresolvable."""
    clean = dst.strip().strip("'\"")
    files = {n["file"] for n in nodes if n.get("file")}
    if PurePosixPath(src_file).suffix == ".py":
        if clean in modules:
            return modules[clean]
        if not clean.startswith("."):
            return None
        base = PurePosixPath(src_file).parent
        for _ in range(len(clean) - len(clean.lstrip(".")) - 1):
            base = base.parent
        stem = "/".join(p for p in (base.as_posix(), clean.lstrip(".")) if p not in ("", "."))
        return next((f for f in (f"{stem}.py", f"{stem}/__init__.py") if f in files), None)
    if clean.startswith("@/"):
        # Bundler path alias (`@/lib/api` -> web/src/lib/api.ts). Resolve by
        # unique match: link only when exactly one snapshot file ends with
        # the aliased path; ambiguity stays dangling, never guessed.
        suffix = clean[2:]
        hits = [
            f for f in files
            if any(f.endswith(f"/{suffix}{ext}") for ext in (".ts", ".tsx", ".js", ".jsx"))
        ]
        return hits[0] if len(hits) == 1 else None
    if not clean.startswith("."):
        return None
    # TS/JS relative specifier: '../lib/api' from 'web/src/screens/x.tsx'.
    parts = PurePosixPath(src_file).parent.parts + PurePosixPath(clean).parts
    stack: list[str] = []
    for part in parts:
        if part == "..":
            stack.pop()
        elif part not in (".", ""):
            stack.append(part)
    resolved = "/".join(stack)
    candidates = (resolved, *(f"{resolved}{ext}" for ext in (".ts", ".tsx", ".js", ".jsx")),
                  *(f"{resolved}/index{ext}" for ext in (".ts", ".tsx")))
    return next((c for c in candidates if c in files), None)


def _route_joins(repo: Path, nodes: list[dict]) -> tuple[list[dict], list[dict]]:
    """(joins, unreadable). `joins` are (verb, path) pairs declared by a client
    line and a server line — the IR v2 route identity, verb plus normalized
    path. `unreadable` names the client lines the reader could not read, with
    the reason (`path`, `verb`, or `member`), so a line that yields no join,
    or a join with nobody to attribute it to, is visible instead of silent.

    The join fails closed: an unreadable path, an unreadable verb (a variable,
    which joins nothing), or no readable member name produces no crossing,
    never a guess."""
    endpoints = _server_endpoints(repo, nodes)
    server_by_id: dict[tuple[str, str], list[dict]] = {}
    for route in endpoints:
        server_by_id.setdefault((route["verb"], _norm(route["mounted"])), []).append(route)
    joins: list[dict] = []
    unreadable: list[dict] = []

    def flag(rel: str, lineno: int, reason: str, line: str) -> None:
        unreadable.append({
            "file": rel, "line": lineno, "reason": reason, "text": line.strip()[:160],
        })

    for rel in sorted({n["file"] for n in nodes
                       if PurePosixPath(n.get("file") or "").suffix in {".ts", ".tsx", ".js", ".jsx"}}):
        try:
            lines = (repo / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for lineno, line in enumerate(lines, start=1):
            if not _CLIENT_START.search(line):
                continue
            path = _client_path(line)
            if path is None:
                flag(rel, lineno, "path", line)
                continue
            verb = _verb_of(lines, lineno)
            if verb is None:
                flag(rel, lineno, "verb", line)
                continue
            members = _member_names(lines, lineno - 1)
            joined = server_by_id.get((verb, _norm(path)), [])
            if joined and not members:
                # The route is declared on both sides, but nothing names the
                # member a caller would use — so no caller can be attributed
                # and the crossing cannot be proven. Named, never silent.
                flag(rel, lineno, "member", line)
            for route in joined:
                joins.append({
                    "verb": verb,
                    "path": route["mounted"],
                    "client": {"file": rel, "line": lineno, "text": line.strip()[:160]},
                    "members": members,
                    "server": {"file": route["file"], "line": route["line"]},
                    "provenance": {
                        "resolved": "declared",
                        "confidence": 1.0,
                        "pass_name": "literal-route-join",
                        "note": "both route strings read literally from source lines, "
                                "verb from the call site; not semantically resolved",
                    },
                })
    return joins, unreadable


def _server_endpoints(repo: Path, nodes: list[dict]) -> list[dict]:
    """Every (verb, mounted path, file, line) the snapshot's python files
    declare; `include_router(prefix=...)` supplies the mount, matched through
    the `import ... as alias` line — both literal text, both with a line."""
    py_files = sorted({n["file"] for n in nodes if (n.get("file") or "").endswith(".py")})
    modules = _python_module_map(nodes)
    module_of = {v: k for k, v in modules.items()}
    routes: list[dict] = []
    prefixes: dict[str, str] = {}
    texts: dict[str, str] = {}
    for rel in py_files:
        try:
            texts[rel] = (repo / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(texts[rel].splitlines(), start=1):
            match = _ROUTE_VERB.search(line)
            if match:
                routes.append({
                    "verb": match.group(1).upper(),
                    "path": match.group(2),
                    "file": rel,
                    "line": lineno,
                })
            mount = _MOUNT.search(line)
            if mount:
                for mod, alias in _ALIAS.findall(texts[rel]):
                    if alias == mount.group(1):
                        target = modules.get(mod)
                        if target:
                            prefixes[target] = mount.group(2)
    for route in routes:
        route["mounted"] = (prefixes.get(route["file"], "") + route["path"]).rstrip("/") or "/"
    return routes


def _calls_member(text: str, name: str) -> bool:
    """Does the file's source call `name` as a member — `.getShopping(`?

    The tie between a changed file and a contract is a call a reader can see,
    not a word: a CALLS edge in this snapshot is always syntactic (its name is
    often an arrow function or a builtin), and a bare word match fires on
    comments and on translated strings like `t("prices.search")`.
    """
    return re.search(rf"\.\s*{re.escape(name)}\s*\(", text) is not None


def _call_lines(text: str, name: str) -> list[int]:
    """The lines `name` is called as a member on, for the crossing entry's
    evidence. Found over the whole text so a call split across lines
    (`api\\n  .member(`) still reports the line the dot sits on."""
    pattern = re.compile(rf"\.\s*{re.escape(name)}\s*\(")
    return sorted({text.count("\n", 0, match.start()) + 1 for match in pattern.finditer(text)})


def _member_names(lines: list[str], index: int) -> list[str]:
    """The declared member name owning route line `lines[index]`: the
    identifier a caller uses (`getShopping: (`, `const x =`, `function x(`).

    A route literal can sit well below its declaration — a parameter type
    that spans lines, a call wrapped onto its own line — so the scan goes
    back to the enclosing declaration rather than one line. An empty list
    means no declaration owns the literal; `_route_joins` names that case
    instead of letting the join look independent.

    ponytail: nearest declaration within `_MEMBER_BACK` lines, same line
    first. A function-typed property written on its own line above the
    literal would shadow the member name; no real client does that."""
    for offset in range(min(index, _MEMBER_BACK - 1) + 1):
        match = _MEMBER_HEAD.match(lines[index - offset])
        if match:
            return [next(g for g in match.groups() if g)]
    return []


def _verb_of(lines: list[str], lineno: int) -> str | None:
    """The call's verb, read off the route line and off the line after it when
    that line *begins* with the method key: a client writes `method: "POST"`
    on the line its route literal opens, and the verb belongs to the call —
    but the next line of the neighbouring member is not this call's verb.

    None when a method key is present but its value is not a literal — a
    variable verb joins nothing, and is named rather than guessed."""
    following = lines[lineno] if lineno < len(lines) else ""
    text = f"{lines[lineno - 1]}\n{following}" if _LEADING_METHOD.match(following) else lines[lineno - 1]
    match = _METHOD.search(text)
    if match:
        return match.group(1).upper()
    return None if "method" in text else "GET"


def _norm(path: str) -> str:
    path = path.split("?")[0]
    return "/".join(
        "*" if seg.startswith(("{", "$")) else seg for seg in path.split("/")
    )


def _slices(nodes: list[dict], closure: list[str]) -> list[dict]:
    """VSA: the slice folder is the owner. The surface lists every snapshot
    file of each touched slice and marks which are in the closure."""
    touched = set()
    for rel in closure:
        parts = PurePosixPath(rel).parts
        if "features" in parts and len(parts) > parts.index("features") + 1:
            touched.add(parts[parts.index("features") + 1])
    if not touched:
        return []
    all_files = sorted({n["file"] for n in nodes if n.get("file")})
    return [
        {
            "slice": name,
            "files": [
                {"file": f, "in_closure": f in set(closure)}
                for f in all_files if f"features/{name}/" in f
            ],
        }
        for name in sorted(touched)
    ]


def _is_shared(rel: str) -> bool:
    return bool(SHARED_DIRS & set(PurePosixPath(rel).parts[:-1]))


def _is_test(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    return "tests" in parts[:-1] or parts[-1].startswith("test_")


def _edge_view(edge: Any) -> dict:
    if isinstance(edge, dict) and "provenance" in edge:  # a contract join
        prov = edge["provenance"]
        return {
            "src": edge["client"]["file"], "dst": edge["server"]["file"],
            "type": "CONTRACT", "route": f"{edge['verb']} {edge['path']}",
            "resolved": prov["resolved"], "confidence": prov["confidence"],
            "pass_name": prov["pass_name"],
            "verified": prov["resolved"] == "semantic",
        }
    return {
        "src": edge["src"], "dst": edge["dst"], "type": edge["type"],
        "resolved": edge["resolved"], "confidence": edge["confidence"],
        "pass_name": edge["pass_name"],
        "verified": edge["resolved"] == "semantic",
    }
