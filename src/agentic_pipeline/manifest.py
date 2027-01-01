"""pipeline.yaml manifest: load/validate per t_0b7d66f8 comment 7 (binding).

Exit code 2 = config error throughout: caller maps ManifestError -> 2.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .docclaims import DEFAULT_ID_PATTERN as DOC_CLAIMS_ID_PATTERN
from .docclaims import DEFAULT_MARKDOWN as DOC_CLAIMS_MARKDOWN

from .conventions_schema import Conventions, validate_conventions


class ManifestError(Exception):
    """Config error — carries the list of human-readable error strings."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


#: ``release.owner_paths`` without the key (#829): what later agent sessions load as their instructions.
DEFAULT_OWNER_PATHS = ("CLAUDE.md", "AGENTS.md", "CLAUDE.local.md", ".claude/skills/", ".claude/commands/", "skills/")


def _err(errors: list[str], msg: str) -> None:
    errors.append(msg)


def _require_str(errors: list[str], where: str, v: Any) -> str:
    if not isinstance(v, str) or not v.strip():
        _err(errors, f"{where}: must be a non-empty string")
        return ""
    return v


def _reject_multiline_cmd(errors: list[str], where: str, v: Any) -> None:
    """A command the workflow template emits as `run: <cmd>` must be one line.

    The template writes the value verbatim on the `run:` line, so a YAML block
    scalar leaves its continuation lines at column 0 and the emitted
    pipeline.yml no longer parses (P6a pilot defect, t_17e366ac). Refuse at
    validation time (exit-2 semantics) and name the offending lines.
    """
    if isinstance(v, str) and "\n" in v:
        extra = [ln.strip() for ln in v.splitlines() if ln.strip()][1:]
        _err(
            errors,
            f"{where}: cmd must be a single line — multi-line cmd corrupts the "
            "generated `run:` block (offending lines: " + "; ".join(extra) + ")",
        )


def _valid_runs_on(runs_on) -> bool:
    return bool((isinstance(runs_on, str) and runs_on.strip()) or
                (isinstance(runs_on, list) and runs_on and
                 all(isinstance(label, str) and label.strip() for label in runs_on)))


@dataclass
class GateSpec:
    cmd: str
    workdir: str = "."
    timeout_minutes: int = 15
    env: dict[str, str] = field(default_factory=dict)
    # CI environment for the command: None = detect, "node" = JS toolchain
    # and dependency install, "none" = checkout only.
    setup: str | None = None
    # Per-gate runner override (same shape as `ci.runs_on`); None = inherit.
    runs_on: str | list[str] | None = None


# Closed set for `gates.<name>.setup`.
GATE_SETUP_VALUES = ("node", "none")


@dataclass
class ContractDriftSpec:
    spec: str
    gen_cmd: str
    check_cmd: str
    fail_hint: str | None = None


@dataclass
class ContractOrphansSpec:
    """The `gates.contract_orphans:` marker (t_721843ff).

    Deliberately EMPTY: the gate takes no options. Its source (the graph
    projection) and its scope (the actionable unmatched rows the diff
    touches) are the toolkit's answer, not per-repo configuration — an
    option here would be a knob nobody can defend a second value for. The
    block's PRESENCE is the declaration: building a graph is not free, so
    a repo that does not name the block gets no gate, no graph build, and
    no FAIL.
    """


@dataclass
class E2ESpec:
    cmd: str = ""
    workdir: str = "."
    services: list[str] = field(default_factory=list)
    compose_file: str = "docker-compose.yml"
    artifacts_dir: str = ".apipe/artifacts/e2e"
    journeys_precheck: bool = True
    # CI job shape, same meaning as on GateSpec (#358: a browser-test job).
    timeout_minutes: int = 15
    setup: str | None = None
    runs_on: str | list[str] | None = None


@dataclass
class DocClaimsSpec:
    """The `doc_claims:` block — the DECLARED doc-claims gate (t_d52ecb42).

    A citation/table check needs a per-repo answer to "which file is the
    decision register", so unlike the five generic gates it cannot run with
    zero manifest: a repo that declares nothing gets no gate and no FAIL.

    The three fields are independent. `citation_registers` names one register
    per identifier namespace; `markdown` is the file set BOTH checks scan;
    `id_pattern` is the citation grammar (unbounded quantifier — a two-digit
    ceiling stops matching once the register reaches three digits).
    """

    citation_registers: list[str] = field(default_factory=list)
    markdown: list[str] = field(default_factory=lambda: list(DOC_CLAIMS_MARKDOWN))
    id_pattern: str = DOC_CLAIMS_ID_PATTERN


@dataclass(frozen=True)
class ArchLayer:
    """One `architecture.layers[]` entry: a name and the globs of its files."""

    name: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class ArchForbidden:
    """One `architecture.forbidden[]` entry: no file of `from_` depends on a file of `to`."""

    name: str
    from_: tuple[str, ...]
    to: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class ArchIndependent:
    """One `architecture.independent[]` entry: no group depends on another group."""

    name: str
    groups: tuple[tuple[str, ...], ...]
    reason: str


@dataclass(frozen=True)
class ArchitectureSpec:
    """The `architecture:` section (#601): what the repository's structure must stay.

    `layers` are ordered top first: a file of a layer may depend on its own layer
    and the layers below it, never on one above. Project-only and tighten-only:
    it is read from the committed manifest and from nothing else.
    """

    layers: tuple[ArchLayer, ...] = ()
    forbidden: tuple[ArchForbidden, ...] = ()
    independent: tuple[ArchIndependent, ...] = ()

    def names(self) -> tuple[str, ...]:
        """Every contract name, layers first."""
        return tuple(c.name for c in (*self.layers, *self.forbidden, *self.independent))


ARCHITECTURE_KEYS = ("layers", "forbidden", "independent")
_ARCH_ENTRY_KEYS = {
    "layers": ("name", "paths"),
    "forbidden": ("name", "from", "to", "reason"),
    "independent": ("name", "groups", "reason"),
}
_ARCH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z")


