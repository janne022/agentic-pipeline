"""Trusted model/provider policy loaded from ``.hermes/model-policy.json``.

The repo file is reviewed like other config (CODEOWNERS). A per-call allowlist
may only narrow it. The loader fails closed: unknown keys, a wrong schema
version or a malformed entry raise ``ModelPolicyError``.
"""
from __future__ import annotations

import json
import logging
import subprocess
import warnings
from pathlib import Path
from typing import Any

POLICY_RELATIVE_PATH = ".hermes/model-policy.json"
SUPPORTED_SCHEMA_VERSION = 1
TIER_NAMES = ("strong", "standard", "cheap")

_log = logging.getLogger(__name__)
_TOP_KEYS = {"schema_version", "tiers", "allowlist"}
_ALLOWLIST_KEYS = {"provider", "allowed_providers", "allowed_models", "tier_defaults"}


class ModelPolicyError(ValueError):
    """The policy file is unreadable or invalid."""


class ModelPolicyVersionError(ModelPolicyError):
    """The policy file declares an unsupported schema_version."""


def _str_list(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise ModelPolicyError(f"{where} must be a non-empty list of non-empty strings")
    return list(value)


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
        if not isinstance(entry, dict) or set(entry) != {"provider", "model"}:
            raise ModelPolicyError(f"tiers.{name} must have exactly provider and model")
        t_provider, t_model = entry["provider"], entry["model"]
        if not isinstance(t_provider, str) or not isinstance(t_model, str):
            raise ModelPolicyError(f"tiers.{name} provider/model must be strings")
        if t_provider and t_provider not in providers:
            raise ModelPolicyError(f"tiers.{name}.provider {t_provider!r} is not allowed")
        if t_model and t_model not in models:
            raise ModelPolicyError(f"tiers.{name}.model {t_model!r} is not allowed")
    return {
        "schema_version": SUPPORTED_SCHEMA_VERSION,
        "tiers": {k: dict(v) for k, v in tiers.items()},
        "allowlist": {
            "provider": provider,
            "allowed_providers": providers,
            "allowed_models": models,
            "tier_defaults": dict(tier_defaults),
        },
    }


def load_model_policy(root: Path) -> dict[str, Any]:
    """Load and validate ``<root>/.hermes/model-policy.json``; raise on any fault."""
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
    try:
        cmd = ["git", "-C", str(start), "rev-parse"]
        cmd += ["--path-format=absolute", "--git-common-dir"]  # g0:allow:secrets git flags, not a secret
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=True).stdout.strip()
        common = Path(out)
        if common.name == ".git":
            main = common.parent
        else:
            return None
    except (OSError, subprocess.SubprocessError):
        main = start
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
