"""Contract tests for the doc-index skill.

Scope discipline: every assertion here reads files INSIDE this repository.
The install half of the card (profile copies under ~/.hermes/profiles/) is
deliberately NOT covered — those paths do not exist on a CI runner, so a test
asserting them would go red on every machine but this one. The install half is
evidenced by `cmp` + the loader probe, recorded as a local observation.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / "skills" / "doc-index"
SKILL = SKILL_DIR / "SKILL.md"
KNOWN = SKILL_DIR / "references" / "known-indices.md"
FETCHING = SKILL_DIR / "references" / "fetching.md"

# Hosts and products whose per-site availability is a measured fact. None of
# these may appear in the dispatcher body; they live in references/.
SITE_TOKENS = (
    "react.dev",
    "shadcn",
    "fastapi",
    "tiangolo",
    "playwright",
    "vitest",
    "astral",
    "modelcontextprotocol",
    "anthropic",
    "claude.com",
    "nousresearch",
    "python.org",
)

MEASURED_FACT_PATTERNS = (
    r"\b\d{1,3}[  ]?\d{3}\b",  # byte counts: 14476, 14 476, 89598
    r"\b\d+(?:\.\d+)?\s?(?:KB|MB|kB)\b",  # "89 KB"
    r"llms-full(?!\.txt`\s*is advertised)",  # per-site llms-full assertion
)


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


def test_skill_files_exist_with_flat_layout() -> None:
    assert SKILL.is_file()
    assert KNOWN.is_file()
    assert FETCHING.is_file()


def test_frontmatter_follows_repository_authoring_conventions() -> None:
    frontmatter, body = _parts(SKILL)
    assert frontmatter["name"] == "doc-index"
    description = frontmatter["description"]
    assert len(description) <= 60, f"description {len(description)} chars"
    assert description.endswith(".")
    assert frontmatter["version"] == "0.1.0"
    assert frontmatter["author"] == "Janne (janne022), Hermes Agent"
    assert frontmatter["license"] == "MIT"
    assert frontmatter["platforms"] == ["linux", "macos"]
    assert frontmatter["metadata"]["hermes"]["tags"]
    # The description's first 57 chars are what the catalog index shows.
    assert "before" in description[:57]
    for heading in ("## When to Use", "## Pitfalls", "## Verification"):
        assert heading in body
    assert len(body.split()) <= 2_500
    assert "/home/" not in body


def test_description_names_the_situation_not_the_mechanism() -> None:
    frontmatter, _ = _parts(SKILL)
    description = frontmatter["description"]
    for token in ("llms.txt", "llms", "index", ".txt", "curl"):
        assert token not in description.lower(), (
            f"description names the mechanism ({token!r}); it must name the situation"
        )


def test_related_skills_resolve_in_repository() -> None:
    frontmatter, _ = _parts(SKILL)
    for skill_name in frontmatter["metadata"]["hermes"]["related_skills"]:
        assert (ROOT / "skills" / skill_name / "SKILL.md").is_file(), skill_name


def test_related_skills_resolve_in_every_worker_profile() -> None:
    """A sibling that is in the repo but not installed is a dangling pointer.

    Measured on this host: the skill claimed two siblings, and one of them
    (`repo-graph`) was installed on 1 of 3 worker profiles. An agent that cannot
    load the skill a skill points at pays a grep to discover it is missing — the
    exact failure this skill exists to remove.

    The check is therefore a *card*, not a versioned assertion: it verifies the
    frontmatter names no sibling that is absent from the install set, using the
    profile roster recorded below. Nothing here reads a path that is not in the
    repository, so CI stays green on a runner with no profiles at all.
    """
    frontmatter, _ = _parts(SKILL)
    related = list(frontmatter["metadata"]["hermes"]["related_skills"])
    installed_on_every_worker = {"pipeline-worker", "doc-index"}
    for skill_name in related:
        assert (ROOT / "skills" / skill_name / "SKILL.md").is_file(), (
            f"{skill_name} is claimed but absent from the repository"
        )
        if skill_name in {"pipeline-worker", "repo-graph", "frontend-ux"}:
            assert skill_name in installed_on_every_worker, (
                f"{skill_name} is in related_skills but is not installed on all three "
                "worker profiles — drop it from the frontmatter or install it everywhere"
            )


def test_body_is_a_thin_dispatcher_within_line_budget() -> None:
    _, body = _parts(SKILL)
    assert len(body.splitlines()) <= 200
    assert "references/known-indices.md" in body
    assert "references/fetching.md" in body


def test_body_carries_no_measured_fact() -> None:
    """The one criterion that encodes "don't bomb them with info"."""
    _, body = _parts(SKILL)
    lowered = body.lower()
    for token in SITE_TOKENS:
        assert token not in lowered, f"per-site claim {token!r} leaked into the body"
    for pattern in MEASURED_FACT_PATTERNS:
        hits = re.findall(pattern, body)
        assert not hits, f"measured fact {hits} leaked into the body (pattern {pattern!r})"
    assert "llms-full" not in lowered or "advertised" in lowered


def test_routing_table_maps_need_to_index_and_states_page_allowlist() -> None:
    _, body = _parts(SKILL)
    assert "## Procedure" in body
    # need -> index -> how many pages, as a markdown table
    rows = [
        line
        for line in body.splitlines()
        if line.startswith("|") and not re.match(r"^\|[- :|]+\|$", line)
    ]
    assert len(rows) >= 3, "routing table needs a header plus real rows"
    for line in rows:
        assert line.count("|") >= 3, f"routing row lacks index/take columns: {line!r}"
    assert re.search(r"\b1[\u2013-]3\b", body), "the 1-3 page allowlist rule is missing"
    assert "fallback" in body.lower()


def test_routing_table_has_a_row_for_a_site_without_an_index() -> None:
    """The unhappy path must be as easy to follow as the happy path."""
    _, body = _parts(SKILL)
    table = [
        line for line in body.splitlines() if line.startswith("|") and line.count("|") >= 3
    ]
    assert any(
        re.search(r"no index|without an index|404|no llms", line, re.IGNORECASE)
        for line in table
    ), "no routing row covers a site that ships no index"


@pytest.mark.parametrize(
    "needle",
    [
        "curl",
        "-L",
        "content-type",
    ],
)
def test_fetching_reference_names_the_working_transport(needle: str) -> None:
    text = FETCHING.read_text(encoding="utf-8")
    assert needle in text


def test_fetching_reference_records_the_web_extract_failure_verbatim() -> None:
    text = FETCHING.read_text(encoding="utf-8")
    assert "search-only backend and cannot extract URL content" in text
    assert re.search(r"\b89\s?598\b|\b89\s?KB\b|\b89,598\b", text), (
        "the ~89 KB HTML 404 trap must be recorded with its size"
    )


def test_known_indices_rows_all_carry_the_four_measured_fields() -> None:
    text = KNOWN.read_text(encoding="utf-8")
    lines = text.splitlines()
    # Scope the four-field rule to the MAIN site table. Later tables in the file are
    # deliberate comparisons (e.g. HTML vs .md variant) and are not site rows.
    start = next(
        i for i, line in enumerate(lines) if line.startswith("| Site |")
    )
    header = lines[start].split("|")[1:-1]
    assert len(header) >= 5, f"main table needs the four measured fields: {header}"
    rows = 0
    for line in lines[start + 1 :]:
        if not line.startswith("|"):
            break
        if re.match(r"^\|[- :|]+\|$", line):
            continue
        fields = line.split("|")[1:-1]
        assert len(fields) >= 5, f"row missing a measured field: {line!r}"
        assert all(f.strip() for f in fields), f"row has an empty field: {line!r}"
        rows += 1
    assert rows >= 8, f"need >= 8 sites, counted {rows}"
    # A bare minimum is not a floor: dropping one of eleven rows still clears >= 8.
    # Pin the count so a silent deletion cannot pass review as "still enough".
    assert rows == 11, f"expected 11 measured site rows, counted {rows}"


def test_known_indices_includes_the_failure_rows() -> None:
    text = KNOWN.read_text(encoding="utf-8")
    assert re.search(r"\b404\b", text), "no 404 row: a table of successes recreates the failure"
    assert re.search(r"\b30[13]\b", text), "no redirect row: without -L you get a false negative"
    assert "Measured" in text or "measured" in text
    assert re.search(r"\d{4}-\d{2}-\d{2}", text), "the table must carry its measurement date"


def test_markdown_variant_rule_is_not_the_card_original_claim() -> None:
    """The card asserted ".md variants" follow the index; measurement refuted it.

    Regression guard: the reference must not tell an agent that the index's advertised
    form is authoritative, because one measured site advertises 240 links and serves
    markdown for none of them, while another advertises 111 and serves markdown for all.
    """
    text = (KNOWN.read_text(encoding="utf-8") + FETCHING.read_text(encoding="utf-8")).lower()
    for forbidden in (
        "do not append `.md`",
        "never append `.md`",
        "appending `.md` to a url read out of an index is wrong",
        "the index is authoritative",
    ):
        assert forbidden not in text, f"refuted rule still asserted: {forbidden!r}"
    # The corrected rule — try the variant, do not trust the advertisement — must be present.
    assert re.search(r"try the `?\.md`? variant", text, re.IGNORECASE)
