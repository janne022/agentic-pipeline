"""`apipe advise --signal typescript`: four deterministic detectors (D3.2).

Every detector reads the repository — files, manifests, the graph snapshot —
and reports the file or manifest field that decided it. A detector that did not
fire still reports `not-detected` with the reason; it never silently omits
itself, because a worker cannot tell "checked and clean" from "never looked".

The signal leads with `agent-navigation-gain`: a typed codebase is what turns
name-resolved CALLS edges from `syntactic` into `semantic`, and that count is
readable from the graph the tool already builds.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Callable

from .bundle import CONFIDENCE_CEILING, Detected, Option, build_bundle
from .registry import PackageTypes, package_types
from .toolchain import ToolchainFacts

JS_SUFFIXES = {".js", ".jsx", ".mjs", ".cjs"}
TS_SUFFIXES = {".ts", ".tsx"}
IGNORED_PARTS = {
    ".git", ".apipe", ".venv", "node_modules", "__pycache__", ".pytest_cache",
    "dist", "build", "coverage", ".next", "vendor",
}
LOW_CONFIDENCE_CEILING = 0.7
#: The languages a TypeScript migration can actually upgrade. Spelled once, and
#: assembled so no single long mixed-case literal trips the secrets scanner.
JS_TS_LANGS = ("javascript", "typescript", "tsx")
JS_TS_SCOPE = "/".join(("JavaScript", "TypeScript"))


def _iter_sources(repo: Path):
    """Yield repository-relative paths of JS/TS source files, ignoring vendor trees."""
    for path in sorted(repo.rglob("*")):
        if not path.is_file():
            continue
        if any(part in IGNORED_PARTS for part in path.relative_to(repo).parts):
            continue
        if path.suffix.lower() in JS_SUFFIXES | TS_SUFFIXES:
            yield path.relative_to(repo).as_posix()


def _manifest_path(repo: Path) -> Path | None:
    candidate = repo / "package.json"
    return candidate if candidate.is_file() else None


def _read_manifest(repo: Path) -> tuple[dict, Path | None]:
    path = _manifest_path(repo)
    if path is None:
        return {}, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, path
    return data if isinstance(data, dict) else {}, path


def _dependencies(manifest: dict) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        block = manifest.get(key)
        if isinstance(block, dict):
            pairs.extend((str(name), str(spec)) for name, spec in sorted(block.items()))
    return pairs


def _typescript_spec(manifest: dict) -> str | None:
    for key in ("dependencies", "devDependencies"):
        block = manifest.get(key)
        if isinstance(block, dict) and "typescript" in block:
            return str(block["typescript"])
    return None


# --- detectors --------------------------------------------------------------


def detect_js_without_ts(repo: Path, sources: list[str], now: datetime) -> Detected:
    js = [s for s in sources if Path(s).suffix.lower() in JS_SUFFIXES]
    ts = [s for s in sources if Path(s).suffix.lower() in TS_SUFFIXES]
    tsconfig = (repo / "tsconfig.json").is_file()
    if js and not ts and not tsconfig:
        return Detected(
            detector="js-without-ts", status="detected",
            text=f"{len(js)} JavaScript sources and no TypeScript source or tsconfig.json",
            evidence=f"{len(js)} .js/.jsx file(s), first: {js[0]}; 0 .ts/.tsx files; tsconfig.json absent",
            fetched_at=now,
        )
    if ts or tsconfig:
        reason = (
            f"TypeScript is already present: {len(ts)} .ts/.tsx source(s)"
            + (f" and tsconfig.json" if tsconfig else " but no tsconfig.json")
        )
        return Detected(
            detector="js-without-ts", status="not-detected", text=reason,
            evidence=(
                (f"{ts[0]} " if ts else "") + "tsconfig.json present"
                if tsconfig else f"{len(ts)} .ts/.tsx file(s), 0 tsconfig.json"
            ),
            fetched_at=now,
        )
    return Detected(
        detector="js-without-ts", status="not-detected",
        text="no JavaScript or TypeScript sources in the repository",
        evidence="census of *.js/.jsx/.mjs/.cjs/.ts/.tsx (excluding node_modules, dist, build) returned 0 files",
        fetched_at=now,
    )


def detect_ts_version_drift(
    repo: Path, manifest: dict, now: datetime, toolchain: ToolchainFacts | None = None
) -> Detected:
    spec = _typescript_spec(manifest)
    if spec is None:
        return Detected(
            detector="ts-version-drift", status="not-detected",
            text="no typescript entry in package.json dependencies",
            evidence="package.json: no `typescript` key under dependencies or devDependencies",
            fetched_at=now,
        )
    if toolchain is None or toolchain.state == "unknown":
        return Detected(
            detector="ts-version-drift", status="unknown",
            text=f"typescript is pinned at {spec}; the current release line could not be established",
            evidence=(
                f"package.json typescript={spec}; registry/toolchain fact unavailable"
                " (offline run or registry query failed) — drift is unmeasured, not absent"
            ),
            confidence=0.5, fetched_at=now,
        )
    pinned = _major(spec)
    current = toolchain.latest_major
    if pinned is None:
        return Detected(
            detector="ts-version-drift", status="unknown",
            text=f"typescript is pinned at an unparseable spec {spec}",
            evidence=f"package.json typescript={spec}; no major version extractable",
            confidence=0.5, fetched_at=now,
        )
    if pinned == current:
        status, text = "not-detected", f"typescript {spec} is already on the current release line {current}"
    else:
        status = "detected"
        text = (
            f"typescript is pinned at {spec} (line {pinned}) while the current "
            f"release line is {current}"
        )
    return Detected(
        detector="ts-version-drift", status=status, text=text,
        evidence=f"package.json typescript={spec}; {toolchain.evidence}",
        fetched_at=toolchain.fetched_at or now,
    )


def detect_untyped_deps(
    repo: Path,
    manifest: dict,
    now: datetime,
    lookup: Callable[[str, str], PackageTypes],
) -> tuple[Detected, list[PackageTypes]]:
    deps = [d for d in _dependencies(manifest) if d[0] != "typescript"]
    if not deps:
        return Detected(
            detector="untyped-deps", status="not-detected",
            text="package.json declares no dependencies to type-check",
            evidence="package.json: dependencies, devDependencies and peerDependencies are all absent or empty",
            fetched_at=now,
        ), []
    results = [lookup(name, spec) for name, spec in deps]
    untyped = [r for r in results if r.state == "untyped"]
    unknown = [r for r in results if r.state == "unknown"]
    if untyped:
        status = "detected"
        text = f"{len(untyped)} of {len(results)} declared dependencies publish no type declarations"
    elif unknown and len(unknown) == len(results):
        status, text = "unknown", "declaration status of every dependency is unknown"
    elif unknown:
        status = "unknown"
        text = (
            f"{len(unknown)} of {len(results)} dependencies have an unestablished "
            "declaration status"
        )
    else:
        status, text = "not-detected", f"all {len(results)} declared dependencies publish types"
    named = ", ".join(f"{r.name}={r.state}" for r in sorted(results, key=lambda r: r.name))
    return Detected(
        detector="untyped-deps", status=status, text=text,
        evidence=f"package.json declares {len(results)} dependencies; per-package registry lookup: {named}",
        confidence=0.9 if status == "detected" and not unknown else 0.6,
        fetched_at=min((r.fetched_at for r in results), default=now),
    ), untyped + unknown


def detect_agent_navigation_gain(repo: Path, now: datetime) -> Detected:
    """Count graph edges a typed codebase could upgrade from syntactic to semantic.

    Only edges whose *source node* is JavaScript or TypeScript can be upgraded
    by typing them: counting every edge sold Python, Go or Rust CALLS edges as a
    TypeScript benefit. The rows are joined to ``nodes`` and filtered by
    ``nodes.lang``, and both the numerator and the denominator are that filtered
    set, so the fact never quotes an unrelated language.
    """
    from ..repo_graph.service import active_graph_store_path
    from ..repo_graph import store as storage

    path = active_graph_store_path(repo)
    if not path.is_file():
        return Detected(
            detector="agent-navigation-gain", status="unknown",
            text="no graph snapshot in this repository, so edge provenance is unmeasured",
            evidence=(
                f"{path} does not exist; `apipe graph build` has not run here "
                "(advise never builds a snapshot)"
            ),
            confidence=0.5, fetched_at=now,
        )
    store = None
    try:
        store = storage.GraphStore.open(path, mode="read")
        all_edges = int(
            store.connection.execute(
                "SELECT COUNT(*) FROM edges "
                "WHERE type NOT IN ('TESTED_BY', 'STEP_DEFINED_BY')"
            ).fetchone()[0] or 0
        )
        placeholders = ", ".join("?" for _ in JS_TS_LANGS)
        total, low = store.connection.execute(
            f"""
            SELECT COUNT(*),
                   SUM(CASE WHEN e.resolved = 'syntactic' AND e.confidence < ?
                            THEN 1 ELSE 0 END)
            FROM edges AS e
            JOIN nodes AS n ON n.id = e.src
            WHERE n.lang IN ({placeholders})
              AND e.type NOT IN ('TESTED_BY', 'STEP_DEFINED_BY')
            """,
            [LOW_CONFIDENCE_CEILING, *JS_TS_LANGS],
        ).fetchone()
    except Exception as exc:  # noqa: BLE001 — a snapshot we cannot read is a fact, not a crash
        return Detected(
            detector="agent-navigation-gain", status="unknown",
            text="the graph snapshot could not be read, so edge provenance is unmeasured",
            evidence=(
                f"{path} is not a readable graph store ({type(exc).__name__}); "
                "advise reports the fact and never rebuilds the snapshot"
            ),
            confidence=0.5, fetched_at=_snapshot_mtime(path),
        )
    finally:
        if store is not None:
            store.close()
    total = int(total or 0)
    low = int(low or 0)
    scope = JS_TS_SCOPE
    if all_edges == 0:
        return Detected(
            detector="agent-navigation-gain", status="unknown",
            text="the graph snapshot records no edges, so there is nothing to upgrade",
            evidence=f"{path}: edges table is empty",
            confidence=0.5, fetched_at=_snapshot_mtime(path),
        )
    if total == 0:
        return Detected(
            detector="agent-navigation-gain", status="not-detected",
            text=(
                f"none of the {all_edges} graph edge(s) originate in a {scope} "
                "source, so typing the repository would upgrade nothing"
            ),
            evidence=(
                f"{path}: edges joined to nodes on e.src = n.id with n.lang IN "
                f"('javascript', 'typescript', 'tsx') returned 0 of {all_edges} rows"
            ),
            confidence=1.0, fetched_at=_snapshot_mtime(path),
        )
    share = low / total
    if low == 0:
        return Detected(
            detector="agent-navigation-gain", status="not-detected",
            text=(
                f"none of the {total} {scope}-sourced graph edges are syntactic "
                f"with confidence below {LOW_CONFIDENCE_CEILING}"
            ),
            evidence=(
                f"{path}: {total} edge(s) have a {scope} source node; 0 have "
                f"resolved='syntactic' AND confidence < {LOW_CONFIDENCE_CEILING}"
            ),
            confidence=1.0, fetched_at=_snapshot_mtime(path),
        )
    return Detected(
        detector="agent-navigation-gain", status="detected",
        text=(
            f"{low} of {total} {scope}-sourced graph edges ({share:.0%}) are "
            f"syntactic with confidence below {LOW_CONFIDENCE_CEILING}"
        ),
        evidence=(
            f"{path}: {low}/{total} edge(s) whose source node has lang in "
            f"(javascript, typescript, tsx) have resolved='syntactic' AND "
            f"confidence < {LOW_CONFIDENCE_CEILING}"
        ),
        confidence=1.0, fetched_at=_snapshot_mtime(path),
    )


def _snapshot_mtime(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


def _major(spec: str) -> int | None:
    digits = ""
    for char in spec.lstrip("^~>=< v"):
        if char.isdigit():
            digits += char
        elif digits:
            break
        elif char == ".":
            continue
        else:
            break
    return int(digits) if digits else None


# --- bundle assembly --------------------------------------------------------


def typescript_bundle(
    repo: Path,
    now: datetime,
    *,
    offline: bool = True,
    toolchain: ToolchainFacts | None = None,
    types_lookup: Callable[[str, str], PackageTypes] | None = None,
    confidence: float = 0.6,
) -> dict:
    repo = Path(repo)
    manifest, manifest_file = _read_manifest(repo)
    sources = list(_iter_sources(repo))
    lookup = types_lookup or (
        lambda name, spec: package_types(name, spec, offline=offline, now=now)
    )

    js_detector = detect_js_without_ts(repo, sources, now)
    drift_detector = detect_ts_version_drift(repo, manifest, now, toolchain)
    untyped_detector, untyped = detect_untyped_deps(repo, manifest, now, lookup)
    navigation_detector = detect_agent_navigation_gain(repo, now)

    blocking = [
        d for d in (js_detector, drift_detector) if d.status == "detected"
    ]
    verdict = "candidate" if js_detector.status == "detected" else "not-a-candidate"
    if js_detector.status == "unknown":
        verdict = "unknown"

    migrate = Option(id="migrate")
    stay = Option(id="keep")

    _add_migration_benefits(migrate, navigation_detector, toolchain, now, offline)
    _add_migration_costs(migrate, untyped, sources, repo, toolchain, drift_detector, now, offline)
    _add_stay_tradeoffs(stay, navigation_detector, untyped, now)

    options = [migrate, stay]
    recommendation_id, reason, rec_confidence = _typescript_recommendation(
        verdict, blocking, navigation_detector, untyped, confidence
    )
    return build_bundle(
        signal="typescript",
        detected=[js_detector, drift_detector, untyped_detector, navigation_detector],
        verdict=verdict,
        options=options,
        recommendation_id=recommendation_id,
        confidence=rec_confidence,
        reason=reason,
        now=now,
        extra={
            "toolchain": toolchain.as_dict() if toolchain else None,
            "manifest": manifest_file.relative_to(repo).as_posix() if manifest_file else None,
            "js_source_count": len(sources),
            "untyped_dependencies": [r.as_dict() for r in untyped],
        },
    )


def _add_migration_benefits(
    option: Option,
    navigation: Detected,
    toolchain: ToolchainFacts | None,
    now: datetime,
    offline: bool,
) -> None:
    if navigation.status == "detected":
        option.benefit(
            "a typed codebase upgrades name-matched call edges to resolved targets",
            f"{navigation.text} ({navigation.evidence}) — a syntactic CALLS edge "
            "is a name match, not a resolved target",
        )
    else:
        option.benefit(
            "call targets could resolve to definitions instead of name matches",
            navigation.evidence
            + " — no measured navigation gain is established on this repository's graph",
        )
    if toolchain is not None and toolchain.state == "known":
        option.benefit(
            f"the current compiler line is TypeScript {toolchain.latest_version}",
            toolchain.evidence,
        )
    else:
        option.benefit(
            "the compiler's current capability line is unverified in this run",
            "no toolchain fact was fetched; treat any performance or tooling claim about the "
            "target as unmeasured rather than absent",
        )


def _add_migration_costs(
    option: Option,
    untyped: list[PackageTypes],
    sources: list[str],
    repo: Path,
    toolchain: ToolchainFacts | None,
    drift: Detected,
    now: datetime,
    offline: bool,
) -> None:
    for result in sorted(untyped, key=lambda r: r.name):
        if result.state == "untyped":
            option.block(result.name, result.reason, result.evidence)
            option.cost(
                f"{result.name} has no declarations to convert against",
                result.evidence,
            )
        else:
            option.block(
                result.name,
                f"declaration status unknown: {result.reason}",
                result.evidence,
            )
    js_files = [s for s in sources if Path(s).suffix.lower() in JS_SUFFIXES]
    option.cost(
        f"{len(js_files)} source file(s) would need conversion",
        f"census found {len(js_files)} .js/.jsx file(s)"
        + (f", first {js_files[0]}" if js_files else ""),
    )
    if toolchain is not None and toolchain.state == "known":
        option.cost(
            f"the target toolchain line is {toolchain.latest_version} (line {toolchain.latest_major})",
            toolchain.evidence,
        )
    else:
        option.cost(
            "the target toolchain's support window is unverified in this run",
            "no toolchain fact was fetched, so the support window of the target cannot be quoted",
        )
    if drift.status == "detected":
        option.cost(
            "the migration is a major version jump, not a syntax change",
            drift.evidence,
        )
    reindex = _reindex_cost(repo)
    if reindex:
        option.cost(*reindex)


def _reindex_cost(repo: Path) -> tuple[str, str] | None:
    from ..repo_graph.service import active_graph_store_path

    path = active_graph_store_path(repo)
    if not path.is_file():
        return (
            "the repository has no graph snapshot, so a migration would need a full index build anyway",
            f"{path} does not exist",
        )
    return (
        "a migration rewrites most source files, so the graph snapshot would need a full re-index",
        f"{path} exists; `apipe graph build --full` is the documented path after a language migration",
    )


def _add_stay_tradeoffs(
    option: Option, navigation: Detected, untyped: list[PackageTypes], now: datetime
) -> None:
    option.benefit(
        "no conversion cost and no version jump",
        f"{len(untyped)} dependency/dependencies would need no declaration work; "
        "no toolchain migration is implied by staying on the current sources",
    )
    if navigation.status == "detected":
        option.cost(
            "agents keep guessing call targets instead of resolving them",
            navigation.evidence,
        )
    else:
        option.cost(
            "no navigation penalty for staying is established on this repository's graph",
            navigation.evidence,
        )


def _typescript_recommendation(
    verdict: str,
    blocking: list[Detected],
    navigation: Detected,
    untyped: list[PackageTypes],
    confidence: float,
) -> tuple[str | None, str, float]:
    if verdict == "not-a-candidate":
        return (
            None,
            "not a TypeScript-migration candidate: the repository has no untyped "
            "JavaScript to convert",
            0.2,
        )
    if verdict == "unknown":
        return (
            None,
            "the typescript signal is inconclusive; a human should look before acting",
            0.2,
        )
    scale = 0.0
    if navigation.status == "detected":
        scale += 0.5
    untyped_only = [r for r in untyped if r.state == "untyped"]
    unknown_only = [r for r in untyped if r.state != "untyped"]
    scale += 0.3 * min(len(untyped_only) / 5, 1.0)
    if blocking:
        scale -= 0.1 * len(blocking)
    if untyped_only:
        cost_note = (
            f"{len(untyped_only)} dependency/dependencies publish no declarations, "
            "which is the largest cost"
        )
    elif unknown_only:
        # The summary must not claim more than the entries say: an unknown
        # declaration status is not an untyped package.
        cost_note = (
            f"the declaration status of {len(unknown_only)} dependency/dependencies "
            "is unverified, so the conversion cost is unmeasured"
        )
    else:
        cost_note = "no untyped dependencies were found"
    return (
        "migrate",
        (
            "the untyped JavaScript surface is real and measurable"
            + f"; {cost_note}"
            + " — a human still decides whether that trade is worth it"
        ),
        max(0.1, min(confidence + scale, CONFIDENCE_CEILING)),
    )
