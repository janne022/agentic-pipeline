"""Structured QA findings (#270): schema, verdict parser, controller validation, reports, agent sync."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentic_pipeline import agent_roles, review_findings as rf, run_trace
from agentic_pipeline.ci_admission import CIAdmissionAuthority
from agentic_pipeline.cli import main as cli_main
from agentic_pipeline.controller import Controller, ControllerError

from repair_repo import commit_change, head, init_repo

ROOT = Path(__file__).resolve().parents[1]

BLOCKING = {"id": "F1", "severity": "blocking", "class": "fail-open", "escaped_from": "worker",
            "found_at": "qa-review", "disposition": "sent-back",
            "summary": "non-bool flag accepted; the gate never fires", "evidence": ["src/a.py:33"]}
ADVISORY = {"id": "F2", "severity": "advisory", "class": "missing-negative-test", "escaped_from": "gate:g0-laziness",
            "found_at": "qa-review", "disposition": "follow-up",
            "summary": "no test for the milestone-level flag", "evidence": ["tests/test_a.py:10-12"]}
REPAIRED = {"id": "F3", "severity": "advisory", "class": "docs-drift", "escaped_from": "worker",
            "found_at": "qa-review", "disposition": "repaired-in-qa",
            "summary": "stale doc line fixed in QA", "evidence": []}


def _verdict(block: str | None, head: str = "REQUEST_CHANGES") -> str:
    text = f"""## qa-judge (Sonnet), round 1 (`dd1b907`): {head}

