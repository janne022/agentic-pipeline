"""Contract tests for the abstraction-and-evaluation skill.

Scope discipline: every assertion here reads files INSIDE this repository, so the
suite stays green on a CI runner with no installed profiles. The install half
(profile copies, `scripts/sync-skills.sh`) is covered by
`tests/skills/test_skill_sync.py`; this file covers the skill's own contract.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / "skills" / "abstraction-and-evaluation"
SKILL = SKILL_DIR / "SKILL.md"
REFERENCES = SKILL_DIR / "references"

EXPECTED_REFERENCES = {
    "references/closures.md",
    "references/data-as-code.md",
    "references/evaluator-pattern.md",
    "references/lazy-vs-strict.md",
    "references/streams.md",
}


def _parts(path: Path) -> tuple[dict[str, Any], str]:
    """The frontmatter parser the sibling contract tests use (test_doc_index_skill.py)."""
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path} must start with --- at byte 0"
    match = re.search(r"\n---\n", text[4:])
    assert match, f"missing closing frontmatter delimiter in {path}"
    frontmatter = yaml.safe_load(text[4 : 4 + match.start() + 1])
    body = text[4 + match.end() :]
    assert isinstance(frontmatter, dict)
    assert isinstance(body, str) and body.strip()
    return frontmatter, body


def _reference_table(body: str) -> set[str]:
    """The `references/…` paths named by the skill's References table."""
    assert "## References" in body, "the skill lost its ## References table"
    section = body.split("## References", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"`(references/[\w./-]+\.md)`", section))


def test_skill_files_exist_with_flat_layout() -> None:
    assert SKILL.is_file()
    assert REFERENCES.is_dir()


def test_frontmatter_follows_repository_authoring_conventions() -> None:
    frontmatter, _ = _parts(SKILL)
    assert frontmatter["name"] == "abstraction-and-evaluation"
    description = frontmatter["description"]
    assert isinstance(description, str)
    assert len(description) <= 60, f"description {len(description)} chars"
    assert description.endswith(".")
    # The description's first 57 chars are what the catalog index shows, so that
    # window must stand on its own: whole words, and carrying the subject.
    window = description[:57]
    assert len(description) <= 57 or description[57] in " ", (
        f"the 57-char catalog window cuts mid-word: {description[50:64]!r}"
    )
    assert "interpret" in window.lower(), f"catalog window names no subject: {window!r}"


def test_related_skills_resolve_in_repository() -> None:
    frontmatter, _ = _parts(SKILL)
    related = frontmatter["metadata"]["hermes"]["related_skills"]
    assert related, "related_skills is empty; a skill that points at nothing is a dead end"
    for skill_name in related:
        assert (ROOT / "skills" / skill_name / "SKILL.md").is_file(), skill_name


def test_reference_table_and_disk_listing_agree_both_ways() -> None:
    _, body = _parts(SKILL)
    listed = _reference_table(body)
    on_disk = {f"references/{p.name}" for p in REFERENCES.glob("*.md")}
    assert not sorted(listed - on_disk), (
        f"the References table names files that do not exist: {sorted(listed - on_disk)}"
    )
    assert not sorted(on_disk - listed), (
        f"files in references/ are missing from the table: {sorted(on_disk - listed)}"
    )
    assert on_disk == EXPECTED_REFERENCES, f"reference set changed: {sorted(on_disk)}"
    for rel in sorted(on_disk):
        assert (SKILL_DIR / rel).is_file()
