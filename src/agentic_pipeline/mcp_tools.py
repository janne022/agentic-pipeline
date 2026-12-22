"""The read-only apipe MCP server's published tool specs: names, descriptions, schemas.

Data only, no server machinery and no entry-point import, so a library module
(`agent_roles`, `feature_surfaces`) can read the tool names without importing
`mcp_server`. `mcp_server` pairs each spec with its handler by name.
"""

from __future__ import annotations

from typing import Any

from . import decisions as decision_records

MAX_ROWS = 200
MAX_BYTES = 64 * 1024
#: Decision tools default lower: a Claude Code tool result is size-limited and a
#: caller that needs more asks for it with `max_bytes`, up to `MAX_BYTES`.
DECISIONS_DEFAULT_BYTES = 16 * 1024
MIN_BYTES = 1024
#: Consumers are pulled one hop from a seed or contract-joined file, never
#: transitively (see `impact.impact_closure`): the traversal's depth bound.
IMPACT_CONSUMER_HOPS = 1
#: Default characters of decision body text `decisions_get` returns.
BODY_CHARS_DEFAULT = 1500
DEFAULT_CONTROLLER_DB = ".apipe/artifacts/pipeline-v2/controller.db"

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
        "Where a function or class is defined. Same as `apipe graph query "
        "definition SYMBOL --repo REPO`.",
    ),
    (
        "graph_references",
        "Every CALLS/DEPENDS_ON edge touching a symbol: who calls and who depends. "
        "Same as `apipe graph query references SYMBOL --repo REPO`.",
    ),
    (
        "graph_imports",
        "The outgoing DEPENDS_ON edges of a file or symbol node. Same as `apipe "
        "graph query imports NODE --repo REPO`.",
    ),
    (
        "graph_neighbors",
        "Every edge touching a node, both directions. Same as `apipe graph query "
        "neighbors NODE --repo REPO`.",
    ),
)

#: (name, description, input schema), in listing order.
SPECS: tuple[tuple[str, str, dict[str, Any]], ...] = tuple(
    (name, description, _graph_schema(description)) for name, description in _GRAPH_TOOLS
) + (
    (
        "decisions_list",
        "The decision records governing this repository, filtered by status and by "
        "the path prefix the records govern. Same as `apipe decisions list --status "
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
    ),
    (
        "decisions_get",
        "One decision record: identifying fields plus the first body_chars "
        f"(default {BODY_CHARS_DEFAULT}) characters of its body text, so a reader can "
        "act on it without opening the file. A cut is marked (`truncated`, "
        "`omitted_chars`, `hint`). The whole response stays within max_bytes "
        f"(default {DECISIONS_DEFAULT_BYTES}). Same as `apipe decisions get KEY "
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
    ),
    (
        "test_corrections_list",
        "Test-correction requests of a feature that still await an independent decision "
        "(status REQUESTED), from the controller database, read-only. Same as `apipe "
        "controller list-test-corrections --feature F --open`.",
        {
            "type": "object",
            "properties": {
                "repo": _REPO_PROP,
                "feature": {"type": "string", "description": "Feature id, as `apipe controller status` takes it."},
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
    ),
    (
        "graph_impact",
        "Bounded blast-radius closure of changed files or symbols: crossed contracts, "
        "unread client lines, shared kernel, backend slices, closure files, each as a "
        "row with its kind and provenance. Consumers are pulled one hop (`max_depth`). "
        "Same as `apipe impact TARGET... --repo REPO`.",
        {
            "type": "object",
            "properties": {
                "repo": _REPO_PROP,
                "targets": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "minItems": 1,
                    "description": "Changed file paths, node ids or symbol names, as `apipe impact` takes.",
                },
                "max_bytes": _MAX_BYTES_PROP,
            },
            "required": ["repo", "targets"],
            "additionalProperties": False,
        },
    ),
    (
        "graph_orphans",
        "The orphan adjudication queue: files with no inbound reference and no "
        "co-change partner, oldest first. A queue to adjudicate, not dead code. Same "
        "as `apipe graph query orphans --repo REPO`.",
        {
            "type": "object",
            "properties": {"repo": _REPO_PROP, "max_bytes": _MAX_BYTES_PROP},
            "required": ["repo"],
            "additionalProperties": False,
        },
    ),
    (
        "graph_cochange",
        "Measured co-change pair weights from git history, optionally only the pairs "
        "touching one path. Same as `apipe graph query cochange [PATH] --repo REPO`.",
        {
            "type": "object",
            "properties": {
                "repo": _REPO_PROP,
                "path": {"type": "string", "description": "Only pairs that include this path."},
                "max_bytes": _MAX_BYTES_PROP,
            },
            "required": ["repo"],
            "additionalProperties": False,
        },
    ),
    (
        "graph_documentation",
        "The documentation chain and governing decision records of one node, one row "
        "per document and per decision. Same as `apipe graph query documentation NODE "
        "--repo REPO`.",
        {
            "type": "object",
            "properties": {
                "repo": _REPO_PROP,
                "node": {"type": "string", "description": "Node id or file path, as the CLI takes it."},
                "max_bytes": _MAX_BYTES_PROP,
            },
            "required": ["repo"],
            "additionalProperties": False,
        },
    ),
)

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _description, _schema in SPECS)
