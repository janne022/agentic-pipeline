"""Keep the portable lifecycle contract's tables honest."""

import re
from pathlib import Path

from agentic_pipeline.controller import FEATURE_TRANSITIONS
from agentic_pipeline.harness_inventory import HARNESSES

DOCS = Path(__file__).resolve().parents[1] / "docs"
DOC = DOCS / "portable-lifecycle-contract.md"
LINK = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def section(title):
    text = DOC.read_text(encoding="utf-8")
    match = re.search(rf"^### {re.escape(title)}\n(.*?)(?=^##+ |\Z)", text, re.S | re.M)
    assert match, f"missing section {title!r}"
    return match.group(1)


def table_rows(body):
    rows = [ln for ln in body.splitlines() if ln.startswith("|")]
    return [[c.strip() for c in ln.strip("|").split("|")] for ln in rows[2:]]


def capability_rows():
    return {row[0].strip("`"): row for row in table_rows(section("Per-harness capability table"))}


def test_every_harness_has_a_capability_row():
    assert set(capability_rows()) == set(HARNESSES)


def test_supported_cells_link_existing_evidence_and_others_are_labeled():
    for harness, row in capability_rows().items():
        for cell in row[1:]:
            if cell.startswith("supported"):
                links = LINK.findall(cell)
                assert links, f"{harness}: supported cell without evidence link: {cell}"
                for target in links:
                    path = target.split("#")[0]
                    assert (DOC.parent / path).resolve().exists(), f"{harness}: dangling link {target}"
            else:
                assert cell.startswith(("unverified", "unsupported")), f"{harness}: unlabeled cell: {cell}"


def test_transition_table_matches_controller():
    documented = {}
    for state, nxt in table_rows(section("Feature state transitions")):
        documented[state.strip("`")] = set(re.findall(r"`([A-Z_]+)`", nxt))
    assert documented == {k: set(v) for k, v in FEATURE_TRANSITIONS.items()}


def test_error_class_table_has_rows_and_stale_line_is_fixed():
    assert len(table_rows(section("Error classes"))) >= 5
    assert "Recovery does not yet quarantine" not in DOC.read_text(encoding="utf-8")


def test_contract_is_frozen_as_v1():
    text = DOC.read_text(encoding="utf-8")
    # doc-stale front matter (#483) is metadata; the title is the first line after it.
    body = re.sub(r"\A---\n.*?\n---\n\n", "", text, count=1, flags=re.S)
    assert "(v1)" in body.splitlines()[0]
    status = text.split("**Status:**", 1)[1].split("\n\n", 1)[0]
    assert re.search(r"[0-9a-f]{40}", status)
    assert re.search(r"\d{4}-\d{2}-\d{2}", status)
    assert "## Changing the contract" in text
