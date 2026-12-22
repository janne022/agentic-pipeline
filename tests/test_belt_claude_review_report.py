"""#745: the belt's reviewer reads the complete final report, or refuses it.

The real ``ClaudeAdapter`` (fake transport) and the real ``ClaudeQA`` are used throughout.
"""
from __future__ import annotations

import pytest

from belt_fakes import HEAD_2
from test_belt_claude import APPROVE, Rig

from agentic_pipeline import belt_claude
from agentic_pipeline import claude_adapter as ca

TAIL = f"VERDICT: APPROVE\nHEAD: {HEAD_2}"
REJECT_TAIL = f"VERDICT: REQUEST_CHANGES\nHEAD: {HEAD_2}"


def _report(length: int, tail: str, finding: str = "finding at src/x.py:1") -> str:
    """A report of exactly ``length`` characters: filler, then the finding, then the verdict lines."""
    end = f"\n{finding}\n{tail}"
    return ("review line\n" * (length // 12 + 1))[:length - len(end)] + end


def _review(tmp_path, text: str) -> dict:
    return Rig(tmp_path, qa=[text]).ports().qa.review("feat", head_sha=HEAD_2, pr_number=7)


def test_long_report_ending_in_approve_is_approved(tmp_path):
    text = _report(3500, TAIL)
    assert len(text) == 3500
    r = _review(tmp_path, text)
    assert r["verdict"] == "APPROVED" and r["defects"] == []
    assert r["review_content"] == text


def test_long_request_changes_keeps_its_findings(tmp_path):
    finding = "BLOCKING: src/y.py:42 drops the lock"
    rig = Rig(tmp_path, qa=[_report(3500, REJECT_TAIL, finding), APPROVE])
    rig.belt().run("feat")
    first = [kw for n, kw in rig.ctrl.calls if n == "record_review_verdict"][0]
    assert first["verdict"] == "DEFECTS_FOUND"
    assert first["defects"][0].startswith("qa-judge requested changes: ")
    assert finding in first["defects"][0] and finding in first["review_content"]


def test_defect_of_a_very_long_report_is_bounded_and_keeps_both_ends(tmp_path):
    text = "FIRST FINDING\n" + _report(40_000, REJECT_TAIL, "LAST FINDING")
    r = _review(tmp_path, text)
    defect = r["defects"][0]
    assert "FIRST FINDING" in defect and "LAST FINDING" in defect and "characters omitted" in defect
    assert len(defect) <= belt_claude.MAX_DEFECT_REPORT_CHARS + 200
    assert r["review_content"] == text


def test_report_at_the_limit_is_read(tmp_path):
    assert ca.MAX_REPORT_CHARS == 64 * 1024
    r = _review(tmp_path, _report(ca.MAX_REPORT_CHARS, TAIL))
    assert r["verdict"] == "APPROVED"


@pytest.mark.parametrize("tail_first", [False, True])
def test_report_over_the_limit_is_refused_and_names_the_limit(tmp_path, tail_first):
    # tail_first: the cut head of this report alone would read as an approval
    text = _report(ca.MAX_REPORT_CHARS + 1, TAIL)
    if tail_first:
        text = TAIL + "\n" + "x" * ca.MAX_REPORT_CHARS
    r = _review(tmp_path, text)
    assert r["verdict"] == "DEFECTS_FOUND" and r["review_content"] == ""
    assert f"too long: {len(text)} characters, limit {ca.MAX_REPORT_CHARS}" in r["defects"][0]


@pytest.mark.parametrize("dropped", [("report", "report_chars"), ("report",)])
def test_old_run_record_without_the_report_does_not_approve(tmp_path, dropped):
    rig = Rig(tmp_path, qa=[APPROVE])
    qa = rig.ports().qa
    observe = qa.adapter.observe

    def old_record(run):
        obs = observe(run)
        result = qa.adapter._runs[obs["run_id"]]["result"]
        for key in dropped:
            result.pop(key, None)
        return obs

    qa.adapter.observe = old_record
    r = qa.review("feat", head_sha=HEAD_2, pr_number=7)
    assert r["verdict"] == "DEFECTS_FOUND" and "no complete final report" in r["defects"][0]


def test_adopted_run_has_no_report(tmp_path):
    adapter = Rig(tmp_path).ports().qa.adapter
    adapter.adopt({"run_id": "old", "session_id": "s", "project_dir": str(adapter.project_dir), "role": "qa-judge"})
    assert adapter.final_report("old") == (None, None)


def test_only_the_reviewer_keeps_the_full_report_and_receipts_are_unchanged(tmp_path):
    rig = Rig(tmp_path, worker=["w" * 3500], qa=["q" * 3500])
    adapter = rig.ports().qa.adapter
    for role, run_id, expected in (("backend-worker", "w", (None, 3500)), ("qa-judge", "q", ("q" * 3500, 3500))):
        adapter.start({"feature_id": "feat", "milestone_id": "M1"}, role, "p", {"run_id": run_id, "lease_id": run_id})
        obs = adapter.observe(run_id)
        assert adapter.final_report(run_id) == expected
        receipt = adapter.build_receipt(run_id, outcome="completed", observed=obs)
        assert len(receipt["output_excerpt"]) == ca.MAX_EXCERPT_CHARS and "report" not in receipt
