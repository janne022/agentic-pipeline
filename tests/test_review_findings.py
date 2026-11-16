"""Review-findings harvest: parser, validator, report. No network."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from hermes_pipeline import review_findings as rf

ROOT = Path(__file__).resolve().parents[1]

STRUCTURED = """## qa-judge (Sonnet), round 1 (`dd1b907`): REQUEST_CHANGES

**Scope:** PR #240.
**Evidence**
- tests pass.
**Blocking**
1. `controller.py:333` a non-bool flag is accepted and the gate never fires.
**Follow-ups**
- No test for the milestone-level flag.
- Formatting slip in the helper signature.
"""
BRACKET = """## qa-judge (Sonnet): REQUEST_CHANGES

**Head:** `ef020f94e3710260f505c1b1b8353da0b8add663`

**[blocking] `strip_vendored` path parsing**
- **Where:** `src/hermes_pipeline/g0.py:12`
- **Fix:** take the path from the +++ line.

**Held up under probes:**
- prefix lookalikes are still scanned.

**Follow-ups:**
- Design note: the vendored list lives in a file the PR can edit.
"""
DRIFT = """## Independent review, round 3: REQUEST_CHANGES at `c578b82600`

Reviewer: `qa-judge`, a fresh agent.

**Blocking (regression)**
Reading pushes only from parsed segments treats scripts as data:
- `bash <<'EOF' ... EOF`
- `eval "..."`

**Non-blocking**
- Re-parsing stops at a fixed nesting depth.
"""
INLINE = """## qa-judge (Sonnet), round 1 (b03f353): APPROVE

