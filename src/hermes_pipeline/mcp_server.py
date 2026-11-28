"""hpipe-mcp — the graph and the decision records as MCP tools over stdio.

One concept, two transports: every tool here is the same operation `hpipe`
performs, so a tool that cannot be written as an `hpipe` invocation does not
exist here. Read-only is the point — there is no `decisions_set` and no
`rename`, because a tool that writes the repository is a different risk class
from a tool that reads, and a worker writes records through the CLI so the
write is reviewable.

Transport: MCP's stdio transport is newline-delimited JSON-RPC 2.0 on
stdin/stdout, spoken here on the standard library. The alternative was a
runtime MCP SDK, which is a new dependency this package's supply-chain
cooldown would have to review first; the protocol surface actually used
(`initialize`, `tools/list`, `tools/call`, `ping`, `notifications/*`) is
small enough that stdlib is the smaller diff.

The byte bound covers the whole rendered response, not only its rows: `errors`
(one per unreadable decision file) used to sit outside it, which let
`decisions_get` return 113 KB. `fit_envelope` is the single check, applied to
every `call_tool` result before it is rendered. Decision tools default to
16 KiB; a caller raises `max_bytes` up to 64 KiB.

Bounds (D7.3): every tool declares a row maximum and a UTF-8 byte budget in
`BOUNDS`, and a result that hits either is returned with an explicit
`omitted` marker — never silently shortened, never a partial row presented as
complete. No shipped tool traverses, so a depth bound has nothing to bound
yet; a traversal tool (`graph_trace`, `graph_impact`) must declare one when it
lands. Bounds are enforced on emission, not on the query: the store API
materializes a result set, so a pathological query is bounded on the way out,
not on the way in.

Scope (D7.4): `repo` is required by every tool. A tool that defaulted to the
current directory is how two agents read each other's half without noticing.
"""

from __future__ import annotations

import json
import queue
import sqlite3
import sys
import threading
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Literal, cast

from . import decisions as decision_records
from . import test_correction
from .repo_graph import GraphError, query_graph
from .repo_graph.service import active_graph_store_path

GraphQueryKind = Literal["definition", "references", "imports", "neighbors"]

SERVER_NAME = "hpipe-mcp"
SERVER_VERSION = "0.1.0"
DEFAULT_PROTOCOL_VERSION = "2025-06-18"

#: Tool-name -> documented maximum. `max_rows` counts returned rows (nodes or
#: edges, never a merged mix); `max_bytes` is the UTF-8 size of the returned
#: rows. Both are part of the tool contract and are echoed in every response.
MAX_ROWS = 200
MAX_BYTES = 64 * 1024
#: Decision tools default lower: a Claude Code tool result is size-limited and a
#: caller that needs more asks for it with `max_bytes`, up to `MAX_BYTES`.
DECISIONS_DEFAULT_BYTES = 16 * 1024
MIN_BYTES = 1024
#: Default characters of decision body text `decisions_get` returns.
BODY_CHARS_DEFAULT = 1500

BOUNDS: dict[str, dict[str, int]] = {
    "graph_definition": {"max_rows": MAX_ROWS, "max_bytes": MAX_BYTES},
    "graph_references": {"max_rows": MAX_ROWS, "max_bytes": MAX_BYTES},
    "graph_imports": {"max_rows": MAX_ROWS, "max_bytes": MAX_BYTES},
    "graph_neighbors": {"max_rows": MAX_ROWS, "max_bytes": MAX_BYTES},
    "decisions_list": {"max_rows": MAX_ROWS, "max_bytes": DECISIONS_DEFAULT_BYTES},
    "decisions_get": {"max_rows": 1, "max_bytes": DECISIONS_DEFAULT_BYTES},
    "test_corrections_list": {"max_rows": MAX_ROWS, "max_bytes": MAX_BYTES},
}

#: Tools whose caller may raise `max_bytes` (never above `MAX_BYTES`).
_SIZED_TOOLS = frozenset({"decisions_list", "decisions_get"})