def _arch_globs(val: Any, where: str, errors: list[str]) -> tuple[str, ...] | None:
    """A non-empty list of repo-relative POSIX globs, or None after reporting."""
    if not isinstance(val, list):
        _err(errors, f"{where}: must be a list of globs")
        return None
    if not val:
        _err(errors, f"{where}: must not be empty")
        return None
    out: list[str] = []
    ok = True
    for i, g in enumerate(val):
        gw = f"{where}[{i}]"
        if not isinstance(g, str) or not g.strip():
            _err(errors, f"{gw}: must be a non-empty string")
            ok = False
        elif "\\" in g or g.startswith("/") or re.match(r"^[A-Za-z]:", g):
            _err(errors, f"{gw}: {g!r} must be a repo-relative glob with '/' separators")
            ok = False
        elif ".." in g.split("/"):
            _err(errors, f"{gw}: {g!r} must not contain '..'")
            ok = False
        elif g in out:
            _err(errors, f"{gw}: {g!r} is a duplicate entry")
            ok = False
        else:
            out.append(g)
    return tuple(out) if ok else None


def _arch_name(entry: dict[str, Any], where: str, seen: dict[str, str],
               errors: list[str]) -> str | None:
    name = entry.get("name")
    if not isinstance(name, str) or not _ARCH_NAME_RE.match(name):
        _err(errors, f"{where}.name: must be a name of letters, digits, '.', '_' or '-'")
        return None
    if name in seen:
        _err(errors, f"{where}.name: duplicate name {name!r} (already used by {seen[name]})")
        return None
    seen[name] = where
    return name


def _validate_architecture(val: Any, errors: list[str]) -> ArchitectureSpec | None:
    """Validate the optional top-level `architecture:` section.

    Every error names its path into the section. Which globs match no file is
    not decidable here (the manifest is read without the file list); that is
    `archgate.unmatched_globs`, a warning in `apipe install doctor` and an error
    in the gate with `APIPE_ARCHITECTURE_STRICT=1`.
    """
    if val is None:
        return None
    start = len(errors)
    if not isinstance(val, dict):
        _err(errors, "architecture: must be a mapping with layers, forbidden or independent")
        return None
    for key in val:
        if key not in ARCHITECTURE_KEYS:
            _err(errors, f"architecture.{key}: unknown key "
                         f"(allowed: {', '.join(ARCHITECTURE_KEYS)})")
    if not any(k in val for k in ARCHITECTURE_KEYS):
        _err(errors, "architecture: must declare at least one of "
                     f"{', '.join(ARCHITECTURE_KEYS)}")
    seen: dict[str, str] = {}
    layers: list[ArchLayer] = []
    forbidden: list[ArchForbidden] = []
    independent: list[ArchIndependent] = []
    layer_at: dict[str, int] = {}
    glob_layer: dict[str, str] = {}
    for section in ARCHITECTURE_KEYS:
        if section not in val:
            continue
        entries = val[section]
        if not isinstance(entries, list):
            _err(errors, f"architecture.{section}: must be a list")
            continue
        if not entries:
            _err(errors, f"architecture.{section}: must not be empty")
            continue
        allowed = _ARCH_ENTRY_KEYS[section]
        for i, entry in enumerate(entries):
            where = f"architecture.{section}[{i}]"
            if not isinstance(entry, dict):
                _err(errors, f"{where}: must be a mapping with {', '.join(allowed)}")
                continue
            bad = [k for k in entry if k not in allowed]
            for key in bad:
                _err(errors, f"{where}.{key}: unknown key (allowed: {', '.join(allowed)})")
            missing = [k for k in allowed if k not in entry]
            for key in missing:
                _err(errors, f"{where}.{key}: required")
            if bad or missing:
                continue
            if section == "layers" and isinstance(entry.get("name"), str) \
                    and entry["name"] in layer_at:
                _err(errors, f"{where}.name: layer {entry['name']!r} is listed twice "
                             f"(also architecture.layers[{layer_at[entry['name']]}])")
                continue
            name = _arch_name(entry, where, seen, errors)
            if name is None:
                continue
            if section == "layers":
                layer_at[name] = i
                paths = _arch_globs(entry["paths"], f"{where}.paths", errors)
                if paths is None:
                    continue
                clash = [g for g in paths if g in glob_layer]
                for g in clash:
                    _err(errors, f"{where}.paths: {g!r} is already in layer {glob_layer[g]!r}; "
                                 "a file belongs to one layer")
                if clash:
                    continue
                glob_layer.update({g: name for g in paths})
                layers.append(ArchLayer(name, paths))
                continue
            reason = entry["reason"]
            if not isinstance(reason, str) or not reason.strip():
                _err(errors, f"{where}.reason: must be a non-empty string")
                continue
            if section == "forbidden":
                src = _arch_globs(entry["from"], f"{where}.from", errors)
                dst = _arch_globs(entry["to"], f"{where}.to", errors)
                if src is not None and dst is not None:
                    forbidden.append(ArchForbidden(name, src, dst, reason.strip()))
                continue
            groups_raw = entry["groups"]
            if not isinstance(groups_raw, list) or not groups_raw:
                _err(errors, f"{where}.groups: must be a non-empty list of glob lists")
                continue
            if len(groups_raw) < 2:
                _err(errors, f"{where}.groups: needs at least two groups to be independent")
                continue
            groups = [_arch_globs(g, f"{where}.groups[{j}]", errors)
                      for j, g in enumerate(groups_raw)]
            if all(g is not None for g in groups):
                independent.append(ArchIndependent(
                    name, tuple(g for g in groups if g is not None), reason.strip()))
    if len(errors) > start:
        return None
    return ArchitectureSpec(tuple(layers), tuple(forbidden), tuple(independent))


# The wheel's distribution name is split so this vendored module never spells
# the package name (a vendored copy must carry no reference to the package).
DEFAULT_GATE_WHEEL_URL = (
    "https://github.com/janne022/agentic-pipeline/releases/download/"
    "v{version}/agentic_" "pipeline-{version}-py3-none-any.whl"
)
_GATE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_GATE_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_GATE_URL_RE = re.compile(r"^https://[A-Za-z0-9][A-Za-z0-9._~:/?&=%+@-]*\.whl$")
_GATE_SOURCE_KEYS = ("mode", "version", "sha256", "url")


