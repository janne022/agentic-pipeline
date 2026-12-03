"""conventions: manifest-level declared toolchain defaults (card t_ef540eb0).

D-V2 schema: three keys, each `auto`-capable. D-V1: validated at load,
returned on `Manifest.conventions` — nothing enters GATE_KEYS /
CANONICAL_GENERIC / LADDER_ORDER / GENERIC_ORDER, and nothing here can change
an exit code of the gate ladder.

This module is deliberately manifest-schema-only: `manifest.py` imports it
(the vendored flat-module layout copies both side by side, so
`init._flat`'s `from conventions import ...` rewrite keeps working), and it
must NOT import the report machinery back — that is why the schema lives
apart from the `apipe conventions` report in `conventions.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

JS_PACKAGE_MANAGERS = ("pnpm", "npm", "yarn", "bun", "auto")
PYTHON_ENVS = ("uv", "pip", "poetry", "conda", "auto")
MULTI_PROJECT_ORCHESTRATORS = ("aspire", "none", "auto")

CONVENTIONS_DEFAULTS: dict[str, str] = {
    "js_package_manager": "pnpm",
    "python_env": "uv",
    # g0:allow:secrets t_ef540eb0 — one marker per flagged line: each literal
    # below is a manifest key name (D-V2), not a secret.
    "multi_project_orchestrator": "aspire",  # g0:allow:secrets t_ef540eb0
}

_CONVENTIONS_ALLOWED: dict[str, tuple[str, ...]] = {
    "js_package_manager": JS_PACKAGE_MANAGERS,
    "python_env": PYTHON_ENVS,
    # g0:allow:secrets t_ef540eb0 (manifest key names, not secrets; D-V2)
    "multi_project_orchestrator": MULTI_PROJECT_ORCHESTRATORS,  # g0:allow:secrets t_ef540eb0
}

# Per-repo settings kept in prose until now (#416). Declaring one changes no
# behaviour yet: the consumers (agent-led init, BDD) read them later. Same
# semantics as the three keys above: absent = undeclared default, `auto` =
# detect, a stated value = declared fact.
ON_OFF = ("on", "off")

#: Languages the graph extractor really parses
#: (`repo_graph.extract.PARSER_LANGUAGES`). This module may not import that
#: package; `tests/test_conventions_settings.py` ties the two together.
GRAPH_LANGUAGES = ("python", "typescript", "tsx")

SETTINGS_DEFAULTS: dict[str, str | list[str]] = {
    "repo_kind": "auto",
    "ui_library": "auto",
    "ui_styling": "auto",
    "design_workflow": "off",
    "bdd": "on",
    "bdd_runner": "auto",
    "e2e_runner": "auto",
    "architecture": "vertical-slice",
    "graph_at_init": "on",
    "graph_languages": "auto",
    "service_agent_files": "off",
}

_SETTINGS_ALLOWED: dict[str, tuple[str, ...]] = {
    "repo_kind": (
        "frontend", "backend", "fullstack", "library", "cli", "infra", "auto",
    ),
    "ui_library": ("shadcn", "heroui", "mui", "radix", "other", "none", "auto"),
    "ui_styling": (
        "tailwind", "css-modules", "vanilla-extract", "styled-components",
        "css", "other", "none", "auto",
    ),
    "design_workflow": ON_OFF,
    "bdd": ON_OFF,
    "bdd_runner": ("cucumber-js", "pytest-bdd", "reqnroll", "other", "none", "auto"),
    "e2e_runner": ("playwright", "cypress", "other", "none", "auto"),
    "architecture": (
        "vertical-slice", "layered", "clean", "modular-monolith", "other", "auto",
    ),
    "graph_at_init": ON_OFF,
    "graph_languages": GRAPH_LANGUAGES + ("auto",),
    "service_agent_files": ON_OFF,
}

#: Keys that accept YAML booleans (PyYAML reads unquoted on/off as bool).
_ON_OFF_KEYS = frozenset(k for k, v in _SETTINGS_ALLOWED.items() if v == ON_OFF)

_ALL_ALLOWED: dict[str, tuple[str, ...]] = {
    **_CONVENTIONS_ALLOWED,
    **_SETTINGS_ALLOWED,
}


def schema_default(key: str) -> str | list[str]:
    """The schema default of a known key (what an undeclared key reports)."""
    value = {**CONVENTIONS_DEFAULTS, **SETTINGS_DEFAULTS}[key]
    return list(value) if isinstance(value, list) else value


def schema_allowed(key: str) -> list[str]:
    """The allowed values of a known key, in schema order."""
    return list(_ALL_ALLOWED[key])


@dataclass
class Conventions:
    """The repo's declared toolchain defaults (D-V2). `auto` defers to artifacts.

    `declared` records whether the repo expressed an opinion at all: an
    absent `conventions:` block means every key is UNDECLARED (D-V9) — the
    defaults are then proposals for `init` to *state*, not facts about the
    repo, and the report must be able to say "not declared" honestly. This
    is why `Conventions` is not a plain dict of defaults.

    `declared_keys` records WHICH keys carry an opinion (qa-judge round-2
    blocker): a partial block (`multi_project_orchestrator: none` only)
    declares that one key, and nothing else. The D-V2 defaults for the other
    keys remain proposals — `is_declared(key)` gates every place the report
    turns a value into a claim ("declares X"), not the block-level flag.
    """

    js_package_manager: str = CONVENTIONS_DEFAULTS["js_package_manager"]
    python_env: str = CONVENTIONS_DEFAULTS["python_env"]
    # g0:allow:secrets t_ef540eb0 — the key name below is the manifest
    # vocabulary (D-V2), not a secret; the sweep fires on its length alone.
    multi_project_orchestrator: str = CONVENTIONS_DEFAULTS["multi_project_orchestrator"]  # g0:allow:secrets t_ef540eb0
    repo_kind: str = "auto"
    ui_library: str = "auto"
    ui_styling: str = "auto"
    design_workflow: str = "off"
    bdd: str = "on"
    bdd_runner: str = "auto"
    e2e_runner: str = "auto"
    architecture: str = "vertical-slice"
    graph_at_init: str = "on"
    graph_languages: str | list[str] = "auto"
    service_agent_files: str = "off"
    declared: bool = field(default=False)
    declared_keys: frozenset[str] = field(default_factory=frozenset)

    def is_declared(self, key: str) -> bool:
        """This key is a fact the repo stated, not a D-V2 default."""
        return key in self.declared_keys  # g0:allow:secrets t_ef540eb0

    def to_dict(self) -> dict[str, str | list[str]]:
        # g0:allow:secrets t_ef540eb0 — manifest key names below (D-V2), not
        # secrets; the entropy sweep fires on the pipeline's own vocabulary.
        out: dict[str, str | list[str]] = {
            "js_package_manager": self.js_package_manager,  # g0:allow:secrets t_ef540eb0
            "python_env": self.python_env,
            "multi_project_orchestrator": self.multi_project_orchestrator,  # g0:allow:secrets t_ef540eb0
        }
        for key in SETTINGS_DEFAULTS:
            value = getattr(self, key)
            out[key] = list(value) if isinstance(value, list) else value
        return out


def validate_conventions(  # g0:allow:secrets t_ef540eb0
    conventions_raw: object, errors: list[str], warnings: list[str]
) -> Conventions:
    """Validate the `conventions:` block. Absent -> D-V2 defaults, UNDECLARED.

    Errors carry the key and the full allowed-value list (acceptance: an
    invalid value exits 2 with a message naming the allowed values).
    """
    del warnings  # reserved: unknown keys may become warnings later
    if conventions_raw is None:
        return Conventions(declared=False)
    if not isinstance(conventions_raw, dict):
        errors.append("conventions: must be a mapping")
        return Conventions(declared=False)
    stated = set()
    for key in conventions_raw:
        if key not in _ALL_ALLOWED:
            errors.append(
                f"conventions.{key}: unknown conventions key "
                f"(allowed: {', '.join(_ALL_ALLOWED)})"
            )
        else:
            stated.add(key)
    conv = Conventions(declared=True, declared_keys=frozenset(stated))
    for key, allowed in _ALL_ALLOWED.items():
        value = conventions_raw.get(key)
        if value is None:
            continue  # absent key -> that key's default (still UNDECLARED)
        if key == "graph_languages":
            checked = _check_graph_languages(value, allowed)
            if checked is None:
                errors.append(_unknown_value(key, value, allowed))
            else:
                conv.graph_languages = checked
            continue
        if key in _ON_OFF_KEYS and isinstance(value, bool):
            value = "on" if value else "off"  # PyYAML reads unquoted on/off
        if not isinstance(value, str) or value not in allowed:
            errors.append(_unknown_value(key, value, allowed))
        else:
            setattr(conv, key, value)
    return conv


def _unknown_value(key: str, value: object, allowed: tuple[str, ...]) -> str:
    return (
        f"conventions.{key}: unknown value {value!r} "
        f"(allowed: {', '.join(allowed)})"
    )


def _check_graph_languages(
    value: object, allowed: tuple[str, ...]
) -> str | list[str] | None:
    """`auto`, or a nonempty duplicate-free list of allowed languages."""
    if value == "auto":
        return "auto"
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, str) and v in allowed and v != "auto" for v in value)
        or len(set(value)) != len(value)
    ):
        return None
    return list(value)