_BODY_FIELDS = ("decision", "why", "rejected_because", "revisit_when")

_CAVEAT = (
    "navigation evidence, not proof: a record states what was decided, not that "
    "the decision still holds for the code you are reading"
)

_REPO_PROP = {
    "type": "string",
    "description": (
        "Required. Repository root the snapshot was built from. There is no "
        "default: a tool that guessed would let two agents read each other's half."
    ),
}
_MAX_BYTES_PROP = {
    "type": "integer",
    "minimum": MIN_BYTES,
    "maximum": MAX_BYTES,
    "description": (
        f"UTF-8 byte limit of the whole response. Default {DECISIONS_DEFAULT_BYTES}; "
        f"values above {MAX_BYTES} are clamped to it."
    ),
}
_SYMBOL_PROP = {
    "type": "string",
    "description": (
        "Symbol name (`greet`) or stable node id (`python:repo/src/app.py#greet`)."
    ),
}


class ToolError(Exception):
    """A refusal the caller can act on: bad scope, no snapshot, unknown key."""


# --------------------------------------------------------------------------
# bounds
# --------------------------------------------------------------------------


def _row_bytes(row: Any) -> int:
    """UTF-8 bytes of one row, not characters: an accented name is not one byte."""
    return len(json.dumps(row, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def bound_rows(
    rows: list[Any],
    *,
    max_rows: int,
    max_bytes: int,
    is_cancelled: Callable[[], bool] | None = None,
) -> tuple[list[Any], int, bool]:
    """Keep whole rows until the row or byte budget would be exceeded.

    Returns the kept rows, the UTF-8 bytes of everything dropped, and whether a
    cancellation stopped the loop. Rows are never split: a partial row would be
    a payload a reader cannot tell from a complete one.
    """
    kept: list[Any] = []
    used = 0
    stop = len(rows)
    cancelled = False
    for index, row in enumerate(rows):
        if is_cancelled is not None and is_cancelled():
            cancelled = True
            stop = index
            break
        size = _row_bytes(row)
        if len(kept) >= max_rows or used + size > max_bytes:
            stop = index
            break
        kept.append(row)
        used += size
    return kept, sum(_row_bytes(row) for row in rows[stop:]), cancelled


def render(envelope: dict[str, Any]) -> str:
    """The one serialization of a response: what goes on the wire, and what the
    byte bound is measured against (indent and envelope included)."""
    return json.dumps(envelope, indent=2, sort_keys=True, ensure_ascii=False)


def _size(envelope: dict[str, Any]) -> int:
    return len(render(envelope).encode("utf-8"))


def fit_envelope(envelope: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    """Make the whole serialized response <= `max_bytes`, cutting whole items.

    Rows are bounded on their compact size before this, but the response also
    carries an indent, the bounds, a caveat and `errors` (one entry per
    unreadable decision file, unbounded). This is the check on the rendered
    response itself: errors are cut to a share of the budget, then rows are
    dropped from the end, each cut reported, never a split item.

    Guarantee: for any `max_bytes >= MIN_BYTES` the result is <= `max_bytes`.
    If the frame alone is still too large (a very long `repo`), a minimal
    envelope is returned (tool, truncated, cancelled, empty results, omitted
    counts, `errors_omitted`, `repo` capped with `repo_truncated`, bounds).
    """
    if _size(envelope) <= max_bytes:
        return envelope
    envelope["truncated"] = True
    omitted = envelope.setdefault("omitted", {"rows": 0, "bytes": 0})
    errors = envelope.get("errors")
    if errors:
        share, kept_errors, used = max_bytes // 4, [], 0
        for entry in errors:
            cost = len(json.dumps(entry, ensure_ascii=False).encode("utf-8")) + 8
            if used + cost > share:
                break
            kept_errors.append(entry)
            used += cost
        dropped = len(errors) - len(kept_errors)
        if kept_errors:
            envelope["errors"] = kept_errors
        else:
            del envelope["errors"]
        envelope["errors_omitted"] = dropped
    results = envelope["results"]
    while results and _size(envelope) > max_bytes:
        row = results.pop()
        if omitted.get("rows") is not None:
            omitted["rows"] += 1
        if omitted.get("bytes") is not None:
            omitted["bytes"] += _row_bytes(row)
        envelope["rows_returned"] = len(results)
    if _size(envelope) > max_bytes:
        # Nothing but the frame is left and it is still over: keep the contract
        # over the detail.
        for name in ("caveat", "errors"):
            envelope.pop(name, None)
    if _size(envelope) > max_bytes:
        # Still over (e.g. a very long `repo`): a fixed-shape envelope whose only
        # free-text fields are capped, so it fits MIN_BYTES for any input.
        envelope = _minimal_envelope(envelope, max_bytes)
    return envelope


_MINIMAL_TEXT_BYTES = 128


def _rendered_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _cap_text(value: Any) -> Any:
    """Cut a string on character boundaries until its rendered JSON fits."""
    if not isinstance(value, str) or _rendered_bytes(value) <= _MINIMAL_TEXT_BYTES:
        return value
    lo, hi = 0, len(value)
    while lo < hi:  # largest prefix whose rendering (with marker) fits
        mid = (lo + hi + 1) // 2
        if _rendered_bytes(value[:mid] + "...") <= _MINIMAL_TEXT_BYTES:
            lo = mid
        else:
            hi = mid - 1
    return value[:lo] + "..."


def _minimal_envelope(envelope: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    omitted = envelope.get("omitted")
    omitted = omitted if isinstance(omitted, dict) else {}
    minimal: dict[str, Any] = {
        "tool": _cap_text(envelope.get("tool")),
        "truncated": True,
        "cancelled": bool(envelope.get("cancelled", False)),
        "results": [],
        "rows_returned": 0,
        "omitted": {"rows": omitted.get("rows"), "bytes": omitted.get("bytes")},
    }
    if "errors_omitted" in envelope:
        minimal["errors_omitted"] = envelope["errors_omitted"]
    if "repo" in envelope:
        repo = envelope["repo"]
        minimal["repo"] = _cap_text(repo)
        if minimal["repo"] != repo:
            minimal["repo_truncated"] = True
    if minimal["tool"] != envelope.get("tool"):
        minimal["tool_truncated"] = True
    if "bounds" in envelope:
        minimal["bounds"] = envelope["bounds"]
    # Belt: whatever the inputs, the bound holds.
    for name in ("repo", "tool", "bounds"):
        if _size(minimal) <= max_bytes:
            break
        minimal.pop(name, None)
    return minimal


def _resolve_max_bytes(name: str, arguments: dict[str, Any]) -> int:
    default = BOUNDS[name]["max_bytes"]
    if name not in _SIZED_TOOLS or arguments.get("max_bytes") is None:
        return default
    value = arguments["max_bytes"]
    if isinstance(value, bool) or not isinstance(value, int) or value < MIN_BYTES:
        raise ToolError(f"max_bytes must be an integer >= {MIN_BYTES} (got {value!r})")
    return min(value, MAX_BYTES)


# --------------------------------------------------------------------------
# scope and tool bodies
# --------------------------------------------------------------------------


def _require_repo(arguments: dict[str, Any]) -> Path:
    repo = arguments.get("repo")
    if not isinstance(repo, str) or not repo.strip():
        raise ToolError(
            "repo is required: every tool is scoped to one checkout and this one "
            "refuses to default to the current directory. Pass the repository root "
            "the snapshot was built from."
        )
    path = Path(repo).expanduser()
    if not path.is_dir():
        raise ToolError(f"repo does not exist or is not a directory: {repo}")
    return path.resolve()


def _require_text(arguments: dict[str, Any], name: str, repo: Path) -> str:
    value = arguments.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ToolError(
            f"{name} is required (string): pass the value the equivalent `hpipe` "
            f"call takes. Scope: {repo}"
        )
    return value.strip()


def _require_snapshot(repo: Path) -> Path:
    store = active_graph_store_path(repo)
    if not store.is_file():
        raise ToolError(
            f"no snapshot for {repo}: this surface reads snapshots, it never builds "
            f"one. Run `hpipe graph build --repo {repo}` first."
        )
    return store


def _graph_handler(kind: str) -> Callable[..., tuple[list[Any], bool, list[str] | None]]:
    def handler(arguments: dict[str, Any], is_cancelled: Callable[[], bool]):
        repo = _require_repo(arguments)
        symbol = _require_text(arguments, "symbol", repo)
        if is_cancelled():
            return [], True, None
        query_kind = cast("GraphQueryKind", kind)
        return query_graph(_require_snapshot(repo), query_kind, symbol), False, None

    return handler


def _decisions_list_handler(arguments: dict[str, Any], is_cancelled: Callable[[], bool]):
    repo = _require_repo(arguments)
    records, errors = decision_records.load_decisions(repo)
    records = decision_records.filter_records(
        records,
        status=arguments.get("status") or None,
        scope=arguments.get("scope") or None,
    )
    return [record.to_json() for record in records], False, list(errors) or None


def _decisions_get_handler(arguments: dict[str, Any], is_cancelled: Callable[[], bool]):
    repo = _require_repo(arguments)
    key = _require_text(arguments, "key", repo)
    records, errors = decision_records.load_decisions(repo)
    match = next((record for record in records if record.key == key), None)
    if match is None:
        raise ToolError(
            f"unknown decision key: {key} ({len(records)} record(s) found; "
            f"run `hpipe decisions list`)"
        )
    max_bytes = _resolve_max_bytes("decisions_get", arguments)
    chars = arguments.get("body_chars")
    if chars is None:
        chars = BODY_CHARS_DEFAULT
    if isinstance(chars, bool) or not isinstance(chars, int) or chars < 0:
        raise ToolError(f"body_chars must be a non-negative integer (got {chars!r})")
    # Never ask for more text than the byte budget could carry.
    return [_trim_record(match.to_json(), min(chars, max_bytes // 4))], False, list(errors) or None


DEFAULT_CONTROLLER_DB = ".hermes/artifacts/pipeline-v2/controller.db"


def _controller_db(arguments: dict[str, Any], repo: Path) -> Path:
    """The controller database to read: the repo's default, or `db` if it stays inside the repo."""
    given = arguments.get("db")
    if given is not None and (not isinstance(given, str) or not given.strip()):
        raise ToolError(f"db must be a path string (got {given!r})")
    path = (repo / DEFAULT_CONTROLLER_DB) if given is None else (repo / Path(given.strip()))
    path = path.resolve()  # an absolute `db` replaces `repo` in the join, so the check below sees it
    if repo != path and repo not in path.parents:
        raise ToolError(f"db must be inside the repo scope {repo}")
    if not path.is_file():
        raise ToolError(f"no controller database at {path}: pass `db` (relative to repo) or run `hpipe controller` first")
    return path


def _test_corrections_handler(arguments: dict[str, Any], is_cancelled: Callable[[], bool]):
    repo = _require_repo(arguments)
    feature = _require_text(arguments, "feature", repo)
    db = _controller_db(arguments, repo)
    try:
        # mode=ro: this tool can neither create nor change a controller database.
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            if conn.execute("SELECT 1 FROM features WHERE feature_id = ?", (feature,)).fetchone() is None:
                raise ToolError(f"unknown feature: {feature}")
            rows = test_correction.list_corrections(conn, feature, open_only=True)
    except sqlite3.Error as exc:
        raise ToolError(f"{db} is not a readable controller database: {exc}") from exc
    return rows, False, None


def _trim_record(row: dict[str, Any], budget: int) -> dict[str, Any]:
    """Cut body sections to `budget` characters in all, marking every cut.

    Identifying fields are never cut. A section is cut as text with an explicit
    marker, so the JSON stays whole and a reader can see it is partial.
    """
    cut: dict[str, int] = {}
    omitted_bytes = 0
    for name in _BODY_FIELDS:
        text = row.get(name) or ""
        if len(text) <= budget:
            budget -= len(text)
            continue
        dropped = text[budget:]
        omitted_bytes += len(dropped.encode("utf-8"))
        cut[name] = len(dropped)
        row[name] = text[:budget] + f"\n[... truncated, {len(dropped)} more characters]"
        budget = 0
    if cut:
        row["truncated"] = True
        row["omitted_chars"] = cut
        row["omitted_bytes"] = omitted_bytes
        row["hint"] = (
            "body cut: pass body_chars (characters of body text) together with "
            f"max_bytes (up to {MAX_BYTES}) to read more, or open `path`"
        )
    return row


def _list_caveat(_arguments: dict[str, Any]) -> str:
    return _CAVEAT


def _get_caveat(arguments: dict[str, Any]) -> str:
    key = str(arguments.get("key") or "KEY")
    return f"{_CAVEAT}; read the record itself with `hpipe decisions get {key}`"


def _graph_schema(description: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"repo": _REPO_PROP, "symbol": _SYMBOL_PROP},
        "required": ["repo", "symbol"],
        "additionalProperties": False,
        "description": description,
    }


_GRAPH_TOOLS: tuple[tuple[str, str], ...] = (
    (
        "graph_definition",
        "Where a function or class is defined. Same as `hpipe graph query "
        "definition SYMBOL --repo REPO`.",
    ),
    (
        "graph_references",
        "Every CALLS/DEPENDS_ON edge touching a symbol: who calls and who depends. "
        "Same as `hpipe graph query references SYMBOL --repo REPO`.",
    ),
    (
        "graph_imports",
        "The outgoing DEPENDS_ON edges of a file or symbol node. Same as `hpipe "
        "graph query imports NODE --repo REPO`.",
    ),
    (
        "graph_neighbors",
        "Every edge touching a node, both directions. Same as `hpipe graph query "
        "neighbors NODE --repo REPO`.",
    ),
)

_TABLE: tuple[tuple[str, str, dict[str, Any], Callable, Callable], ...] = tuple(
    (name, description, _graph_schema(description), _graph_handler(name[len("graph_"):]), _list_caveat)
    for name, description in _GRAPH_TOOLS
) + (
    (
        "decisions_list",
        "The decision records governing this repository, filtered by status and by "
        "the path prefix the records govern. Same as `hpipe decisions list --status "
        "STATUS --scope PREFIX --json --repo REPO`.",
        {
            "type": "object",
            "properties": {
                "repo": _REPO_PROP,
                "status": {
                    "type": "string",
                    "enum": list(decision_records.STATUSES),
                    "description": "Only records with this status.",
                },
                "scope": {
                    "type": "string",
                    "description": (
                        "Only records whose scope governs this path prefix — the "
                        "CLI's --scope filter, not the repository scope."
                    ),
                },
                "max_bytes": _MAX_BYTES_PROP,
            },
            "required": ["repo"],
            "additionalProperties": False,
        },
        _decisions_list_handler,
        _list_caveat,
    ),
    (
        "decisions_get",
        "One decision record: identifying fields plus the first body_chars "
        f"(default {BODY_CHARS_DEFAULT}) characters of its body text, so a reader can "
        "act on it without opening the file. A cut is marked (`truncated`, "
        "`omitted_chars`, `hint`). The whole response stays within max_bytes "
        f"(default {DECISIONS_DEFAULT_BYTES}). Same as `hpipe decisions get KEY "
        "--repo REPO --json`, bounded.",
        {
            "type": "object",
            "properties": {
                "repo": _REPO_PROP,
                "key": {
                    "type": "string",
                    "description": "Decision key (kebab-case), as `decisions_list` reports it.",
                },
                "body_chars": {
                    "type": "integer",
                    "minimum": 0,
                    "description": (
                        "Characters of body text (decision, why, rejected_because, "
                        f"revisit_when) to return. Default {BODY_CHARS_DEFAULT}; "
                        "also limited by max_bytes."
                    ),
                },
                "max_bytes": _MAX_BYTES_PROP,
            },
            "required": ["repo", "key"],
            "additionalProperties": False,
        },
        _decisions_get_handler,
        _get_caveat,
    ),
    (
        "test_corrections_list",
        "Test-correction requests of a feature that still await an independent decision "
        "(status REQUESTED), from the controller database, read-only. Same as `hpipe "
        "controller list-test-corrections --feature F --open`.",
        {
            "type": "object",
            "properties": {
                "repo": _REPO_PROP,
                "feature": {"type": "string", "description": "Feature id, as `hpipe controller status` takes it."},
                "db": {
                    "type": "string",
                    "description": (
                        f"Controller database, relative to repo, inside it. Default {DEFAULT_CONTROLLER_DB}."
                    ),
                },
            },
            "required": ["repo", "feature"],
            "additionalProperties": False,
        },
        _test_corrections_handler,
        lambda _arguments: "requester and approver names are not authenticated (owner decision D1)",
    ),
)

#: The published surface, in listing order. Additive-only within a minor
#: `SERVER_VERSION`: see "MCP tools" in the README for the versioning rule.
TOOLS: tuple[dict[str, Any], ...] = tuple(
    {"name": name, "description": description, "inputSchema": schema}
    for name, description, schema, _handler, _caveat in _TABLE
)

_SPECS: dict[str, tuple[Callable, dict[str, int], Callable]] = {
    name: (handler, BOUNDS[name], caveat)
    for name, _description, _schema, handler, caveat in _TABLE
}


# --------------------------------------------------------------------------
# the tool call, transport-free so it is callable from a test
# --------------------------------------------------------------------------


def _envelope(
    tool: str,
    repo: str,
    kept: list[Any],
    bounds: dict[str, int],
    *,
    truncated: bool,
    cancelled: bool,
    omitted: dict[str, int | None],
    caveat: str | None,
    errors: list[str] | None,
) -> dict[str, Any]:
    envelope: dict[str, Any] = {
        "tool": tool,
        "repo": repo,
        "bounds": dict(bounds),
        "rows_returned": len(kept),
        "truncated": truncated,
        "cancelled": cancelled,
        "omitted": omitted,
    }
    if caveat is not None:
        envelope["caveat"] = caveat
    if errors:
        envelope["errors"] = errors
    envelope["results"] = kept
    return envelope


def call_tool(
    name: str,
    arguments: dict[str, Any] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Run one tool and return its bounded envelope. Raises `ToolError` to refuse."""
    spec = _SPECS.get(name)
    if spec is None:
        raise ToolError(f"unknown tool: {name}")
    handler, bounds, caveat = spec
    arguments = arguments or {}
    bounds = {**bounds, "max_bytes": _resolve_max_bytes(name, arguments)}
    check = is_cancelled or (lambda: False)
    repo = _require_repo(arguments)

    if check():
        return fit_envelope(
            _envelope(name, str(repo), [], bounds, truncated=True, cancelled=True,
                      omitted={"rows": None, "bytes": None}, caveat=caveat(arguments),
                      errors=None),
            bounds["max_bytes"])

    rows, cancelled, errors = handler(arguments, check)
    if cancelled:
        # Stopped before the rows were in hand, so there is no count to report.
        return fit_envelope(
            _envelope(name, str(repo), [], bounds, truncated=True, cancelled=True,
                      omitted={"rows": None, "bytes": None}, caveat=caveat(arguments),
                      errors=errors),
            bounds["max_bytes"])

    kept, omitted_bytes, cancelled = bound_rows(
        rows, max_rows=bounds["max_rows"], max_bytes=bounds["max_bytes"], is_cancelled=check
    )
    # A row a handler cut itself (decisions_get body text) is partial output too.
    cut_bytes = sum(row.get("omitted_bytes", 0) for row in kept if isinstance(row, dict))
    cut = any(isinstance(row, dict) and row.get("truncated") for row in kept)
    omitted: dict[str, int | None] = {
        "rows": len(rows) - len(kept), "bytes": omitted_bytes + cut_bytes
    }
    return fit_envelope(
        _envelope(
            name, str(repo), kept, bounds,
            truncated=bool(omitted["rows"]) or cancelled or cut,
            cancelled=cancelled, omitted=omitted, caveat=caveat(arguments), errors=errors,
        ),
        bounds["max_bytes"],
    )


# --------------------------------------------------------------------------
# stdio transport
# --------------------------------------------------------------------------


class _Inbox:
    """stdin frames, parsed on a reader thread.

    The reader thread is what makes cancellation possible: a `tools/call` is
    running on the main thread, so nothing else is reading stdin, and only a
    second thread can see the `notifications/cancelled` that arrives while the
    row loop is still emitting.
    """

    def __init__(self, stream) -> None:
        self._stream = stream
        self._frames: queue.Queue = queue.Queue()
        self._deferred: list[dict[str, Any]] = []

    def start(self) -> None:
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self._stream:
            line = line.strip()
            if not line:
                continue
            try:
                self._frames.put(json.loads(line))
            except ValueError:
                self._frames.put({
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "parse error"},
                })
        self._frames.put(None)

    def get(self) -> dict[str, Any] | None:
        if self._deferred:
            return self._deferred.pop(0)
        return self._frames.get()

    def cancellation(self, request_id: Any) -> Callable[[], bool]:
        """A poll for this request's cancellation, draining frames while polling.

        A frame that is not this request's cancellation is deferred, never
        dropped: the next `get()` must still see it in order.
        """
        def is_cancelled() -> bool:
            while True:
                message = self._frames.get_nowait() if not self._frames.empty() else None
                if message is None:
                    return False
                if _is_cancellation_of(message, request_id):
                    return True
                self._deferred.append(message)

        return is_cancelled


def _is_cancellation_of(message: Any, request_id: Any) -> bool:
    if not isinstance(message, dict) or message.get("method") != "notifications/cancelled":
        return False
    return (message.get("params") or {}).get("requestId") == request_id


def _send(message: dict[str, Any]) -> None:
    # stdout carries frames and nothing else: a stray print corrupts the stream.
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _content(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _initialize(params: dict[str, Any]) -> dict[str, Any]:
    requested = params.get("protocolVersion")
    return {
        # Echo the client's revision when it names one: this server implements
        # the stable core of the handshake and nothing version-specific.
        "protocolVersion": requested if isinstance(requested, str) and requested
        else DEFAULT_PROTOCOL_VERSION,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
    }


def _tools_call(params: dict[str, Any], is_cancelled: Callable[[], bool]) -> dict[str, Any]:
    name = str(params.get("name") or "")
    try:
        envelope = call_tool(name, params.get("arguments") or {}, is_cancelled=is_cancelled)
    except ToolError as exc:
        return _content(str(exc), is_error=True)
    except (GraphError, OSError, ValueError) as exc:
        return _content(f"{name} failed: {exc}", is_error=True)
    return _content(render(envelope))


def main() -> int:
    """Serve the tool surface on stdio until stdin closes."""
    inbox = _Inbox(sys.stdin)
    inbox.start()
    while True:
        message = inbox.get()
        if message is None:
            return 0
        if "method" not in message:
            _send(message)  # a reader-thread parse error, already shaped
            continue
        request_id = message.get("id")
        method = message.get("method")
        if request_id is None:
            continue  # notifications are never answered
        if method == "initialize":
            _send(_result(request_id, _initialize(message.get("params") or {})))
        elif method == "tools/list":
            _send(_result(request_id, {"tools": list(TOOLS)}))
        elif method == "tools/call":
            _send(_result(
                request_id,
                _tools_call(message.get("params") or {}, inbox.cancellation(request_id)),
            ))
        elif method == "ping":
            _send(_result(request_id, {}))
        else:
            _send({
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32601, "message": f"method not found: {method}"},
            })


if __name__ == "__main__":
    raise SystemExit(main())