@dataclass(frozen=True)
class GateSource:
    """Where the gate code comes from: the vendored copy, or a pinned release."""

    mode: str = "vendored"
    version: str | None = None
    sha256: str | None = None
    url: str | None = None  # effective wheel URL (release mode only)

    @property
    def wheel_name(self) -> str | None:
        return self.url.rsplit("/", 1)[-1] if self.url else None


@dataclass
class Manifest:
    version: int = 1
    owner: str | None = None
    name: str | None = None
    default_branch: str | None = None
    base: str | None = None
    stacks: list[str] = field(default_factory=list)
    gates: dict[str, Any] = field(default_factory=dict)
    ci_provider: str = "github-actions"
    ci_required_checks: list[str] = field(default_factory=list)
    ci_contract: str | None = None
    db_guard_pattern: str = r"(?:^|[_\-.])(?:test|ci)(?:$|[_\-.])"
    pnpm_minimum_release_age: int = 4320
    deps_popularity: dict[str, int] = field(default_factory=dict)
    deps_max_age_days: int = 90
    journeys_dir: str = ".apipe/journeys"
    axe: bool | None = None
    doc_claims: DocClaimsSpec | None = None
    architecture: ArchitectureSpec | None = None
    vendored: list[str] = field(default_factory=list)
    features: list[FeatureDecl] = field(default_factory=list)
    gate_source: GateSource = field(default_factory=GateSource)
    release_enabled: bool = False
    release_auto_merge: bool = False
    release_owner_paths: list[str] = field(default_factory=lambda: list(DEFAULT_OWNER_PATHS))
    release_full_suite: str = ""  # a workflow file name in .github/workflows/; empty: no such wait
    approvals_allowed_signers: str | None = None
    approvals_require_signature: list[str] = field(default_factory=list)
    conventions: Conventions = field(default_factory=Conventions)
    raw: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def load_validate(path: Path) -> Manifest:
    """Parse + validate the manifest at `path`.

    Missing file is valid: implicit version 1, empty manifest (defaults apply).
    Raises ManifestError (exit-2 semantics) on any validation failure.
    """
    if not Path(path).exists():
        return Manifest()

    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ManifestError([f"manifest: invalid YAML ({e})"]) from e

    if raw is None:
        return Manifest()
    if not isinstance(raw, dict):
        raise ManifestError(["manifest: top level must be a mapping"])

    return validate_mapping(raw, Path(path))


# Sections `apipe ext validate` checks. This module is vendored into CI with
# only pyyaml, so it cannot import the loader: it warns and points at it.
UNWIRED_SECTIONS = ("flow", "ports", "extensions")


def _validate_owner_paths(value: Any, errors: list[str]) -> list[str]:
    """``release.owner_paths``: ``folder/`` from the root, a bare file name, or one exact path. No globs.

    A spelling that could never match a path of a diff is an error, not an entry that protects nothing."""
    if not isinstance(value, list):
        _err(errors, "release.owner_paths: must be a list of strings")
        return []
    for i, entry in enumerate(value):
        if not isinstance(entry, str) or not entry or entry != entry.strip():
            _err(errors, f"release.owner_paths[{i}]: must be a non-empty string without surrounding blanks")
        elif (entry.startswith("/") or "\\" in entry or "*" in entry or re.match(r"[A-Za-z]:", entry)
              or any(part in ("", ".", "..") for part in entry.removesuffix("/").split("/"))):
            _err(errors, f"release.owner_paths[{i}]: must be a path from the repository's root with '/' and "
                         f"without '..', '.' or '*', not {entry!r}")
    return list(value)


