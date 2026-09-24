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
class GateSpec:
    cmd: str
    workdir: str = "."
    timeout_minutes: int = 15
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class ContractDriftSpec:
    spec: str
    gen_cmd: str
    check_cmd: str
    fail_hint: str | None = None


@dataclass
class E2ESpec:
    cmd: str = ""
    workdir: str = "."
    services: list[str] = field(default_factory=list)
    compose_file: str = "docker-compose.yml"
    artifacts_dir: str = ".hermes/artifacts/e2e"
    journeys_precheck: bool = True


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

    gates: dict[str, Any] = {}
    if "gates" in raw and raw["gates"] is not None:
        gates_raw = raw["gates"]
        if not isinstance(gates_raw, dict):
            _err(errors, "gates: must be a mapping")
        else:
            for key, val in gates_raw.items():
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

    return Manifest(
        version=version,
        owner=(raw.get("repo") or {}).get("owner"),
        name=(raw.get("repo") or {}).get("name"),
        default_branch=(raw.get("repo") or {}).get("default_branch"),
        stacks=[s for s in (raw.get("stacks") or []) if isinstance(s, str)],
        gates=gates,
        raw=raw,
        warnings=warnings,
    )


KNOWN_STACKS = ("python", "node", "dotnet", "go", "rust", "java-kotlin")
GATE_KEYS = ("lint", "typecheck", "unit", "build", "contract_drift", "e2e")


def _validate_gate(
    key: str, val: dict[str, Any], errors: list[str], manifest_path: Path
) -> Any:
    if key == "contract_drift":
        spec = _require_str(errors, f"gates.contract_drift.spec", val.get("spec"))
        gen_cmd = _require_str(
            errors, "gates.contract_drift.gen_cmd", val.get("gen_cmd")
        )
        check_cmd = _require_str(
            errors, "gates.contract_drift.check_cmd", val.get("check_cmd")
        )
        fail_hint = val.get("fail_hint")
        if fail_hint is not None and not isinstance(fail_hint, str):
            _err(errors, "gates.contract_drift.fail_hint: must be a string")
        return ContractDriftSpec(spec, gen_cmd, check_cmd, fail_hint)

    if key == "e2e":
        cmd = _require_str(errors, "gates.e2e.cmd", val.get("cmd"))
        workdir = val.get("workdir", ".")
        services = val.get("services") or []
        if not isinstance(services, list) or not all(
            isinstance(s, str) for s in services
        ):
            _err(errors, "gates.e2e.services: must be a list of strings")
            services = []
        compose_file = val.get("compose_file", "docker-compose.yml")
        artifacts_dir = val.get("artifacts_dir", ".hermes/artifacts/e2e")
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
        return E2ESpec(
            cmd, workdir, services, compose_file, artifacts_dir, journeys_precheck
        )

    cmd = _require_str(errors, f"gates.{key}.cmd", val.get("cmd"))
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
    return GateSpec(cmd, workdir, timeout_minutes, env)
