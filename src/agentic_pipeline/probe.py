"""`apipe probe facts` — the pre-work fact scan (card t_a6a9deed, D6.1/D6.4).

A FACT is a measurement with evidence attached, never a conclusion. This
module reports what the repository is; the person running the card decides
what it means. That separation is the whole point: `apipe advise` already
exists to render options, and a tool that says "migrate" here would make the
user's structural choice into the tool's suggestion — the exact failure this
card exists to prevent.

So: no recommendation field, no second person, no verdict key. A test asserts
that absence rather than asserting some wording is present, because a
prose ban is only meaningful as a shape ban.

## Scope of the detector set

Card D6.1 names the four detectors of `t_f63b7051` (D3.2) and says to reuse
them. That PR (#29) has now MERGED, and its shared set lives in
`agentic_pipeline.advise.typescript_signal`. Per the PR body's own fallback,
this file no longer duplicates that set: the file/manifest constants
(`JS_SUFFIXES`, `TS_SUFFIXES`, `IGNORED_PARTS`) are the shared module's, by
import.

The *measurement source* stays local, and that is deliberate: the shared
detectors answer `untyped-deps` per package from the npm registry, which is a
network call — D6.4 forbids probe from ever leaving the host (the test below
patches the socket to explode). So `untyped-deps` answers from the installed
tree and reports `unknown` when a package is not present, exactly as the
acceptance items for this card require. If the shared set ever grows an
installed-tree lookup, this module's residue (the `_declares_types`/
`_installed_findings` checks) is what gets deleted in favour of it.

## Offline is a property, not a fallback

D6.4 forbids a network call. The consequence is that `untyped-deps` answers
from the installed tree, which means it can be wrong about a package that is
not installed. It reports that as `unknown` and keeps the two states apart
for the reason this repo keeps re-learning: a measurement that was never
taken is not a measurement that came back clean.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .advise.typescript_signal import (
    IGNORED_PARTS,
    JS_SUFFIXES,
    TS_SUFFIXES,
)

MANIFEST_NAME = "package.json"
TYPES_SUBSTITUTE = "@types"


@dataclass(frozen=True)
class Fact:
    """One measured fact. The four fields are the contract; there is no fifth."""

    id: str
    severity: str  # "blocking" | "advisory"
    evidence: str
    path_prefix: str

    def as_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "severity": self.severity,
            "evidence": self.evidence,
            "path_prefix": self.path_prefix,
        }


def normalise_scope(scope: str) -> str:
    """`./web/` and `web` name the same subtree; the reported prefix is stable."""
    text = str(scope or ".").replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    return text.rstrip("/")


def validate_scope(root: Path, prefix: str) -> None:
    """Reject absolute, traversal, and symlink scopes outside the repository."""
    base = (root / prefix).resolve() if prefix not in {"", "."} else root.resolve()
    if not base.is_relative_to(root.resolve()):
        raise ValueError(f"scope escapes repository: {prefix}")


def _under(root: Path, prefix: str) -> Path:
    return (root / prefix) if prefix not in {"", "."} else root


def _scoped_files(root: Path, prefix: str, suffixes: set[str]) -> list[str]:
    """Repo-relative paths of source files under the scope, vendor trees skipped."""
    base = _under(root, prefix)
    if not base.is_dir():
        return []
    found: list[str] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in suffixes:
            continue
        rel = path.relative_to(root)
        if set(rel.parts) & IGNORED_PARTS:
            continue
        found.append(rel.as_posix())
    return found


def _tsconfig_in_scope(root: Path, base: Path) -> str | None:
    """The nearest tsconfig.json at or above the scope.

    A monorepo keeps one tsconfig at the root governing a package in a
    subdirectory, so looking only inside the scope would report a typed
    package as untyped. Walking up stops at the repo root and never above
    it — a tsconfig in a parent of the repo governs nothing here.
    """
    for directory in (base, *base.parents):
        candidate = directory / "tsconfig.json"
        if candidate.is_file():
            return candidate.relative_to(root).as_posix()
        if directory == root:
            break
    return None


def detect_js_without_ts(root: Path, prefix: str) -> Fact | None:
    js = _scoped_files(root, prefix, JS_SUFFIXES)
    if not js:
        return None
    ts = _scoped_files(root, prefix, TS_SUFFIXES)
    if ts:
        return None
    tsconfig = _tsconfig_in_scope(root, _under(root, prefix))
    if tsconfig:
        return None
    return Fact(
        id="js-without-ts",
        severity="blocking",
        evidence=(
            f"{len(js)} JavaScript sources, 0 TypeScript sources, no tsconfig.json "
            f"at or above {prefix}/ (first source: {js[0]})"
        ),
        path_prefix=prefix,
    )


def _read_manifest(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _declares_types(package_dir: Path) -> bool | None:
    """True/False when the installed package answers, None when it is absent.

    None is "not looked at", and collapsing it into False would turn a
    missing `node_modules` into a claim about a package nobody inspected.
    """
    if not package_dir.is_dir():
        return None
    manifest = _read_manifest(package_dir / MANIFEST_NAME)
    if manifest.get("types") or manifest.get("typings"):
        return True
    try:
        return any(p.suffix == ".ts" and p.name.endswith(".d.ts") for p in package_dir.rglob("*.d.ts"))
    except OSError:
        return None


def _installed_findings(package_dir: Path, names: list[str]) -> list[tuple[str, str, str]]:
    """(name, state, reason) for each declared dependency, from the local tree."""
    findings: list[tuple[str, str, str]] = []
    for name in names:
        declared = _declares_types(package_dir / "node_modules" / name)
        if declared is True:
            continue
        if declared is False:
            substitute = package_dir / "node_modules" / TYPES_SUBSTITUTE / name
            reason = "installed, no types field and no .d.ts among its published files"
            if substitute.is_dir():
                reason += f"; declarations live in the separate {TYPES_SUBSTITUTE}/{name} package"
            findings.append((name, "untyped", reason))
            continue
        findings.append(
            (
                name,
                "unknown",
                "not present in the installed tree, so its declaration status "
                "was not established",
            )
        )
    return findings


def detect_untyped_deps(root: Path, prefix: str) -> list[Fact]:
    """One fact per manifest under the scope that has something to report."""
    base = _under(root, prefix)
    if not base.is_dir():
        return []
    facts: list[Fact] = []
    for manifest_path in sorted(base.rglob(MANIFEST_NAME)):
        rel = manifest_path.relative_to(root)
        if set(rel.parts) & IGNORED_PARTS:
            continue
        manifest = _read_manifest(manifest_path)
        names: list[str] = []
        for block in ("dependencies", "devDependencies", "peerDependencies"):
            declared = manifest.get(block)
            if isinstance(declared, dict):
                names.extend(str(n) for n in declared)
        names = sorted({n for n in names if n != "typescript"})
        if not names:
            continue
        findings = _installed_findings(manifest_path.parent, names)
        if not findings:
            continue
        untyped = [f for f in findings if f[1] == "untyped"]
        # Every finding is named with its state and reason, confirmed or not:
        # an unestablished status is reported next to the finding it affects
        # rather than dropped, so the reader sees what was and was not measured.
        named = "; ".join(f"{name} [{state}]: {reason}" for name, state, reason in findings)
        facts.append(
            Fact(
                id="untyped-deps",
                severity="blocking" if untyped else "advisory",
                evidence=(
                    f"{len(findings)} of {len(names)} declared dependencies in "
                    f"{rel.as_posix()} have no established type declarations — {named}"
                ),
                path_prefix=rel.parent.as_posix(),
            )
        )
    return facts


def collect_facts(repo: Path, scope: str) -> list[Fact]:
    """Every fact the scope yields, blocking first then advisory, stable within
    each. Deterministic order keeps two runs byte-identical, which is what
    makes the report pasteable into a card."""
    prefix = normalise_scope(scope)
    validate_scope(repo, prefix)
    facts: list[Fact] = []
    js = detect_js_without_ts(repo, prefix)
    if js:
        facts.append(js)
    facts.extend(detect_untyped_deps(repo, prefix))
    return sorted(facts, key=lambda f: (f.severity != "blocking", f.id, f.path_prefix))


def render(facts: list[Fact], scope: str) -> str:
    """Human output. States what was measured and stops there."""
    if not facts:
        return f"probe facts: no facts detected under {scope}\n"
    lines = [f"probe facts: {len(facts)} fact(s) under {scope}", ""]
    for fact in facts:
        lines.append(f"[{fact.severity}] {fact.id}  ({fact.path_prefix})")
        lines.append(f"  {fact.evidence}")
    return "\n".join(lines) + "\n"