def validate_mapping(raw: dict[str, Any], path: Path) -> Manifest:
    """Validate an already-parsed manifest mapping (`path` locates the repo)."""
    errors: list[str] = []
    warnings: list[str] = []

    version = raw.get("version", 1)
    if not isinstance(version, int) or isinstance(version, bool):
        _err(errors, "version: must be an integer")
    elif version != 1:
        _err(errors, f"version: unsupported version {version} (only 1)")

    if "repo" in raw and not isinstance(raw["repo"], dict):
        _err(errors, "repo: must be a mapping")

    if "base" in raw and raw["base"] is not None:
        if not isinstance(raw["base"], str) or not raw["base"].strip():
            _err(errors, "base: must be a non-empty string (the diff base ref)")

    gates: dict[str, Any] = {}
    if "gates" in raw and raw["gates"] is not None:
        gates_raw = raw["gates"]
        if not isinstance(gates_raw, dict):
            _err(errors, "gates: must be a mapping")
        else:
            for key, val in gates_raw.items():
                if key == "custom":
                    _err(
                        errors,
                        "gates.custom: custom gates are validated by "
                        "`apipe ext validate` but not run by this version; "
                        "refusing rather than skipping a declared gate",
                    )
                    continue
                if key not in GATE_KEYS:
                    _err(
                        errors,
                        f"gates.{key}: unknown gate key (allowed: {', '.join(GATE_KEYS)})",
                    )
                    continue
                if not isinstance(val, dict):
                    _err(errors, f"gates.{key}: must be a mapping")
                    continue
                gates[key] = _validate_gate(key, val, errors, Path(path))

    if "stacks" in raw and raw["stacks"] is not None:
        stacks = raw["stacks"]
        if not isinstance(stacks, list):
            _err(errors, "stacks: must be a list")
        else:
            for s in stacks:
                if not isinstance(s, str):
                    _err(errors, f"stacks: entries must be strings, got {s!r}")
                elif s not in KNOWN_STACKS:
                    warnings.append(f"stacks: unknown value {s!r} ignored (extensible)")

    if errors:
        raise ManifestError(errors)

    ci = raw.get("ci") or {}
    contract = ci.get("contract")
    if contract is not None and not re.fullmatch(r"[\w.-]+/[\w.-]+", str(contract)):
        _err(errors, f"ci.contract: '{contract}' does not match OWNER/REPO")
    provider = ci.get("provider", "github-actions")
    if provider != "github-actions":
        _err(errors, f"ci.provider: unknown provider {provider!r} (v1: github-actions)")
    if not _valid_runs_on(ci.get("runs_on", "ubuntu-latest")):
        _err(errors, "ci.runs_on: must be a non-empty runner label or non-empty list of labels")
    if "allow_fork_prs" in ci and not isinstance(ci["allow_fork_prs"], bool):
        _err(errors, "ci.allow_fork_prs: must be a boolean")
    required_checks = ci.get("required_checks") or _default_required_checks(raw, gates)
    canonical = set(CANONICAL_GENERIC) | {"doc-claims", "architecture"} | {
        k.replace("_", "-") for k in GATE_KEYS
    }
    for rc in required_checks:
        if rc not in canonical:
            _err(errors, f"ci.required_checks: unknown check name {rc!r}")

    if "cancel_run_on_failure" in ci:
        cancel = ci["cancel_run_on_failure"]
        produced = set(CANONICAL_GENERIC) | {"doc-claims", "architecture"} | {
            k.replace("_", "-") for k in gates
        }
        if not isinstance(cancel, list) or not cancel:
            _err(errors, "ci.cancel_run_on_failure: must be a non-empty list of gate job names")
        else:
            for c in cancel:
                if not isinstance(c, str) or not c.strip():
                    _err(errors, f"ci.cancel_run_on_failure: entries must be non-empty strings, got {c!r}")
                elif c not in produced:
                    _err(errors, f"ci.cancel_run_on_failure: {c!r} is not a gate job this manifest produces")

    db_guard = raw.get("db_guard") or {}
    db_pattern = db_guard.get("pattern", r"(?:^|[_\-.])(?:test|ci)(?:$|[_\-.])")
    try:
        re.compile(db_pattern)
    except re.error as e:
        _err(errors, f"db_guard.pattern: invalid regex ({e})")

    supply = raw.get("supply_chain") or {}
    min_age = supply.get("pnpm_minimumReleaseAge", 4320)
    if not isinstance(min_age, int) or isinstance(min_age, bool):
        _err(errors, "supply_chain.pnpm_minimumReleaseAge: must be an integer")

    # deps: block (t_57cd00ba D-E1, D-E5). A top-level configuration block for
    # the `apipe deps scan` subcommand — NOT a gate: it must never appear in
    # GATE_KEYS, LADDER_ORDER, CANONICAL_GENERIC or ci.required_checks (D-E7).
    # Unknown subkeys are ignored (open like the top level); the values that
    # WOULD be silently misread are validated here.
    deps = raw.get("deps") or {}
    if not isinstance(deps, dict):
        _err(errors, "deps: must be a mapping")
        deps = {}
    deps_popularity = {
        **{eco: threshold for eco, threshold in DEPS_DEFAULT_POPULARITY.items()},
        **(deps.get("popularity") or {}),
    }
    if isinstance(deps.get("popularity"), dict):
        for eco, threshold in deps["popularity"].items():
            if eco not in DEPS_DEFAULT_POPULARITY:
                _err(errors, f"deps.popularity.{eco}: unknown ecosystem "
                             f"(allowed: {', '.join(DEPS_DEFAULT_POPULARITY)})")
            elif not isinstance(threshold, int) or isinstance(threshold, bool) or threshold < 0:
                _err(errors, f"deps.popularity.{eco}: must be a non-negative integer")
    deps_max_age_days = deps.get("max_age_days", 90)
    if not isinstance(deps_max_age_days, int) or isinstance(deps_max_age_days, bool) \
            or deps_max_age_days <= 0:
        _err(errors, "deps.max_age_days: must be a positive integer")

    frontend = raw.get("frontend") or {}
    journeys_dir = frontend.get("journeys_dir", ".apipe/journeys")
    axe = frontend.get("axe")
    if axe is not None:
        warnings.append(
            "frontend.axe: reserved, not used yet (no accessibility check reads it); "
            "the value is parsed and kept"
        )
    if axe is None:
        axe = "node" in [s for s in (raw.get("stacks") or []) if isinstance(s, str)]

    # doc_claims: block (t_d52ecb42). The declared doc-claims gate. A repo that
    # omits the block gets no gate at all; a repo that names the block but no
    # register is a config error, because an empty register list would run the
    # citation check against nothing and report clean.
    doc_claims: DocClaimsSpec | None = None
    if raw.get("doc_claims") is not None:
        block = raw["doc_claims"]
        if not isinstance(block, dict):
            _err(errors, "doc_claims: must be a mapping")
        else:
            doc_claims = _validate_doc_claims(block, errors)

    architecture = _validate_architecture(raw.get("architecture"), errors)
    vendored = _validate_vendored(raw.get("vendored"), errors)
    features = _validate_features(raw.get("features"), errors)
    gate_source = _validate_gate_source(raw.get("gate_source"), "gate_source" in raw, errors)

    # release: block (#277). Off unless the repo says `release: {enabled: true}`;
    # submit_release merges through merge-exec only then. `auto_merge` (#829) lets
    # `apipe run` call it itself and needs `enabled: true`. Both strictly a bool.
    # `owner_paths` is what such a run leaves to the owner to merge; `full_suite`
    # names the workflow that has to pass on the head first.
    release = {"enabled": False, "auto_merge": False}
    owner_paths = list(DEFAULT_OWNER_PATHS)
    full_suite = ""
    if raw.get("release") is not None:
        block = raw["release"]
        if not isinstance(block, dict):
            _err(errors, "release: must be a mapping")
        else:
            for key in block:
                if key not in release and key not in ("owner_paths", "full_suite"):
                    _err(errors, f"release.{key}: unknown key (allowed: enabled, auto_merge, owner_paths, full_suite)")
            if "owner_paths" in block:
                owner_paths = _validate_owner_paths(block["owner_paths"], errors)
            for key in release:
                if key in block:
                    if not isinstance(block[key], bool):
                        _err(errors, f"release.{key}: must be a boolean")
                    else:
                        release[key] = block[key]
            if release["auto_merge"] and not release["enabled"]:
                _err(errors, "release.auto_merge: needs release.enabled: true")
            if "full_suite" in block:
                value = block["full_suite"]
                if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]*[A-Za-z0-9_-]\.ya?ml", value):
                    _err(errors, "release.full_suite: must be the file name of a workflow in .github/workflows/ "
                                 f"(*.yml or *.yaml, no path), not {value!r}")
                elif not release["auto_merge"]:
                    _err(errors, "release.full_suite: needs release.auto_merge: true")
                else:
                    full_suite = value

    # approvals: block (#279). Opt-in SSH-signed approvals; empty require_signature keeps names unauthenticated.
    approvals_signers, approvals_required = _validate_approvals(raw.get("approvals"), errors)

    if errors:
        raise ManifestError(errors)

    conventions = validate_conventions(raw.get("conventions"), errors, warnings)

    for section in UNWIRED_SECTIONS:
        if raw.get(section) is not None:
            warnings.append(
                f"{section}: declared but not wired in this version (nothing "
                "reads it yet); run `apipe ext validate` to check it"
            )

    if errors:
        raise ManifestError(errors)

    return Manifest(
        version=version,
        owner=(raw.get("repo") or {}).get("owner"),
        name=(raw.get("repo") or {}).get("name"),
        default_branch=(raw.get("repo") or {}).get("default_branch"),
        base=(raw.get("base") if isinstance(raw.get("base"), str) else None),
        stacks=[s for s in (raw.get("stacks") or []) if isinstance(s, str)],
        gates=gates,
        ci_provider=provider,
        ci_required_checks=list(required_checks),
        ci_contract=contract,
        db_guard_pattern=db_pattern,
        pnpm_minimum_release_age=min_age,
        deps_popularity=deps_popularity,
        deps_max_age_days=deps_max_age_days,
        journeys_dir=journeys_dir,
        axe=axe,
        doc_claims=doc_claims,
        architecture=architecture,
        vendored=vendored,
        features=features,
        gate_source=gate_source,
        release_enabled=release["enabled"],
        release_auto_merge=release["auto_merge"],
        release_owner_paths=owner_paths,
        release_full_suite=full_suite,
        approvals_allowed_signers=approvals_signers,
        approvals_require_signature=approvals_required,
        conventions=conventions,
        raw=raw,
        warnings=warnings,
    )


