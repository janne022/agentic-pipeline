"""Contract checks for the in-repo frontend-ux skill.

These tests intentionally inspect the document rather than reimplement its
behavior: the pipeline uses this file as a machine-checkable acceptance probe.
"""

from pathlib import Path
import re

import yaml


SKILL = Path(__file__).parents[1] / "skills" / "frontend-ux" / "SKILL.md"
SKILLS_DIR = Path(__file__).parents[1] / "skills"


def _frontmatter(content: str) -> dict:
    closing = content.find("\n---\n", 4)
    assert closing != -1
    parsed = yaml.safe_load(content[4:closing])
    assert isinstance(parsed, dict)
    return parsed


def test_frontmatter_and_skill_size() -> None:
    content = SKILL.read_text(encoding="utf-8")
    assert content.startswith("---\n")
    assert "\n---\n" in content[4:]
    assert len(content) <= 100_000
    assert "\nname: frontend-ux\n" in content
    assert "\nversion: 0.1.0\n" in content


def test_description_is_short_self_contained_and_punctuated() -> None:
    frontmatter = _frontmatter(SKILL.read_text(encoding="utf-8"))
    description = frontmatter["description"]
    assert isinstance(description, str)
    assert len(description) <= 60
    assert description.endswith(".")
    assert description.startswith("Use when ") or " UI " in description
    assert len("Use when building or changing user-facing UI — journeys, interaction states, verification") > 60
    assert "building or changing user-facing UI" in SKILL.read_text(encoding="utf-8")
    assert "journeys, interaction states" in SKILL.read_text(encoding="utf-8")
    assert "verification" in SKILL.read_text(encoding="utf-8")


def test_related_skills_resolve_in_repo() -> None:
    frontmatter = _frontmatter(SKILL.read_text(encoding="utf-8"))
    related = frontmatter["metadata"]["hermes"]["related_skills"]
    assert related
    for name in related:
        assert (SKILLS_DIR / name / "SKILL.md").is_file(), name


def test_ladder_tier_range_is_v0_through_v4() -> None:
    content = SKILL.read_text(encoding="utf-8")
    assert "## C. Verification ladder V0-V4" in content
    assert "V0-V5" not in content
    assert "V0-V4 are verification ladder tiers" in content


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
        "- [ ] journeys added/updated under `.apipe/journeys/` — every feature has failure + empty scenarios",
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


def test_v0_tier_is_stated_as_advisory_and_diff_scoped() -> None:
    """The skill must state the severity the code honours (t_2bd01f66, D-A3).

    `g0.py` emits the four V0 UI rules into `G0Result.warnings`, and
    `runner.run_checks` fails only on FAIL — so V0 is advisory. Claiming
    otherwise is the documentation-vs-code truth defect this card closed.
    """
    content = SKILL.read_text(encoding="utf-8")
    assert "**CI-blocking in v1.** The generic `g0-laziness` job carries V0." not in content
    assert "**V0 is advisory in v1.**" in content
    row = next(ln for ln in content.splitlines() if ln.startswith("| V0 |"))
    assert "advisory warnings only" in row
    for rule in (
        "ui-field-count",
        "ui-native-confirm",
        "ui-icon-button-no-label",
        "ui-list-no-empty-state",
    ):
        assert rule in content, rule
    assert "**V0 evidence is the diff, not the repository.**" in content
    assert "**What each V0 rule actually decides.**" in content


def test_v0_rule_boundaries_match_the_engine() -> None:
    """The boundaries the skill claims for each rule are the engine's.

    A doc that understates a rule's blindness is a truth defect of the same kind
    D-A3 closed: it tells a reader a green V0 means more than it does.
    """
    from agentic_pipeline.g0 import g0_scan

    def ui(added):
        diff = "\n".join(
            ["diff --git a/web/src/A.tsx b/web/src/A.tsx",
             "--- a/web/src/A.tsx", "+++ b/web/src/A.tsx",
             f"@@ -0,0 +1,{len(added)} @@"]
            + [f"+{ln}" for ln in added]
        )
        return g0_scan(diff, stacks=["node"])

    def warns(result, rule):
        return any(w.rule == rule for w in result.warnings)

    # "recognises only svg/*Icon children, so a <Trash2 /> button is a miss"
    assert not warns(
        ui(['<button type="button" onClick={x}>', "  <Trash2 />", "</button>"]),
        "ui-icon-button-no-label",
    )
    # "a .filter(…) result still fires" — the receiver's spelling must not
    # decide it, so the underscore-prefixed binding fires as well
    assert warns(
        ui([
            "export function R({ items, term }) {",
            "  const rows = items.filter((i) => i.title.includes(term));",
            "  return <ul>{rows.map((r) => <li key={r.id}>{r.title}</li>)}</ul>;",
            "}",
        ]),
        "ui-list-no-empty-state",
    )
    assert warns(
        ui([
            "export function R2({ items, term }) {",
            "  const _rows = items.filter((i) => i.title.includes(term));",
            "  return <ul>{_rows.map((r) => <li key={r.id}>{r.title}</li>)}</ul>;",
            "}",
        ]),
        "ui-list-no-empty-state",
    )
    # "a render already wrapped in {x ? … : null}" stays quiet
    assert not warns(
        ui([
            "export function V({ counters }) {",
            "  return (",
            "    <section>",
            "      {counters ? (",
            "        <dl>",
            "          {counters.map((c) => (",
            "            <div key={c.label}>{c.value}</div>",
            "          ))}",
            "        </dl>",
            "      ) : null}",
            "    </section>",
            "  )",
            "}",
        ]),
        "ui-list-no-empty-state",
    )


def test_v0_severity_matches_the_gate_engine() -> None:
    """The documented severity is the severity the engine implements."""
    from agentic_pipeline.g0 import g0_scan

    diff = "\n".join(
        [
            "diff --git a/web/src/Editor.tsx b/web/src/Editor.tsx",
            "--- a/web/src/Editor.tsx",
            "+++ b/web/src/Editor.tsx",
            "@@ -0,0 +1,4 @@",
            "+function E() { return <form>" + '<input />' * 9 + "</form>; }",
            "+export function L({ rows }) {",
            "+  return <ul>{rows.map((r) => <li>{r.k}</li>)}</ul>;",
            "+}",
        ]
    )
    res = g0_scan(diff, stacks=["node"])
    assert res.violations == []  # advisory rules never violate
    assert any(w.rule == "ui-field-count" for w in res.warnings)
    assert any(w.rule == "ui-list-no-empty-state" for w in res.warnings)
