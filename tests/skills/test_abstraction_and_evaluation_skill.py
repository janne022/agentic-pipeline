"""Contract tests for the abstraction-and-evaluation skill.

Scope discipline: every assertion reads files INSIDE this repository. The
install half of skill delivery is covered by `tests/skills/test_skill_sync.py`
against the manifest, so nothing here needs a worker profile to exist and
nothing here reaches the network.

The skill distils *Structure and Interpretation of Computer Programs* down to
its evaluation-strategy material. Three checks below exist to keep that
distillation honest: the source claims must stay traceable to named sections,
the file must not drift back into a Scheme course, and it must not become a
second copy of the two neighbouring book skills.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / "skills" / "abstraction-and-evaluation"
SKILL = SKILL_DIR / "SKILL.md"
REFERENCES_DIR = SKILL_DIR / "references"
MANIFEST = ROOT / ".hermes" / "skills-to-profiles.tsv"

# The themes this skill owns, one file each. A reference earns its place with a
# decision table: prose with no rule is a chapter summary, and a chapter summary
# is what this skill exists to replace.
REFERENCE_FILES = ("decision-rules.md",)

# Sections of SICP 2nd ed. the distilled claims come from. Each theme in the
# SKILL.md body traces to one of these, so a reader can check the claim rather
# than trust the summary.
SOURCE_SECTIONS = ("1.1.5", "2.1.2", "3.2.2", "3.5.1", "4.1.1", "4.1.5", "4.2.1", "4.2.2")

# Vocabulary that belongs to a neighbouring book skill. `dependency-injection`
# owns construction and lifetime; `data-intensive-design` owns the systems-level
# streaming and consistency framing. Either one appearing here means two skills
# will disagree with each other over time.
SIBLING_OWNED_VOCABULARY = (
    "autofac",
    "composition root",
    "object lifetime",
    "interceptor",
    "service provider",
    "replication",
    "shard",
    "partition",
    "kafka",
    "quorum",
    "consensus",
    "eventual consistency",
)

# Skills this one must point at in prose (they are not resolvable through
# related_skills, so the boundary has to be stated in the text).
SIBLINGS_TO_NAME = ("dependency-injection", "data-intensive-design")

# A shipped skill is not a draft. Markers are assembled from parts so this file
# does not itself carry the token the repository's g0 gate scans for.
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
    parts += [p.read_text(encoding="utf-8") for p in sorted(REFERENCES_DIR.rglob("*.md"))]
    return "\n".join(parts)


def _manifest_rows() -> list[list[str]]:
    rows: list[list[str]] = []
    for raw in MANIFEST.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        fields = [f for f in (f.strip() for f in raw.split("\t")) if f]
        assert len(fields) >= 3, f"malformed manifest row: {raw!r}"
        rows.append(fields)
    return rows


def test_files_exist_at_the_flat_source_layout() -> None:
    assert SKILL.is_file(), f"missing {SKILL}"
    for name in REFERENCE_FILES:
        assert (REFERENCES_DIR / name).is_file(), f"missing reference {name}"


def test_frontmatter_follows_repository_authoring_conventions() -> None:
    frontmatter, body = _parts(SKILL)
    assert frontmatter["name"] == "abstraction-and-evaluation"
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
    # The catalog index shows the first 57 characters, so the trigger has to be
    # inside that window or the skill is invisible in the list.
    assert re.search(r"lazy", frontmatter["description"][:57], re.IGNORECASE), (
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


def test_related_skills_resolve_and_are_installed() -> None:
    frontmatter, _ = _parts(SKILL)
    related = list(frontmatter["metadata"]["hermes"]["related_skills"])
    assert related, "the skill must name at least one sibling"
    declared = {row[0] for row in _manifest_rows()}
    for name in related:
        assert (ROOT / "skills" / name / "SKILL.md").is_file(), (
            f"{name} is claimed but absent from skills/"
        )
        assert name in declared, (
            f"{name} resolves in the repo but has no install destination in "
            f"{MANIFEST.name}; the pointer dangles for every profile"
        )


def test_manifest_row_is_one_depth_per_profile() -> None:
    """The skill must be declared once, at one depth, for every worker profile.

    Two rows, or one row per profile at different depths, is how a shadow copy
    is created: the profile then resolves one copy and loads the other.

    Depth `software-development` is where the rest of this knowledge layer
    already resolves in all three worker profiles (`pipeline-worker`,
    `dependency-injection`), so the new skill lands beside them rather than in a
    second location that has to be kept in step.
    """
    rows = [row for row in _manifest_rows() if row[0] == "abstraction-and-evaluation"]
    assert len(rows) == 1, f"expected exactly one manifest row, found {len(rows)}"
    _, depth, *profiles = rows[0]
    assert depth == "software-development", f"expected the category depth, got {depth!r}"
    assert profiles == ["backend-worker", "frontend-worker", "qa-judge"], profiles


def test_references_carry_decision_rules() -> None:
    """A reference earns its place with a table, not with paragraphs."""
    for name in REFERENCE_FILES:
        text = (REFERENCES_DIR / name).read_text(encoding="utf-8")
        assert "## " in text, f"{name} has no section structure"
        rows = [
            line for line in text.splitlines() if line.startswith("|") and line.count("|") >= 3
        ]
        assert len(rows) >= 3, f"{name} carries no decision table (header plus at least one row)"
        assert re.search(r"\bapplicative\b", text, re.IGNORECASE), (
            f"{name} never states the applicative/normal choice it exists to settle"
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


def test_every_theme_traces_to_a_named_source_section() -> None:
    """The distillation is checkable only if the sections it came from are named."""
    # Prose wraps: compare with whitespace collapsed so a line break in the
    # middle of the book's title is not read as a missing citation.
    text = " ".join(_skill_texts().split())
    assert "Structure and Interpretation of Computer Programs" in text
    for section in SOURCE_SECTIONS:
        assert section in text, (
            f"{section} is a source of this skill but is never cited; a claim "
            "with no source cannot be checked against the book"
        )


def test_no_scheme_tutorial_and_no_book_exercise_content() -> None:
    """The reader is not being taught Scheme here (janne: only what is necessary)."""
    lowered = _skill_texts().lower()
    assert "(define" not in lowered, "a Scheme definition example is a tutorial, not a rule"
    assert "exerci" not in lowered, "book exercises are out of scope for this skill"
    assert "lambda" not in lowered, "Scheme syntax belongs in no reference file here"


def test_no_sibling_duplication() -> None:
    """The card's non-duplication criterion, encoded as a check."""
    lowered = _skill_texts().lower()
    for token in SIBLING_OWNED_VOCABULARY:
        assert token not in lowered, (
            f"{token!r} belongs to a neighbouring book skill; cross-reference it in "
            "prose instead of re-teaching it"
        )
    for sibling in SIBLINGS_TO_NAME:
        assert sibling in lowered, (
            f"the boundary with {sibling} must be stated in prose, because it is "
            "not resolvable through related_skills"
        )


def test_no_unfinished_markers() -> None:
    text = _skill_texts()
    for marker in STUB_MARKERS:
        assert not re.search(rf"\b{marker}\b", text), (
            f"unfinished-work marker {marker} in a skill that ships"
        )
