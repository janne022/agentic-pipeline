"""Tests for `apipe ticket` (#397): durable task tickets for elephant-goldfish handover.

The main session (the elephant) writes one ticket per task under
`.apipe/tickets/<id>.md`. Each subagent (a goldfish) starts from a bounded brief
rendered from that ticket and must answer with a fixed-shape report, which
`check-report` validates. Spec: plans/tickets/ticket-spec.md.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentic_pipeline import tickets
from agentic_pipeline.cli import main as apipe_main

SHA = "c" * 40

DRAFT = """\
## Goal
Add a widget.

## Requirements
R1. The widget exists.

## Acceptance
- `uv run pytest -q tests/test_widget.py` passes.

## Out of scope
Gadgets.
"""

WORKER_OK = f"""\
STATUS: done
COMMIT: {SHA}
FILES:
- src/widget.py
TESTS:
- uv run pytest -q tests/test_widget.py -> 3 passed
UNVERIFIED:
- none
"""

REVIEW_OK = f"""\
VERDICT: APPROVE
HEAD: {SHA}
EVIDENCE:
- tests pass -> ran pytest, 3 passed
FINDINGS:
- none
FOLLOW-UPS:
- none

```json findings
[]
```
"""

NOTES_OK = """\
SUMMARY: The API returns 404 for missing keys.
FINDINGS:
- none
SOURCES:
- https://example.invalid/docs
"""


@pytest.fixture
def repo(tmp_path):
    (tmp_path / ".apipe").mkdir()
    return tmp_path


def make(repo, tid="widget", **kw):
    kw.setdefault("title", "Add widget")
    return tickets.new_ticket(repo, tid, draft_text=kw.pop("draft_text", DRAFT), **kw)


# --- ids and creation ----------------------------------------------------


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "A", "-x", "x" * 65, "a b", "a\\b", "."])
def test_invalid_ids_rejected(repo, bad):
    with pytest.raises(tickets.TicketError):
        make(repo, bad)


def test_new_writes_exact_format(repo):
    path = make(repo, issue=397, branch="feat/widget")
    assert path == repo / ".apipe" / "tickets" / "widget.md"
    text = path.read_bytes().decode("utf-8")
    assert "\r" not in text
    assert text.startswith("# Ticket widget: Add widget\n\nissue: #397\nbranch: feat/widget\n\n## Goal\n")
    # sections keep the canonical order; absent optional sections are not added
    assert text.index("## Goal") < text.index("## Requirements") < text.index("## Acceptance") < text.index("## Out of scope")
    assert "## Files" not in text and "## Decisions" not in text


def test_new_defaults_issue_and_branch_to_none(repo):
    text = make(repo).read_text(encoding="utf-8")
    assert "\nissue: none\nbranch: none\n" in text


def test_new_reorders_sections_canonically(repo):
    draft = "## Acceptance\n- a\n\n## Goal\ng\n\n## Requirements\nr\n"
    text = make(repo, draft_text=draft).read_text(encoding="utf-8")
    assert text.index("## Goal") < text.index("## Requirements") < text.index("## Acceptance")


def test_new_refuses_existing_unless_force(repo):
    make(repo)
    with pytest.raises(tickets.TicketError):
        make(repo)
    make(repo, title="Second", force=True)
    assert "Second" in tickets.ticket_path(repo, "widget").read_text(encoding="utf-8")


@pytest.mark.parametrize("section", ["Goal", "Requirements", "Acceptance"])
def test_new_requires_required_sections(repo, section):
    draft = "\n\n".join(block for block in DRAFT.split("\n\n") if not block.startswith(f"## {section}"))
    with pytest.raises(tickets.TicketError, match=section):
        make(repo, draft_text=draft)


def test_new_rejects_blank_required_section(repo):
    draft = DRAFT.replace("Add a widget.", "   ")
    with pytest.raises(tickets.TicketError, match="Goal"):
        make(repo, draft_text=draft)


def test_new_rejects_unknown_section(repo):
    with pytest.raises(tickets.TicketError, match="Notes"):
        make(repo, draft_text=DRAFT + "\n## Notes\nextra\n")


def test_title_is_single_lined(repo):
    text = make(repo, title="Add\nwidget\r\n now").read_text(encoding="utf-8")
    assert text.splitlines()[0] == "# Ticket widget: Add widget  now"


def test_parse_round_trip(repo):
    path = make(repo, issue=5, branch="b")
    parsed = tickets.parse_ticket(path.read_text(encoding="utf-8"))
    assert parsed["id"] == "widget"
    assert parsed["title"] == "Add widget"
    assert parsed["issue"] == "#5"
    assert parsed["branch"] == "b"
    assert parsed["sections"]["Goal"].strip() == "Add a widget."
    assert "Out of scope" in parsed["sections"]


def test_parse_rejects_bad_header():
    with pytest.raises(tickets.TicketError):
        tickets.parse_ticket("not a ticket\n")


# --- briefs ----------------------------------------------------------------


def test_unknown_role_rejected(repo):
    make(repo)
    with pytest.raises(tickets.TicketError, match="backend-worker"):
        tickets.render_brief(repo, "widget", "general-purpose")


def test_role_map():
    assert tickets.ROLES["backend-worker"] == "worker"
    assert tickets.ROLES["frontend-worker"] == "worker"
    assert tickets.ROLES["designer"] == "worker"
    assert tickets.ROLES["qa-judge"] == "review"
    assert tickets.ROLES["spec-verifier"] == "notes"
    assert tickets.ROLES["researcher"] == "notes"
    assert tickets.ROLES["planner"] == "notes"


def test_brief_contains_ticket_and_worker_shape(repo):
    make(repo, issue=397)
    brief = tickets.render_brief(repo, "widget", "backend-worker")
    assert brief.startswith("# Brief: ticket widget (backend-worker)\n")
    assert ".apipe/tickets/widget.md" in brief
    assert "R1. The widget exists." in brief
    assert "issue: #397" in brief
    assert "## Report" in brief
    for key in ("STATUS:", "COMMIT:", "FILES:", "TESTS:", "UNVERIFIED:"):
        assert key in brief
    assert brief.index("## Acceptance") < brief.index("## Report")


def test_brief_review_shape(repo):
    make(repo)
    brief = tickets.render_brief(repo, "widget", "qa-judge")
    assert "VERDICT:" in brief and "HEAD:" in brief and "FOLLOW-UPS:" in brief


def test_brief_is_deterministic(repo):
    make(repo)
    assert tickets.render_brief(repo, "widget", "researcher") == tickets.render_brief(repo, "widget", "researcher")


def test_brief_missing_ticket(repo):
    with pytest.raises(tickets.TicketError):
        tickets.render_brief(repo, "nope", "backend-worker")


def test_brief_includes_findings(repo):
    make(repo)
    brief = tickets.render_brief(repo, "widget", "backend-worker", findings="- [blocking] x.py:1 bug")
    assert "## Findings to address" in brief
    assert "[blocking] x.py:1 bug" in brief
    assert brief.index("## Findings to address") < brief.index("## Report")


def test_brief_cuts_findings_first(repo):
    make(repo)
    base = tickets.render_brief(repo, "widget", "backend-worker")
    cap = len(base.encode("utf-8")) + 300
    brief = tickets.render_brief(repo, "widget", "backend-worker", findings="é" * 5000, max_bytes=cap)
    raw = brief.encode("utf-8")
    assert len(raw) <= cap
    raw.decode("utf-8")  # still valid UTF-8
    assert "findings truncated" in brief
    assert "R1. The widget exists." in brief and "## Report" in brief


def test_brief_refuses_oversized_ticket(repo):
    big = DRAFT.replace("R1. The widget exists.", "R1. " + "x" * 8000)
    make(repo, draft_text=big)
    with pytest.raises(tickets.TicketError, match="too large"):
        tickets.render_brief(repo, "widget", "backend-worker")


def test_brief_minimum_cap(repo):
    make(repo)
    with pytest.raises(tickets.TicketError):
        tickets.render_brief(repo, "widget", "backend-worker", max_bytes=499)


# --- reports ---------------------------------------------------------------


def test_worker_report_ok():
    assert tickets.check_report("backend-worker", "\n" + WORKER_OK + "\n\n") == WORKER_OK.strip()


def test_worker_report_fence_stripped():
    assert tickets.check_report("backend-worker", "```\n" + WORKER_OK + "```\n") == WORKER_OK.strip()


def test_worker_report_crlf_normalised():
    assert tickets.check_report("backend-worker", WORKER_OK.replace("\n", "\r\n")) == WORKER_OK.strip()


@pytest.mark.parametrize(
    "mutate, problem",
    [
        (lambda t: t.replace("STATUS: done", "STATUS: finished"), "STATUS"),
        (lambda t: t.replace(f"COMMIT: {SHA}", "COMMIT: none"), "COMMIT"),
        (lambda t: t.replace(f"COMMIT: {SHA}", "COMMIT: abc123"), "COMMIT"),
        (lambda t: t.replace("TESTS:\n- uv run pytest -q tests/test_widget.py -> 3 passed\n", "TESTS:\n- none\n"), "TESTS"),
        (lambda t: t.replace("FILES:\n- src/widget.py\n", "FILES:\n"), "FILES"),
        (lambda t: t.replace("UNVERIFIED:\n- none\n", ""), "UNVERIFIED"),
        (lambda t: "Here is my report, all went well!\n" + t, "before"),
        (lambda t: t + "\nThanks, let me know if you need anything else.\n", "after"),
        (lambda t: t + "STATUS: done\n", "STATUS"),
        (lambda t: t.replace("FILES:\n- src/widget.py\n", "FILES:\n" + "- f.py\n" * 400), "bytes"),
    ],
)
def test_worker_report_violations(mutate, problem):
    with pytest.raises(tickets.TicketError, match=problem):
        tickets.check_report("backend-worker", mutate(WORKER_OK))


def test_worker_blocked_without_commit_ok():
    text = WORKER_OK.replace("STATUS: done", "STATUS: blocked").replace(f"COMMIT: {SHA}", "COMMIT: none")
    assert tickets.check_report("frontend-worker", text).startswith("STATUS: blocked")


def test_worker_report_lists_every_problem():
    with pytest.raises(tickets.TicketError) as err:
        tickets.check_report("backend-worker", "STATUS: nope\nCOMMIT: zz\n")
    msg = str(err.value)
    assert "STATUS" in msg and "COMMIT" in msg and "FILES" in msg


def test_review_report_ok_keeps_json_block():
    out = tickets.check_report("qa-judge", REVIEW_OK)
    assert out.startswith("VERDICT: APPROVE")
    assert "```json findings" in out


def test_review_json_block_excluded_from_cap():
    big_json = "```json findings\n[" + ",".join(['{"id":"F%d"}' % i for i in range(400)]) + "]\n```\n"
    text = REVIEW_OK.split("```json findings")[0] + big_json
    assert tickets.check_report("qa-judge", text)


@pytest.mark.parametrize(
    "mutate, problem",
    [
        (lambda t: t.replace("VERDICT: APPROVE", "VERDICT: LGTM"), "VERDICT"),
        (lambda t: t.replace(f"HEAD: {SHA}", "HEAD: main"), "HEAD"),
        (lambda t: t.replace("VERDICT: APPROVE", "VERDICT: REQUEST_CHANGES"), "blocking"),
        (lambda t: t.replace("FOLLOW-UPS:\n- none\n", ""), "FOLLOW-UPS"),
    ],
)
def test_review_report_violations(mutate, problem):
    with pytest.raises(tickets.TicketError, match=problem):
        tickets.check_report("qa-judge", mutate(REVIEW_OK))


def test_review_request_changes_with_blocking_ok():
    text = REVIEW_OK.replace("VERDICT: APPROVE", "VERDICT: REQUEST_CHANGES").replace(
        "FINDINGS:\n- none", "FINDINGS:\n- [blocking] a.py:1 bug -> crash"
    )
    assert tickets.check_report("qa-judge", text).startswith("VERDICT: REQUEST_CHANGES")


def test_notes_report_ok():
    assert tickets.check_report("researcher", NOTES_OK) == NOTES_OK.strip()


def test_notes_summary_on_following_lines_ok():
    text = NOTES_OK.replace("SUMMARY: The API", "SUMMARY:\nThe API")
    assert tickets.check_report("spec-verifier", text)


@pytest.mark.parametrize(
    "mutate, problem",
    [
        (lambda t: t.replace("SUMMARY: The API returns 404 for missing keys.", "SUMMARY:"), "SUMMARY"),
        (lambda t: t.replace("SOURCES:\n- https://example.invalid/docs\n", ""), "SOURCES"),
    ],
)
def test_notes_report_violations(mutate, problem):
    with pytest.raises(tickets.TicketError, match=problem):
        tickets.check_report("researcher", mutate(NOTES_OK))


# --- list ------------------------------------------------------------------


def test_list_tickets(repo):
    assert tickets.list_tickets(repo) == []
    make(repo, "b-two", title="Two", issue=2)
    make(repo, "a-one", title="One")
    (repo / ".apipe" / "tickets" / "c-bad.md").write_text("garbage\n", encoding="utf-8")
    rows = tickets.list_tickets(repo)
    assert [r["id"] for r in rows] == ["a-one", "b-two", "c-bad"]
    assert rows[0] == {"id": "a-one", "title": "One", "issue": "none", "branch": "none"}
    assert "error" in rows[2]


def test_list_missing_hermes_dir(tmp_path):
    assert tickets.list_tickets(tmp_path) == []


# --- CLI -------------------------------------------------------------------


def test_cli_new_brief_list(repo, tmp_path, capsysbinary):
    draft = tmp_path / "draft.md"
    draft.write_text(DRAFT, encoding="utf-8")
    rc = apipe_main(["ticket", "new", "widget", "--title", "Add widget", "--from", str(draft),
                     "--issue", "397", "--repo", str(repo)])
    assert rc == 0
    assert b"widget.md" in capsysbinary.readouterr().out

    rc = apipe_main(["ticket", "brief", "widget", "--role", "backend-worker", "--repo", str(repo)])
    assert rc == 0
    assert b"# Brief: ticket widget (backend-worker)" in capsysbinary.readouterr().out

    rc = apipe_main(["ticket", "list", "--repo", str(repo), "--json"])
    assert rc == 0
    assert json.loads(capsysbinary.readouterr().out)[0]["id"] == "widget"


def test_cli_new_existing_exit_2(repo, tmp_path, capsys):
    draft = tmp_path / "draft.md"
    draft.write_text(DRAFT, encoding="utf-8")
    args = ["ticket", "new", "widget", "--title", "T", "--from", str(draft), "--repo", str(repo)]
    assert apipe_main(args) == 0
    capsys.readouterr()
    assert apipe_main(args) == 2
    assert "apipe ticket:" in capsys.readouterr().err


def test_cli_brief_findings_file(repo, tmp_path, capsysbinary):
    make(repo)
    findings = tmp_path / "f.md"
    findings.write_text("- [blocking] a.py:1 bug", encoding="utf-8")
    rc = apipe_main(["ticket", "brief", "widget", "--role", "backend-worker",
                     "--findings", str(findings), "--repo", str(repo)])
    assert rc == 0
    assert b"[blocking] a.py:1 bug" in capsysbinary.readouterr().out


def test_cli_check_report_file_and_stdin(tmp_path, capsys, monkeypatch):
    report = tmp_path / "r.txt"
    report.write_text(WORKER_OK, encoding="utf-8")
    assert apipe_main(["ticket", "check-report", "--role", "backend-worker", "--from", str(report)]) == 0
    capsys.readouterr()

    import io
    import sys

    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"STATUS: done\nCOMMIT: none\n"), encoding="utf-8"))
    assert apipe_main(["ticket", "check-report", "--role", "backend-worker"]) == 1
    assert "apipe ticket:" in capsys.readouterr().err


def test_cli_unknown_role_exit_2(repo, capsys):
    make(repo)
    assert apipe_main(["ticket", "brief", "widget", "--role", "nobody", "--repo", str(repo)]) == 2
    assert "apipe ticket:" in capsys.readouterr().err


def test_docs_exist():
    root = Path(__file__).resolve().parents[1]
    doc = (root / "docs" / "tickets.md").read_text(encoding="utf-8")
    for cmd in ("apipe ticket new", "apipe ticket brief", "apipe ticket check-report", "apipe ticket list"):
        assert cmd in doc
    assert "docs/tickets.md" in (root / "CLAUDE.md").read_text(encoding="utf-8")
    assert "tickets.md" in (root / "docs" / "handoff.md").read_text(encoding="utf-8")


# --- prototype tournament shapes (#509) ------------------------------------

PROTO_OK = """\
OPTION: queue
BRANCH: spike/queue
STATUS: done
COMMANDS:
- uv run pytest -q -> 3 passed
RESULTS:
- latency: 5ms
- simplicity: missing
BUDGET:
- time: 10 min
- tool calls: 12
- lines changed: 80
UNVERIFIED:
- none
"""

JUDGE_OK = """\
PICK: queue
TABLE:
- queue | latency | 5ms
- poll | latency | 50ms
REASONS:
- faster
UNVERIFIED:
- none
"""


def test_new_accepts_prototypes_section_in_canonical_order(repo):
    draft = DRAFT.replace("## Out of scope", "## Files\n- a.py\n\n## Prototypes\nrubric\n\n## Out of scope")
    text = make(repo, draft_text=draft).read_text(encoding="utf-8")
    assert text.index("## Acceptance") < text.index("## Prototypes") < text.index("## Files") < text.index("## Out of scope")


def test_prototype_and_judge_reports_ok():
    assert tickets.check_report("prototype", PROTO_OK).startswith("OPTION: queue")
    assert tickets.check_report("prototype-judge", JUDGE_OK).startswith("PICK: queue")


@pytest.mark.parametrize("role,good,old,new,problem", [
    ("prototype", PROTO_OK, "spike/queue", "feat/queue", "BRANCH must start with 'spike/'"),
    ("prototype", PROTO_OK, "- tool calls: 12\n", "", "'tool calls:'"),
    ("prototype", PROTO_OK, "- uv run pytest -q -> 3 passed", "- none", "COMMANDS must list"),
    ("prototype-judge", JUDGE_OK, "- poll | latency | 50ms", "- poll | 50ms", "exactly 3"),
    ("prototype-judge", JUDGE_OK, "PICK: queue", "PICK: other", "not the option of any TABLE row"),
])
def test_prototype_report_violations(role, good, old, new, problem):
    with pytest.raises(tickets.ReportViolation, match=problem):
        tickets.check_report(role, good.replace(old, new))


def test_judge_pick_none_ok():
    tickets.check_report("prototype-judge", JUDGE_OK.replace("PICK: queue", "PICK: NONE"))


def test_brief_prototype_shape(repo):
    make(repo)
    assert "BRANCH: spike/" in tickets.render_brief(repo, "widget", role="prototype")
