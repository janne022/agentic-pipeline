"""Contract tests for the systems-under-the-hood skill.

Scope discipline: every assertion reads files INSIDE this repository. The install
half (profile copies under the worker profiles) is deliberately NOT asserted here
-- a CI runner has no profiles, and `tests/skills/test_skill_sync.py` plus
`scripts/sync-skills.sh --check` already own that mechanism.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILL_NAME = "systems-under-the-hood"
SKILL_DIR = ROOT / "skills" / SKILL_NAME
SKILL = SKILL_DIR / "SKILL.md"
REFERENCES = SKILL_DIR / "references"
MANIFEST = ROOT / ".hermes" / "skills-to-profiles.tsv"

# The card's theme list, one file per theme. Named here so a deletion is a failure
# rather than a smaller-but-green set.
EXPECTED_REFERENCES = (
    "memory-hierarchy.md",
    "locality-and-paging.md",
    "amdahl.md",
    "linking-and-processes.md",
    "processes-and-signals.md",
    "cheatsheet.md",
)

# Siblings that live outside this repository (profile-local skills). They may be
# named in prose; a frontmatter pointer at one would be a dangling reference.
OUT_OF_REPO_SIBLINGS = (
    "memory-limit-diagnostics",
    "container-runtime-diagnostics",
    "vertical-slice-architecture",
)

RULE_RE = re.compile(r"(?m)^\d+\.\s+\*\*If\b")
REFERENCE_RE = re.compile(r"`references/([A-Za-z0-9._-]+\.md)`")


def _parts(path: Path = SKILL) -> tuple[dict[str, Any], str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path} must start with --- at byte 0"
    match = re.search(r"\n---\n", text[4:])
    assert match, f"missing closing frontmatter delimiter in {path}"
    frontmatter = yaml.safe_load(text[4 : 4 + match.start() + 1])
    body = text[4 + match.end() :]
    assert isinstance(frontmatter, dict)
    assert isinstance(body, str) and body.strip()
    return frontmatter, body


def test_skill_and_every_reference_file_exists() -> None:
    assert SKILL.is_file(), f"missing {SKILL}"
    for name in EXPECTED_REFERENCES:
        assert (REFERENCES / name).is_file(), f"missing references/{name}"


def test_frontmatter_follows_repository_authoring_conventions() -> None:
    frontmatter, body = _parts()
    assert frontmatter["name"] == SKILL_NAME
    description = frontmatter["description"]
    assert len(description) <= 60, f"description {len(description)} chars"
    assert description.endswith(".")
    # The catalog truncates the description at 57 chars: the trigger must survive it.
    assert len(description) <= 57, f"description {len(description)} chars, 57 is the window"
    assert frontmatter["version"] == "0.1.0"
    assert frontmatter["author"] == "Janne (janne022), Hermes Agent"
    assert frontmatter["license"] == "MIT"
    assert frontmatter["platforms"], "platforms must be declared"
    assert frontmatter["metadata"]["hermes"]["tags"]
    for heading in ("## When to Use", "## Procedure", "## Routing", "## Pitfalls", "## Verification"):
        assert heading in body, f"{heading} is missing from the body"
    assert len(body.split()) <= 2_500, "the dispatcher body is a summary, not a chapter"
    assert "/home/" not in body, "no machine-local path may appear in the body"


def test_description_names_the_symptom_not_the_textbook() -> None:
    frontmatter, _ = _parts()
    description = frontmatter["description"].lower()
    for token in ("cs:app", "csapp", "bryant", "o'hallaron", "textbook", "chapter", "perspective"):
        assert token not in description, (
            f"description names the source ({token!r}); it must name the reason a worker loads it"
        )


def test_related_skills_resolve_in_repository() -> None:
    frontmatter, _ = _parts()
    related = list(frontmatter["metadata"]["hermes"]["related_skills"])
    assert related, "related_skills must not be empty"
    for skill_name in related:
        assert (ROOT / "skills" / skill_name / "SKILL.md").is_file(), (
            f"{skill_name} is claimed in related_skills but does not exist in this repository"
        )


def test_out_of_repo_siblings_are_named_in_prose_not_frontmatter() -> None:
    frontmatter, body = _parts()
    related = frontmatter["metadata"]["hermes"]["related_skills"]
    for skill_name in OUT_OF_REPO_SIBLINGS:
        assert skill_name not in related, (
            f"{skill_name} is profile-local, not in-repo: a frontmatter pointer would dangle"
        )
        assert not (ROOT / "skills" / skill_name / "SKILL.md").exists()
    # The two overlapping runbooks must be cross-referenced, not restated.
    for skill_name in ("memory-limit-diagnostics", "container-runtime-diagnostics"):
        assert skill_name in body, f"{skill_name} must be cross-referenced in the body"


def test_routing_table_names_every_reference_file_and_no_others() -> None:
    _, body = _parts()
    named = set(REFERENCE_RE.findall(body))
    assert named == set(EXPECTED_REFERENCES), (
        f"routing table and references/ disagree: named={sorted(named)}, "
        f"on disk={sorted(p.name for p in REFERENCES.iterdir() if p.is_file())}"
    )
    on_disk = {p.name for p in REFERENCES.iterdir() if p.is_file()}
    assert named == on_disk, f"unreferenced file in references/: {sorted(on_disk - named)}"


def test_every_reference_carries_decision_rules_not_a_summary() -> None:
    """The card's hard requirement: each reference is an if-X-do-Y set."""
    for name in EXPECTED_REFERENCES:
        text = (REFERENCES / name).read_text(encoding="utf-8")
        assert "## Decision rules" in text, f"references/{name} has no decision-rule section"
        rules = RULE_RE.findall(text)
        assert len(rules) >= 3, (
            f"references/{name} carries {len(rules)} numbered if-X-do-Y rules; a summary is not enough"
        )
        assert "/home/" not in text, f"references/{name} contains a machine-local path"


def test_amdahl_reference_reproduces_the_books_worked_example() -> None:
    """alpha=0.6, k=3 -> 1.67 is the book's own number; the table must agree."""
    text = (REFERENCES / "amdahl.md").read_text(encoding="utf-8")
    assert "1.67" in text, "the book's worked example alpha=0.6,k=3 -> 1.67 is missing"
    assert re.search(r"1\s*/\s*\(1\s*-\s*alpha\)|1/\(1 - alpha\)", text), (
        "the k -> infinity ceiling 1/(1-alpha) must be stated"
    )


def test_manifest_declares_exactly_one_row_at_one_depth() -> None:
    rows = []
    for raw in MANIFEST.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip("\n")
        if not line.strip() or line.startswith("#"):
            continue
        rows.append([field for field in line.split("\t") if field])
    matching = [row for row in rows if row and row[0] == SKILL_NAME]
    assert len(matching) == 1, f"expected exactly one manifest row for {SKILL_NAME}, got {matching}"
    row = matching[0]
    assert len(row) >= 4, f"row must name a skill, a depth and at least one profile: {row}"
    assert row[1] == "software-development", (
        f"install depth must be the category the sibling workflow skills use, got {row[1]!r}"
    )
    profiles = row[2:]
    assert profiles, "row declares no profile"
    assert len(profiles) == len(set(profiles)), f"duplicate profile in row: {profiles}"
    for profile in profiles:
        assert "/" not in profile, f"{profile!r} is not a bare profile name"
