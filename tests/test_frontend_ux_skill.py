"""Contract checks for the in-repo frontend-ux skill.

These tests intentionally inspect the document rather than reimplement its
behavior: the pipeline uses this file as a machine-checkable acceptance probe.
"""

from pathlib import Path
import re


SKILL = Path(__file__).parents[1] / "skills" / "frontend-ux" / "SKILL.md"


def test_frontmatter_and_skill_size() -> None:
    content = SKILL.read_text(encoding="utf-8")
    assert content.startswith("---\n")
    assert "\n---\n" in content[4:]
    assert len(content) <= 100_000
    assert "\nname: frontend-ux\n" in content
    assert "\nversion: 0.1.0\n" in content


def test_every_interaction_rule_has_violation_and_check() -> None:
    content = SKILL.read_text(encoding="utf-8")
    for number in range(1, 8):
        section = re.search(
            rf"^### R{number} — .*?(?=^### R{number + 1} — |^## C\.)",
            content,
            re.MULTILINE | re.DOTALL,
        )
        assert section, f"R{number} missing"
        text = section.group(0)
        assert "**Violation:**" in text, f"R{number} missing violation example"
        assert "**Deterministic check" in text, f"R{number} missing deterministic check"


def test_v4_and_c9_contract() -> None:
    content = SKILL.read_text(encoding="utf-8")
    assert "Every vision finding is a hypothesis until DOM-confirmed" in content
    assert "Vision invents numbers" in content
    assert "unconfirmable finding is dropped, not fixed" in content
    assert "there is no `contrast` gate key" in content
    assert "The v1\n`gates` schema keys remain exactly" in content


def test_pr_checklist_lines_are_verbatim() -> None:
    content = SKILL.read_text(encoding="utf-8")
    expected = [
        "- [ ] journeys added/updated under `.hermes/journeys/` — every feature has failure + empty scenarios",
        "- [ ] every async action verified in idle / waiting / failed states (R1)",
        "- [ ] failed submit preserves typed input (R2)",
        "- [ ] destructive actions name the object in a confirm, or undo within 5 s (R3)",
        "- [ ] one primary action per view (R5)",
        "- [ ] axe: 0 critical, 0 serious (V3)",
        "- [ ] contrast: 0 failures, or waived with reason (V2)",
        "- [ ] vision findings, if any, each carry a DOM confirmation",
    ]
    for line in expected:
        assert content.count(line) == 1, line
