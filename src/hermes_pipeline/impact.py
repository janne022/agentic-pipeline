"""impact — bounded blast-radius closure for a changed file or symbol.

Answers one question mechanically: given what changed, what is the review
surface? The trace runs frontend ownership -> the API contract -> the owning
backend slice, over the snapshot `hpipe graph build` already wrote. Nothing
here guesses: graph edges carry their provenance, and the frontend<->backend
crossing is a literal join — the route text is read from the source line on
both sides with the IR v2 route-identity rule (`route:<VERB> <path>`): GET
only when the call states no method key, `?` when a method key exists but is
unreadable, and `?` joins nothing.

Two rules from repo-graph carry over verbatim: a low-provenance edge is
labeled, never presented as certain, and a missing edge is never presented
as independence — every payload ships the caveat. The result is advisory
input at review start, not a gate.
"""

from __future__ import annotations

from collections import deque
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
_CLIENT_PATH = re.compile(r"""['"`](/[^\s'"`]*)['"`]""")


def impact_closure(repo: Path | str, targets: list[str]) -> dict[str, Any]:
    """Breadth-first closure from `targets` over graph edges and literal
    contract joins; both directions cross the frontend<->backend boundary."""

    repo = Path(repo).resolve()
    store = active_graph_store_path(repo)
    if not Path(store).is_file():
        raise GraphError(
            f"no graph snapshot at {store}; run `hpipe graph build --repo {repo}` first"
        )
    facts = graph_facts(store)
    nodes, raw_edges = facts["nodes"], facts["edges"]

    seeds = _resolve_targets(repo, targets, nodes)
    adjacency = _file_adjacency(repo, nodes, raw_edges)
    all_joins = _route_joins(repo, nodes)

    # reached: file -> the adjacency entry that pulled it in (None for seeds)
    reached: dict[str, Any] = {seed: None for seed in seeds}
    queue = deque(seeds)
    while True:
        while queue:
            current = queue.popleft()
            for other, edge in adjacency.get(current, []):
                if other not in reached:
                    reached[other] = edge
                    queue.append(other)
        # A contract join is itself an edge: a crossed file pulls in the
        # other side, and the BFS continues from wherever the join landed.
        grew = False
        for pair in all_joins:
            client, server = pair["client"]["file"], pair["server"]["file"]
            if client in reached and server not in reached:
                reached[server] = pair
                queue.append(server)
                grew = True
            elif server in reached and client not in reached:
                reached[client] = pair
                queue.append(client)
                grew = True
        if not grew:
            break
    contracts = [pair for pair in all_joins
                 if pair["client"]["file"] in reached or pair["server"]["file"] in reached]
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
        "contracts": contracts,
        "backend_slices": _slices(nodes, files),
        "edges_used": [
            _edge_view(reached[f]) for f in files if reached.get(f) is not None
        ],
        "isolated": files == sorted(set(seeds)) and not contracts,
        "advisory": ADVISORY,
        "caveat": CAVEAT,
    }


def _resolve_targets(repo: Path, targets: list[str], nodes: list[dict]) -> list[str]:
    files = {n["file"] for n in nodes if n.get("file")}
    by_name: dict[str, list[str]] = {}
    for n in nodes:
        if n.get("file"):
            by_name.setdefault(n["name"], []).append(n["file"])
    seeds: list[str] = []
    for target in targets:
        rel = str(target).replace(str(repo) + "/", "").strip("/")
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
            f"match', not absence from source; build with `hpipe graph build`"
        )
    return seeds