APPROVAL_KINDS = ("test_correction", "review_verdict")


def _validate_approvals(block: Any, errors: list[str]) -> tuple[str | None, list[str]]:
    """Validate ``approvals: {allowed_signers: <repo-relative path>, require_signature: [kinds]}``."""
    if block is None:
        return None, []
    if not isinstance(block, dict):
        _err(errors, "approvals: must be a mapping")
        return None, []
    for key in block:
        if key not in ("allowed_signers", "require_signature"):
            _err(errors, f"approvals.{key}: unknown key (allowed: allowed_signers, require_signature)")
    signers = block.get("allowed_signers")
    if signers is not None:
        if (not isinstance(signers, str) or not signers.strip() or signers.startswith(("/", "\\"))
                or re.match(r"^[A-Za-z]:", signers) or ".." in signers.replace("\\", "/").split("/")):
            _err(errors, "approvals.allowed_signers: must be a non-empty repo-relative path without '..'")
            signers = None
    required: list[str] = []
    if block.get("require_signature") is not None:
        raw_kinds = block["require_signature"]
        if not isinstance(raw_kinds, list):
            _err(errors, "approvals.require_signature: must be a list")
        else:
            for kind in raw_kinds:
                if kind not in APPROVAL_KINDS:
                    _err(errors, f"approvals.require_signature: unknown kind {kind!r} (allowed: {', '.join(APPROVAL_KINDS)})")
                elif kind not in required:
                    required.append(kind)
    if required and signers is None:
        _err(errors, "approvals.allowed_signers: required when require_signature is not empty")
    return (signers.strip() if isinstance(signers, str) else None), required


def _validate_gate_source(val: Any, present: bool, errors: list[str]) -> GateSource:
    """Validate the top-level `gate_source:` key (vendored copy or pinned release)."""
    if not present or val is None:
        return GateSource()
    if not isinstance(val, dict):
        _err(errors, "gate_source: must be a mapping")
        return GateSource()
    start = len(errors)
    for key in val:
        if key not in _GATE_SOURCE_KEYS:
            _err(errors, f"gate_source.{key}: unknown key "
                         f"(allowed: {', '.join(_GATE_SOURCE_KEYS)})")
    mode = val.get("mode")
    if mode not in ("vendored", "release"):
        _err(errors, "gate_source.mode: must be 'vendored' or 'release'")
        return GateSource()
    if mode == "vendored":
        for key in ("version", "sha256", "url"):
            if key in val:
                _err(errors, f"gate_source.{key}: only valid with mode: release")
        return GateSource()
    version, sha, url = val.get("version"), val.get("sha256"), val.get("url")
    if not isinstance(version, str) or not _GATE_VERSION_RE.match(version):
        _err(errors, "gate_source.version: must be a release version string like \"1.2.3\"")
    if not isinstance(sha, str) or not _GATE_SHA_RE.match(sha):
        _err(errors, "gate_source.sha256: must be 64 hex characters (the wheel's sha256)")
    if url is not None and (not isinstance(url, str) or not _GATE_URL_RE.match(url)):
        _err(errors, "gate_source.url: must be an https URL of a .whl file")
    if len(errors) > start:
        return GateSource()
    return GateSource(
        mode="release", version=version, sha256=sha.lower(),
        url=url if url is not None else DEFAULT_GATE_WHEEL_URL.format(version=version),
    )


def parse_gate_source(val: Any) -> GateSource:
    """The validated `GateSource` for a `gate_source:` mapping, or ManifestError."""
    errors: list[str] = []
    out = _validate_gate_source(val, True, errors)
    if errors:
        raise ManifestError(errors)
    return out


_VENDORED_GLOB_CHARS = frozenset("*?[]{}")


def _validate_vendored(val: Any, errors: list[str]) -> list[str]:
    """Validate the `vendored:` list of third-party directories.

    Each entry is a repo-relative POSIX directory path. The diff gates
    (secrets, g0-laziness, db-guard) skip files under these directories, so
    the list is a reviewed allowlist: no globs, no escapes, no duplicates.
    """
    if val is None:
        return []
    if not isinstance(val, list):
        _err(errors, "vendored: must be a list of repo-relative directory paths")
        return []
    out: list[str] = []
    for i, entry in enumerate(val):
        where = f"vendored[{i}]"
        if not isinstance(entry, str) or not entry.strip():
            _err(errors, f"{where}: must be a non-empty string")
            continue
        norm = _repo_relative_path(entry, where, errors)
        if norm is None:
            continue
        if norm in out:
            _err(errors, f"{where}: {entry!r} is a duplicate entry")
            continue
        out.append(norm)
    return out


