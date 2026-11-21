"""Per-repo extensions: schema, spine invariants and the effective flow (phase 1).

Design: docs/extending.md, decision `user-extensions`. Phase 1 validates and
reports; it wires nothing into the belt, the ladder or the role renderer, and
says so (`wired: False` plus a `not_wired` note) rather than skipping silently.

Fail closed: an unknown key at any level, a broken spine invariant or a bad
reference is an error. All errors are collected and raised once as
`ExtensionError`; the CLI maps that to exit 2.

`manifest.py` is vendored into CI with only pyyaml and never imports this
module; it only warns that these sections are not wired.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import agent_roles, manifest as mf
from .extension_paths import EXTENSION_DIRS, LINE_SECTIONS
from .model_routing import TIER_NAMES

API_VERSION = 1
HOOK_POINTS = (
    "before_dispatch", "after_worker", "before_verify", "after_verify",
    "before_ci", "after_ci", "before_review", "after_review",
    "on_stop", "on_merge_decision",
)
SLOTS = ("implementer", "reviewer", "verifier", "planner", "researcher", "designer", "helper")
PORTS = ("worker", "verifier", "ci", "qa", "merge")
ON_FAIL = ("return_to_worker", "stop", "warn")
SPINE_GATES = mf.CANONICAL_GENERIC

BUILTIN_SLOTS = {
    "planner": "planner",
    "researcher": "researcher",
    "spec-verifier": "verifier",
    "backend-worker": "implementer",
    "frontend-worker": "implementer",
    "qa-judge": "reviewer",
    "designer": "designer",
}
# Built-in step ids. Empty until the labels step exists: `builtin:` is refused.
BUILTIN_STEPS: tuple[str, ...] = ()

# A step that returns work to the worker needs a worker still to come.
_NO_RETURN_HOOKS = ("before_dispatch", "on_stop", "on_merge_decision")
_READ_ONLY_SLOTS = ("reviewer", "verifier")
_STEP_ROLE_SLOTS = ("reviewer", "verifier", "helper")
MANIFEST_REL = ".hermes/pipeline.yaml"
_ROLES_DIR = ".hermes/roles"
_EXT_DIR = ".hermes/extensions"

_TOP_KEYS = frozenset({
    "version", "repo", "base", "gates", "stacks", "ci", "db_guard", "supply_chain",
    "deps", "frontend", "doc_claims", "vendored", "conventions",
    "roles", "flow", "ports", "extensions",
})
_KEBAB = re.compile(r"^[a-z][a-z0-9-]*$")
_PYREF = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*:[A-Za-z_]\w*$")
_PKG = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")
_PORT_REF = re.compile(r"^([A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?):([A-Za-z_]\w*)$")
_GATE_KEYS = frozenset({"cmd", "after", "scope", "paths", "timeout_minutes", "runs_on", "required"})
_OVERRIDE_KEYS = frozenset({"append", "remove", "skills"})
_NEW_ROLE_KEYS = frozenset({"slot", "description", "extends", "access", "tools", "body",
                            "skills", "model_binding"})
_STEP_KEYS = frozenset({"id", "at", "run", "role", "python", "builtin", "when", "on_fail"})
_RULE_KEYS = frozenset({"when", "role", "tier", "default"})


class ExtensionError(ValueError):
    """The extension declarations are invalid; `.errors` lists every problem."""

    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


@dataclass
class ExtensionSet:
    custom_gates: dict[str, dict[str, Any]] = field(default_factory=dict)
    roles: dict[str, dict[str, Any]] = field(default_factory=dict)
    routing: list[dict[str, Any]] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    ports: dict[str, str] = field(default_factory=dict)
    extensions: list[dict[str, Any]] = field(default_factory=list)
    removed_roles: list[str] = field(default_factory=list)
    manifest: Any = None


def _is_str(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _str_list(v: Any) -> bool:
    return isinstance(v, list) and all(_is_str(x) for x in v)


def _builtin_gate_names() -> set[str]:
    names = {n for n, _ in mf.LADDER_ORDER}
    return names | {n.replace("-", "_") for n in names}


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------


def _read_raw(repo: Path, errs: list[str]) -> dict[str, Any]:
    path = repo / MANIFEST_REL
    if not path.exists():
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError) as exc:
        errs.append(f"{MANIFEST_REL}: cannot read ({exc})")
        return {}
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errs.append(f"{MANIFEST_REL}: top level must be a mapping")
        return {}
    return raw


def _load_manifest(repo: Path, raw: dict[str, Any], errs: list[str]) -> mf.Manifest:
    """Validate the built-in part of the manifest (gates.custom removed)."""
    copy_raw = copy.deepcopy(raw)
    gates = copy_raw.get("gates")
    if isinstance(gates, dict):
        gates.pop("custom", None)
    try:
        return mf.validate_mapping(copy_raw, repo / MANIFEST_REL)
    except mf.ManifestError as exc:
        errs.extend(exc.errors)
        return mf.Manifest()


def _check_when(where: str, when: Any, errs: list[str]) -> dict[str, list[str]] | None:
    if not isinstance(when, dict) or not when:
        errs.append(f"{where}.when: must be a non-empty mapping with surfaces and/or risk")
        return None
    out: dict[str, list[str]] = {}
    ok = True
    for key, val in when.items():
        if key not in ("surfaces", "risk"):
            errs.append(f"{where}.when: unknown key {key!r} (allowed: surfaces, risk)")
            ok = False
        elif not _str_list(val) or not val:
            errs.append(f"{where}.when.{key}: must be a non-empty list of strings")
            ok = False
        else:
            out[key] = list(val)
    return out if ok else None


def _check_role_file(repo: Path, where: str, value: Any, errs: list[str]) -> str | None:
    if not _is_str(value):
        errs.append(f"{where}: must be a repo-relative path string")
        return None
    rel = value
    if "\\" in rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel) or ".." in rel.split("/"):
        errs.append(f"{where}: {rel!r} must be a repo-relative POSIX path without '..'")
        return None
    if not rel.startswith(_ROLES_DIR + "/") or not rel.endswith(".md"):
        errs.append(f"{where}: {rel!r} must be a .md file under {_ROLES_DIR}/")
        return None
    target = repo / rel
    if not target.is_file():
        errs.append(f"{where}: {rel!r} does not exist")
        return None
    try:
        resolved = target.resolve()
        resolved.relative_to((repo / _ROLES_DIR).resolve())
    except (OSError, ValueError):
        errs.append(f"{where}: {rel!r} resolves outside {_ROLES_DIR}/ (symlink escape)")
        return None
    return rel


def _gate_section(raw: dict[str, Any], errs: list[str]) -> dict[str, dict[str, Any]]:
    gates = raw.get("gates")
    custom = gates.get("custom") if isinstance(gates, dict) else None
    if custom is None:
        return {}
    if not isinstance(custom, dict):
        errs.append("gates.custom: must be a mapping of gate name to spec")
        return {}
    builtin = _builtin_gate_names()
    out: dict[str, dict[str, Any]] = {}
    for name, spec in custom.items():
        where = f"gates.custom.{name}"
        if name in builtin:
            errs.append(f"{where}: {name!r} is a built-in gate name and cannot be reused")
            continue
        if not isinstance(name, str) or not _KEBAB.match(name):
            errs.append(f"{where}: gate name {name!r} must be kebab-case ({_KEBAB.pattern})")
            continue
        if not isinstance(spec, dict):
            errs.append(f"{where}: must be a mapping")
            continue
        bad = False
        for key in spec:
            if key not in _GATE_KEYS:
                errs.append(f"{where}: unknown key {key!r} (allowed: {', '.join(sorted(_GATE_KEYS))})")
                bad = True
        cmd = spec.get("cmd")
        if not _is_str(cmd):
            errs.append(f"{where}.cmd: must be a non-empty string")
            bad = True
        elif "\n" in cmd:
            errs.append(f"{where}.cmd: must be a single line")
            bad = True
        scope = spec.get("scope", "diff")
        if scope not in ("diff", "repo"):
            errs.append(f"{where}.scope: must be diff or repo, got {scope!r}")
            bad = True
        paths = spec.get("paths", [])
        if not _str_list(paths):
            errs.append(f"{where}.paths: must be a list of strings")
            bad = True
        timeout = spec.get("timeout_minutes", 15)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
            errs.append(f"{where}.timeout_minutes: must be an integer >= 1")
            bad = True
        runs_on = spec.get("runs_on")
        if runs_on is not None and not mf._valid_runs_on(runs_on):
            errs.append(f"{where}.runs_on: must be a non-empty runner label or list of labels")
            bad = True
        required = spec.get("required", True)
        if not isinstance(required, bool):
            errs.append(f"{where}.required: must be a boolean")
            bad = True
        after = spec.get("after")
        if after is not None and not _is_str(after):
            errs.append(f"{where}.after: must be a gate name")
            bad = True
        if not bad:
            out[name] = {"cmd": cmd, "after": after, "scope": scope, "paths": list(paths),
                         "timeout_minutes": timeout, "runs_on": runs_on, "required": required}
    # Anchors and cycles.
    ladder = {n for n, _ in mf.LADDER_ORDER}
    for name, spec in out.items():
        after = spec["after"]
        if after is not None and after not in ladder and after not in out:
            errs.append(f"gates.custom.{name}.after: unknown anchor {after!r} "
                        "(a ladder gate or another custom gate)")
    reported: set[str] = set()
    for name in out:
        seen = [name]
        cur = out[name]["after"]
        while cur in out:
            if cur in seen:
                loop = seen[seen.index(cur):]
                key = ",".join(sorted(loop))
                if key not in reported:
                    reported.add(key)
                    errs.append("gates.custom: cycle in 'after' anchors: "
                                + " -> ".join(loop + [cur]))
                break
            seen.append(cur)
            cur = out[cur]["after"]
    return out


def _ordered_gates(manifest: mf.Manifest, custom: dict[str, dict[str, Any]]) -> list[str]:
    """Plan names with custom gates inserted after their anchors."""
    plan = [g["name"] for g in mf.plan_gates(manifest)]
    ladder = [n for n, _ in mf.LADDER_ORDER]
    children: dict[str, list[str]] = {}
    attached: dict[str | None, list[str]] = {}
    tail: list[str] = []
    for name, spec in custom.items():
        after = spec["after"]
        if after is None:
            tail.append(name)
        elif after in custom:
            children.setdefault(after, []).append(name)
        else:
            idx = ladder.index(after)
            anchor = None
            for p in plan:
                if ladder.index(p) <= idx:
                    anchor = p
            attached.setdefault(anchor, []).append(name)
    out: list[str] = []

    def emit(name: str) -> None:
        out.append(name)
        for c in children.get(name, []):
            emit(c)

    for c in attached.get(None, []):
        emit(c)
    for p in plan:
        out.append(p)
        for c in attached.get(p, []):
            emit(c)
    for c in tail:
        emit(c)
    return out


def _role_section(repo: Path, raw: dict[str, Any], errs: list[str]
                  ) -> tuple[dict[str, dict[str, Any]], list[str], dict[str, dict[str, Any]]]:
    """Return (user-touched roles, removed names, all effective roles)."""
    base = agent_roles.load_manifest()
    section = raw.get("roles")
    touched: dict[str, dict[str, Any]] = {}
    removed: list[str] = []
    if section is not None and not isinstance(section, dict):
        errs.append("roles: must be a mapping of role name to spec")
        section = None
    section = section or {}

    def base_view(name: str) -> dict[str, Any]:
        r = base[name]
        return {"slot": BUILTIN_SLOTS[name], "access": r["access"], "tools": list(r["tools"]),
                "body": f"hermes_pipeline/agent_roles_data/{name}.md", "skills": []}

    resolving: set[str] = set()
    resolved: dict[str, dict[str, Any]] = {}

    def resolve_new(name: str, spec: dict[str, Any]) -> dict[str, Any] | None:
        where = f"roles.{name}"
        bad = False
        for key in spec:
            if key not in _NEW_ROLE_KEYS:
                errs.append(f"{where}: unknown key {key!r} (allowed: {', '.join(sorted(_NEW_ROLE_KEYS))})")
                bad = True
        slot = spec.get("slot")
        if slot is None:
            errs.append(f"{where}: new role needs a slot (one of {', '.join(SLOTS)})")
            bad = True
        elif slot not in SLOTS:
            errs.append(f"{where}.slot: {slot!r} is not one of {', '.join(SLOTS)}")
            bad = True
        desc = spec.get("description")
        if desc is None:
            errs.append(f"{where}: new role needs a description")
            bad = True
        elif not _is_str(desc) or "\n" in desc or "\r" in desc:
            errs.append(f"{where}.description: must be a non-empty single-line string")
            bad = True
        extends = spec.get("extends")
        inherited: dict[str, Any] = {}
        if extends is not None:
            if not _is_str(extends):
                errs.append(f"{where}.extends: must be a role name")
                bad = True
            elif extends in base:
                inherited = base_view(extends)
            elif extends in section and extends not in BUILTIN_SLOTS:
                if extends in resolving:
                    errs.append(f"{where}.extends: cycle through {extends!r}")
                    bad = True
                else:
                    other = resolve_user(extends)
                    if other is None:
                        bad = True
                    else:
                        inherited = other
            else:
                errs.append(f"{where}.extends: unknown role {extends!r}")
                bad = True
        access = spec.get("access", inherited.get("access"))
        tools = spec.get("tools", inherited.get("tools"))
        body = spec.get("body", inherited.get("body"))
        if extends is None:
            missing = [k for k in ("access", "tools", "body") if k not in spec]
            if missing:
                errs.append(f"{where}: a role without extends needs {', '.join(missing)}")
                bad = True
        if "body" in spec:
            body = _check_role_file(repo, f"{where}.body", spec["body"], errs)
            bad = bad or body is None
        skills = spec.get("skills", inherited.get("skills", []))
        if not _str_list(skills):
            errs.append(f"{where}.skills: must be a list of strings")
            bad = True
        mb = spec.get("model_binding")
        if mb is not None and mb not in TIER_NAMES:
            errs.append(f"{where}.model_binding: must be one of {', '.join(TIER_NAMES)}")
            bad = True
        if access is not None and tools is not None:
            if access not in agent_roles.ACCESS_VALUES:
                errs.append(f"{where}.access: {access!r} is not one of "
                            f"{', '.join(agent_roles.ACCESS_VALUES)}")
                bad = True
            elif isinstance(tools, list) and agent_roles.DELEGATE_TOOLS & set(tools):
                errs.append(f"{where}: delegation tool granted (roles may not delegate)")
                bad = True
            else:
                entry = {"name": name, "purpose": "x", "description": "x", "access": access,
                         "tools": (agent_roles._expand_hpipe(tools) if isinstance(tools, list) else tools),
                         "may_delegate": False, "outputs": [], "model_binding": "",
                         "claude_model": "inherit"}
                try:
                    agent_roles._validate(name, entry)
                    tools = entry["tools"]
                except agent_roles.RoleError as exc:
                    errs.append(f"{where}: {exc}")
                    bad = True
        if slot in _READ_ONLY_SLOTS and access is not None and access != "read-only":
            errs.append(f"{where}: a {slot}-slot role must be read-only (access: {access})")
            bad = True
        if bad:
            return None
        return {"slot": slot, "origin": "user", "source": MANIFEST_REL, "access": access,
                "tools": list(tools), "body": body, "append": None, "skills": list(skills),
                "description": desc, "extends": extends, "model_binding": mb, "wired": False}

    def resolve_user(name: str) -> dict[str, Any] | None:
        if name in resolved:
            return resolved[name]
        spec = section.get(name)
        if not isinstance(spec, dict):
            return None
        resolving.add(name)
        r = resolve_new(name, spec)
        resolving.discard(name)
        if r is not None:
            resolved[name] = r
        return r

    for name, spec in section.items():
        where = f"roles.{name}"
        if not isinstance(spec, dict):
            errs.append(f"{where}: must be a mapping")
            continue
        if name in BUILTIN_SLOTS:
            bad = False
            for key in spec:
                if key not in _OVERRIDE_KEYS:
                    errs.append(f"{where}: built-in role {name!r} accepts only append, remove, "
                                f"skills; got {key!r}")
                    bad = True
            entry: dict[str, Any] = {}
            if "remove" in spec:
                if not isinstance(spec["remove"], bool):
                    errs.append(f"{where}.remove: must be a boolean")
                    bad = True
                elif spec["remove"]:
                    if "append" in spec or "skills" in spec:
                        errs.append(f"{where}: remove cannot be combined with append or skills")
                        bad = True
                    removed.append(name)
            if "append" in spec:
                rel = _check_role_file(repo, f"{where}.append", spec["append"], errs)
                bad = bad or rel is None
                entry["append"] = rel
            if "skills" in spec:
                if not _str_list(spec["skills"]):
                    errs.append(f"{where}.skills: must be a list of strings")
                    bad = True
                else:
                    entry["skills"] = list(spec["skills"])
            if not bad and entry and name not in removed:
                touched[name] = entry
            continue
        if not isinstance(name, str) or not _KEBAB.match(name):
            errs.append(f"{where}: role name {name!r} must be kebab-case ({_KEBAB.pattern})")
            continue
        r = resolve_user(name)
        if r is not None:
            touched[name] = r

    effective: dict[str, dict[str, Any]] = {}
    for name, role in base.items():
        if name in removed:
            continue
        view = base_view(name)
        view.update({"origin": "builtin", "source": "hermes_pipeline/agent_roles_data/manifest.json",
                     "append": None, "wired": True})
        extra = touched.get(name)
        if extra:
            view["origin"] = "builtin+user"
            view["wired"] = False
            if extra.get("append"):
                view["append"] = extra["append"]
            if "skills" in extra:
                view["skills"] = extra["skills"]
        effective[name] = view
    for name, role in touched.items():
        if name not in BUILTIN_SLOTS:
            effective[name] = role
    for slot, why in (("implementer", "a worker to dispatch"),
                      ("reviewer", "independent review (S3)"),
                      ("verifier", "verification")):
        if not any(r["slot"] == slot for r in effective.values()):
            errs.append(f"roles: no {slot}-slot role remains; the spine needs at least one "
                        f"({why})")
    return touched, removed, effective


def _routing_section(raw: dict[str, Any], effective: dict[str, dict[str, Any]],
                     removed: list[str], errs: list[str]) -> list[dict[str, Any]]:
    flow = raw.get("flow") or {}
    rules = flow.get("routing") if isinstance(flow, dict) else None
    if rules is None:
        return []
    if not isinstance(rules, list):
        errs.append("flow.routing: must be a list of rules")
        return []
    out: list[dict[str, Any]] = []
    defaults = 0
    for i, rule in enumerate(rules):
        where = f"flow.routing[{i}]"
        if not isinstance(rule, dict):
            errs.append(f"{where}: must be a mapping")
            continue
        for key in rule:
            if key not in _RULE_KEYS:
                errs.append(f"{where}: unknown key {key!r}")
        is_default = "default" in rule
        if is_default:
            defaults += 1
            if i != len(rules) - 1:
                errs.append(f"{where}: the default rule must be last")
            if "when" in rule or "role" in rule:
                errs.append(f"{where}: the default rule takes only `default: <role>` and tier")
            role = rule.get("default")
        else:
            role = rule.get("role")
        entry: dict[str, Any] = {"id": "default" if is_default else f"rule-{i + 1}"}
        if not is_default:
            when = _check_when(where, rule.get("when"), errs)
            entry["when"] = when
        else:
            entry["default"] = True
        if not _is_str(role):
            errs.append(f"{where}: needs a role name")
        elif role not in effective:
            why = "was removed" if role in removed else "does not exist"
            errs.append(f"{where}: role {role!r} {why}")
        elif effective[role]["slot"] != "implementer":
            errs.append(f"{where}: role {role!r} has slot {effective[role]['slot']}; "
                        "routing targets must be implementer-slot roles")
        tier = rule.get("tier")
        if tier is not None and tier not in TIER_NAMES:
            errs.append(f"{where}.tier: {tier!r} is not one of {', '.join(TIER_NAMES)}")
        entry.update({"role": role, "tier": tier, "origin": "user"})
        out.append(entry)
    if defaults == 0:
        errs.append("flow.routing: needs exactly one `default: <role>` rule as the last rule")
    elif defaults > 1:
        errs.append("flow.routing: only one default rule is allowed")
    return out


def _step_section(raw: dict[str, Any], effective: dict[str, dict[str, Any]],
                  removed: list[str], gate_names: set[str], errs: list[str]
                  ) -> list[dict[str, Any]]:
    flow = raw.get("flow") or {}
    steps = flow.get("steps") if isinstance(flow, dict) else None
    if steps is None:
        return []
    if not isinstance(steps, list):
        errs.append("flow.steps: must be a list of steps")
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, step in enumerate(steps):
        where = f"flow.steps[{i}]"
        if not isinstance(step, dict):
            errs.append(f"{where}: must be a mapping")
            continue
        for key in step:
            if key not in _STEP_KEYS:
                errs.append(f"{where}: unknown key {key!r} (allowed: {', '.join(sorted(_STEP_KEYS))})")
        sid = step.get("id")
        if not isinstance(sid, str) or not _KEBAB.match(sid):
            errs.append(f"{where}.id: {sid!r} must be kebab-case ({_KEBAB.pattern})")
        else:
            where = f"flow.steps[{sid}]"
            if sid in seen:
                errs.append(f"{where}: duplicate step id {sid!r}")
            seen.add(sid)
            if sid in gate_names:
                errs.append(f"{where}: step id {sid!r} may not equal a gate name")
        at = step.get("at")
        at_list: list[str] = []
        if isinstance(at, str):
            at_list = [at]
        elif isinstance(at, list) and at and all(isinstance(a, str) for a in at):
            at_list = list(at)
        else:
            errs.append(f"{where}.at: must be a hook point or a non-empty list of hook points")
        for a in at_list:
            if a not in HOOK_POINTS:
                errs.append(f"{where}.at: unknown hook point {a!r} (allowed: {', '.join(HOOK_POINTS)})")
        kinds = [k for k in ("run", "role", "python", "builtin") if k in step]
        kind = kinds[0] if len(kinds) == 1 else None
        if len(kinds) != 1:
            errs.append(f"{where}: needs exactly one of run, role, python, builtin")
        elif kind == "run":
            v = step["run"]
            if not _is_str(v) or "\n" in v:
                errs.append(f"{where}.run: must be a single-line command")
        elif kind == "python":
            v = step["python"]
            if not isinstance(v, str) or not _PYREF.match(v):
                errs.append(f"{where}.python: {v!r} must look like module.path:func")
        elif kind == "builtin":
            v = step["builtin"]
            if v not in BUILTIN_STEPS:
                errs.append(f"{where}.builtin: unknown built-in step {v!r}")
        else:
            v = step["role"]
            if v not in effective:
                why = "was removed" if v in removed else "does not exist"
                errs.append(f"{where}.role: role {v!r} {why}")
            elif effective[v]["slot"] not in _STEP_ROLE_SLOTS:
                errs.append(f"{where}.role: role {v!r} has slot {effective[v]['slot']}; a step "
                            f"role needs a {'/'.join(_STEP_ROLE_SLOTS)} slot")
        on_fail = step.get("on_fail", "warn")
        if on_fail not in ON_FAIL:
            errs.append(f"{where}.on_fail: {on_fail!r} is not one of {', '.join(ON_FAIL)}")
        elif on_fail == "return_to_worker":
            for a in at_list:
                if a in _NO_RETURN_HOOKS:
                    errs.append(f"{where}: on_fail return_to_worker is not allowed at {a} "
                                "(no worker run to return to)")
        when = None
        if "when" in step:
            when = _check_when(where, step["when"], errs)
        out.append({"id": sid, "at": at_list, "kind": kind, "target": step.get(kind) if kind else None,
                    "when": when, "on_fail": on_fail, "origin": "user", "source": MANIFEST_REL,
                    "wired": False})
    return out


def _extension_section(repo: Path, raw: dict[str, Any], errs: list[str]) -> list[dict[str, Any]]:
    section = raw.get("extensions")
    if section is None:
        return []
    if not isinstance(section, list):
        errs.append("extensions: must be a list")
        return []
    out: list[dict[str, Any]] = []
    names: set[str] = set()
    for i, item in enumerate(section):
        where = f"extensions[{i}]"
        if not isinstance(item, dict):
            errs.append(f"{where}: must be a mapping")
            continue
        for key in item:
            if key not in ("package", "path"):
                errs.append(f"{where}: unknown key {key!r}")
        if sum(k in item for k in ("package", "path")) != 1:
            errs.append(f"{where}: needs exactly one of package, path")
            continue
        entry: dict[str, Any] | None = None
        if "package" in item:
            pkg = item["package"]
            if not isinstance(pkg, str) or not _PKG.match(pkg):
                errs.append(f"{where}.package: {pkg!r} is not a valid package name")
            else:
                entry = {"name": pkg, "kind": "package", "source": pkg, "wired": False}
        else:
            entry = _local_extension(repo, where, item["path"], errs)
        if entry is None:
            continue
        if entry["name"] in names:
            errs.append(f"{where}: duplicate extension {entry['name']!r}")
            continue
        names.add(entry["name"])
        out.append(entry)
    return out


def _local_extension(repo: Path, where: str, path: Any, errs: list[str]) -> dict[str, Any] | None:
    parts = path.split("/") if isinstance(path, str) else []
    if (not isinstance(path, str) or len(parts) != 3 or ".." in parts or not parts[2]
            or "/".join(parts[:2]) != _EXT_DIR):
        errs.append(f"{where}.path: {path!r} must be {_EXT_DIR}/<name>")
        return None
    target = repo / path
    manifest_file = target / "extension.yaml"
    if not target.is_dir() or not manifest_file.is_file():
        errs.append(f"{where}.path: {path!r} has no extension.yaml (directory absent?)")
        return None
    try:
        target.resolve().relative_to((repo / _EXT_DIR).resolve())
        meta = yaml.safe_load(manifest_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        errs.append(f"{where}.path: {path!r} cannot be read ({exc})")
        return None
    if not isinstance(meta, dict):
        errs.append(f"{where}.path: {path}/extension.yaml must be a mapping")
        return None
    ok = True
    for key in meta:
        if key not in ("api_version", "name", "description"):
            errs.append(f"{where}.path: {path}/extension.yaml has unknown key {key!r}")
            ok = False
    if meta.get("api_version") != API_VERSION:
        errs.append(f"{where}.path: {path}/extension.yaml api_version is "
                    f"{meta.get('api_version')!r}, this version needs {API_VERSION}")
        ok = False
    if meta.get("name") != parts[2]:
        errs.append(f"{where}.path: {path}/extension.yaml name {meta.get('name')!r} must equal "
                    f"the directory name {parts[2]!r}")
        ok = False
    if not ok:
        return None
    return {"name": parts[2], "kind": "path", "source": path, "wired": False}


def _port_section(raw: dict[str, Any], ext_names: set[str], errs: list[str]) -> dict[str, str]:
    section = raw.get("ports")
    if section is None:
        return {}
    if not isinstance(section, dict):
        errs.append("ports: must be a mapping of port name to <extension>:<Attr>")
        return {}
    out: dict[str, str] = {}
    for port, ref in section.items():
        where = f"ports.{port}"
        if port not in PORTS:
            errs.append(f"{where}: unknown port (allowed: {', '.join(PORTS)})")
            continue
        m = _PORT_REF.match(ref) if isinstance(ref, str) else None
        if not m:
            errs.append(f"{where}: {ref!r} must look like <extension>:<Attr>")
        elif m.group(1) not in ext_names:
            errs.append(f"{where}: extension {m.group(1)!r} is not declared under extensions")
        else:
            out[port] = ref
    return out


def _analyze(repo: Path) -> tuple[ExtensionSet, dict[str, Any]]:
    repo = Path(repo)
    errs: list[str] = []
    raw = _read_raw(repo, errs)
    for key in raw:
        if key not in _TOP_KEYS:
            errs.append(f"{MANIFEST_REL}: unknown top-level key {key!r}")
    manifest = _load_manifest(repo, raw, errs)
    custom = _gate_section(raw, errs)
    touched, removed, effective = _role_section(repo, raw, errs)
    flow = raw.get("flow")
    if flow is not None and not isinstance(flow, dict):
        errs.append("flow: must be a mapping")
    elif isinstance(flow, dict):
        for key in flow:
            if key not in ("routing", "steps"):
                errs.append(f"flow: unknown key {key!r} (allowed: routing, steps)")
    routing = _routing_section(raw, effective, removed, errs)
    if not routing:
        if "backend-worker" in removed:
            errs.append("flow.routing: the built-in default routes to backend-worker, which was "
                        "removed; declare flow.routing with your own default")
    gate_names = _builtin_gate_names() | set(custom)
    steps = _step_section(raw, effective, removed, gate_names, errs)
    extensions = _extension_section(repo, raw, errs)
    ports = _port_section(raw, {e["name"] for e in extensions}, errs)
    if errs:
        raise ExtensionError(errs)
    extset = ExtensionSet(custom_gates=custom, roles=touched, routing=routing, steps=steps,
                          ports=ports, extensions=extensions, removed_roles=removed,
                          manifest=manifest)
    return extset, {"effective": effective, "raw": raw}


def load(repo: Path) -> ExtensionSet:
    """Validate the repo's extension declarations; raise ExtensionError with all errors."""
    return _analyze(repo)[0]