def _file_adjacency(repo: Path, nodes: list[dict], edges: list[dict]) -> dict[str, list]:
    """File-level adjacency. An edge joins two files only when its target
    text names them: a DEPENDS_ON module path resolves through the tree, a
    CALLS name resolves through a definition node. Unresolvable target text
    stays dangling — never connected by a guess."""
    defined: dict[str, set[str]] = {}
    for n in nodes:
        if n["type"] in {"function", "class"} and n.get("file"):
            defined.setdefault(n["name"], set()).add(n["file"])
    files = {n["file"] for n in nodes if n.get("file")}
    services = {n["service"] for n in nodes if n.get("service")}
    modules = _python_module_map(nodes)
    adjacency: dict[str, list] = {}

    def file_from_id(node_id: str) -> str | None:
        """Snapshot ids are `<scheme>:<service>/<relpath>[#name]`. Strip the
        scheme, the service prefix the snapshot itself records, and the
        anchor; the remainder must be a snapshot file or it is nothing."""
        after = node_id.split(":", 1)[1] if ":" in node_id else node_id
        after = after.split("#", 1)[0]
        for svc in services:
            if after.startswith(f"{svc}/") and after[len(svc) + 1:] in files:
                return after[len(svc) + 1:]
        return None

    def link(src_file: str, dst_file: str, edge: dict) -> None:
        adjacency.setdefault(src_file, []).append((dst_file, edge))
        adjacency.setdefault(dst_file, []).append((src_file, edge))

    for edge in edges:
        if edge["type"] not in CONNECTIVITY:
            continue
        src = file_from_id(edge["src"])
        if src is None:
            continue
        if edge["type"] == "DEPENDS_ON":
            dst = _module_target(edge["dst"], src, modules, nodes)
            if dst:
                link(src, dst, edge)
        else:
            called = edge["dst"].split(".")[-1]
            for dst in sorted(defined.get(called, ())):
                if dst != src:
                    link(src, dst, edge)
    return adjacency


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


def _route_joins(repo: Path, nodes: list[dict]) -> list[dict]:
    """(verb, path) pairs declared by a client line and a server line. The
    join is the IR v2 route identity — verb plus normalized path — and it
    fails closed: an unreadable client verb is '?', which joins nothing."""
    endpoints = _server_endpoints(repo, nodes)
    server_by_id: dict[tuple[str, str], list[dict]] = {}
    for route in endpoints:
        server_by_id.setdefault((route["verb"], _norm(route["mounted"])), []).append(route)
    joins = []
    for rel in sorted({n["file"] for n in nodes
                       if PurePosixPath(n.get("file") or "").suffix in {".ts", ".tsx", ".js", ".jsx"}}):
        try:
            lines = (repo / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for lineno, line in enumerate(lines, start=1):
            path = _CLIENT_PATH.search(line)
            if not path:
                continue
            verb_match = _METHOD.search(line)
            verb = (verb_match.group(1).upper() if verb_match
                    else ("?" if "method" in line else "GET"))
            for route in server_by_id.get((verb, _norm(path.group(1))), []):
                joins.append({
                    "verb": verb,
                    "path": route["mounted"],
                    "client": {"file": rel, "line": lineno, "text": line.strip()[:160]},
                    "server": {"file": route["file"], "line": route["line"]},
                    "provenance": {
                        "resolved": "declared",
                        "confidence": 1.0,
                        "pass_name": "literal-route-join",
                        "note": "both route strings read literally from source lines, "
                                "verb from the call site; not semantically resolved",
                    },
                })
    return joins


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


def _edge_view(edge: Any) -> dict:
    if isinstance(edge, dict) and "provenance" in edge:  # a contract join
        prov = edge["provenance"]
        return {
            "src": edge["client"]["file"], "dst": edge["server"]["file"],
            "type": "CONTRACT", "route": f"{edge['verb']} {edge['path']}",
            "resolved": prov["resolved"], "confidence": prov["confidence"],
            "pass_name": prov["pass_name"], "verified": True,
        }
    return {
        "src": edge["src"], "dst": edge["dst"], "type": edge["type"],
        "resolved": edge["resolved"], "confidence": edge["confidence"],
        "pass_name": edge["pass_name"], "verified": edge["resolved"] != "syntactic",
    }
