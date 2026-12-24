"""Enumerate the real feature surfaces, as registry ids (issue #335).

Each function reads the code that defines a surface, never a hand list, so a
new subcommand, tool, gate, role, skill or hook shows up here the moment it
exists. `tests/test_features_registry.py` compares these ids with
`features.REGISTRY`.

Importing this module is cheap: every enumerator imports what it reads lazily.
"""

from __future__ import annotations

import argparse
import ast
import inspect
from pathlib import Path
from typing import Callable

# Dispatchers that hand argv to their own parser. Their subcommands are
# enumerated by letting that parser build itself. `controller` is registered
# as one feature: its ~30 operations are one subsystem.
_NESTED_DISPATCHERS = ("agent", "analytics", "install", "opencode", "run-trace")
_LEAF_DISPATCHERS = ("controller",)


class _Captured(Exception):
    def __init__(self, parser: argparse.ArgumentParser) -> None:
        super().__init__("parser captured")
        self.parser = parser


def _capture_parser(call: Callable[[], object]) -> argparse.ArgumentParser:
    """Run `call` until it parses arguments and return that parser, unparsed."""
    original = argparse.ArgumentParser.parse_args

    def grab(self, *args, **kwargs):  # noqa: ANN001
        raise _Captured(self)

    argparse.ArgumentParser.parse_args = grab  # type: ignore[method-assign]
    try:
        call()
    except _Captured as cap:
        return cap.parser
    finally:
        argparse.ArgumentParser.parse_args = original  # type: ignore[method-assign]
    raise RuntimeError("the entry point returned without building an argparse parser")


def _children(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    out: dict[str, argparse.ArgumentParser] = {}
    for action in parser._actions:  # noqa: SLF001 - argparse has no public walk
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            out.update(action.choices)
    return out


def _leaves(prefix: str, parser: argparse.ArgumentParser) -> set[str]:
    kids = _children(parser)
    if not kids:
        return {prefix}
    found: set[str] = set()
    for name, child in kids.items():
        found |= _leaves(f"{prefix} {name}", child)
    return found


def _hand_dispatched_names() -> set[str]:
    """Names `cli.main` routes on `argv[0] == "<name>"` before argparse runs."""
    from . import cli

    names: set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(cli.main))):
        if (isinstance(node, ast.Compare) and isinstance(node.left, ast.Subscript)
                and isinstance(node.left.value, ast.Name) and node.left.value.id == "argv"
                and len(node.comparators) == 1
                and isinstance(node.comparators[0], ast.Constant)
                and isinstance(node.comparators[0].value, str)):
            names.add(node.comparators[0].value)
    return names


def cli_ids() -> set[str]:
    from . import cli

    top = _capture_parser(lambda: cli.main(["__probe__"]))
    commands = set(_children(top)) | _hand_dispatched_names()
    entry_points: dict[str, Callable[[], object]] = {
        "agent": lambda: __import__("agentic_pipeline.agent_render", fromlist=["x"]).agent_cli_main([]),
        "install": lambda: __import__("agentic_pipeline.install_claude", fromlist=["x"]).install_cli_main([]),
        "opencode": lambda: __import__("agentic_pipeline.opencode_adapter", fromlist=["x"]).opencode_cli_main([]),
        "run-trace": lambda: __import__("agentic_pipeline.run_trace", fromlist=["x"]).run_trace_main([]),
        "analytics": lambda: __import__("agentic_pipeline.analytics.command", fromlist=["x"]).analytics_main([]),
    }
    ids: set[str] = set()
    top_children = _children(top)
    for name in commands:
        if name in _NESTED_DISPATCHERS:
            for leaf in _leaves(name, _capture_parser(entry_points[name])):
                ids.add(f"cli:{leaf}")
        elif name in _LEAF_DISPATCHERS or name not in top_children:
            ids.add(f"cli:{name}")
        else:
            for leaf in _leaves(name, top_children[name]):
                ids.add(f"cli:{leaf}")
    return ids


def _hand_entry_points() -> dict[str, Callable[[], object]]:
    """Hand-dispatched commands that parse their own subcommands, by name.

    `cli_ids()` counts them as leaves (one feature each); a call recorder needs
    the second word. Every other hand-dispatched command is flat (no
    subparsers) except `controller`, which stays one name.
    """
    def call(module: str, func: str) -> Callable[[], object]:
        return lambda: getattr(__import__(f"agentic_pipeline.{module}", fromlist=["x"]), func)([])

    return {
        "ticket": call("tickets", "ticket_main"),
        "labels": call("labels", "labels_main"),
        "ext": call("extensions", "ext_cli_main"),
        "flow": call("extensions", "flow_cli_main"),
    }


def cli_call_ids() -> set[str]:
    """CLI ids as a call recorder sees them: at most two words (`cli:ticket brief`).

    Everything in `cli_ids()`, cut to two words, plus the second word of the
    hand-dispatched commands that have subcommands. The bare dispatcher name
    stays, for a call with no or an unknown second word. `controller` is one name.
    """
    ids = {"cli:" + " ".join(i[4:].split()[:2]) for i in cli_ids()}
    for name, entry in _hand_entry_points().items():
        for child in _children(_capture_parser(entry)):
            ids.add(f"cli:{name} {child}")
    return ids


def mcp_ids() -> set[str]:
    from .mcp_tools import TOOL_NAMES

    return {f"mcp:{name}" for name in TOOL_NAMES}


def mcp_dev_ids() -> set[str]:
    from .dev_mcp_tools import TOOL_NAMES

    return {f"mcp-dev:{name}" for name in TOOL_NAMES}


def gate_ids() -> set[str]:
    from .manifest import CANONICAL_GENERIC, GATE_KEYS

    names = set(CANONICAL_GENERIC) | {key.replace("_", "-") for key in GATE_KEYS}
    names.add("doc-claims")  # declared by the `doc_claims:` block, not a GATE_KEYS entry
    names.add("architecture")  # declared by the `architecture:` section
    return {f"gate:{name}" for name in names}


def role_ids() -> set[str]:
    import json

    from .agent_roles import DATA, OPTIONAL_ROLES, REQUIRED_ROLES

    manifest = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    names = {role["name"] for role in manifest["roles"]}
    return {f"role:{name}" for name in names | set(REQUIRED_ROLES) | set(OPTIONAL_ROLES)}


def skills_dir(root: Path | None = None) -> Path:
    """`skills/` under `root` (default: the current directory, i.e. the checkout)."""
    return (root if root is not None else Path.cwd()) / "skills"


def skill_ids(root: Path | None = None) -> set[str]:
    """Every folder under `skills/`; empty when not running from a checkout."""
    skills = skills_dir(root)
    if not skills.is_dir():
        return set()
    return {f"skill:{d.name}" for d in skills.iterdir() if d.is_dir()}


def hook_ids() -> set[str]:
    from .install_claude import DESIGN_HOOKS, HOOK_MATCHER

    assert HOOK_MATCHER  # the guard hook is installed through this matcher
    return {"hook:pipeline-guard"} | {f"hook:impeccable-{event}" for event in DESIGN_HOOKS}


def guard_ids() -> set[str]:
    # Deferred (#335, PR 2): read RULE_IDS from plugins/pipeline-guard once it exists.
    return set()


ENUMERATORS: dict[str, Callable[[], set[str]]] = {
    "cli": cli_ids,
    "mcp": mcp_ids,
    "mcp-dev": mcp_dev_ids,
    "gate": gate_ids,
    "guard": guard_ids,
    "hook": hook_ids,
    "role": role_ids,
    "skill": skill_ids,
}