# --------------------------------------------------------------------------
# Effective flow
# --------------------------------------------------------------------------


def effective_flow(repo: Path) -> dict[str, Any]:
    """The built-ins plus the user's extensions, tagged spine/builtin/user."""
    ext, ctx = _analyze(repo)
    manifest = ext.manifest
    plan = {g["name"]: g for g in mf.plan_gates(manifest)}
    gates: list[dict[str, Any]] = []
    for name in _ordered_gates(manifest, ext.custom_gates):
        if name in ext.custom_gates:
            spec = ext.custom_gates[name]
            gates.append({"name": name, "origin": "user", "source": MANIFEST_REL, "wired": False,
                          "required": spec["required"], "after": spec["after"],
                          "scope": spec["scope"]})
        elif name in SPINE_GATES:
            gates.append({"name": name, "origin": "spine", "source": "hermes_pipeline",
                          "wired": True, "required": True})
        else:
            gates.append({"name": name, "origin": "builtin", "source": MANIFEST_REL,
                          "wired": True, "required": bool(plan[name]["required"])})
    roles = []
    for name, r in ctx["effective"].items():
        roles.append({"name": name, "slot": r["slot"], "origin": r["origin"], "source": r["source"],
                      "access": r["access"], "tools": list(r["tools"]), "body": r["body"],
                      "append": r["append"], "skills": list(r["skills"]), "wired": r["wired"]})
    if ext.routing:
        routing = [dict(r) for r in ext.routing]
    else:
        routing = []
        if "frontend-worker" not in ext.removed_roles:
            routing.append({"id": "builtin-ui", "when": {"surfaces": ["ui"]},
                            "role": "frontend-worker", "tier": None, "origin": "builtin"})
        routing.append({"id": "builtin-default", "default": True, "role": "backend-worker",
                        "tier": None, "origin": "builtin"})
    ports = {p: {"impl": "builtin", "origin": "builtin"} for p in PORTS}
    for p, ref in ext.ports.items():
        ports[p] = {"impl": ref, "origin": "user"}
    not_wired: list[str] = []
    if ext.custom_gates:
        not_wired.append("gates.custom: declared but not wired; custom gates run from phase 3")
    if ext.roles or ext.removed_roles:
        not_wired.append("roles: declared but not wired; the overlay is rendered from phase 4")
    if ext.routing:
        not_wired.append("flow.routing: declared but not wired; the belt uses it from phase 5a")
    if ext.steps:
        not_wired.append("flow.steps: declared but not wired; the belt runs steps from phase 5b")
    if ext.ports:
        not_wired.append("ports: declared but not wired; ports are replaceable from phase 6")
    if ext.extensions:
        not_wired.append("extensions: declared but not wired; extensions load from phase 6")
    return {
        "api_version": API_VERSION,
        "gates": gates,
        "roles": roles,
        "removed_roles": list(ext.removed_roles),
        "routing": routing,
        "steps": [dict(s) for s in ext.steps],
        "ports": ports,
        "extensions": [dict(e) for e in ext.extensions],
        "not_wired": not_wired,
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def ext_cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="hpipe ext")
    sub = parser.add_subparsers(dest="ext_command", required=True)
    p = sub.add_parser("validate", help="validate the repo's extension declarations")
    p.add_argument("--repo", default=".", type=Path)
    p.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    try:
        flow = effective_flow(args.repo)
    except ExtensionError as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "errors": exc.errors}, indent=2))
        else:
            print(f"hpipe ext validate: {len(exc.errors)} error(s)", file=sys.stderr)
            for e in exc.errors:
                print(f"  {e}", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps({"ok": True, "errors": [], "not_wired": flow["not_wired"]}, indent=2))
    else:
        print("ok")
        for note in flow["not_wired"]:
            print(f"  not wired: {note}")
    return 0


