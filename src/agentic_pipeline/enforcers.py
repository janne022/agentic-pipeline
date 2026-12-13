"""Typed enforcer references and the check that each one exists (#475, #602).

A rule or a decision names what enforces it. The forms:

* ``gate:<name>``, ``ci:<job>``, ``hook:<guard rule id>``, ``github:<setting>``
* ``test:<path>::<name>`` and ``code:<path>::<name>`` (a function or class defined there)
* ``lint:ruff:<code>`` (selected in ``[tool.ruff.lint]`` of pyproject.toml) and
  ``lint:mypy:<setting-or-module>`` (a ``[tool.mypy]`` key, or a module that
  ``files`` or ``[[tool.mypy.overrides]]`` configures)
* ``contract:<name>`` (the ``name`` of a ``[[tool.apipe.architecture.contracts]]``, or of a
  layer, ``forbidden`` or ``independent`` entry of the manifest's ``architecture:`` section)
* ``none:#<n>`` (nothing enforces it yet; the issue tracks it; not checked online)

Used by ``tests/test_rule_enforcers.py`` and the decisions compiler. No network.
"""

from __future__ import annotations

import ast
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

import yaml

FORM_RE = re.compile(
    r"^(?P<kind>gate|test|hook|ci|github|code|lint|contract|none):(?P<ref>\S+)$"
)
GITHUB_SETTINGS = frozenset({"main-ruleset-required-unit", "main-ruleset-pull-request"})
LINT_TOOLS = ("ruff", "mypy")
RUFF_CODE_RE = re.compile(r"[A-Z]+[0-9]*")


@dataclass(frozen=True)
class Known:
    """What an enforcer may point at, read from the repository by `load_known`."""

    root: Path
    gates: frozenset[str]
    jobs: frozenset[str]
    hook_rules: frozenset[str]
    github: frozenset[str] = GITHUB_SETTINGS


def _defines(path: Path, name: str) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return False
    return any(
        isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name
        for n in ast.walk(tree)
    )


def _pyproject(root: Path) -> dict:
    try:
        return tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def contract_names(root: Path) -> frozenset[str]:
    """Names of the contracts in `[tool.apipe.architecture]` of pyproject.toml."""
    arch = _pyproject(root).get("tool", {}).get("apipe", {}).get("architecture", {})
    return frozenset(str(c["name"]) for c in arch.get("contracts", []) if "name" in c)


def manifest_contract_names(root: Path) -> frozenset[str]:
    """Names of the layers, forbidden and independent entries of the manifest's
    `architecture:` section (#601); empty when there is none."""
    arch = _yaml(root / ".apipe" / "pipeline.yaml").get("architecture")
    if not isinstance(arch, dict):
        return frozenset()
    names: set[str] = set()
    for section in ("layers", "forbidden", "independent"):
        entries = arch.get(section)
        if isinstance(entries, list):
            names.update(str(e["name"]) for e in entries if isinstance(e, dict) and "name" in e)
    return frozenset(names)


def _ruff_selected(root: Path, code: str) -> bool:
    lint = _pyproject(root).get("tool", {}).get("ruff", {}).get("lint", {})
    selected = [str(s) for s in lint.get("select", [])]
    ignored = [str(s) for s in lint.get("ignore", [])]
    return any(code.startswith(s) for s in selected) and not any(code.startswith(i) for i in ignored)


def _mypy_configured(root: Path, ref: str) -> bool:
    mypy = _pyproject(root).get("tool", {}).get("mypy", {})
    value = mypy.get(ref)
    if ref not in ("files", "overrides") and value not in (None, False, "", []):
        return True
    for override in mypy.get("overrides", []):
        mods = override.get("module", [])
        if ref in ([mods] if isinstance(mods, str) else mods):
            return True
    dotted = ref.replace(".", "/")
    return any(dotted in str(f) for f in mypy.get("files", []))


