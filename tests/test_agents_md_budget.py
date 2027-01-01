"""Root AGENTS.md is loaded by every session and subagent: keep it short.

Design: issue #517. The byte budget stops the file growing back; detail belongs in docs/.
"""
from __future__ import annotations

import re
from pathlib import Path

from agentic_pipeline import install_claude

ROOT = Path(__file__).resolve().parents[1]
AGENTS_MD = ROOT / "AGENTS.md"

# Size after dropping rules the guard and gates already teach (#884) was 5,226 bytes; room for small edits only.
BUDGET_BYTES = 5_500


def normalised(text: str) -> str:
    return text.replace("\r\n", "\n")


def size_findings(text: str, budget: int = BUDGET_BYTES) -> list[str]:
    """Return one message when the LF-normalised text is over the byte budget."""
    size = len(normalised(text).encode("utf-8"))
    if size <= budget:
        return []
    return [
        f"AGENTS.md is {size} bytes, over the budget of {budget}. Move reference detail "
        "to docs/ and leave a one-line pointer; do not raise the budget."
    ]


def test_budget_helper_passes_within_budget():
    assert size_findings("a" * 100, budget=100) == []


def test_budget_helper_fails_when_padded_past_budget():
    padded = "a" * 100 + "\n" + "b" * 10
    findings = size_findings(padded, budget=100)
    assert len(findings) == 1
    assert "do not raise the budget" in findings[0] and "docs/" in findings[0]


def test_budget_helper_counts_lf_normalised_bytes():
    assert size_findings("a\r\n" * 50, budget=100) == []


def test_root_agents_md_is_within_budget():
    text = AGENTS_MD.read_text(encoding="utf-8")
    assert size_findings(text) == []


def test_managed_block_equals_rules_block():
    text = normalised(AGENTS_MD.read_text(encoding="utf-8"))
    assert text.count(install_claude.rules_block()) == 1


def test_linked_docs_pages_exist():
    text = AGENTS_MD.read_text(encoding="utf-8")
    pages = set(re.findall(r"`(docs/[A-Za-z0-9_./-]+\.md)`", text))
    assert "docs/install-claude.md" in pages
    missing = sorted(p for p in pages if not (ROOT / p).is_file())
    assert missing == []


def test_install_claude_doc_has_the_sections_agents_md_points_to():
    doc = (ROOT / "docs" / "install-claude.md").read_text(encoding="utf-8")
    for heading in ("## The guard", "## Vendored code and the diff gates",
                    "## The guard protects its own configuration"):
        assert heading in doc, heading
    assert "APIPE_PUSH_BASE" in doc