def _repo_relative_path(path: str, where: str, errors: list[str]) -> str | None:
    """Check one repo-relative POSIX path; return it normalised, or None.

    The one path rule of `vendored:` and `features[].paths`: '/' separators,
    relative, no glob characters, no '..', not the repository root.
    """
    if "\\" in path:
        _err(errors, f"{where}: {path!r} must use '/' separators (POSIX path)")
        return None
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        _err(errors, f"{where}: {path!r} must be relative (no leading '/')")
        return None
    if any(c in _VENDORED_GLOB_CHARS for c in path):
        _err(errors, f"{where}: {path!r} must not contain glob characters")
        return None
    parts = path.rstrip("/").split("/")
    if ".." in parts:
        _err(errors, f"{where}: {path!r} must not contain '..'")
        return None
    norm = "/".join(p for p in parts if p not in ("", "."))
    if not norm:
        _err(errors, f"{where}: {path!r} names the repository root")
        return None
    return norm


@dataclass(frozen=True)
class FeatureDecl:
    """One `features:` entry: a name and the repo paths that belong to it."""

    name: str
    paths: tuple[str, ...] = ()


def normalise_feature_name(name: str) -> str:
    """The comparison form of a feature name: whitespace collapsed, case folded."""
    return " ".join(name.split()).casefold()


_FEATURE_KEYS = ("name", "paths")
#: The normalised name is a key of the graph store; an unbounded one crashes
#: the build, and a manifest must never fail the build.
MAX_FEATURE_NAME_CHARS = 200


def _is_utf8_text(text: str) -> bool:
    """Whether ``text`` can be encoded as UTF-8 (no lone surrogate).

    YAML decodes an emoji written as a UTF-16 escape pair (in double quotes) to
    two surrogates; neither the graph store nor a printed message can hold one.
    """
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _validate_features(val: Any, errors: list[str]) -> list[FeatureDecl]:
    """Validate the optional top-level `features:` list.

    An entry is a name, or a mapping with `name` and optional `paths`. Names are
    unique after `normalise_feature_name`; paths follow the `vendored:` rules.
    """
    if val is None:
        return []
    if not isinstance(val, list):
        _err(errors, "features: must be a list of names or {name, paths} mappings")
        return []
    out: list[FeatureDecl] = []
    seen: dict[str, int] = {}
    for i, entry in enumerate(val):
        where = f"features[{i}]"
        raw_paths: Any = None
        if isinstance(entry, str):
            name = entry
        elif isinstance(entry, dict):
            bad = [k for k in entry if k not in _FEATURE_KEYS]
            for key in bad:
                _err(errors, f"{where}.{key}: unknown key (allowed: name, paths)")
            if bad:
                continue
            name = entry.get("name")
            raw_paths = entry.get("paths")
        else:
            _err(errors, f"{where}: must be a name or a mapping with name and paths")
            continue
        if not isinstance(name, str) or not name.strip():
            _err(errors, f"{where}: name must be a non-empty string")
            continue
        if not _is_utf8_text(name):
            _err(errors, f"{where}: name must be text that can be written as UTF-8 "
                         f"(it has a lone surrogate: {ascii(name)[:80]})")
            continue
        shown = " ".join(name.split())
        if len(shown) > MAX_FEATURE_NAME_CHARS:
            _err(errors, f"{where}: name is {len(shown)} characters; "
                         f"at most {MAX_FEATURE_NAME_CHARS} are allowed")
            continue
        if any(unicodedata.category(c) == "Cc" for c in shown):
            _err(errors, f"{where}: name must not contain control characters")
            continue
        paths: list[str] = []
        ok = True
        if raw_paths is not None:
            if not isinstance(raw_paths, list):
                _err(errors, f"{where}.paths: must be a list of repo-relative paths")
                continue
            for j, p in enumerate(raw_paths):
                pwhere = f"{where}.paths[{j}]"
                if not isinstance(p, str) or not p.strip():
                    _err(errors, f"{pwhere}: must be a non-empty string")
                    ok = False
                    continue
                if not _is_utf8_text(p):
                    _err(errors, f"{pwhere}: must be text that can be written as UTF-8 "
                                 f"(it has a lone surrogate: {ascii(p)[:80]})")
                    ok = False
                    continue
                norm = _repo_relative_path(p, pwhere, errors)
                if norm is None:
                    ok = False
                elif norm in paths:
                    _err(errors, f"{pwhere}: {p!r} is a duplicate entry")
                    ok = False
                else:
                    paths.append(norm)
        key = normalise_feature_name(name)
        if key in seen:
            _err(errors, f"{where}: {name!r} duplicates features[{seen[key]}] "
                         "(names are compared ignoring case and whitespace)")
            continue
        seen[key] = i
        if ok:
            out.append(FeatureDecl(" ".join(name.split()), tuple(paths)))
    return out


KNOWN_STACKS = ("python", "node", "dotnet", "go", "rust", "java-kotlin")
GATE_KEYS = (
    "lint",
    "typecheck",
    "unit",
    "unit_graph",
    "build",
    "contract_drift",
    "contract_orphans",
    "e2e",
)
CANONICAL_GENERIC = (
    "g0-laziness",
    "secrets",
    "db-guard",
    "pr-checklist",
    "supply-chain",
    "decision-citation",
)

# Popularity thresholds, per ecosystem, for `apipe deps scan` (t_57cd00ba D-E5).
# Stated POLICY, not measurement: npm weekly downloads, pypi monthly downloads,
# nuget total downloads. Deliberately conservative — every package named in the
# card clears these with headroom. Overridable per repo in the manifest:
#
#   deps:
#     popularity: { npm: 1000000, pypi: 100000, nuget: 1000000 }
#
DEPS_DEFAULT_POPULARITY = {"npm": 1_000_000, "pypi": 100_000, "nuget": 1_000_000}
DEPS_ECOSYSTEMS = tuple(DEPS_DEFAULT_POPULARITY)


