"""Contract tests for the clean-architecture skill.

Scope discipline: every assertion reads files INSIDE this repository. The
install half of `skill delivery` is covered by `tests/skills/test_skill_sync.py`
against the manifest, so nothing here needs a worker profile to exist and
nothing here reaches the network.

The skill is the *principle* layer above the two sibling skills that already
teach the mechanics: `dependency-injection` (composition, lifetime) and
`vertical-slice-architecture` (Python/FastAPI slicing). Two of the checks below
exist specifically to keep it from drifting into a second copy of either.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / "skills" / "clean-architecture"
SKILL = SKILL_DIR / "SKILL.md"
REFERENCES_DIR = SKILL_DIR / "references"
MANIFEST = ROOT / ".hermes" / "skills-to-profiles.tsv"

# The themes this skill owns, one file each. Every file must earn its place:
# a reference that is pure prose with no decision table is not a rule a worker
# can apply, so it is rejected rather than tolerated.
REFERENCE_FILES = (
    "dependency-rule.md",
    "solid.md",
    "entities-and-use-cases.md",
    "boundaries.md",
    "cheatsheet.md",
    "glossary.md",
)

# Siblings this skill must point at instead of re-teaching.
SIBLING_SKILLS = ("dependency-injection", "vertical-slice-architecture")

# Vocabulary that belongs to `dependency-injection` (Seemann). Container choice,
# lifetime management and interception are that skill's subject; carrying them
# here would make two skills that disagree with each other over time.
INJECTION_MECHANISM = (
    "autofac",
    "simple injector",
    "composition root",
    "object lifetime",
    "interceptor",
)

# Shipped content, not a draft. The markers are assembled from parts so this
# file does not itself carry the token the repository's g0 gate scans for: a
# check for unfinished work would otherwise be reported as unfinished work.
# Markdown carries no language mapping in that gate, so nothing else covers a
# skill that ships with one of these in it.
STUB_MARKERS = ("TO" "DO", "FIX" "ME", "XX" "X", "HA" "CK")


def _parts(path: Path) -> tuple[dict[str, Any], str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path} must start with --- at byte 0"
    match = re.search(r"\n---\n", text[4:])
    assert match, f"missing closing frontmatter delimiter in {path}"
    frontmatter = yaml.safe_load(text[4 : 4 + match.start() + 1])
    body = text[4 + match.end() :]
    assert isinstance(frontmatter, dict)
    assert isinstance(body, str) and body.strip()
    return frontmatter, body


def _skill_texts() -> str:
    parts = [SKILL.read_text(encoding="utf-8")]
    parts += [
        p.read_text(encoding="utf-8")
        for p in sorted(REFERENCES_DIR.rglob("*.md"))
    ]
    return "\n".join(parts)


def test_files_exist_at_the_flat_source_layout() -> None:
    assert SKILL.is_file(), f"missing {SKILL}"
    for name in REFERENCE_FILES:
        assert (REFERENCES_DIR / name).is_file(), f"missing reference {name}"


def test_frontmatter_follows_repository_authoring_conventions() -> None:
    frontmatter, body = _parts(SKILL)
    assert frontmatter["name"] == "clean-architecture"
    description = frontmatter["description"]
    assert len(description) <= 60, f"description {len(description)} chars"
    assert description.endswith(".")
    assert frontmatter["version"] == "0.1.0"
    assert frontmatter["author"] == "Janne (janne022), Hermes Agent"
    assert frontmatter["license"] == "MIT"
    assert frontmatter["platforms"] == ["linux", "macos", "windows"]
    assert frontmatter["metadata"]["hermes"]["tags"]
    for heading in ("## When to Use", "## Procedure", "## References"):
        assert heading in body, f"SKILL.md is missing {heading}"


def test_description_is_a_self_contained_trigger() -> None:
    frontmatter, _ = _parts(SKILL)
    description = frontmatter["description"]
    # The catalog index shows the first 57 characters; the trigger has to be
    # inside that window, or the skill is invisible in the list.
    assert re.search(r"boundar", description[:57], re.IGNORECASE), (
        "the first 57 characters must carry the trigger"
    )


def test_reference_table_matches_disk() -> None:
    """No dangling pointer out, no orphan file in."""
    _, body = _parts(SKILL)
    named = set(re.findall(r"references/([a-z0-9-]+\.md)", body))
    on_disk = {p.name for p in REFERENCES_DIR.glob("*.md")}
    assert named == on_disk, (
        f"SKILL.md names {sorted(named)} but references/ holds {sorted(on_disk)}"
    )
    assert set(REFERENCE_FILES) <= on_disk


def test_related_skills_resolve_and_are_installed() -> None:
    frontmatter, _ = _parts(SKILL)
    related = list(frontmatter["metadata"]["hermes"]["related_skills"])
    declared = {
        line.split("\t")[0]
        for line in MANIFEST.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }
    for name in related:
        assert (ROOT / "skills" / name / "SKILL.md").is_file(), (
            f"{name} is claimed but absent from skills/"
        )
        assert name in declared, (
            f"{name} resolves in the repo but has no install destination in "
            f"{MANIFEST.name}; the pointer dangles for every profile"
        )


def test_references_carry_decision_rules() -> None:
    """A reference earns its place with a table, not with paragraphs."""
    for name in REFERENCE_FILES:
        text = (REFERENCES_DIR / name).read_text(encoding="utf-8")
        assert "## " in text, f"{name} has no section structure"
        rows = [
            line
            for line in text.splitlines()
            if line.startswith("|") and line.count("|") >= 3
        ]
        assert len(rows) >= 3, (
            f"{name} carries no decision table (header plus at least one row)"
        )


def test_body_is_a_lean_index() -> None:
    _, body = _parts(SKILL)
    assert len(body.splitlines()) <= 200, "SKILL.md must stay a lean index"
    assert len(body.split()) <= 2500, "SKILL.md is carrying reference content"
    assert "/home/" not in body, "no machine-local paths in a shipped skill"
    for heading in (
        "## When to Use",
        "## Procedure",
        "## References",
        "## Pitfalls",
        "## Verification",
    ):
        assert heading in body, f"missing {heading}"


def test_no_sibling_duplication() -> None:
    """The card's non-duplication criterion, encoded as a check."""
    lowered = _skill_texts().lower()
    for token in INJECTION_MECHANISM:
        assert token not in lowered, (
            f"{token!r} belongs to the dependency-injection skill; cross-reference "
            "it in prose instead of re-teaching it"
        )
    for sibling in SIBLING_SKILLS:
        assert sibling in lowered, (
            f"the boundary with {sibling} must be stated in prose, because "
            "neither skill is resolvable through related_skills"
        )


def test_no_unfinished_markers() -> None:
    text = _skill_texts()
    for marker in STUB_MARKERS:
        assert not re.search(rf"\b{marker}\b", text), (
            f"unfinished-work marker {marker} in a skill that ships"
        )
