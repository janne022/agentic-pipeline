"""Contract tests for the Stack section of the pipeline-worker skill.

The stack procedure is only worth anything if an agent follows it, and an agent
follows it only if the rules are stated in the skill itself. These tests pin the
section's presence, its binding rules, and the two measured corrections to the
`gh-stack` skill, so deleting or softening the section fails the suite instead
of silently regressing the procedure.

All paths are repository-relative; nothing here depends on a host path.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / "skills" / "pipeline-worker" / "SKILL.md"
PROPOSED_MANIFEST = ROOT / ".hermes" / "pipeline.yaml.proposed"
MANIFEST = ROOT / ".hermes" / "pipeline.yaml"

STACK_HEADING = "## Stack"


def _parts(path: Path) -> tuple[dict[str, object], str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    match = re.search(r"\n---\n", text[4:])
    assert match, f"missing closing frontmatter delimiter in {path}"
    frontmatter = yaml.safe_load(text[4 : 4 + match.start() + 1])
    body = text[4 + match.end() :]
    assert isinstance(frontmatter, dict)
    assert isinstance(body, str) and body.strip()
    return frontmatter, body


def _stack_section(body: str) -> str:
    """The text of the Stack section, up to the next top-level heading."""
    assert STACK_HEADING in body, f"{STACK_HEADING} section missing from {WORKER.name}"
    start = body.index(STACK_HEADING)
    rest = body[start + len(STACK_HEADING) :]
    end = re.search(r"\n## ", rest)
    return rest[: end.start()] if end else rest


def test_worker_skill_has_a_stack_section() -> None:
    section = _stack_section(_parts(WORKER)[1])
    assert section.strip(), "Stack section is empty"


@pytest.mark.parametrize(
    "rule",
    [
        "Create the stack BEFORE writing the files",
        "One concern per layer",
        "Bottom = infrastructure, contracts, schema",
        "Top = UI and consumers",
        "Separate stacks for genuinely parallel work",
        "`gh stack merge <n> --yes`",
        "When not to stack",
    ],
)
def test_stack_section_states_each_binding_rule_in_imperative_form(rule: str) -> None:
    assert rule in _stack_section(_parts(WORKER)[1]), f"Stack section lost: {rule}"


def test_stack_section_records_both_measured_corrections() -> None:
    section = _stack_section(_parts(WORKER)[1])
    # Measured in this repo, 2026-09-25: the gh-stack skill's own text is wrong
    # on both points, so the correction must live here too.
    assert "`gh stack init` takes **no `--remote` flag**" in section
    assert "remote.pushDefault" in section
    assert "`gh stack add <name>` **with an explicit name is non-interactive**" in section


def test_stack_section_never_recommends_the_wrong_invocations() -> None:
    body = _parts(WORKER)[1]
    assert "gh stack init --remote" not in body
    for line in body.splitlines():
        if "`gh pr merge`" in line:
            assert "never" in line, f"`gh pr merge` offered without a prohibition: {line}"


def test_stack_section_gives_a_mechanical_when_not_to_stack_threshold() -> None:
    section = _stack_section(_parts(WORKER)[1])
    assert "one PR" in section
    assert "≥3" in section or ">=3" in section
    assert "never" in section.lower()


def test_manifest_declares_no_unread_stack_hint_key() -> None:
    # The manifest has no tolerant free-text area a `stack:` hint could occupy:
    # `stacks:` there is a list of language stacks, and an unread top-level key
    # is a documented lie. The practice lives in the skill; a schema key needs
    # its own card and its own review.
    for path in (MANIFEST, PROPOSED_MANIFEST):
        if not path.exists():
            continue
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        assert "stack" not in raw, f"{path.name}: unread `stack:` hint key present"
        assert "gh_stack" not in raw, f"{path.name}: unread `gh_stack:` hint key present"


def test_stack_section_keeps_the_skill_within_its_word_budget() -> None:
    body = _parts(WORKER)[1]
    assert len(body.split()) <= 2_500
    assert "/home/" not in body
