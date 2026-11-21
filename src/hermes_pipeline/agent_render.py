"""Render and validate the canonical agent roles for Claude, OpenCode and Codex.

Input is `agent_roles` (manifest plus instruction bodies). Output is config
files only; nothing here starts a harness or touches the network.

* claude   -> `.claude/agents/<role>.md` (delegates to `agent_roles`)
* opencode -> the `agent` section of `opencode.json`, merged key by key so
  unrelated keys and unrelated agents survive
* codex    -> a marked block of `[profiles.<role>]` tables in
  `.codex/config.toml`, with `sandbox_mode` taken from the role's access

Model names are not rendered: a model is chosen by the routing policy
(`model_routing`, tier names), not by these files.

`validate` reports `missing`, `misconfigured` and `unknown` roles. Unknown
roles are only reported for opencode and codex; `.claude/agents` legitimately
holds non-canonical agents such as `designer`.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from pathlib import Path
from typing import Any

from . import agent_roles
from .agent_roles import REQUIRED_ROLES, RoleError, WRITE_TOOLS

HARNESSES = ("claude", "opencode", "codex")
# Roles the existing adapters define for their own runs; not "unknown".
ADAPTER_ROLES = frozenset({"hpipe-implementer", "hpipe-reviewer"})
CODEX_BEGIN = "# >>> hpipe agent roles (generated; edit the manifest)"
CODEX_END = "# <<< hpipe agent roles"
CODEX_APPROVAL = "never"  # same value as codex_adapter.APPROVAL_POLICY
_TOOL_PERMISSION = {
    "Read": ("read", "glob", "grep", "list"),
    "Grep": ("grep",),
    "Glob": ("glob",),
    "WebFetch": ("webfetch",),
    "WebSearch": ("websearch",),
    "Bash": ("bash",),
}


class RenderError(ValueError):
    """Rendering, writing or validating cannot proceed."""


def _paths(harness: str, project: Path) -> Path:
    if harness == "claude":
        return project / ".claude" / "agents"
    if harness == "opencode":
        return project / "opencode.json"
    if harness == "codex":
        return project / ".codex" / "config.toml"
    raise RenderError(f"unknown harness {harness!r}; expected one of {HARNESSES}")


def _roles() -> dict[str, dict[str, Any]]:
    try:
        return agent_roles.load_manifest()
    except RoleError as exc:
        raise RenderError(str(exc)) from exc


def _body(role: str) -> str:
    text = (agent_roles.DATA / f"{role}.md").read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n")


def opencode_permission(role: dict[str, Any]) -> dict[str, Any]:
    """Map manifest tools to an OpenCode permission table (deny by default)."""
    allowed: set[str] = set()
    for tool in role["tools"]:
        allowed.update(_TOOL_PERMISSION.get(tool, ()))
    if WRITE_TOOLS & set(role["tools"]):
        allowed.add("edit")
    keys = ("read", "glob", "grep", "list", "edit", "bash", "webfetch", "websearch")
    perm: dict[str, Any] = {k: ("allow" if k in allowed else "deny") for k in keys}
    perm["external_directory"] = "deny"
    perm["task"] = {"*": "deny"}
    return perm


def _merged(project: Path | None) -> dict[str, tuple[dict[str, Any], str]]:
    """The roles to render (built-ins plus the project's overlay) with final bodies."""
    try:
        return agent_roles.merged_roles(project=project)
    except RoleError as exc:
        raise RenderError(str(exc)) from exc


def _removed(merged: dict[str, Any]) -> list[str]:
    """Built-in roles the overlay removed."""
    return [n for n in REQUIRED_ROLES if n not in merged]


def render_opencode_agents(project: Path | None = None) -> dict[str, dict[str, Any]]:
    return {
        name: {
            "description": role["description"],
            "mode": "subagent",
            "prompt": body,
            "permission": opencode_permission(role),
        }
        for name, (role, body) in _merged(project).items()
    }


def render_codex_profiles(project: Path | None = None) -> dict[str, dict[str, str]]:
    return {
        name: {
            "sandbox_mode": "read-only" if role["access"] == "read-only" else "workspace-write",
            "approval_policy": CODEX_APPROVAL,
            "developer_instructions": body,
        }
        for name, (role, body) in _merged(project).items()
    }


def render_codex_block(project: Path | None = None) -> str:
    lines = [CODEX_BEGIN]
    for name, profile in render_codex_profiles(project).items():
        lines.append(f"[profiles.{name}]")
        for key, value in profile.items():
            lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
        lines.append("")
    lines.append(CODEX_END)
    return "\n".join(lines) + "\n"


def _codex_split(text: str) -> tuple[str, str | None, str]:
    """Return (before, block or None, after) around the managed block."""
    start = text.find(CODEX_BEGIN)
    end = text.find(CODEX_END)
    if start == -1 or end == -1 or end < start:
        return text, None, ""
    end += len(CODEX_END)
    if text[end:end + 1] == "\n":
        end += 1
    return text[:start], text[start:end], text[end:]


def _read(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8").replace("\r\n", "\n")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise RenderError(f"cannot read {path}: {exc}") from exc


def _load_json(path: Path) -> dict[str, Any]:
    text = _read(path)
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RenderError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RenderError(f"{path} must hold a JSON object")
    return data


def _load_toml(path: Path) -> dict[str, Any]:
    text = _read(path)
    if text is None:
        return {}
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise RenderError(f"{path} is not valid TOML: {exc}") from exc


def init(harness: str, project: Path, *, force: bool = False) -> tuple[list[str], list[str]]:
    """Write the rendered config. Returns (written, conflicts).

    With conflicts and no `force`, nothing is written.
    """
    target = _paths(harness, project)
    merged = _merged(project)
    removed = _removed(merged)
    if harness == "claude":
        rendered = {n: agent_roles.render(role, body) for n, (role, body) in merged.items()}
        changes = {f"{n}.md": t for n, t in rendered.items()
                   if agent_roles._normalized(target / f"{n}.md") != t}
        conflicts = [f"{target / n}" for n in changes if (target / n).exists()]
        # A removed built-in's file goes only if it is still the untouched rendering.
        builtin = agent_roles.render_all()
        deletions: list[str] = []
        for n in removed:
            have = agent_roles._normalized(target / f"{n}.md")
            if have is None:
                continue
            if have == builtin[n] or force:
                deletions.append(f"{n}.md")
            else:
                conflicts.append(f"{target / n}.md: removed role was edited by hand")
        if conflicts and not force:
            return [], conflicts
        target.mkdir(parents=True, exist_ok=True)
        for n, t in changes.items():
            (target / n).write_bytes(t.encode("utf-8"))
        for n in deletions:
            (target / n).unlink()
        return [str(target / n) for n in changes] + [f"{target / n} (removed)" for n in deletions], []
    if harness == "opencode":
        data = _load_json(target)
        agents = data.get("agent")
        if agents is None:
            agents = {}
        if not isinstance(agents, dict):
            raise RenderError(f"{target}: 'agent' must be an object")
        wanted = render_opencode_agents(project)
        changes_o = [n for n, v in wanted.items() if agents.get(n) != v]
        conflicts = [f"{target}: agent.{n}" for n in changes_o if n in agents]
        if conflicts and not force:
            return [], conflicts
        drops = [n for n in removed if n in agents]
        if not changes_o and not drops:
            return [], []
        agents.update({n: wanted[n] for n in changes_o})
        for n in drops:
            del agents[n]
        data["agent"] = agents
        data.setdefault("$schema", "https://opencode.ai/config.json")
        target.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                          encoding="utf-8")
        return [f"{target}: agent.{n}" for n in changes_o + drops], []
    text = _read(target) or ""
    before, block, after = _codex_split(text)
    new_block = render_codex_block(project)
    if block == new_block:
        return [], []
    if block is not None:
        conflicts = [f"{target}: managed block differs"]
    else:
        existing = (_load_toml(target).get("profiles") or {})
        conflicts = [f"{target}: profiles.{n}" for n in merged if n in existing]
    if conflicts and not force:
        return [], conflicts
    if block is None and conflicts:
        raise RenderError(
            f"{target}: profiles.{conflicts[0].rsplit('profiles.', 1)[1]} is defined outside "
            "the managed block; remove it by hand, --force will not rewrite your TOML")
    prefix = before if block is not None else text
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if block is None and prefix:
        prefix += "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((prefix + new_block + after).encode("utf-8"))
    return [str(target)], []


def validate(harness: str, project: Path) -> dict[str, list[str]]:
    """Report `missing`, `misconfigured`, `unknown` and `removed` roles for a harness.

    `removed` lists built-ins the project's overlay removed that are still
    present; they are not misconfigured.
    """
    target = _paths(harness, project)
    merged = _merged(project)
    gone = _removed(merged)
    missing: list[str] = []
    bad: list[str] = []
    unknown: list[str] = []
    removed: list[str] = []
    known = set(merged) | ADAPTER_ROLES | set(gone)
    if harness == "claude":
        for n, (role, body) in merged.items():
            have = agent_roles._normalized(target / f"{n}.md")
            if have is None:
                missing.append(n)
            elif have != agent_roles.render(role, body):
                bad.append(f"{n}: differs from the manifest rendering")
        removed = [n for n in gone if (target / f"{n}.md").exists()]
    elif harness == "opencode":
        agents = _load_json(target).get("agent") or {}
        if not isinstance(agents, dict):
            raise RenderError(f"{target}: 'agent' must be an object")
        wanted = render_opencode_agents(project)
        removed = [n for n in gone if n in agents]
        for n in merged:
            have = agents.get(n)
            if have is None:
                missing.append(n)
            elif not isinstance(have, dict):
                bad.append(f"{n}: entry is not an object")
            else:
                for key in ("permission", "mode", "prompt", "description"):
                    if have.get(key) != wanted[n][key]:
                        bad.append(f"{n}: {key} differs from the manifest")
        unknown = sorted(n for n in agents if n not in known)
    else:
        profiles = _load_toml(target).get("profiles") or {}
        wanted_p = render_codex_profiles(project)
        removed = [n for n in gone if n in profiles]
        for n in merged:
            have = profiles.get(n)
            if have is None:
                missing.append(n)
            else:
                for key, value in wanted_p[n].items():
                    if have.get(key) != value:
                        bad.append(f"{n}: {key} differs from the manifest")
        unknown = sorted(n for n in profiles if n not in known)
    return {"missing": missing, "misconfigured": bad, "unknown": unknown, "removed": removed}


def agent_cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="hpipe agent")
    sub = parser.add_subparsers(dest="agent_command", required=True)
    for name, helptext in (("init", "write the rendered role config"),
                           ("doctor", "check the role config against the manifest")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--harness", required=True, choices=HARNESSES)
        p.add_argument("--repo", default=".", type=Path)
        if name == "init":
            p.add_argument("--force", action="store_true", help="overwrite differing entries")
    args = parser.parse_args(argv)
    project = args.repo.resolve()
    try:
        if args.agent_command == "init":
            written, conflicts = init(args.harness, project, force=args.force)
            if conflicts:
                print("refusing to overwrite (use --force):", file=sys.stderr)
                for c in conflicts:
                    print(f"  conflict: {c}", file=sys.stderr)
                return 1
            for w in written:
                print(f"wrote {w}")
            if not written:
                print("already up to date")
            return 0
        report = validate(args.harness, project)
    except RenderError as exc:
        print(f"hpipe agent: {exc}", file=sys.stderr)
        return 2
    for n in report["missing"]:
        print(f"missing: {n}")
    for n in report["misconfigured"]:
        print(f"misconfigured: {n}")
    for n in report["unknown"]:
        print(f"unknown: {n}")
    for n in report["removed"]:
        print(f"removed by the overlay but still present: {n}")
    if report["missing"] or report["misconfigured"] or report["unknown"]:
        return 1
    print(f"ok: {args.harness} roles match the manifest")
    return 0
