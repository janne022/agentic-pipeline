"""pipeline.yaml manifest: load/validate per t_0b7d66f8 comment 7 (binding).

Exit code 2 = config error throughout: caller maps ManifestError -> 2.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class ManifestError(Exception):
    """Config error — carries the list of human-readable error strings."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


def _err(errors: list[str], msg: str) -> None:
    errors.append(msg)


def _require_str(errors: list[str], where: str, v: Any) -> str:
    if not isinstance(v, str) or not v.strip():
        _err(errors, f"{where}: must be a non-empty string")
        return ""
    return v


@dataclass
class Manifest:
    version: int = 1
    owner: str | None = None
    name: str | None = None
    default_branch: str | None = None
    stacks: list[str] = field(default_factory=list)
    gates: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def load_validate(path: Path) -> Manifest:
    """Parse + validate the manifest at `path`.

    Missing file is valid: implicit version 1, empty manifest (defaults apply).
    Raises ManifestError (exit-2 semantics) on any validation failure.
    """
    errors: list[str] = []
    warnings: list[str] = []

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

    version = raw.get("version", 1)
    if not isinstance(version, int) or isinstance(version, bool):
        _err(errors, "version: must be an integer")
    elif version != 1:
        _err(errors, f"version: unsupported version {version} (only 1)")

    if "repo" in raw and not isinstance(raw["repo"], dict):
        _err(errors, "repo: must be a mapping")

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

    return Manifest(
        version=version,
        owner=(raw.get("repo") or {}).get("owner"),
        name=(raw.get("repo") or {}).get("name"),
        default_branch=(raw.get("repo") or {}).get("default_branch"),
        stacks=[s for s in (raw.get("stacks") or []) if isinstance(s, str)],
        gates=raw.get("gates") or {},
        raw=raw,
        warnings=warnings,
    )


KNOWN_STACKS = ("python", "node", "dotnet", "go", "rust", "java-kotlin")
GATE_KEYS = ("lint", "typecheck", "unit", "build", "contract_drift", "e2e")
