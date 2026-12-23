"""Canonical agent roles: one manifest, rendered into `.claude/agents/<role>.md`.

`agent_roles_data/manifest.json` is the source of truth for the six required
roles; `agent_roles_data/<role>.md` holds each role's instruction body. The
renderer fails closed: a missing role, an unknown access value, a tool outside
the known vocabulary, a read-only role holding a write tool, or a delegating
role is refused rather than rendered.

`model_binding` is deliberately empty here. It will name a stage/role key of
the model-routing policy (#145); model names do not belong in this manifest.
`claude_model` is only the Claude Code frontmatter value the checked-in files
already carry (`inherit` or an alias).

One role (the planner) may carry an optional `main_session` entry
(`{"tools": [...], "delegates_to": [...]}`): Claude Code starts every session as
that role, so its rendered `tools:` line also gets those tools and an
`Agent(...)` allow-list. Its own `tools`/`access` stay read-only, which is what
headless runs use. No delegation tool is ever listed in `tools`.

`designer` is an optional role: it is in the manifest but is rendered only on
request (`render_all(optional=True)`, used by `apipe install claude --design`).
Other agents outside the required set (`impeccable-*`) are never read, written
or flagged by the renderer.

Usage:
    python -m agentic_pipeline.agent_roles          # write .claude/agents
    python -m agentic_pipeline.agent_roles --check  # exit 1 if out of date
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from agentic_pipeline.role_names import OPTIONAL_ROLES, REQUIRED_ROLES, is_added_role_name

DATA = Path(__file__).resolve().parent / "agent_roles_data"
ACCESS_VALUES = ("read-only", "write")
WRITE_TOOLS = frozenset({"Write", "Edit", "NotebookEdit", "MultiEdit"})
DELEGATE_TOOLS = frozenset({"Task", "Agent"})
READ_TOOLS = frozenset({"Read", "Grep", "Glob", "WebFetch", "WebSearch", "Bash"})
DEV_TOOL_PREFIX = "dev:"  # manifest shorthand for the apipe-dev MCP tools
CLAUDE_DEV_PREFIX = "mcp__apipe-dev__"
APIPE_TOOL_PREFIX = "apipe:"  # manifest shorthand for the read-only apipe MCP tools
APIPE_ALL = "apipe:*"  # expands to every tool mcp_server.TOOLS publishes
CLAUDE_APIPE_PREFIX = "mcp__apipe__"
# manifest shorthand -> Claude Code MCP tool name prefix
MCP_TOOL_PREFIXES = {
    DEV_TOOL_PREFIX: CLAUDE_DEV_PREFIX,
    "penpot:": "mcp__penpot__",
    APIPE_TOOL_PREFIX: CLAUDE_APIPE_PREFIX,
    "browser:": "mcp__Claude_Browser__",  # g0:allow:secrets #311 tool name, not a secret
}
BUILTIN_DELEGATES = frozenset({"Explore", "Plan", "claude-code-guide", "web-fetch"})
_MCP_SUFFIX = re.compile(r"[A-Za-z0-9_]+")
ROLE_KEYS = frozenset(
    {"name", "purpose", "description", "access", "tools", "may_delegate",
     "outputs", "model_binding", "claude_model"}
)


class RoleError(ValueError):
    """The manifest cannot be rendered safely."""


def _mcp_split(tool: str) -> tuple[str, str] | None:
    """Return (claude prefix, suffix) for a valid manifest MCP shorthand."""
    for short, full in MCP_TOOL_PREFIXES.items():
        if tool.startswith(short):
            suffix = tool[len(short):]
            if _MCP_SUFFIX.fullmatch(suffix):
                return full, suffix
    return None


def is_mcp_tool(tool: str) -> bool:
    """True for a manifest MCP shorthand (`dev:`, `penpot:`, `browser:`)."""
    return _mcp_split(tool) is not None


def _known_tool(tool: str) -> bool:
    return tool in WRITE_TOOLS or tool in READ_TOOLS or is_mcp_tool(tool)


def apipe_tool_names() -> list[str]:
    """Every tool the read-only apipe MCP server publishes: the one source of truth."""
    from .mcp_tools import TOOL_NAMES

    return list(TOOL_NAMES)


def _expand_apipe(tools: list[Any]) -> list[Any]:
    """Replace the `apipe:*` shorthand with one `apipe:<tool>` per published tool."""
    out: list[Any] = []
    for tool in tools:
        if tool == APIPE_ALL:
            out += [APIPE_TOOL_PREFIX + n for n in apipe_tool_names()
                    if APIPE_TOOL_PREFIX + n not in tools]
        else:
            out.append(tool)
    return out


def load_manifest(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Return the validated roles by name, or raise RoleError."""
    source = path or DATA / "manifest.json"
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RoleError(f"cannot read manifest {source}: {exc}") from exc
    entries = raw.get("roles") if isinstance(raw, dict) else None
    if not isinstance(entries, list):
        raise RoleError("manifest has no 'roles' list")
    roles: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise RoleError("role entry without a string 'name'")
        name = entry["name"]
        if name in roles:
            raise RoleError(f"duplicate role {name!r}")
        if isinstance(entry.get("tools"), list):
            entry = {**entry, "tools": _expand_apipe(entry["tools"])}
        _validate(name, entry)
        roles[name] = entry
    missing = [r for r in REQUIRED_ROLES if r not in roles]
    if missing:
        raise RoleError(f"missing required role(s): {', '.join(missing)}")
    holders = [n for n, r in roles.items() if "main_session" in r]
    if len(holders) > 1:
        raise RoleError(f"main_session: at most one role may carry it, found {holders}")
    for n in holders:
        _validate_delegates(n, roles[n]["main_session"], set(roles))
    return roles


