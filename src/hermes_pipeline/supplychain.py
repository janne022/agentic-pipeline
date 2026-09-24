"""supply-chain gate: JS lockfile present -> cooldown config present and >= minimum."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .g0 import Violation

LOCKFILES = ("pnpm-lock.yaml", "package-lock.json", "yarn.lock", "bun.lockb")


@dataclass
class SupplyChainResult:
    violations: list[Violation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    skipped: bool = False

    def __iter__(self):
        return iter(self.violations)

    def __len__(self) -> int:
        return len(self.violations)


def _config_values(root: Path) -> list[tuple[str, int]]:
    """All (source, value) cooldown declarations found in the repo root."""
    out: list[tuple[str, int]] = []
    pkg = root / "package.json"
    if pkg.exists():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            v = (data.get("pnpm") or {}).get("minimumReleaseAge")
            if isinstance(v, int):
                out.append(("package.json pnpm.minimumReleaseAge", v))
        except (json.JSONDecodeError, OSError):
            pass
    npmrc = root / ".npmrc"
    if npmrc.exists():
        try:
            for line in npmrc.read_text(encoding="utf-8").splitlines():
                m = re.match(r"^\s*minimum-release-age\s*=\s*(\d+)\s*$", line)
                if m:
                    out.append((".npmrc minimum-release-age", int(m.group(1))))
        except OSError:
            pass
    return out


def check_supply_chain(root: Path, pnpm_minimum_release_age: int = 4320) -> SupplyChainResult:
    """Lockfile present -> cooldown config must exist and be >= the minimum."""
    result = SupplyChainResult()
    root = Path(root)
    has_lock = any((root / lf).exists() for lf in LOCKFILES)
    if not has_lock:
        result.skipped = True
        result.notes.append("supply-chain: no JS lockfile — gate skipped")
        return result

    configs = _config_values(root)
    if not configs:
        result.violations.append(
            Violation(
                "cooldown-missing",
                "package.json/.npmrc",
                0,
                "JS lockfile present but no pnpm minimumReleaseAge / "
                ".npmrc minimum-release-age config found",
                gate="supply-chain",
            )
        )
        return result

    best = max(v for _, v in configs)
    if best < pnpm_minimum_release_age:
        result.violations.append(
            Violation(
                "cooldown-below-minimum",
                "package.json/.npmrc",
                0,
                f"cooldown {best} < required {pnpm_minimum_release_age} minutes",
                gate="supply-chain",
            )
        )
    else:
        result.notes.append(
            f"supply-chain: cooldown config {best} >= {pnpm_minimum_release_age}"
        )
    return result