def _default_required_checks(raw: dict[str, Any], gates: dict[str, Any]) -> list[str]:
    """ALL declared gate names present (hyphenated) union the canonical generics."""
    declared = [k.replace("_", "-") for k in GATE_KEYS if k in gates]
    if isinstance(raw.get("doc_claims"), dict):
        declared.append("doc-claims")
    if isinstance(raw.get("architecture"), dict):
        declared.append("architecture")
    return list(CANONICAL_GENERIC) + declared


LADDER_ORDER = (
    ("g0-laziness", "generic"),
    ("secrets", "generic"),
    ("db-guard", "generic"),
    ("pr-checklist", "generic"),
    ("supply-chain", "generic"),
    ("doc-claims", "declared"),
    ("architecture", "declared"),
    ("decision-citation", "generic"),
    ("lint", "declared"),
    ("typecheck", "declared"),
    ("unit", "declared"),
    ("unit-graph", "declared"),
    ("build", "declared"),
    ("contract-drift", "declared"),
    ("contract-orphans", "declared"),
    ("e2e", "declared"),
)


def architecture_plan_entry(spec: ArchitectureSpec | None) -> dict[str, Any]:
    """The plan entry of the `architecture` gate (also used for a bare request)."""
    return {
        "name": "architecture",
        "kind": "declared",
        "cmd": None,
        "workdir": ".",
        "env": {},
        "timeout_minutes": 15,
        "required": True,
        "spec": spec,
    }


def plan_gates(manifest: Manifest) -> list[dict[str, Any]]:
    """Ordered gate plan per the C3 ladder (t_3b27eacf synthesis).

    Returns [{name, kind, cmd, workdir, env, timeout_minutes, required}].
    Generic gates always present (cmd=None; the engine implements them).
    Declared gates appear only when the manifest declares them.
    """
    plan: list[dict[str, Any]] = []
    for name, kind in LADDER_ORDER:
        if name == "doc-claims":
            # Declared AND toolkit-implemented: present only when the manifest
            # carries the block, unlike a manifest-less repo which gets five
            # generic checks and no doc-claims at all.
            spec = manifest.doc_claims
            if spec is None:
                continue
            plan.append(
                {
                    "name": name,
                    "kind": "declared",
                    "cmd": None,
                    "workdir": ".",
                    "env": {},
                    "timeout_minutes": 15,
                    "required": True,
                    "spec": spec,
                }
            )
            continue
        if name == "architecture":
            # Declared AND toolkit-implemented, like doc-claims: present only
            # when the manifest carries the section, so a repo that states no
            # architecture gets no job (and this repository's CI is unchanged).
            if manifest.architecture is None:
                continue
            plan.append(architecture_plan_entry(manifest.architecture))
            continue
        if kind == "generic":
            plan.append(
                {
                    "name": name,
                    "kind": "generic",
                    "cmd": None,
                    "workdir": ".",
                    "env": {},
                    "timeout_minutes": 15,
                    "required": True,
                }
            )
            continue
        key = name.replace("-", "_")
        spec = manifest.gates.get(key)
        if spec is None:
            continue
        entry: dict[str, Any] = {
            "name": name,
            "kind": "declared",
            # contract_orphans is toolkit-implemented with no command and no
            # per-gate fields (t_721843ff): the engine reads the projection.
            "cmd": getattr(spec, "gen_cmd", None)
            if key == "contract_drift"
            else getattr(spec, "cmd", None),
            "workdir": getattr(spec, "workdir", "."),
            "env": dict(getattr(spec, "env", {}) or {}),
            "timeout_minutes": getattr(spec, "timeout_minutes", 15),
            "required": True,
            "setup": getattr(spec, "setup", None),
            "runs_on": getattr(spec, "runs_on", None),
        }
        if key == "contract_drift":
            entry["spec"] = spec.spec
            entry["check_cmd"] = spec.check_cmd
            entry["fail_hint"] = spec.fail_hint
        if key == "contract_orphans":
            # Toolkit-implemented like doc-claims: the engine reads the
            # graph projection itself, so there is no user command and the
            # CI job runs the vendored runner.
            entry["cmd"] = None
            entry["spec"] = spec
        if key == "e2e":
            entry["services"] = spec.services
            entry["compose_file"] = spec.compose_file
            entry["artifacts_dir"] = spec.artifacts_dir
            entry["journeys_precheck"] = spec.journeys_precheck
        plan.append(entry)
    return plan


def resolve_defaults(manifest: Manifest, repo_root: Path) -> Manifest:
    """Fill owner/name/default_branch from git where the manifest omits them.

    owner/name: parsed from `git remote get-url origin` (https or ssh, .git
    stripped, github.com only in v1). default_branch: `git symbolic-ref --short
    refs/remotes/origin/HEAD`, fallback "main". Unparsable remote leaves None.
    """
    repo_root = Path(repo_root)
    import subprocess

    if not manifest.owner or not manifest.name:
        try:
            url = subprocess.run(
                ["git", "remote", "get-url", "origin"],
                cwd=repo_root,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            ).stdout.strip()
            m =re.match(r"^(?:https://github\.com/|git@github\.com:)([\w.-]+)/([\w.-]+?)(?:\.git)?$", url)
            if m:
                if not manifest.owner:
                    manifest.owner = m.group(1)
                if not manifest.name:
                    manifest.name = m.group(2)
        except (subprocess.CalledProcessError, OSError):
            pass

    if not manifest.default_branch:
        try:
            ref = subprocess.run(
                ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                cwd=repo_root,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            ).stdout.strip()
            manifest.default_branch = ref.split("/")[-1] if ref else "main"
        except (subprocess.CalledProcessError, OSError):
            manifest.default_branch = "main"

    return manifest