Blocking: none. Tests: 259 passed.
Follow-ups: apply rules to effective defaults; fixtures reuse the same case id
"""
ONELINE = ("QA verdict: NOT APPROVED — reviewed head f0973fb9c76f588f0e40670a0bfea76df01306eb. "
           "The PR still changes an unrelated denylist file beyond the card scope.")
NOISE = "## @planner: published. The blocker was mine, not git's."


def _c(cid, pr, body, day="2026-11-16", issue=False, hour="10"):
    kind = "issues" if issue else "pull"
    return {"id": cid, "html_url": f"https://github.com/o/r/{kind}/{pr}#issuecomment-{cid}",
            "issue_url": f"https://api.github.com/repos/o/r/issues/{pr}",
            "created_at": f"{day}T{hour}:00:00Z", "body": body}


def test_structured_verdict_parses_blocking_and_followups():
    p = rf.parse_comment(STRUCTURED)
    assert (p["verdict"], p["round"], p["head"]) == ("REQUEST_CHANGES", 1, "dd1b907")
    assert [f["severity"] for f in p["findings"]] == ["blocking", "advisory", "advisory"]
    assert p["findings"][0]["refs"] == ["controller.py:333"]


def test_bracket_blocking_is_one_finding_and_probe_section_is_skipped():
    p = rf.parse_comment(BRACKET)
    assert [f["severity"] for f in p["findings"]] == ["blocking", "advisory"]
    assert "Fix" in p["findings"][0]["text"]
    assert p["findings"][0]["refs"] == ["src/hermes_pipeline/g0.py:12"]
    assert p["head"] == "ef020f94e3710260f505c1b1b8353da0b8add663"


def test_format_drift_parenthetical_header_and_nested_bullets():
    p = rf.parse_comment(DRIFT)
    assert p["round"] == 3 and p["verdict"] == "REQUEST_CHANGES"
    sev = [f["severity"] for f in p["findings"]]
    assert sev == ["blocking", "advisory"]
    assert "eval" in p["findings"][0]["text"]  # bullets under a ':' line join their parent


def test_inline_none_and_semicolon_followups():
    p = rf.parse_comment(INLINE)
    assert p["verdict"] == "APPROVE"
    assert [f["severity"] for f in p["findings"]] == ["advisory", "advisory"]


def test_single_line_request_changes_becomes_one_blocking_finding():
    p = rf.parse_comment(ONELINE)
    assert p["verdict"] == "REQUEST_CHANGES"
    assert len(p["findings"]) == 1 and p["findings"][0]["severity"] == "blocking"


def test_non_verdict_comment_is_ignored():
    assert rf.parse_comment(NOISE) is None
    assert rf.parse_comment("") is None


def test_heading_verdict_wins_over_body_mentions():
    body = "## qa-judge (Sonnet), round 1 (`dad7cda`): APPROVE\n\nreplayed r1 REQUEST_CHANGES then APPROVE"
    assert rf.parse_comment(body)["verdict"] == "APPROVE"


def _fixture():
    return [
        _c(2, 241, STRUCTURED, hour="12"),
        _c(1, 241, ONELINE, hour="09"),
        _c(3, 242, INLINE),
        _c(4, 241, "Follow-ups from the qa-judge review of #241 (non-blocking):\n\n- [ ] A link to a missing file counts.",
           issue=True),
        _c(5, 50, STRUCTURED),  # outside range
        _c(6, 243, NOISE),
    ]


def test_harvest_orders_verdicts_and_numbers_findings_stably():
    verdicts, findings, followups, unparsed = rf.harvest(_fixture(), 120, 268)
    assert [(v["pr"], v["ordinal"], v["verdict"]) for v in verdicts] == [
        (241, 1, "REQUEST_CHANGES"), (241, 2, "REQUEST_CHANGES"), (242, 1, "APPROVE")]
    assert [f["id"] for f in findings] == ["241.1.1", "241.2.1", "241.2.2", "241.2.3", "242.1.1", "242.1.2"]
    assert [(f["pr"], f["issue"]) for f in followups] == [(241, 241)]
    assert unparsed == []
    # running twice gives identical output
    assert rf.harvest(list(reversed(_fixture())), 120, 268) == (verdicts, findings, followups, unparsed)


def test_request_changes_without_blocking_is_listed_unparsed():
    body = "## Independent review, round 3: REQUEST_CHANGES at `adf35080c5` (no blocking findings)\n\nReviewer: `qa-judge`.\n"
    _, _, _, unparsed = rf.harvest([_c(1, 154, body)], 120, 268)
    assert [u["verdict"] for u in unparsed] == ["154.1"]


def _label(fid="1.1.1", **kw):
    base = {"id": fid, "class": "fail-open", "escaped_from": "worker", "found_at": "qa-review",
            "disposition": "sent-back", "rationale": "x"}
    base.update(kw)
    return base


def test_validator_accepts_vocabulary_and_gate_stations():
    assert rf.validate_label(_label()) == []
    assert rf.validate_label(_label(escaped_from="gate:secrets")) == []
    assert rf.validate_label(_label(post_merge=True)) == []


@pytest.mark.parametrize("bad", [
    {"class": "bug"}, {"escaped_from": "planner"}, {"found_at": "gate:"}, {"found_at": "gates"},
    {"disposition": "ignored"}, {"rationale": " "}, {"post_merge": "yes"},
])
def test_validator_rejects_unknown_values(bad):
    assert rf.validate_label(_label(**bad))


def test_dataset_validation_flags_orphan_and_duplicate_labels():
    findings = [{"id": "1.1.1"}]
    errs = rf.validate_dataset(findings, [_label(), _label(), _label("9.9.9")])
    assert any("duplicate" in e for e in errs) and any("unknown finding" in e for e in errs)


def _dataset(tmp_path):
    verdicts, findings, _, _ = rf.harvest(_fixture(), 120, 268)
    labels = []
    for f, cls, esc in zip(findings, ["fail-open", "missing-negative-test", "other", "logic-bug",
                                      "spec-ambiguity", "fail-open"],
                           ["worker", "worker", "worker", "worker", "planner-contract", "worker"]):
        labels.append(_label(f["id"], **{"class": cls, "escaped_from": esc,
                                         "disposition": "sent-back" if f["severity"] == "blocking" else "follow-up"}))
    rf.write_jsonl(tmp_path / "verdicts.jsonl", verdicts)
    rf.write_jsonl(tmp_path / "raw.jsonl", findings)
    rf.write_jsonl(tmp_path / "labels.jsonl", labels)
    return tmp_path


def test_report_is_deterministic_and_correct(tmp_path, capsys):
    d = _dataset(tmp_path)
    assert rf.report_main(d, True) == 0
    first = capsys.readouterr().out
    assert rf.report_main(d, True) == 0
    assert capsys.readouterr().out == first
    rep = json.loads(first)
    assert rep["verdicts"] == 3 and rep["findings"] == 6 and rep["prs"] == 2
    assert rep["by_class"]["fail-open"] == 2
    assert rep["severity_by_class"]["fail-open"] == {"advisory": 1, "blocking": 1}
    assert rep["found_late"]["by_escaped_from"] == {"planner-contract": 1, "worker": 5}
    assert rep["approved_round_1"] == {"prs": 1, "of": 2, "share": 0.5}
    assert rep["rounds_to_approval"] == {"1": 1, "2": 1}
    assert rf.report_main(d, False) == 0
    assert "by class:" in capsys.readouterr().out


def test_post_merge_ci_finding_counts_as_found_late():
    findings = [{"id": "m.1", "pr": 1, "severity": "blocking"}]
    labels = [_label("m.1", escaped_from="qa-review", found_at="ci", post_merge=True)]
    rep = rf.build_report([], findings, labels)
    assert rep["found_late"]["count"] == 1
    labels[0].pop("post_merge")
    assert rf.build_report([], findings, labels)["found_late"]["count"] == 0


def test_report_refuses_invalid_labels(tmp_path, capsys):
    d = _dataset(tmp_path)
    bad = rf.read_jsonl(d / "labels.jsonl")
    bad[0]["class"] = "nonsense"
    rf.write_jsonl(d / "labels.jsonl", bad)
    assert rf.report_main(d, False) == 1
    assert "unknown class" in capsys.readouterr().out


def test_script_offline_writes_dataset(tmp_path):
    spec = importlib.util.spec_from_file_location("harvest_script", ROOT / "scripts" / "harvest_review_findings.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    src = tmp_path / "comments.jsonl"
    rf.write_jsonl(src, _fixture())
    out = tmp_path / "out"
    assert mod.main(["--offline", str(src), "--out", str(out)]) == 0
    assert len(rf.read_jsonl(out / "verdicts.jsonl")) == 3
    first = (out / "raw.jsonl").read_bytes()
    assert mod.main(["--offline", str(src), "--out", str(out)]) == 0
    assert (out / "raw.jsonl").read_bytes() == first


def test_committed_dataset_is_fully_labelled_and_valid():
    data = ROOT / "data" / "review-findings"
    findings = rf.read_jsonl(data / "raw.jsonl") + rf.read_jsonl(data / "manual.jsonl")
    labels = rf.read_jsonl(data / "labels.jsonl")
    assert rf.validate_dataset(findings, labels) == []
    assert {f["id"] for f in findings} == {x["id"] for x in labels}
