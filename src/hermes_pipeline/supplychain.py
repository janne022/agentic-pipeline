"""supply-chain gate: JS lockfile present -> cooldown config present and >= minimum."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .g0 import Violation

LOCKFILES = ("pnpm-lock.yaml", "package-lock.json", "yarn.lock", "bun.lockb")

# Lockfiles this gate can SEE but not police. The cooldown config for these
# ecosystems is a recorded follow-up (card t_c5a1ec08); until it exists the
# gate must say so rather than pass silently over the repo. Extend this mapping
# when a new ecosystem's lockfile becomes common — one entry per lockfile.
UNCOVERED_LOCKFILES = {
    "packages.lock.json": "NuGet",
    "uv.lock": "uv/PyPI",
}


@dataclass
class SupplyChainResult:
    violations: list[Violation] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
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
    """Lockfile present -> cooldown config must exist and be >= the minimum.

    The cooldown rule is implemented for the JS ecosystems only. A repo whose
    only lockfile is NuGet or uv gets no coverage, so this gate WARNS (advisory,
    exit 0) naming the lockfile it saw and the ecosystem it could not check —
    reporting as "run" over a repo it never covered is the defect this closes.
    """
    result = SupplyChainResult()
    root = Path(root)
    uncovered = [
        (lf, ecosystem)
        for lf, ecosystem in UNCOVERED_LOCKFILES.items()
        if (root / lf).exists()
    ]
    has_lock = any((root / lf).exists() for lf in LOCKFILES)

    for lf, ecosystem in uncovered:
        result.warnings.append(
            f"{lf} present — this gate enforces the JS cooldown only; no "
            f"{ecosystem} cooldown config is checked"
        )

    if not has_lock:
        if not uncovered:
            result.skipped = True
            result.notes.append("supply-chain: no lockfile — gate skipped")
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