def _validate_gate(
    key: str, val: dict[str, Any], errors: list[str], manifest_path: Path
) -> Any:
    if key == "contract_drift":
        spec = _require_str(errors, "gates.contract_drift.spec", val.get("spec"))
        gen_cmd = _require_str(
            errors, "gates.contract_drift.gen_cmd", val.get("gen_cmd")
        )
        _reject_multiline_cmd(errors, "gates.contract_drift.gen_cmd", val.get("gen_cmd"))
        check_cmd = _require_str(
            errors, "gates.contract_drift.check_cmd", val.get("check_cmd")
        )
        fail_hint = val.get("fail_hint")
        if fail_hint is not None and not isinstance(fail_hint, str):
            _err(errors, "gates.contract_drift.fail_hint: must be a string")
        return ContractDriftSpec(spec, gen_cmd, check_cmd, fail_hint)

    if key == "contract_orphans":
        # The block takes no fields (t_721843ff D-G1.1): its presence is the
        # declaration. Naming any field is a config error, because a field
        # the gate would silently ignore reads as configured when it is not.
        if val:
            _err(
                errors,
                f"gates.contract_orphans: takes no fields (got "
                f"{', '.join(sorted(val))}) — the block's presence is the "
                "whole declaration",
            )
        return ContractOrphansSpec()

    if key == "e2e":
        cmd = _require_str(errors, "gates.e2e.cmd", val.get("cmd"))
        _reject_multiline_cmd(errors, "gates.e2e.cmd", val.get("cmd"))
        workdir = val.get("workdir", ".")
        services = val.get("services") or []
        if not isinstance(services, list) or not all(
            isinstance(s, str) for s in services
        ):
            _err(errors, "gates.e2e.services: must be a list of strings")
            services = []
        compose_file = val.get("compose_file", "docker-compose.yml")
        artifacts_dir = val.get("artifacts_dir", ".apipe/artifacts/e2e")
        journeys_precheck = val.get("journeys_precheck", True)
        if services and not isinstance(compose_file, str):
            _err(errors, "gates.e2e.compose_file: must be a string")
        if services and isinstance(compose_file, str):
            repo_root = manifest_path.parent.parent
            if not (repo_root / compose_file).exists():
                _err(
                    errors,
                    f"gates.e2e: services configured but compose file "
                    f"'{compose_file}' not found at repo root",
                )
        if not isinstance(journeys_precheck, bool):
            _err(errors, "gates.e2e.journeys_precheck: must be a boolean")
        timeout_minutes = val.get("timeout_minutes", 15)
        if not isinstance(timeout_minutes, int) or isinstance(timeout_minutes, bool):
            _err(errors, "gates.e2e.timeout_minutes: must be an integer")
            timeout_minutes = 15
        setup = val.get("setup")
        if setup is not None and setup not in GATE_SETUP_VALUES:
            _err(
                errors,
                f"gates.e2e.setup: must be one of {', '.join(GATE_SETUP_VALUES)}",
            )
            setup = None
        runs_on = val.get("runs_on")
        if runs_on is not None and not _valid_runs_on(runs_on):
            _err(
                errors,
                "gates.e2e.runs_on: must be a non-empty runner label or "
                "non-empty list of labels",
            )
            runs_on = None
        return E2ESpec(
            cmd, workdir, services, compose_file, artifacts_dir, journeys_precheck,
            timeout_minutes, setup, runs_on,
        )

    cmd = _require_str(errors, f"gates.{key}.cmd", val.get("cmd"))
    _reject_multiline_cmd(errors, f"gates.{key}.cmd", val.get("cmd"))
    workdir = val.get("workdir", ".")
    timeout_minutes = val.get("timeout_minutes", 15)
    env = val.get("env") or {}
    if not isinstance(workdir, str):
        _err(errors, f"gates.{key}.workdir: must be a string")
    if not isinstance(timeout_minutes, int) or isinstance(timeout_minutes, bool):
        _err(errors, f"gates.{key}.timeout_minutes: must be an integer")
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v2, str) for k, v2 in env.items()
    ):
        _err(errors, f"gates.{key}.env: must be a mapping of strings")
    setup = val.get("setup")
    if setup is not None and setup not in GATE_SETUP_VALUES:
        _err(
            errors,
            f"gates.{key}.setup: must be one of {', '.join(GATE_SETUP_VALUES)}",
        )
        setup = None
    runs_on = val.get("runs_on")
    if runs_on is not None and not _valid_runs_on(runs_on):
        _err(
            errors,
            f"gates.{key}.runs_on: must be a non-empty runner label or "
            "non-empty list of labels",
        )
        runs_on = None
    return GateSpec(cmd, workdir, timeout_minutes, env, setup, runs_on)


def _validate_doc_claims(val: dict[str, Any], errors: list[str]) -> DocClaimsSpec:
    """Validate the `doc_claims:` block, defaulting the fields it omits.

    An EXPLICITLY empty `citation_registers` (or `markdown`) is a config error:
    the key is present, so the author meant to run that check, and an empty set
    would make it scan nothing and report clean. Omitting the key is how you
    say "do not run this half".
    """
    registers = val.get("citation_registers")
    if registers is None:
        registers = []
    elif not isinstance(registers, list) or not all(
        isinstance(r, str) and r.strip() for r in registers
    ):
        _err(errors, "doc_claims.citation_registers: must be a list of non-empty strings")
        registers = []
    elif not registers:
        _err(
            errors,
            "doc_claims.citation_registers: must name at least one register when the "
            "key is present (an empty list would run the citation check against "
            "nothing); omit the key to run the table check alone",
        )

    markdown = val.get("markdown")
    if markdown is None:
        markdown = list(DOC_CLAIMS_MARKDOWN)
    elif not isinstance(markdown, list) or not all(
        isinstance(m, str) and m.strip() for m in markdown
    ):
        _err(errors, "doc_claims.markdown: must be a list of non-empty strings")
        markdown = list(DOC_CLAIMS_MARKDOWN)
    elif not markdown:
        _err(
            errors,
            "doc_claims.markdown: must name at least one glob when the key is "
            "present; omit the key to scan **/*.md",
        )

    id_pattern = val.get("id_pattern", DOC_CLAIMS_ID_PATTERN)
    if not isinstance(id_pattern, str) or not id_pattern.strip():
        _err(errors, "doc_claims.id_pattern: must be a non-empty string")
        id_pattern = DOC_CLAIMS_ID_PATTERN
    else:
        try:
            re.compile(id_pattern)
        except re.error as e:
            _err(errors, f"doc_claims.id_pattern: invalid regex ({e})")

    return DocClaimsSpec(list(registers), list(markdown), id_pattern)