def _validate_main_session(name: str, spec: Any) -> None:
    if (not isinstance(spec, dict) or set(spec) != {"tools", "delegates_to"}
            or not all(isinstance(spec[k], list) and spec[k]
                       and all(isinstance(i, str) for i in spec[k])
                       for k in ("tools", "delegates_to"))):
        raise RoleError(f"{name}: main_session must be {{tools, delegates_to}}, "
                        "each a non-empty list of strings")
    for tool in spec["tools"]:
        if (not _known_tool(tool) or tool in DELEGATE_TOOLS
                or "," in tool or "\n" in tool):
            raise RoleError(f"{name}: main_session tool {tool!r} cannot be represented")


def _validate_delegates(name: str, spec: dict[str, Any], names: set[str]) -> None:
    for target in spec["delegates_to"]:
        ok = (target in names or target in BUILTIN_DELEGATES
              or (target.startswith("impeccable-") and re.fullmatch(r"[a-z0-9-]+", target)))
        if not ok or target == name or target == "general-purpose" \
                or re.search(r"[,\s]", target):
            raise RoleError(f"{name}: main_session delegates_to {target!r} is not allowed")


def _validate(name: str, role: dict[str, Any]) -> None:
    if "main_session" in role:
        _validate_main_session(name, role["main_session"])
    unknown = set(role) - ROLE_KEYS - {"main_session"}
    absent = ROLE_KEYS - set(role)
    if unknown or absent:
        raise RoleError(f"{name}: unexpected keys {sorted(unknown)} / missing {sorted(absent)}")
    if role["access"] not in ACCESS_VALUES:
        raise RoleError(f"{name}: access {role['access']!r} is not one of {ACCESS_VALUES}")
    tools = role["tools"]
    if not isinstance(tools, list) or not tools or not all(isinstance(t, str) for t in tools):
        raise RoleError(f"{name}: tools must be a non-empty list of strings")
    for tool in tools:
        if not _known_tool(tool):
            raise RoleError(f"{name}: tool {tool!r} cannot be represented")
        if "," in tool or "\n" in tool:
            raise RoleError(f"{name}: tool {tool!r} cannot be represented")
    if role["may_delegate"] is not False:
        raise RoleError(f"{name}: may_delegate must be false")
    if DELEGATE_TOOLS & set(tools):
        raise RoleError(f"{name}: delegation tool granted")
    if role["access"] == "read-only" and WRITE_TOOLS & set(tools):
        raise RoleError(f"{name}: read-only role holds a write tool")
    if role["access"] == "write" and not WRITE_TOOLS & set(tools):
        raise RoleError(f"{name}: write role holds no write tool")
    if role["model_binding"] != "":
        raise RoleError(f"{name}: model_binding must stay empty until #145 defines keys")
    for key in ("description", "claude_model", "purpose"):
        value = role[key]
        if not isinstance(value, str) or not value or "\n" in value:
            raise RoleError(f"{name}: {key} must be a single-line string")


def _claude_tool(tool: str) -> str:
    split = _mcp_split(tool)
    if split:
        return split[0] + split[1]
    return tool


def main_session_role(manifest: Path | None = None) -> str:
    """Name of the role Claude Code runs as the main session (`agent` setting)."""
    for name, role in load_manifest(manifest).items():
        if "main_session" in role:
            return name
    raise RoleError("no role carries main_session")


def _tools_line(role: dict[str, Any]) -> str:
    tools = [_claude_tool(t) for t in role["tools"]]
    spec = role.get("main_session")
    if spec:
        tools += [c for c in map(_claude_tool, spec["tools"]) if c not in tools]
        tools.append(f"Agent({', '.join(spec['delegates_to'])})")
    return ", ".join(tools)


def render(role: dict[str, Any], body: str) -> str:
    return (
        "---\n"
        f"name: {role['name']}\n"
        f"description: {role['description']}\n"
        f"tools: {_tools_line(role)}\n"
        f"model: {role['claude_model']}\n"
        "---\n"
        + body
    )