VERDICT: {head}
HEAD: dd1b907
EVIDENCE:
- acceptance 1 -> ran `pytest tests/test_a.py`, 3 passed
FINDINGS:
- [blocking] src/a.py:33 non-bool flag accepted -> the gate never fires
FOLLOW-UPS:
- no test for the milestone-level flag
"""
    return text if block is None else text + "\n" + block + "\n"


def _block(findings, info="json findings") -> str:
    return f"```{info}\n{json.dumps(findings, indent=2)}\n```"


# ------------------------------------------------------------ schema

def test_validate_finding_accepts_good_findings():
    for f in (BLOCKING, ADVISORY, REPAIRED):
        assert rf.validate_finding(f) == []
    assert rf.validate_findings([BLOCKING, ADVISORY, REPAIRED]) == []
    assert rf.validate_findings([]) == []


@pytest.mark.parametrize("field,value,needle", [
    ("class", "made-up", "unknown class"),
    ("escaped_from", "nowhere", "unknown station for escaped_from"),
    ("found_at", "Qa Review", "unknown station for found_at"),
    ("disposition", "ignored", "unknown disposition"),
    ("severity", "critical", "unknown severity"),
    ("summary", " ", "summary missing"),
    ("evidence", "src/a.py:3", "evidence must be a list"),
    ("evidence", ["no line number"], "not file:line"),
    ("id", "", "id missing"),
])
def test_validate_finding_rejects_bad_fields(field, value, needle):
    bad = dict(BLOCKING, **{field: value})
    assert any(needle in e for e in rf.validate_finding(bad))


@pytest.mark.parametrize("level", ["said", "line", "reasoned", "ran", "reproduced"])
def test_validate_finding_accepts_each_evidence_level(level):
    assert rf.validate_finding(dict(BLOCKING, level=level)) == []


def test_validate_finding_level_is_optional_and_unknown_rejected():
    assert "level" not in BLOCKING and rf.validate_finding(BLOCKING) == []
    errs = rf.validate_finding(dict(BLOCKING, level="maybe"))
    assert any("unknown evidence level 'maybe'" in e for e in errs)


def test_report_with_zero_findings_has_zero_share_and_renders():
    rep = rf.build_report([], [], [])
    el = rep["evidence_levels"]
    assert el["share"] == 0.0 and el["of"] == 0 and el["ran_or_above"] == 0
    assert all(v == 0 for v in el["counts"].values())
    text = rf.render_report(rep)
    assert "evidence at ran or above: 0/0 (0.0%)" in text


def test_report_share_of_findings_at_ran_or_above(tmp_path, capsys):
    fs = [dict(BLOCKING, id="A", level="ran"), dict(BLOCKING, id="B", level="reproduced"),
          dict(ADVISORY, id="C", level="line"), dict(ADVISORY, id="D")]
    comments = [{"id": 1, "html_url": "https://github.com/o/r/pull/130#c1",
                 "issue_url": "https://api.github.com/repos/o/r/issues/130",
                 "created_at": "2026-11-16T10:00:00Z", "body": _verdict(_block(fs))}]
    v, f, _fu, _u = rf.harvest(comments)
    rf.write_jsonl(tmp_path / "verdicts.jsonl", v)
    rf.write_jsonl(tmp_path / "raw.jsonl", f)
    assert rf.report_main(tmp_path, True) == 0
    el = json.loads(capsys.readouterr().out)["evidence_levels"]
    assert el["counts"] == {"said": 0, "line": 1, "reasoned": 0, "ran": 1, "reproduced": 1, "unknown": 1}
    assert (el["ran_or_above"], el["of"], el["share"]) == (2, 4, 0.5)
    assert rf.report_main(tmp_path, False) == 0
    assert "evidence at ran or above: 2/4 (50.0%)" in capsys.readouterr().out


def test_validate_finding_rejects_missing_field_and_non_object():
    missing = {k: v for k, v in BLOCKING.items() if k != "class"}
    assert rf.validate_finding(missing)
    assert rf.validate_finding("a string") == ["finding is not an object"]
    assert rf.validate_findings({"id": "F1"}) == ["findings is not a list"]


def test_validate_findings_rejects_duplicate_ids():
    errs = rf.validate_findings([BLOCKING, dict(ADVISORY, id="F1")])
    assert any("duplicate id" in e for e in errs)


def test_validate_defects_accepts_legacy_and_flags_structured():
    assert rf.validate_defects(["a string", {"defect_id": "D1", "description": "x"}, BLOCKING]) == []
    assert rf.validate_defects(None) == []
    assert rf.validate_defects([dict(BLOCKING, **{"class": "nope"})])


# ------------------------------------------------------------ parser

def test_parser_extracts_block_from_realistic_verdict():
    text = _verdict(_block([BLOCKING, ADVISORY, REPAIRED])) + "\n(posted by the session)\n"
    found, present = rf.parse_verdict_block(text)
    assert present and [f["id"] for f in found] == ["F1", "F2", "F3"]
    assert rf.parse_verdict_findings(text) == found


def test_parser_accepts_empty_list_and_label_line_form():
    assert rf.parse_verdict_block(_verdict(_block([]))) == ([], True)
    labelled = _verdict("findings:\n```json\n" + json.dumps([BLOCKING]) + "\n```")
    assert rf.parse_verdict_block(labelled) == ([BLOCKING], True)


def test_parser_missing_block_is_empty_and_flagged():
    assert rf.parse_verdict_block(_verdict(None)) == ([], False)
    assert rf.parse_verdict_findings(_verdict(None)) == []
    other = _verdict("```json\n{\"unrelated\": true}\n```")  # a json block that is not the findings block
    assert rf.parse_verdict_block(other) == ([], False)


def test_parser_invalid_json_and_schema_raise_precise_errors():
    with pytest.raises(rf.FindingsError, match="not valid JSON"):
        rf.parse_verdict_findings(_verdict("```json findings\n[{\"id\": \n```"))
    with pytest.raises(rf.FindingsError, match=r"findings\[1\].*unknown class 'made-up'"):
        rf.parse_verdict_findings(_verdict(_block([BLOCKING, dict(ADVISORY, **{"class": "made-up"})])))
    with pytest.raises(rf.FindingsError, match="not a list"):
        rf.parse_verdict_findings(_verdict(_block({"id": "F1"})))


def test_harvest_prefers_structured_block_and_falls_back():
    def comment(cid, pr, body):
        return {"id": cid, "html_url": f"https://github.com/o/r/pull/{pr}#c{cid}",
                "issue_url": f"https://api.github.com/repos/o/r/issues/{pr}",
                "created_at": f"2026-11-16T1{cid}:00:00Z", "body": body}
    comments = [
        comment(1, 130, _verdict(_block([BLOCKING, ADVISORY]))),
        comment(2, 130, _verdict(None)),
        comment(3, 131, _verdict("```json findings\n[{\n```")),
    ]
    verdicts, findings, _followups, unparsed = rf.harvest(comments)
    assert [v["findings_block"] for v in verdicts] == ["present", "missing", "invalid"]
    structured = [f for f in findings if f["verdict"] == "130.1"]
    assert [f["structured"]["class"] for f in structured] == ["fail-open", "missing-negative-test"]
    assert structured[0]["refs"] == ["src/a.py:33"]
    assert any(f["verdict"] == "130.2" and "structured" not in f for f in findings)  # heuristic fallback
    assert any(u["verdict"] == "131.1" and "invalid" in u["reason"] for u in unparsed)


def test_report_main_labels_structured_findings(tmp_path, capsys):
    comments = [{"id": 1, "html_url": "https://github.com/o/r/pull/130#c1",
                 "issue_url": "https://api.github.com/repos/o/r/issues/130",
                 "created_at": "2026-11-16T10:00:00Z", "body": _verdict(_block([BLOCKING, ADVISORY]))}]
    v, f, _fu, _u = rf.harvest(comments)
    rf.write_jsonl(tmp_path / "verdicts.jsonl", v)
    rf.write_jsonl(tmp_path / "raw.jsonl", f)
    assert rf.report_main(tmp_path, True) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["labelled"] == 2 and rep["by_class"] == {"fail-open": 1, "missing-negative-test": 1}


# ------------------------------------------------------------ controller

def _ctrl(tmp_path):
    """A feature whose worktree is a real repository: the feature head is the first commit and the
    worktree HEAD is a second commit that changes ``file`` (what a repair would record, #384)."""
    auth = CIAdmissionAuthority()
    ctrl = Controller(tmp_path / "controller.db", ci_admission_authority=auth)
    repo = tmp_path / "wt"
    old = init_repo(repo)
    commit_change(repo, {"file": "two\n"})
    ctrl.create_feature("feature", repository="example/repo", worktree_path=str(repo),
                        branch="feature", base_sha=old, idempotency_key="create")
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET pr_number = 1, head_sha = ? WHERE feature_id = 'feature'", (old,))
        conn.execute("UPDATE features SET feature_state = 'QA_READY', qa_state = 'ELIGIBLE', "
                     "ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    return ctrl


def _review(ctrl, defects, key="review"):
    return ctrl.record_review_verdict("feature", head_sha=ctrl.get_feature("feature")["head_sha"],
                                      verdict="DEFECTS_FOUND",
                                      reviewer="reviewer", defects=defects, idempotency_key=key)


def test_controller_accepts_structured_dict_defects_as_is(tmp_path):
    ctrl = _ctrl(tmp_path)
    out = _review(ctrl, [BLOCKING, ADVISORY])
    assert out["defects"] == [BLOCKING, ADVISORY]
    stored = [e for e in ctrl.list_events("feature") if e["event_type"] == "SUBSTANTIVE_DEFECT_RECORDED"]  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    assert stored[-1]["details"]["defects"] == [BLOCKING, ADVISORY]


@pytest.mark.parametrize("field,value", [("class", "made-up"), ("escaped_from", "nowhere"),
                                          ("disposition", "ignored")])
def test_controller_rejects_unknown_vocabulary(tmp_path, field, value):
    ctrl = _ctrl(tmp_path)
    before = ctrl.get_feature("feature")
    with pytest.raises(ControllerError) as exc:
        _review(ctrl, [dict(BLOCKING, **{field: value})])
    assert exc.value.code == "invalid_finding"
    assert ctrl.get_feature("feature") == before


def test_controller_accepts_legacy_string_and_legacy_dict_defects(tmp_path):
    ctrl = _ctrl(tmp_path)
    assert _review(ctrl, ["a plain string defect"])["defects"] == ["a plain string defect"]
    (tmp_path / "second").mkdir()
    ctrl2 = _ctrl(tmp_path / "second")
    assert _review(ctrl2, [{"defect_id": "D1", "description": "broken"}])["defects"][0]["defect_id"] == "D1"


def test_record_repair_validates_and_stores_findings(tmp_path):
    ctrl = _ctrl(tmp_path)
    _review(ctrl, [BLOCKING])
    args = dict(old_head_sha=ctrl.get_feature("feature")["head_sha"], new_head_sha=head(tmp_path / "wt"),
                repair_diff="fix", affected_paths=["file"],
                cited_defects=["F1"], idempotency_key="repair")
    with pytest.raises(ControllerError) as exc:
        ctrl.record_repair("feature", defects=[dict(REPAIRED, disposition="bogus")], **args)
    assert exc.value.code == "invalid_finding"
    out = ctrl.record_repair("feature", defects=[REPAIRED], **args)  # structured defects are citable by id
    assert out["defects"] == [REPAIRED]


# ------------------------------------------------------------ reports

def _seeded_db(tmp_path):
    ctrl = _ctrl(tmp_path)
    _review(ctrl, [BLOCKING, ADVISORY])
    ctrl.record_repair("feature", old_head_sha=ctrl.get_feature("feature")["head_sha"],
                       new_head_sha=head(tmp_path / "wt"), repair_diff="fix",
                       affected_paths=["file"], cited_defects=["F1"], defects=[REPAIRED],
                       idempotency_key="repair")
    return tmp_path / "controller.db"


def test_findings_report_from_controller_aggregates(tmp_path, capsys):
    db = _seeded_db(tmp_path)
    assert cli_main(["findings", "report", "--from-controller", "--db", str(db), "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["findings"] == 3 and rep["labelled"] == 3
    assert rep["by_class"] == {"docs-drift": 1, "fail-open": 1, "missing-negative-test": 1}
    assert rep["by_escaped_from"] == {"worker": 2, "gate:g0-laziness": 1}
    assert cli_main(["findings", "report", "--from-controller", "--db", str(tmp_path / "none.db")]) == 2


def test_findings_report_from_controller_requires_db(capsys):
    assert cli_main(["findings", "report", "--from-controller"]) == 2
    assert "--db" in capsys.readouterr().err


def test_run_trace_report_shows_structured_findings(tmp_path):
    db = _seeded_db(tmp_path)
    rep = run_trace.build_report(db, "feature")
    qa = [e for e in rep["timeline"] if e["kind"] == "qa_finding"]
    assert [(e["finding_class"], e["escaped_from"], e["disposition"]) for e in qa] == [
        ("fail-open", "worker", "sent-back"),
        ("missing-negative-test", "gate:g0-laziness", "follow-up"),
        ("docs-drift", "worker", "repaired-in-qa")]
    s = rep["summary"]
    assert s["qa_findings_by_class"]["fail-open"] == 1
    assert s["qa_findings_by_disposition"] == {"follow-up": 1, "repaired-in-qa": 1, "sent-back": 1}
    text = run_trace.render_text(rep)
    assert "fail-open" in text and "repaired-in-qa" in text
    assert run_trace.build_aggregate(db)["summary"]["qa_findings_by_escaped_from"]["worker"] == 2


# ------------------------------------------------------------ agent contract

def test_qa_judge_agent_file_matches_manifest_and_documents_contract():
    assert agent_roles.drift(ROOT / ".claude" / "agents") == []
    body = (ROOT / ".claude" / "agents" / "qa-judge.md").read_text(encoding="utf-8")
    assert "```json findings" in body and "repaired-in-qa" in body
    for word in rf.CLASSES + rf.SEVERITIES + ("sent-back", "follow-up"):
        assert word in body


def test_qa_judge_example_block_is_a_valid_finding_list():
    body = (ROOT / "src" / "agentic_pipeline" / "agent_roles_data" / "qa-judge.md").read_text(encoding="utf-8")
    found, present = rf.parse_verdict_block(body)
    assert present and found and rf.validate_findings(found) == []
