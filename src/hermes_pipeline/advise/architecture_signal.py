"""`hpipe advise --signal architecture`: classify, then price the switch (D3.3).

Three behaviours, in this order and never out of it:

1. **Classify** what exists from directory structure, stating the directories
   that decided it. When the structure does not decide, the verdict is
   ``unknown`` and the bundle names the inconclusive signal. It does not guess.
2. **Price** the switch into each option *against the classified current state*,
   so the same target costs different amounts from different starting points.
   The cost of staying is an option like any other, with benefits and costs.
3. **Recommend about the target only.** A repository already shaped the way a
   target wants gets ``verdict: keep-current``; "no change" is never dressed up
   as a positive recommendation about a target.

This module performs no network I/O: the whole architecture signal is a local
read of the working tree, so it cannot ask a registry, a model, or a transport
what the repo looks like.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .bundle import CONFIDENCE_CEILING, Detected, Option, build_bundle

IGNORED_PARTS = {
    ".git", ".hermes", ".venv", "node_modules", "__pycache__", ".pytest_cache",
    "dist", "build", "coverage", ".next", "vendor", "migrations",
}
SOURCE_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".cs", ".go", ".rs", ".java"}

#: Directory names that mean "this repo is organised by technical layer".
LAYER_DIRS = (
    "controllers", "controller", "repositories", "repository", "repos",
    "services", "service", "models", "model", "entities", "entity",
    "handlers", "handler", "serializers", "dto", "dao", "views",
)

#: Directory names that mean "this repo is organised by feature slice".
FEATURE_MARKERS = (
    "features", "feature", "checkout", "billing", "auth", "orders", "users",
    "profile", "search", "cart", "payments", "reporting", "onboarding",
    "modules", "slices", "usecases", "use_cases",
)

TARGETS = (
    ("vertical-slice", "organise by feature: one directory per use case, thin slice through all layers"),
    ("clean-hexagonal", "keep the domain at the centre and push framework details behind ports"),
    ("modular-monolith", "one deployable with enforced internal module boundaries"),
)

#: Path segments that only say "this is where source lives" and never decide a
#: shape. Without this, `src/models/` would read as a layer directory in every
#: repository that has a `models` folder somewhere under src.
CONTAINER_SEGMENTS = frozenset(
    {
        "src", "lib", "libs", "app", "apps", "pkg", "packages", "internal",
        "source", "sources", "code", "server", "client", "api", "backend",
        "frontend", "web", "core", "common", "shared", "util", "utils",
    }
)


def _shape_of(relative_dir: str) -> str:
    """Classify a directory by any of its path segments.

    Real repositories nest: `services/web/src/checkout/` is feature-shaped and
    `services/web/src/controllers/` is layer-shaped, so matching only the leaf
    would call every nested source tree unknown. Segments from well-known
    container directories (src, lib, app, packages, services) are skipped, and a
    layer name anywhere on the path wins over a feature name in the leaf.
    """
    segments = [
        part.lower()
        for part in relative_dir.split("/")
        if part and part not in CONTAINER_SEGMENTS
    ]
    if any(segment in LAYER_DIRS for segment in segments):
        return "layer"
    if any(segment in FEATURE_MARKERS for segment in segments):
        return "feature"
    return "unclassified"


@dataclass(frozen=True)
class DirSignal:
    name: str
    shape: str
    files: tuple[str, ...]

    @property
    def file_count(self) -> int:
        return len(self.files)


def _source_dirs(repo: Path) -> list[DirSignal]:
    """Group repository source files by their immediate parent directory."""
    grouped: dict[str, list[str]] = {}
    for path in sorted(repo.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SOURCE_SUFFIXES:
            continue
        relative = path.relative_to(repo)
        if any(part in IGNORED_PARTS for part in relative.parts):
            continue
        parent = relative.parent.as_posix()
        if parent in {".", ""}:
            continue
        grouped.setdefault(parent, []).append(relative.as_posix())
    return [
        DirSignal(name=name, shape=_shape_of(name), files=tuple(files))
        for name, files in sorted(grouped.items())
    ]


def classify_architecture(repo: Path) -> dict:
    """Classify the current shape from directory structure, with the deciding dirs.

    A directory counts as layer-shaped when its path names a technical role;
    feature-shaped when its path names a capability. The winner is the shape
    with the larger share of source files. A tie, or a repository with no
    recognised directory names at all, is ``unknown`` — never a guess.
    """
    dirs = _source_dirs(repo)
    layer_dirs = [d for d in dirs if d.shape == "layer"]
    feature_dirs = [d for d in dirs if d.shape == "feature"]

    layer_files = sum(d.file_count for d in layer_dirs)
    feature_files = sum(d.file_count for d in feature_dirs)
    total = layer_files + feature_files

    decided_by = [
        {
            "dir": d.name,
            "shape": d.shape,
            "files": d.file_count,
            "evidence": f"{len(d.files)} source file(s) under {d.name}/: {', '.join(d.files[:3])}",
        }
        for d in (*layer_dirs, *feature_dirs)
    ]

    if total == 0:
        return {
            "style": "unknown",
            "evidence": (
                "no directory under the repository root matches a technical layer "
                f"({', '.join(LAYER_DIRS[:6])}, …) or a feature name; {len(dirs)} "
                "source directories were inspected and none decided the shape"
            ),
            "inconclusive": ["directory-shape"],
            "decided_by": [],
            "layer_files": 0,
            "feature_files": 0,
            "source_directories": len(dirs),
        }

    if layer_files == feature_files:
        return {
            "style": "unknown",
            "evidence": (
                f"layer-named and feature-named directories hold the same number of "
                f"source files ({layer_files} each): {', '.join(d.name for d in layer_dirs)} "
                f"vs {', '.join(d.name for d in feature_dirs)} — the structure does not decide"
            ),
            "inconclusive": ["directory-shape"],
            "decided_by": decided_by,
            "layer_files": layer_files,
            "feature_files": feature_files,
            "source_directories": len(dirs),
        }

    if layer_files > feature_files:
        style = "horizontal-layers"
        winners, losers = layer_dirs, feature_dirs
    else:
        style = "vertical-slice"
        winners, losers = feature_dirs, layer_dirs

    winner_files = sum(d.file_count for d in winners)
    share = winner_files / total
    return {
        "style": style,
        "evidence": (
            f"{', '.join(d.name for d in winners)} hold {winner_files} of {total} "
            f"recognised source files ({share:.0%}); "
            f"{', '.join(d.name for d in losers) or 'no competing directories'} hold "
            f"{total - winner_files}"
        ),
        "inconclusive": [],
        "decided_by": decided_by,
        "layer_files": layer_files,
        "feature_files": feature_files,
        "source_directories": len(dirs),
    }


def _switch_cost(
    classification: dict, target: str, repo: Path
) -> tuple[str, str, int | None]:
    """The cost of switching INTO `target` from the classified current state.

    Returns ``(claim, evidence, relocated_files)``. ``relocated_files`` is the
    only cost the tool can measure locally: source files that change directory
    to satisfy the target. ``None`` means the current shape is unclassified, so
    nothing can be priced. A target that adds a boundary in place (a modular
    monolith, or an inward boundary on an already feature-shaped tree) relocates
    nothing, which is measured as 0 rather than guessed.
    """
    style = classification["style"]
    layer_dirs = sorted({d["dir"] for d in classification["decided_by"] if d["shape"] == "layer"})
    feature_dirs = sorted({d["dir"] for d in classification["decided_by"] if d["shape"] == "feature"})

    if style == "unknown":
        return (
            f"switching to {target} cannot be priced: the current shape is unclassified",
            f"classification is unknown: {classification['evidence']}",
            None,
        )
    if style == target:
        return (
            f"already shaped for {target}: no restructuring implied",
            f"classification found {', '.join(feature_dirs or layer_dirs)} "
            f"({classification['evidence']})",
            0,
        )
    if style == "horizontal-layers":
        if target == "vertical-slice":
            return (
                f"{classification['layer_files']} source file(s) under "
                f"{', '.join(layer_dirs)} would move into feature directories",
                f"classification found layer-named directories {', '.join(layer_dirs)} "
                f"({classification['evidence']})",
                classification["layer_files"],
            )
        if target == "modular-monolith":
            return (
                f"no source files need to move: {', '.join(layer_dirs)} stay in "
                "place and become internal modules with enforced boundaries",
                f"classification found layer-named directories {', '.join(layer_dirs)} "
                f"({classification['evidence']})",
                0,
            )
        return (
            f"{classification['layer_files']} source file(s) under "
            f"{', '.join(layer_dirs)} would be re-homed behind an inbound port",
            f"classification found layer-named directories {', '.join(layer_dirs)} "
            f"({classification['evidence']})",
            classification["layer_files"],
        )
    return (
        f"{classification['feature_files']} source file(s) under {', '.join(feature_dirs)} "
        f"would gain an explicit inward boundary",
        f"classification found feature-named directories {', '.join(feature_dirs)} "
        f"({classification['evidence']})",
        0,
    )


def architecture_bundle(repo: Path, now: datetime, *, confidence: float = 0.6) -> dict:
    """Build the architecture evidence bundle for `repo`. Pure local read."""
    repo = Path(repo)
    classification = classify_architecture(repo)
    style = classification["style"]

    if style == "unknown":
        shape_text = (
            "the directory structure does not classify the architecture "
            f"(inconclusive signal: {', '.join(classification['inconclusive'])})"
        )
    else:
        shape_text = f"the repository reads as {style}"

    shape_detector = Detected(
        detector="directory-shape",
        status="detected" if style != "unknown" else "unknown",
        text=shape_text,
        evidence=classification["evidence"],
        confidence=1.0 if style != "unknown" else 0.5,
        fetched_at=now,
    )
    source_detector = Detected(
        detector="source-census",
        status="detected",
        text=f"{classification['source_directories']} source director(ies) inspected",
        evidence=(
            "census of *.py/*.ts/*.tsx/*.js/*.jsx/*.cs/*.go/*.rs/*.java excluding "
            f"{', '.join(sorted(IGNORED_PARTS)[:4])}…"
        ),
        fetched_at=now,
    )

    options: list[Option] = []
    relocated: dict[str, int] = {}
    for target, description in TARGETS:
        cost_claim, cost_evidence, moved = _switch_cost(classification, target, repo)
        if moved is not None:
            relocated[target] = moved
        option = Option(id=target)
        option.cost(cost_claim, cost_evidence)
        option.benefit(
            description,
            f"target option {target} priced against the classified current state: {classification['evidence']}",
        )
        options.append(option)

    keep = Option(id="keep-current")
    keep.benefit(
        f"no restructuring: the current shape already works for {classification['source_directories']} source directories",
        classification["evidence"],
    )
    keep.cost(
        "the cost of staying is whatever the current shape already costs, and it is not priced here",
        "advise has no cost model for the status quo beyond counting what exists; "
        f"source census: {classification['source_directories']} directories",
    )
    options.append(keep)

    verdict, recommendation_id, reason, rec_confidence = _recommendation(
        style, classification, relocated, confidence
    )
    return build_bundle(
        signal="architecture",
        detected=[shape_detector, source_detector],
        verdict=verdict,
        options=options,
        recommendation_id=recommendation_id,
        confidence=rec_confidence,
        reason=reason,
        now=now,
        extra={"classification": classification},
    )


def _recommendation(
    style: str,
    classification: dict,
    relocated: dict[str, int],
    confidence: float,
) -> tuple[str, str | None, str, float]:
    if style == "unknown":
        return (
            "unknown",
            None,
            "the current architecture is unclassified "
            f"({', '.join(classification['inconclusive'])}), so no target can be priced "
            "against it without guessing",
            0.2,
        )
    if style == "vertical-slice":
        return (
            "keep-current",
            "keep-current",
            "the repository is already organised by feature; the vertical-slice target "
            "is the current state, so a human confirming that is the whole decision",
            min(confidence + 0.1, CONFIDENCE_CEILING),
        )
    # Rank the targets by the one cost the tool actually measures — source files
    # that change directory — and break ties by id, so the choice can never come
    # from the declaration order of TARGETS.
    ranked = sorted(relocated.items(), key=lambda item: (item[1], item[0]))
    if not ranked:
        return (
            "unknown",
            None,
            "no target could be priced against the current shape, so naming one "
            "would be a guess",
            0.2,
        )
    cheapest_id, cheapest_moves = ranked[0]
    alternatives = ", ".join(f"{tid} relocates {moves}" for tid, moves in ranked[1:])
    reason = (
        f"the repository is layer-shaped ({classification['evidence']}); of the "
        f"targets, {cheapest_id} relocates the fewest source files ({cheapest_moves}"
        + (f"; {alternatives}" if alternatives else "")
        + ") — the smallest measured move among the targets, and a human still "
        "decides whether it is worth the churn"
    )
    return ("candidate", cheapest_id, reason, min(confidence, CONFIDENCE_CEILING))