def _read_body(name: str, body_file: Path) -> str:
    try:
        return body_file.read_bytes().decode("utf-8").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError) as exc:
        raise RoleError(f"{name}: cannot read body {body_file}: {exc}") from exc


def _skills_section(skills: list[str]) -> str:
    if not skills:
        return ""
    return "\n## Skills\n\nLoad these skills before you start: " + ", ".join(skills) + ".\n"


def _with_newline(text: str) -> str:
    return text if text.endswith("\n") or not text else text + "\n"


_PKG_BODY_PREFIX = "agentic_pipeline/agent_roles_data/"  # g0:allow:secrets path, not a secret


def _overlay_body(name: str, ref: str, project: Path, base: Path) -> str:
    """Read a role body named by the extension loader: a project file or a built-in."""
    if ref.startswith(_PKG_BODY_PREFIX):
        return _read_body(name, base / ref[len(_PKG_BODY_PREFIX):])
    return _read_body(name, project / ref)


def merged_roles(
    manifest: Path | None = None, *, optional: bool = False, project: Path | None = None
) -> dict[str, tuple[dict[str, Any], str]]:
    """The roles to render: name -> (role entry, final body text).

    Without a project (or with a project that declares no `roles:`) this is the
    built-in set. With one, the repo's overlay is merged in: removed built-ins
    leave, `append` adds house rules after a built-in body, new roles are added.
    """
    roles = load_manifest(manifest)
    names = REQUIRED_ROLES + (OPTIONAL_ROLES if optional else ())
    base = (manifest.parent if manifest else DATA)
    out: dict[str, tuple[dict[str, Any], str]] = {}
    for name in names:
        if name not in roles:
            raise RoleError(f"missing role {name!r}")
        out[name] = (roles[name], _read_body(name, base / f"{name}.md"))
    if project is None:
        return out
    from . import extensions

    try:
        ext = extensions.load(Path(project))
    except extensions.ExtensionError as exc:
        raise RoleError("; ".join(exc.errors)) from exc
    for name in ext.removed_roles:
        out.pop(name, None)
    models: dict[str, str] = {n: r["claude_model"] for n, r in roles.items()}
    pending = {n: r for n, r in ext.roles.items() if n not in roles}

    def model_of(name: str, seen: tuple[str, ...] = ()) -> str:
        if name in models:
            return models[name]
        parent = pending.get(name, {}).get("extends")
        if not parent or name in seen:
            return "inherit"
        return model_of(parent, seen + (name,))

    for name, extra in ext.roles.items():
        if name in roles:
            if name not in out:
                continue
            entry, body = out[name]
            if extra.get("append"):
                body = _with_newline(body) + _read_body(name, Path(project) / extra["append"])
            body += _skills_section(extra.get("skills") or [])
            out[name] = (entry, body)
            continue
        body = _overlay_body(name, extra["body"], Path(project), base)
        body += _skills_section(extra.get("skills") or [])
        entry = {
            "name": name, "purpose": extra["description"], "description": extra["description"],
            "access": extra["access"], "tools": list(extra["tools"]), "may_delegate": False,
            "outputs": [], "model_binding": "", "claude_model": model_of(name),
        }
        _validate(name, entry)  # a user role never holds a write tool read-only, nor delegates
        out[name] = (entry, body)
    # #809: the main-session role may delegate to the added roles, as the guard allows.
    added = [n for n in ext.roles if n not in roles and is_added_role_name(n)]
    for name, (entry, body) in out.items():
        spec = entry.get("main_session")
        if spec and added:
            out[name] = ({**entry, "main_session": {
                **spec, "delegates_to": spec["delegates_to"] + added}}, body)
    return out


def render_all(manifest: Path | None = None, *, optional: bool = False,
               project: Path | None = None) -> dict[str, str]:
    return {name: render(role, body)
            for name, (role, body) in merged_roles(manifest, optional=optional,
                                                   project=project).items()}


def _normalized(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8").replace("\r\n", "\n")
    except OSError:
        return None


def drift(target: Path, manifest: Path | None = None) -> list[str]:
    return [
        f"{name}.md"
        for name, text in render_all(manifest).items()
        if _normalized(target / f"{name}.md") != text
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if files drift")
    parser.add_argument("--target", type=Path, default=None, help="agents directory")
    args = parser.parse_args(argv)
    target = args.target or Path(__file__).resolve().parents[2] / ".claude" / "agents"
    try:
        if args.check:
            stale = drift(target)
            for name in stale:
                print(f"out of date: {target / name}", file=sys.stderr)
            return 1 if stale else 0
        target.mkdir(parents=True, exist_ok=True)
        for name, text in render_all().items():
            (target / f"{name}.md").write_bytes(text.encode("utf-8"))
    except RoleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