def check_enforcer(enforcer: str, known: Known) -> str | None:
    """None when the enforcer is well formed and exists, else the reason it is not."""
    m = FORM_RE.match(enforcer)
    if not m:
        return f"unknown enforcer form {enforcer!r}"
    kind, ref = m["kind"], m["ref"]
    if kind == "none":
        return None if re.fullmatch(r"#[1-9]\d*", ref) else f"{enforcer!r}: none needs an issue, none:#<n>"
    if kind == "gate":
        return None if ref in known.gates else f"{enforcer!r}: no such gate"
    if kind == "ci":
        return None if ref in known.jobs else f"{enforcer!r}: no such job in the workflow"
    if kind == "hook":
        return None if ref in known.hook_rules else f"{enforcer!r}: no such guard rule id"
    if kind == "github":
        return None if ref in known.github else f"{enforcer!r}: not a listed github setting"
    if kind == "contract":
        if ref in contract_names(known.root) or ref in manifest_contract_names(known.root):
            return None
        return (f"{enforcer!r}: no such contract in [tool.apipe.architecture] of "
                "pyproject.toml or in the architecture section of .apipe/pipeline.yaml")
    if kind == "lint":
        tool, _, name = ref.partition(":")
        if tool not in LINT_TOOLS or not name:
            return f"{enforcer!r}: needs lint:ruff:<code> or lint:mypy:<setting-or-module>"
        if tool == "ruff":
            if not RUFF_CODE_RE.fullmatch(name):
                return f"{enforcer!r}: {name!r} is not a ruff rule code"
            if not _ruff_selected(known.root, name):
                return f"{enforcer!r}: {name} is not selected in [tool.ruff.lint] of pyproject.toml"
            return None
        if not _mypy_configured(known.root, name):
            return f"{enforcer!r}: {name} is not configured in [tool.mypy] of pyproject.toml"
        return None
    path, sep, name = ref.partition("::")
    if not sep or not name:
        return f"{enforcer!r}: needs <path>::<name>"
    file = known.root / path
    if not file.is_file():
        return f"{enforcer!r}: no such file"
    if kind == "test" and not name.startswith("test"):
        return f"{enforcer!r}: not a test function"
    return None if _defines(file, name) else f"{enforcer!r}: {name} not defined in {path}"


def check_enforcer_list(enforcers: list[str], known: Known) -> list[str]:
    """Reasons an `enforced_by` list is wrong: empty, a bad entry, or `none:` mixed."""
    if not enforcers:
        return ["enforced_by is empty"]
    problems = [why for e in enforcers if (why := check_enforcer(e, known))]
    if len(enforcers) > 1 and any(e.startswith("none:") for e in enforcers):
        problems.append("none: cannot be mixed with another enforcer")
    return problems


def _yaml(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def load_known(root: Path) -> Known:
    """Gates, jobs and guard rule ids of the repository at root; empty where a file is absent."""
    from . import guard_plugin, manifest

    cfg = _yaml(root / ".apipe" / "pipeline.yaml")
    flow = _yaml(root / ".github" / "workflows" / "pipeline.yml")
    gates = {g.replace("_", "-") for g in (cfg.get("gates") or {})} | set(manifest.CANONICAL_GENERIC)
    return Known(root, frozenset(gates), frozenset(flow.get("jobs") or {}), frozenset(guard_plugin.RULE_IDS))


def decision_errors(records: list, root: Path) -> list[str]:
    """Every accepted record names its enforcer, and each enforcer exists (#602).

    Records of other statuses may carry `enforced_by`; it is checked if present. Kept
    out of decisions.py, which is vendored into CI with only pyyaml.
    """
    known = load_known(root)
    errors: list[str] = []
    for record in records:
        if not record.enforced_by:
            if record.status == "accepted":
                errors.append(
                    f"{record.path}: accepted record '{record.key}' has no enforced_by "
                    "(a non-empty list: gate:, test:, code:, hook:, ci:, lint:, contract: "
                    "or none:#<issue>; see docs/rule-enforcers.md)"
                )
            continue
        for why in check_enforcer_list(record.enforced_by, known):
            errors.append(f"{record.path}: record '{record.key}' enforced_by: {why}")
    return errors


def load_checked(root: Path) -> tuple[list, list[str]]:
    """`decisions.load_decisions` plus the enforcer errors: the compiler's view."""
    from . import decisions

    records, errors = decisions.load_decisions(root)
    return records, errors + decision_errors(records, root)
