"""Trusted model/provider policy loaded from ``.apipe/model-policy.json``.

The repo file is reviewed like other config (CODEOWNERS). A per-call allowlist
may only narrow it. The loader fails closed: unknown keys, a wrong schema
version or a malformed entry raise ``ModelPolicyError``.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

POLICY_RELATIVE_PATH = ".apipe/model-policy.json"
SUPPORTED_SCHEMA_VERSION = 1
TIER_NAMES = ("strong", "standard", "cheap")
STAGES = ("plan", "implement", "review", "research")
# Must equal the names in agent_roles_data/manifest.json; a test asserts it.
ROLES = ("planner", "researcher", "spec-verifier", "backend-worker", "frontend-worker", "qa-judge")
KNOWN_HARNESSES = ("claude", "codex", "native", "opencode")
CEILING_KEYS = ("max_tokens", "max_seconds", "max_runs")
_USAGE_KEY = {"max_tokens": "tokens", "max_seconds": "seconds", "max_runs": "runs"}
# Global layer: shipped defaults. Tier -> provider/model stays empty until the owner fills it in.
SHIPPED_ROUTES: dict[str, str] = {"plan": "strong", "implement": "standard", "review": "strong", "research": "cheap"}

_log = logging.getLogger(__name__)
_TOP_KEYS = {"schema_version", "tiers", "allowlist", "routes", "harnesses", "ceilings"}
_HARNESS_KEYS = {"routes", "tiers"}
_ALLOWLIST_KEYS = {"provider", "allowed_providers", "allowed_models", "tier_defaults"}


class ModelPolicyError(ValueError):
    """The policy file is unreadable or invalid."""


class ModelPolicyVersionError(ModelPolicyError):
    """The policy file declares an unsupported schema_version."""


def _str_list(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise ModelPolicyError(f"{where} must be a non-empty list of non-empty strings")
    return list(value)


def _check_tier_entry(entry: Any, where: str, providers: list[str], models: list[str]) -> None:
    if not isinstance(entry, dict) or set(entry) != {"provider", "model"}:
        raise ModelPolicyError(f"{where} must have exactly provider and model")
    t_provider, t_model = entry["provider"], entry["model"]
    if not isinstance(t_provider, str) or not isinstance(t_model, str):
        raise ModelPolicyError(f"{where} provider/model must be strings")
    if t_provider and t_provider not in providers:
        raise ModelPolicyError(f"{where}.provider {t_provider!r} is not allowed")
    if t_model and t_model not in models:
        raise ModelPolicyError(f"{where}.model {t_model!r} is not allowed")


def _validate_routes(routes: Any, where: str) -> dict[str, str]:
    """Route keys are ``stage`` or ``stage:role``; values are tier names."""
    if not isinstance(routes, dict):
        raise ModelPolicyError(f"{where} must be an object")
    for key, tier in routes.items():
        stage, _, role = key.partition(":")
        if stage not in STAGES or (":" in key and role not in ROLES):
            raise ModelPolicyError(f"{where} key {key!r} is not a known stage or stage:role")
        if tier not in TIER_NAMES:
            raise ModelPolicyError(f"{where}[{key!r}] must be one of {list(TIER_NAMES)}")
    return dict(routes)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and value >= 0


def _validate_ceilings(ceilings: Any, where: str) -> dict[str, float]:
    if not isinstance(ceilings, dict) or set(ceilings) - set(CEILING_KEYS):
        raise ModelPolicyError(f"{where} must be an object with keys from {list(CEILING_KEYS)}")
    for key, value in ceilings.items():
        if not _number(value) or value <= 0:
            raise ModelPolicyError(f"{where}[{key!r}] must be a positive number")
    return dict(ceilings)


def validate_model_policy(data: Any) -> dict[str, Any]:
    """Return the validated policy (``tiers`` and ``allowlist``) or raise."""
    if not isinstance(data, dict):
        raise ModelPolicyError("policy must be a JSON object")
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise ModelPolicyError(f"unknown policy keys: {sorted(unknown)}")
    version = data.get("schema_version")
    if isinstance(version, bool) or version != SUPPORTED_SCHEMA_VERSION:
        raise ModelPolicyVersionError(
            f"schema_version {version!r} unsupported; expected {SUPPORTED_SCHEMA_VERSION}"
        )
    allow = data.get("allowlist")
    if not isinstance(allow, dict):
        raise ModelPolicyError("allowlist must be an object")
    unknown = set(allow) - _ALLOWLIST_KEYS
    if unknown:
        raise ModelPolicyError(f"unknown allowlist keys: {sorted(unknown)}")
    providers = _str_list(allow.get("allowed_providers"), "allowlist.allowed_providers")
    models = _str_list(allow.get("allowed_models"), "allowlist.allowed_models")
    provider = allow.get("provider")
    if not isinstance(provider, str) or provider not in providers:
        raise ModelPolicyError("allowlist.provider must be one of allowed_providers")
    tier_defaults = allow.get("tier_defaults")
    if not isinstance(tier_defaults, dict) or not tier_defaults:
        raise ModelPolicyError("allowlist.tier_defaults must be a non-empty object")
    for name, model in tier_defaults.items():
        if not isinstance(model, str) or model not in models:
            raise ModelPolicyError(f"allowlist.tier_defaults[{name!r}] is not an allowed model")
    tiers = data.get("tiers")
    if not isinstance(tiers, dict) or set(tiers) != set(TIER_NAMES):
        raise ModelPolicyError(f"tiers must define exactly {list(TIER_NAMES)}")
    for name, entry in tiers.items():
        _check_tier_entry(entry, f"tiers.{name}", providers, models)
    routes = _validate_routes(data.get("routes", {}), "routes")
    ceilings = _validate_ceilings(data.get("ceilings", {}), "ceilings")
    harnesses = data.get("harnesses", {})
    if not isinstance(harnesses, dict):
        raise ModelPolicyError("harnesses must be an object")
    clean_harnesses: dict[str, Any] = {}
    for hname, section in harnesses.items():
        if not isinstance(section, dict) or set(section) - _HARNESS_KEYS:
            raise ModelPolicyError(f"harnesses.{hname} may only contain {sorted(_HARNESS_KEYS)}")
        h_tiers = section.get("tiers", {})
        if not isinstance(h_tiers, dict) or set(h_tiers) - set(TIER_NAMES):
            raise ModelPolicyError(f"harnesses.{hname}.tiers may only define {list(TIER_NAMES)}")
        for tname, entry in h_tiers.items():
            _check_tier_entry(entry, f"harnesses.{hname}.tiers.{tname}", providers, models)
        clean_harnesses[hname] = {
            "routes": _validate_routes(section.get("routes", {}), f"harnesses.{hname}.routes"),
            "tiers": {k: dict(v) for k, v in h_tiers.items()},
        }
    return {
        "schema_version": SUPPORTED_SCHEMA_VERSION,
        "routes": routes,
        "ceilings": ceilings,
        "harnesses": clean_harnesses,
        "tiers": {k: dict(v) for k, v in tiers.items()},
        "allowlist": {
            "provider": provider,
            "allowed_providers": providers,
            "allowed_models": models,
            "tier_defaults": dict(tier_defaults),
        },
    }


def load_model_policy(root: Path) -> dict[str, Any]:
    """Load and validate ``<root>/.apipe/model-policy.json``; raise on any fault."""
    path = Path(root) / POLICY_RELATIVE_PATH
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ModelPolicyError(f"cannot read {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ModelPolicyError(f"{path} is not valid JSON: {exc}") from exc
    return validate_model_policy(data)


def policy_root(root: Path) -> Path | None:
    """The main project root that owns the policy, or None when it is untrusted.

    A linked worktree is worker-editable, so the policy is read from the git
    common dir's parent instead. A resolved root inside ``.worktrees/`` or that
    is itself a linked worktree (``.git`` is a file) is refused.
    """
    start = Path(root).resolve()
    main = start
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        cmd = ["git", "-C", str(start), "rev-parse"]
        cmd += ["--path-format=absolute", "--git-common-dir"]  # g0:allow:secrets git flags, not a secret
        out = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", timeout=10, check=True, env=env
        ).stdout.strip()
        common = Path(out)
        if common.name == ".git":
            main = common.parent
        else:
            return None
    except (OSError, subprocess.SubprocessError):
        # Fail closed: without git's answer only a plain checkout root is trusted.
        if not (start / ".git").is_dir():
            return None
    if ".worktrees" in main.parts or (main / ".git").is_file():
        return None
    return main


def trusted_allowlist(root: Path, shipped_default: dict[str, Any]) -> dict[str, Any]:
    """The configured allowlist, or the shipped default when the file is missing or invalid."""
    resolved = policy_root(root)
    if resolved is None:
        _log.warning("model policy root %s is a linked worktree, using shipped default", root)
        return shipped_default
    try:
        return load_model_policy(resolved)["allowlist"]
    except ModelPolicyError as exc:
        _log.warning("model policy unavailable, using shipped default: %s", exc)
        return shipped_default


def narrow_allowlist(trusted: dict[str, Any], per_call: dict[str, Any] | None) -> dict[str, Any]:
    """Intersect a per-call allowlist with the trusted one; never wider.

    ``provider`` and ``tier_defaults`` always come from the trusted policy.
    A per-call list that is absent leaves that dimension unchanged; a present
    one that is not a list of strings narrows it to nothing.
    """
    if per_call and ("provider" in per_call or "tier_defaults" in per_call):
        warnings.warn(
            "per-call allowlist 'provider' and 'tier_defaults' are ignored; "
            "they come from the trusted policy",
            DeprecationWarning,
            stacklevel=2,
        )
    result = {
        "provider": trusted["provider"],
        "allowed_providers": list(trusted["allowed_providers"]),
        "allowed_models": list(trusted["allowed_models"]),
        "tier_defaults": dict(trusted["tier_defaults"]),
    }
    if not per_call:
        return result
    for key in ("allowed_providers", "allowed_models"):
        if key not in per_call:
            continue
        asked = per_call[key]
        keep = set(asked) if isinstance(asked, (list, tuple, set)) and all(isinstance(v, str) for v in asked) else set()
        result[key] = [v for v in result[key] if v in keep]
    return result


class RoutingError(ValueError):
    """Stage routing refused; ``code`` is a stable machine-readable reason."""

    code = "routing_error"


class UnknownStageError(RoutingError):
    code = "unknown_stage"


class UnknownRoleError(RoutingError):
    code = "unknown_role"


class UnknownTierError(RoutingError):
    code = "unknown_tier"


class ModelUnconfiguredError(RoutingError):
    code = "model_unconfigured"


class ModelRefusedError(RoutingError):
    code = "model_refused"


class ProviderNotAllowedError(ModelRefusedError):
    code = "provider_not_allowed"


class UnknownModelError(ModelRefusedError):
    """The model is not in the allowlist, so policy does not know it."""

    code = "unknown_model"


class UnknownHarnessError(RoutingError):
    code = "unknown_harness"


class ModelUnavailableError(RoutingError):
    """The availability check said no. Never downgraded to another model."""

    code = "model_unavailable"


class RoutingCeilingReached(RoutingError):
    """A quota/time/token ceiling was hit: a checkpoint, never completion or a downgrade."""

    code = "routing_ceiling_reached"
    state = "checkpoint"

    def __init__(self, message: str, *, ceiling: str, limit: float, used: float) -> None:
        super().__init__(message)
        self.ceiling, self.limit, self.used = ceiling, limit, used

    def checkpoint(self) -> dict[str, Any]:
        return {"state": self.state, "code": self.code, "ceiling": self.ceiling,
                "limit": self.limit, "used": self.used, "completed": False, "downgraded": False}


@dataclass(frozen=True)
class Resolution:
    stage: str
    role: str | None
    harness: str | None
    tier: str
    provider: str
    model: str
    route_layer: str  # layer that chose the tier: run | harness | project | global
    binding_layer: str  # layer that bound the tier to provider/model: harness | project


def _pick(routes: dict[str, str], stage: str, role: str | None) -> str | None:
    if role and f"{stage}:{role}" in routes:
        return routes[f"{stage}:{role}"]
    return routes.get(stage)


def resolve_route(
    policy: dict[str, Any],
    stage: str,
    role: str | None = None,
    harness: str | None = None,
    run_override: dict[str, Any] | None = None,
) -> Resolution:
    """Resolve (stage, role, harness) to a provider/model; precedence run > harness > project > global.

    ``run_override`` may carry ``tier`` (picks a tier for this run) and
    ``allowlist`` (narrowed against the policy allowlist, never widened). There
    is no fallback: an unconfigured or disallowed result raises.
    """
    if stage not in STAGES:
        raise UnknownStageError(f"unknown stage {stage!r}; expected one of {list(STAGES)}")
    if role is not None and role not in ROLES:
        raise UnknownRoleError(f"unknown role {role!r}; expected one of {list(ROLES)}")
    if harness is not None and harness not in KNOWN_HARNESSES and harness not in (policy.get("harnesses") or {}):
        raise UnknownHarnessError(f"unknown harness {harness!r}; expected one of {list(KNOWN_HARNESSES)}")
    if run_override and "tier" in run_override and run_override["tier"] not in TIER_NAMES:
        raise UnknownTierError(f"run override tier {run_override['tier']!r} is not one of {list(TIER_NAMES)}")
    h_section = (policy.get("harnesses") or {}).get(harness or "", {})
    layers = [
        ("run", {stage: run_override["tier"]} if run_override and "tier" in run_override else {}),
        ("harness", h_section.get("routes", {})),
        ("project", policy.get("routes", {})),
        ("global", SHIPPED_ROUTES),
    ]
    tier, route_layer = None, ""
    for name, routes in layers:
        tier = _pick(routes, stage, role)
        if tier is not None:
            route_layer = name
            break
    if tier not in TIER_NAMES:
        raise UnknownTierError(f"tier {tier!r} is not one of {list(TIER_NAMES)}")
    if tier in h_section.get("tiers", {}):
        entry, binding_layer = h_section["tiers"][tier], "harness"
    else:
        entry, binding_layer = policy["tiers"][tier], "project"
    provider, model = entry["provider"], entry["model"]
    if not provider or not model:
        raise ModelUnconfiguredError(f"tier {tier!r} has no provider/model configured ({binding_layer} layer)")
    allow = narrow_allowlist(policy["allowlist"], (run_override or {}).get("allowlist"))
    if provider not in allow["allowed_providers"]:
        raise ProviderNotAllowedError(f"provider {provider!r} for tier {tier!r} is outside the allowlist")
    if model not in allow["allowed_models"]:
        raise UnknownModelError(f"model {model!r} for tier {tier!r} is outside the allowlist")
    return Resolution(stage, role, harness, tier, provider, model, route_layer, binding_layer)


Availability = Callable[[str, str], bool]
RESOLUTION_VERSION = 1


class StaticAvailability:
    """Offline availability from config: provider -> models it serves. No probing."""

    def __init__(self, registry: Mapping[str, Iterable[str]]) -> None:
        self._registry = {p: frozenset(m) for p, m in registry.items()}

    def __call__(self, provider: str, model: str) -> bool:
        return model in self._registry.get(provider, frozenset())


def _check_ceilings(ceilings: Mapping[str, float], usage: Mapping[str, Any] | None) -> None:
    for key in CEILING_KEYS:
        if key not in ceilings:
            continue
        name = _USAGE_KEY[key]
        used = (usage or {}).get(name)
        if not _number(used):
            raise RoutingError(f"ceiling {key} is set but usage.{name} is missing or invalid")
        if used >= ceilings[key]:
            raise RoutingCeilingReached(
                f"{key} ceiling reached ({used} >= {ceilings[key]})",
                ceiling=key, limit=ceilings[key], used=used)


def _narrow_ceilings(policy_ceilings: Mapping[str, float], per_call: Any) -> dict[str, float]:
    """A per-call ceiling can only lower or add a limit, never raise one."""
    result = dict(policy_ceilings)
    if not isinstance(per_call, Mapping):
        return result
    for key in CEILING_KEYS:
        value = per_call.get(key)
        if key in per_call and _number(value) and value > 0:
            result[key] = min(result[key], value) if key in result else value
    return result


def route_dispatch(
    policy: dict[str, Any],
    stage: str,
    role: str | None,
    *,
    availability: Availability,
    harness: str | None = None,
    run_override: dict[str, Any] | None = None,
    usage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve and vet one dispatch; return the routing record for receipt and journal.

    Order: resolve (typed refusal), availability (``ModelUnavailableError``),
    ceilings (``RoutingCeilingReached``). Nothing here falls back to another
    provider or model, and nothing probes a live provider.
    """
    res = resolve_route(policy, stage, role, harness, run_override)
    try:
        available = availability(res.provider, res.model) is True
    except Exception as exc:  # fail closed: a broken check is "unavailable"
        raise ModelUnavailableError(f"availability check failed for {res.provider}/{res.model}: {exc}") from exc
    if not available:
        raise ModelUnavailableError(f"{res.provider}/{res.model} (tier {res.tier!r}) is unavailable; no fallback")
    ceilings = _narrow_ceilings(policy.get("ceilings") or {}, (run_override or {}).get("ceilings"))
    _check_ceilings(ceilings, usage)
    where = f"stage {stage}" + (f"/{role}" if role else "")
    return {
        "version": RESOLUTION_VERSION,
        "stage": res.stage, "role": res.role, "harness": res.harness,
        "requested_tier": res.tier, "requested_model": res.model,
        "resolved_provider": res.provider, "resolved_model": res.model,
        "policy_layer": res.route_layer, "binding_layer": res.binding_layer,
        "rationale": (f"{where} -> tier {res.tier} (layer {res.route_layer}); "
                      f"bound by {res.binding_layer} layer; available; no fallback"),
        "ceilings": ceilings, "usage": dict(usage or {}),
        "actual_model_observed": False,
    }


class DispatchRouter:
    """Policy + injected availability (+ optional usage source) for adapter dispatch."""

    def __init__(self, policy: dict[str, Any], availability: Availability, *, harness: str | None = None,
                 usage: Callable[[], Mapping[str, Any]] | None = None) -> None:
        self.policy, self.availability, self.harness, self._usage = policy, availability, harness, usage

    def route(self, stage: str, role: str | None = None,
              run_override: dict[str, Any] | None = None) -> dict[str, Any]:
        return route_dispatch(self.policy, stage, role, availability=self.availability, harness=self.harness,
                              run_override=run_override, usage=self._usage() if self._usage else None)
