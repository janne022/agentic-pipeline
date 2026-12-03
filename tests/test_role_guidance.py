"""Role bodies: shared tool guidance lives once, per-role workflow, byte budgets.

Design: issue #517. The "Efficient tool use" section lives in the role files, not
in root AGENTS.md; three roles carry the same text; each body has a size budget.
"""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

import pytest

from agentic_pipeline import agent_roles

ROOT = Path(__file__).resolve().parents[1]
DATA = agent_roles.DATA
AGENTS_MD = ROOT / "AGENTS.md"
HEADING = "## Efficient tool use"
SHARED_ROLES = ("backend-worker", "frontend-worker", "qa-judge")
WORKFLOW_ROLES = (*SHARED_ROLES, "planner")

# Each budget is the body size on main plus 300 bytes: a role body may not grow
# more than that. Over budget: move detail to docs/; do not raise the number.
BUDGET_BYTES = {
    "backend-worker": 3_860,
    "frontend-worker": 5_103,
    "qa-judge": 6_723,
    "planner": 5_244,
}
DEV_TOOLS = ("wsl_pytest", "pr_state", "ci_failure", "run_gates", "diff_summary")


def body(role: str) -> str:
    return (DATA / f"{role}.md").read_bytes().decode("utf-8").replace("\r\n", "\n")


def section(text: str, heading: str = HEADING) -> str | None:
    """The text from `heading` to the next `## ` heading (or the end), else None."""
    start = text.find("\n" + heading + "\n")
    if start < 0:
        return None
    start += 1
    nxt = text.find("\n## ", start + len(heading))
    return text[start:] if nxt < 0 else text[start:nxt + 1]


def duplication_findings(agents_md: str, bodies: dict[str, str]) -> list[str]:
    out: list[str] = []
    if section("\n" + agents_md) is not None and any(
            section("\n" + b) is not None for b in bodies.values()):
        out.append("'Efficient tool use' is in root AGENTS.md and in a role body; keep it in the roles")
    sections = {r: section("\n" + bodies[r]) for r in SHARED_ROLES if r in bodies}
    if any(s is None for s in sections.values()) or len(set(sections.values())) > 1:
        out.append("'Efficient tool use' is missing or differs between " + ", ".join(SHARED_ROLES))
    return out


def size_findings(role: str, text: str, budget: int) -> list[str]:
    size = len(text.encode("utf-8"))
    if size <= budget:
        return []
    return [f"{role} body is {size} bytes, over its budget of {budget}; do not raise the budget"]


def manifest_tools(role: str) -> set[str]:
    spec = agent_roles.load_manifest()[role]
    return set(spec["tools"]) | set(spec.get("main_session", {}).get("tools", []))


def tool_findings(role: str, text: str, tools: set[str] | None = None) -> list[str]:
    tools = manifest_tools(role) if tools is None else tools
    named = [f"dev:{n}" for n in DEV_TOOLS if re.search(rf"\b{n}\b", text)]
    named += [f"apipe:{n}" for n in agent_roles.apipe_tool_names()
              if re.search(rf"\b{n}\b", text)]
    return [f"{role} body names {t}, which is not in its manifest tools"
            for t in named if t not in tools]


def test_efficient_tool_use_not_in_root_agents_md():
    text = AGENTS_MD.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert section("\n" + text) is None


def test_shared_section_identical_in_three_roles():
    assert duplication_findings("", {r: body(r) for r in SHARED_ROLES}) == []


def test_duplication_helper_fails_when_agents_md_and_role_both_carry_it():
    bodies = {r: body(r) for r in SHARED_ROLES}
    found = duplication_findings("# x\n\n" + HEADING + "\n\ntext\n", bodies)
    assert any("root AGENTS.md" in f for f in found)


def test_duplication_helper_fails_when_a_role_differs():
    bodies = {r: body(r) for r in SHARED_ROLES}
    bodies["qa-judge"] = bodies["qa-judge"].replace("Never poll.", "Poll often.")
    assert any("differs" in f for f in duplication_findings("", bodies))


@pytest.mark.parametrize("role", sorted(BUDGET_BYTES))
def test_role_body_within_budget(role):
    assert size_findings(role, body(role), BUDGET_BYTES[role]) == []


def test_budget_helper_fails_when_padded():
    assert size_findings("x", body("planner") + "a" * 1000, BUDGET_BYTES["planner"])


@pytest.mark.parametrize("role", WORKFLOW_ROLES)
def test_tools_named_in_body_are_in_manifest(role):
    assert tool_findings(role, body(role)) == []


def test_tool_helper_fails_for_a_tool_the_role_lacks():
    text = "Call `graph_definition` then `pr_state`."
    assert tool_findings("planner", text) == []
    found = tool_findings("planner", text, tools={"apipe:graph_definition"})
    assert found == ["planner body names dev:pr_state, which is not in its manifest tools"]


@pytest.mark.parametrize("role", WORKFLOW_ROLES)
def test_role_has_numbered_workflow(role):
    text = body(role)
    sec = section(text, "## Workflow")
    assert sec is not None
    assert re.search(r"^1\. ", sec, re.M) and re.search(r"^[3-9]\. ", sec, re.M)
    assert "absent" in sec or "Without" in sec or "without" in sec


def test_manifest_unchanged_marker_roles_still_load():
    assert set(WORKFLOW_ROLES) <= set(agent_roles.load_manifest())


def test_fresh_render_has_no_drift():
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp)
        for name, text in agent_roles.render_all().items():
            (target / f"{name}.md").write_text(text, encoding="utf-8", newline="\n")
        assert agent_roles.drift(target) == []


def test_qa_judge_output_formats_present():
    text = body("qa-judge")
    assert "VERDICT: APPROVE | REQUEST_CHANGES | CANNOT_JUDGE" in text
    assert "```json findings" in text
