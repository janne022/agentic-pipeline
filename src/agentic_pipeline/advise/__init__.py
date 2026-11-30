"""`apipe advise` — read-only evidence bundles for two decisions (D3.1, D3.4).

Two signals, one command:

    apipe advise --signal typescript   # is migrating to TypeScript worth it here
    apipe advise --signal architecture # what would it cost to reshape this repo

`advise` records nothing and decides nothing. It is a pure read of the working
tree, the manifests, and the graph snapshot. Writing the outcome is
`apipe decisions set`; its `--evidence` field takes the `apipe advise`
invocation, so the record and the bundle that justified it are linked.

Network: the architecture signal never touches a socket. The typescript signal
only reaches the npm registry when a lookup is actually needed, and only for
the per-package "does it publish types?" question — a narrow interface that
`apipe deps scan` (card t_57cd00ba) is expected to absorb, not a second
dependency-fetching path.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .bundle import (
    CONFIDENCE_CEILING,
    AdviceError,
    Claim,
    Detected,
    Option,
    build_bundle,
    validate_bundle,
)
from .registry import PackageTypes, package_types
from .toolchain import ToolchainFacts, current_typescript
from .typescript_signal import typescript_bundle
from .architecture_signal import architecture_bundle

SIGNALS = ("typescript", "architecture")

__all__ = [
    "AdviceError",
    "Claim",
    "CONFIDENCE_CEILING",
    "Detected",
    "Option",
    "PackageTypes",
    "SIGNALS",
    "ToolchainFacts",
    "advise_architecture",
    "advise_typescript",
    "build_advice",
    "current_typescript",
    "package_types",
    "render_bundle",
    "validate_bundle",
]


def build_advice(
    repo: Path | str,
    signal: str,
    *,
    now: datetime | None = None,
    offline: bool = True,
    toolchain: ToolchainFacts | None = None,
    types_lookup: Callable[[str, str], PackageTypes] | None = None,
    confidence: float = 0.6,
) -> dict[str, Any]:
    """Build one evidence bundle. Pure read: nothing is written to the repo."""
    if signal not in SIGNALS:
        raise AdviceError(
            f"unknown signal: {signal!r}; choose one of {', '.join(SIGNALS)}"
        )
    repo_path = Path(repo)
    if not repo_path.is_dir():
        raise AdviceError(f"repository directory does not exist: {repo_path}")
    moment = now or datetime.now(timezone.utc)

    if signal == "typescript":
        return typescript_bundle(
            repo_path,
            moment,
            offline=offline,
            toolchain=toolchain,
            types_lookup=types_lookup,
            confidence=confidence,
        )
    return architecture_bundle(repo_path, moment, confidence=confidence)


def advise_typescript(repo: Path | str, **kwargs: Any) -> dict[str, Any]:
    return build_advice(repo, "typescript", **kwargs)


def advise_architecture(repo: Path | str, **kwargs: Any) -> dict[str, Any]:
    return build_advice(repo, "architecture", **kwargs)


def render_bundle(bundle: dict[str, Any]) -> str:
    """Human rendering. A convenience; `--json` is the contract."""
    lines: list[str] = []
    lines.append(f"signal: {bundle['signal']}")
    lines.append(f"verdict: {bundle['verdict']}")
    lines.append(
        f"evidence as of {bundle['as_of']} "
        f"({bundle['evidence_age_hours']}h old)"
    )
    lines.append("")
    lines.append("detected:")
    for fact in bundle["detected"]:
        lines.append(
            f"  [{fact['status']:12}] {fact['detector']}: {fact['fact']}"
        )
        lines.append(f"      evidence: {fact['evidence']}")
    for key in sorted(bundle.get("classification", {}) or {}):
        lines.append(f"  {key}: {bundle['classification'][key]}")
    lines.append("")
    lines.append("options:")
    for option in bundle["options"]:
        lines.append(f"  {option['id']}:")
        for kind, label in (("benefits", "benefit"), ("costs", "cost")):
            for claim in option[kind]:
                lines.append(f"    + {label}: {claim['claim']}")
                lines.append(f"      evidence: {claim['evidence']}")
        for blocked in option["blocked_by"]:
            lines.append(f"    ! blocked by {blocked['package']}: {blocked['reason']}")
            lines.append(f"      evidence: {blocked['evidence']}")
    lines.append("")
    recommendation = bundle["recommendation"]
    target = recommendation["id"] or "(none — nothing to recommend)"
    lines.append(
        f"recommendation: {target} (advisory, confidence "
        f"{recommendation['confidence']} capped at {CONFIDENCE_CEILING})"
    )
    lines.append(f"  {recommendation['reason']}")
    lines.append(f"  {bundle['advisory']}")
    return "\n".join(lines)
