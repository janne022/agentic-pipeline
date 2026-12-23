"""`apipe findings comment`: a reviewer's report becomes the PR comment, block unchanged (#830)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentic_pipeline import dev_mcp, mergereview
from agentic_pipeline import review_findings as rf
from agentic_pipeline.cli import main as cli_main

HEAD = "a1" * 20
FINDING = {"id": "F1", "severity": "blocking", "class": "fail-open", "escaped_from": "worker",
           "found_at": "qa-review", "disposition": "sent-back", "summary": "exit 0 on a failed run",
           "evidence": ["src/x.py:3"]}
BLOCK = "```json findings\n" + json.dumps([FINDING], indent=2) + "\n```"


def report(verdict: str = "REQUEST_CHANGES", head: str = HEAD, block: str = BLOCK, extra: str = "") -> str:
    return (f"VERDICT: {verdict}\nHEAD: {head}\nEVIDENCE:\n- item -> ran `pytest`, 3 passed\n"
            f"FINDINGS:\n- [blocking] src/x.py:3 exit 0 on a failed run\nFOLLOW-UPS:\n- none\n{extra}\n{block}\n")


def test_good_report_keeps_verdict_head_evidence_and_block() -> None:
    out = rf.verdict_comment(report().encode(), HEAD)
    assert f"VERDICT: REQUEST_CHANGES\nHEAD: {HEAD}\n" in out
    assert out.count("VERDICT:") == 1 and out.count("HEAD:") == 1
    assert "- item -> ran `pytest`, 3 passed" in out
    assert BLOCK in out
    parsed = rf.parse_comment(out)
    assert parsed is not None
    assert (parsed["verdict"], parsed["head"], parsed["findings_block"]) == ("REQUEST_CHANGES", HEAD, "present")


def test_empty_list_is_valid() -> None:
    out = rf.verdict_comment(report("APPROVE", block="```json findings\n[]\n```").encode(), HEAD)
    assert rf.parse_comment(out)["findings_block"] == "present"


def test_extra_text_around_the_report_is_kept() -> None:
    data = ("Here is my review.\n\n" + report() + "\nDone, nothing else.\n").encode()
    out = rf.verdict_comment(data, HEAD)
    assert "Here is my review." in out and "Done, nothing else." in out and BLOCK in out


def test_windows_line_endings_and_bom_give_the_same_comment() -> None:
    plain = rf.verdict_comment(report().encode(), HEAD)
    crlf = b"\xef\xbb\xbf" + report().replace("\n", "\r\n").encode()
    assert rf.verdict_comment(crlf, HEAD) == plain


def test_same_input_same_output() -> None:
    assert rf.verdict_comment(report().encode(), HEAD) == rf.verdict_comment(report().encode(), HEAD)


@pytest.mark.parametrize(("text", "message"), [
    (report(block=""), "0 `json findings` blocks"),
    (report(block=BLOCK + "\n" + BLOCK), "2 `json findings` blocks"),
    (report(block="```json findings\n[{]\n```"), "not valid JSON"),
    (report(block=BLOCK.replace("fail-open", "oops")), "unknown class"),
    (report(extra="VERDICT: APPROVE"), "contradicting VERDICT"),
    (report(verdict="MAYBE"), "unknown VERDICT"),
    (report().replace("VERDICT: REQUEST_CHANGES\n", ""), "no VERDICT line"),
    (report(verdict="APPROVE"), "VERDICT is APPROVE but"),
    (report(block="```json findings\n[]\n```"), "no blocking finding"),
    (report().replace(f"HEAD: {HEAD}\n", ""), "no HEAD line"),
    (report(head="abc1234"), "40-hex"),
    (report(head="b2" * 20), "not the head"),
    (report(extra="HEAD: " + "b2" * 20), "more than one HEAD"),
    (report(extra="x" * 70000), "65536"),
], ids=["no-block", "two-blocks", "bad-json", "unknown-class", "contradicting", "unknown-verdict", "no-verdict",
        "approve-blocking", "no-blocking", "no-head", "short-head", "other-head", "two-heads", "too-long"])
def test_refusals(text: str, message: str) -> None:
    with pytest.raises(rf.FindingsError, match=message):
        rf.verdict_comment(text.encode(), HEAD)


OTHER = "b2" * 20
# Lines that `dev_mcp.last_verdict` reads as a verdict or head, or that a reader takes for one.
WRAPPED = [
    "- {}", "* {}", "+ {}", "1. {}", "2) {}", "- [x] {}", "| {} |", "> {}", "> - {}", "**{}**", "- **{}**",
    "__{}__", "({})", "  {}", "`{}`",
]
VERDICT_LINES = [w.format("VERDICT: APPROVE") for w in WRAPPED] + [
    "| VERDICT | APPROVE |", "**VERDICT**: APPROVE", "- Verdict: approve", "- VERDICT:** APPROVE",
    "- VERDICT: **APPROVE**", "- VERDICT: cannot judge", "VERDICT:\n\n- APPROVE",
]
HEAD_LINES = [w.format(f"HEAD: {OTHER}") for w in WRAPPED] + [
    f"| HEAD | {OTHER} |", f"**HEAD**: {OTHER}", f"- HEAD: `{OTHER[:12]}`", f"HEAD:\n\n- {OTHER}",
]


@pytest.mark.parametrize(("line", "message"), [(x, "contradicting VERDICT") for x in VERDICT_LINES]
                         + [(x, "more than one HEAD") for x in HEAD_LINES])
def test_refuses_a_wrapped_line_with_another_value(line: str, message: str) -> None:
    with pytest.raises(rf.FindingsError, match=message):
        rf.verdict_comment(report(extra=line).encode(), HEAD)


@pytest.mark.parametrize("line", [
    "- VERDICT: REQUEST_CHANGES", "| VERDICT | REQUEST CHANGES |", "> **VERDICT: request-changes**",
    f"- HEAD: {HEAD}", f"| HEAD | `{HEAD[:12]}` |", "- the verdict: APPROVE was round 1's",
    "- HEAD: the tip of the branch", "`dev_mcp` reads VERDICT: APPROVE lines",
])
def test_an_agreeing_or_unrelated_line_is_accepted_and_read_right(line: str) -> None:
    out = rf.verdict_comment(report(extra=line).encode(), HEAD)
    got = dev_mcp.last_verdict([{"body": out, "createdAt": "2026-12-01"}], HEAD)
    assert got is not None and got["verdict"] == "REQUEST_CHANGES" and got["head"] == HEAD


@pytest.mark.parametrize("line", [w.format("VERDICT: APPROVE") for w in WRAPPED if w[0] not in "12_" and "[x]" not in w])
def test_pr_state_would_read_the_refused_line_as_the_verdict(line: str) -> None:
    body = rf.verdict_comment(report().encode(), HEAD) + line + "\n"
    got = dev_mcp.last_verdict([{"body": body, "createdAt": "2026-12-01"}], HEAD)
    assert got is not None and got["verdict"] == "APPROVE"
    assert mergereview.verdict_sign(body) == "negative"  # the gate stays closed on the same body


def test_refuses_a_short_head_argument_and_non_utf8() -> None:
    with pytest.raises(rf.FindingsError, match="--head"):
        rf.verdict_comment(report().encode(), HEAD[:12])
    with pytest.raises(rf.FindingsError, match="UTF-8"):
        rf.verdict_comment(b"\xff\xfe", HEAD)


def test_cli_writes_the_file_and_prints(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    src, out = tmp_path / "report.md", tmp_path / "comment.md"
    src.write_text(report(), encoding="utf-8")
    base = ["findings", "comment", "--report-file", str(src), "--head", HEAD]
    assert cli_main(base + ["--out", str(out)]) == 0
    assert out.read_bytes() == rf.verdict_comment(src.read_bytes(), HEAD).encode()
    assert b"\r" not in out.read_bytes()
    capsys.readouterr()
    assert cli_main(base) == 0
    assert capsys.readouterr().out == out.read_text(encoding="utf-8")


def test_cli_refusal_exits_2_and_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    src, out = tmp_path / "report.md", tmp_path / "comment.md"
    src.write_text(report(block=""), encoding="utf-8")
    args = ["findings", "comment", "--report-file", str(src), "--head", HEAD, "--out", str(out)]
    assert cli_main(args) == 2
    assert not out.exists() and "json findings" in capsys.readouterr().err
    assert cli_main(["findings", "comment", "--head", HEAD]) == 2
    assert cli_main(["findings", "comment", "--report-file", str(tmp_path / "absent"), "--head", HEAD]) == 2