def _render_text(flow: dict[str, Any]) -> str:
    lines = ["gates:"]
    for g in flow["gates"]:
        req = "required" if g["required"] else "optional"
        wired = "" if g["wired"] else " (not wired)"
        lines.append(f"  [{g['origin']}] {g['name']}  {req}  {g['source']}{wired}")
    lines.append("roles:")
    for r in flow["roles"]:
        wired = "" if r["wired"] else " (not wired)"
        lines.append(f"  [{r['origin']}] {r['name']}  slot={r['slot']}  {r['access']}{wired}")
    if flow["removed_roles"]:
        lines.append("  removed: " + ", ".join(flow["removed_roles"]))
    lines.append("routing:")
    for r in flow["routing"]:
        cond = "default" if r.get("default") else json.dumps(r["when"], sort_keys=True)
        tier = f" tier={r['tier']}" if r["tier"] else ""
        lines.append(f"  [{r['origin']}] {r['id']}: {cond} -> {r['role']}{tier}")
    lines.append("steps:")
    for s in flow["steps"]:
        lines.append(f"  [{s['origin']}] {s['id']}  at={','.join(s['at'])}  {s['kind']}  "
                     f"on_fail={s['on_fail']} (not wired)")
    lines.append("ports:")
    for name, p in flow["ports"].items():
        lines.append(f"  [{p['origin']}] {name} = {p['impl']}")
    if flow["extensions"]:
        lines.append("extensions:")
        for e in flow["extensions"]:
            lines.append(f"  [user] {e['name']}  {e['kind']}  {e['source']} (not wired)")
    for note in flow["not_wired"]:
        lines.append(f"not wired: {note}")
    return "\n".join(lines)


def flow_cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="hpipe flow")
    sub = parser.add_subparsers(dest="flow_command", required=True)
    p = sub.add_parser("show", help="print the effective flow")
    p.add_argument("--repo", default=".", type=Path)
    p.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    try:
        flow = effective_flow(args.repo)
    except ExtensionError as exc:
        print(f"hpipe flow show: {len(exc.errors)} error(s)", file=sys.stderr)
        for e in exc.errors:
            print(f"  {e}", file=sys.stderr)
        return 2
    print(json.dumps(flow, indent=2) if args.as_json else _render_text(flow))
    return 0
