"""Recovered review findings, the harvest beside them and the committed dataset (#830)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from agentic_pipeline import review_findings as rf

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "review-findings"
H1, H2, H3 = "a1" * 20, "b2" * 20, "c3" * 20


def script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def row(head: str, fid: str = "F1", **over) -> dict:
    return {"id": fid, "severity": "advisory", "class": "other", "escaped_from": "worker", "found_at": "qa-review",
            "disposition": "follow-up", "summary": "s " + fid, "evidence": ["a.py:1", "docs/x.md"],
            "head": head, "at": "2026-12-01", **over}


def comment(pr: int, body: str, cid: int = 1, at: str = "2026-12-01T10:00:00Z") -> dict:
    return {"id": cid, "html_url": f"https://github.com/o/r/pull/{pr}#issuecomment-{cid}",
            "issue_url": f"https://api.github.com/repos/o/r/issues/{pr}", "created_at": at, "body": body}


def verdict(pr: int, ordinal: int, head: str, block: str = "missing") -> dict:
    return {"id": f"{pr}.{ordinal}", "pr": pr, "ordinal": ordinal, "head": head[:12], "url": f"u{ordinal}",
            "findings_block": block}


def test_recover_maps_pr_and_round_and_keeps_every_evidence_entry() -> None:
    got, unmapped, dup = rf.recover([row(H1)], [verdict(300, 1, H2), verdict(300, 2, H1)],
                                    [{"pr": 300, "head": H1, "commits": [H2, H1]}])
    assert (unmapped, dup) == ([], 0)
    (f,) = got
    assert (f["id"], f["pr"], f["round"], f["verdict"], f["url"]) == (f"300.s{H1[:12]}.1", 300, 2, "300.2", "u2")
    assert f["source"] == "session-log" and f["refs"] == ["a.py:1"] and f["other_evidence"] == ["docs/x.md"]
    assert rf.validate_finding(f["structured"]) == []
    assert f["structured"]["class"] == "other"


def test_recover_lists_what_it_cannot_map_and_does_not_guess() -> None:
    prs = [{"pr": 1, "head": H2, "commits": [H1, H2]}, {"pr": 2, "head": H3, "commits": [H1, H3]}]
    got, unmapped, _ = rf.recover([row(H1), row("d4" * 20)], [], prs)
    assert got == []
    assert unmapped == [{"head": H1[:12], "reviewed_on": "2026-12-01", "findings": 1},
                        {"head": "d4" * 6, "reviewed_on": "2026-12-01", "findings": 1}]
    got, unmapped, _ = rf.recover([row(H1)], [verdict(2, 1, H1)], prs)
    assert [f["pr"] for f in got] == [2] and unmapped == []


def test_recover_without_a_comment_has_no_round() -> None:
    got, _, _ = rf.recover([row(H1)], [], [{"pr": 5, "head": H1, "commits": []}])
    assert (got[0]["round"], got[0]["verdict"], got[0]["url"]) == (None, None, "")


def test_recover_takes_the_round_from_a_findings_heading_naming_the_head() -> None:
    note = comment(5, f"## Review round 2 findings (PR #5, head {H1[:8]})\n\n- something\n")
    got, _, _ = rf.recover([row(H1)], [], [{"pr": 5, "head": H1, "commits": []}], [note])
    assert (got[0]["round"], got[0]["verdict"], got[0]["url"]) == (2, None, note["html_url"])


def test_import_script_writes_both_files(tmp_path: Path) -> None:
    mod = script("import_recovered_findings")
    rf.write_jsonl(tmp_path / "rows", [row(H1), row(H2)])
    rf.write_jsonl(tmp_path / "comments", [comment(5, f"VERDICT: APPROVE\nHEAD: {H1}\n")])
    rf.write_jsonl(tmp_path / "prs", [{"pr": 5, "head": H1, "commits": []}])
    args = ["--rows", str(tmp_path / "rows"), "--comments", str(tmp_path / "comments"),
            "--prs", str(tmp_path / "prs"), "--out", str(tmp_path)]
    assert mod.main(args) == 0
    assert [f["round"] for f in rf.read_jsonl(tmp_path / "recovered.jsonl")] == [1]
    assert [u["head"] for u in rf.read_jsonl(tmp_path / "recovered-unmapped.jsonl")] == [H2[:12]]
    # A reviewed gate marker added to a row by hand stays on it when the import runs again.
    (first,) = rf.read_jsonl(tmp_path / "recovered.jsonl")
    assert first["head"] == H1[:12]  # a quoted 40-hex string trips the secrets gate
    rf.write_jsonl(tmp_path / "recovered.jsonl", [dict(first, gate_note="reviewed marker")])
    assert mod.main(args) == 0
    assert [f["gate_note"] for f in rf.read_jsonl(tmp_path / "recovered.jsonl")] == ["reviewed marker"]
    with pytest.raises(SystemExit):
        mod.main(["--rows", str(tmp_path / "absent")] + args[2:])


def posted(vid: str, fid: str = "F1", **over) -> dict:
    """A harvested finding of a posted block: the reviewer's finding, usually reworded."""
    said = {k: v for k, v in row(H1, fid).items() if k not in ("head", "at")} | {"evidence": ["a.py:1"]} | over
    return {"id": f"{vid}.{fid}", "verdict": vid, "text": said["summary"], "structured": said}


PRS5 = [{"pr": 5, "head": H1, "commits": []}]


def test_recover_keeps_what_a_posted_subset_of_the_block_does_not_hold() -> None:
    rows = [row(H1), row(H1, "F2", evidence=["c.py:3"]), row(H1, "F3")]
    block = [posted("5.1", summary="reworded"), posted("5.1", "F3", summary="reworded too")]
    got, _, dup = rf.recover(rows, [verdict(5, 1, H1, "present")], PRS5, posted=block)
    assert dup == 2
    # the id keeps the finding's place in the review, not in what is left of it
    assert [(f["id"], f["structured"]["id"], f["verdict"]) for f in got] == [(f"5.s{H1[:12]}.2", "F2", "5.1")]
    assert "maybe_posted_as" not in got[0]


def test_an_omitted_finding_with_the_labels_and_evidence_of_a_posted_one_is_kept_marked() -> None:
    verdicts, block = [verdict(5, 1, H1, "present")], [posted("5.1")]
    got, _, dup = rf.recover([row(H1), row(H1, "F2")], verdicts, PRS5, posted=block)
    assert dup == 1 and [(f["structured"]["id"], f["maybe_posted_as"]) for f in got] == [("F2", "5.1.F1")]
    # the mark does not depend on the rows already left out, so a second harvest writes the same
    assert rf.split_posted(got, verdicts, block) == (got, 0, 1)


@pytest.mark.parametrize("change", [
    {"severity": "blocking"}, {"class": "logic-bug"}, {"escaped_from": "spec"}, {"evidence": ["b.py:2"]},
    {"id": "F9"},  # renumbered when posted
])
def test_recover_keeps_and_marks_a_finding_it_cannot_tell_apart(change: dict) -> None:
    other = posted("5.1", **change)
    got, _, dup = rf.recover([row(H1)], [verdict(5, 1, H1, "present")], PRS5, posted=[other])
    assert dup == 0 and [f["maybe_posted_as"] for f in got] == [other["id"]]


def test_recover_drops_nothing_for_an_empty_posted_block() -> None:
    got, _, dup = rf.recover([row(H1)], [verdict(5, 1, H1, "present")], PRS5, posted=[])
    assert dup == 0 and len(got) == 1 and "maybe_posted_as" not in got[0]


@pytest.mark.parametrize("length", [7, 10, 40])
def test_recover_matches_a_block_posted_with_a_shortened_head(length: int) -> None:
    got, _, dup = rf.recover([row(H1)], [verdict(5, 1, H1[:length], "present")], PRS5, posted=[posted("5.1")])
    assert (got, dup) == ([], 1)


def block_comment(pr: int, head: str, findings: list[dict], cid: int = 1) -> dict:
    block = json.dumps([f["structured"] for f in findings])
    return comment(pr, f"VERDICT: APPROVE\nHEAD: {head}\n\n```json findings\n{block}\n```\n", cid)


@pytest.mark.parametrize("head", [H1, H1[:8]])
def test_harvest_drops_only_the_recovered_rows_the_block_holds(tmp_path: Path, head: str) -> None:
    mod = script("harvest_review_findings")
    rf.write_jsonl(tmp_path / "labels.jsonl", [{"id": "130.1.1"}])
    rows, _, _ = rf.recover([row(H1), row(H1, "F2")], [], [{"pr": 400, "head": H1, "commits": []}])
    rf.write_jsonl(tmp_path / "recovered.jsonl", rows)
    src = tmp_path / "c.jsonl"
    summary = f"VERDICT: APPROVE\nHEAD: {head}\n\n**Follow-ups**\n- a summary of the recovered findings\n"
    rf.write_jsonl(src, [comment(400, summary), block_comment(400, head, [posted("400.2", summary="reworded")], 2)])
    assert mod.main(["--offline", str(src), "--out", str(tmp_path)]) == 0
    first = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert mod.main(["--offline", str(src), "--out", str(tmp_path)]) == 0
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == first
    assert [f["structured"]["id"] for f in rf.read_jsonl(tmp_path / "recovered.jsonl")] == ["F2"]
    # the summary comment is not read a second time beside the recovered rows
    assert [f["id"] for f in rf.read_jsonl(tmp_path / "later.jsonl")] == ["400.2.1"]


def test_read_jsonl_splits_on_newlines_only(tmp_path: Path) -> None:
    body = "one\u2028two\u2029three\x85four"
    path = tmp_path / "c.jsonl"
    path.write_bytes((json.dumps({"body": body}, ensure_ascii=False) + "\r\n").encode())
    assert rf.read_jsonl(path) == [{"body": body}]


def test_fetch_splits_on_newlines_only(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = script("harvest_review_findings")
    out = json.dumps({"body": "one\u2028two"}, ensure_ascii=False) + "\n"
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": out})())
    assert mod.fetch("o/r") == [{"body": "one\u2028two"}]


@pytest.mark.parametrize("private", [
    "C:\\Users\\someone\\repo", "/home/someone/x", "/mnt/c/Users/someone", "me@mail.org",
    "ghp_" + "a" * 36, "-".join(("0f8fad5b", "d9cb", "469f", "a165", "70867728950e")),  # an invented UUID
])
def test_private_text_is_redacted(private: str) -> None:
    got, _, _ = rf.recover([row(H1, summary=f"see {private} now")], [], [{"pr": 5, "head": H1, "commits": []}])
    assert private not in json.dumps(got)
    assert rf.private_text(f"see {private} now") and not rf.private_text(got[0]["text"])


def test_verdict_line_formats_are_verdicts() -> None:
    p = rf.parse_comment(f"VERDICT: request-changes\nHEAD: {H1}\n\nRound 1 approved `{H2}`.\n")
    assert (p["verdict"], p["head"]) == ("REQUEST_CHANGES", H1)
    p = rf.parse_comment(f"VERDICT: APPROVE\nHEAD: {H1}\nRound 1 had request changes.\n")
    assert p["verdict"] == "APPROVE"


def test_harvest_keeps_rows_outside_the_range_and_is_repeatable(tmp_path: Path) -> None:
    mod = script("harvest_review_findings")
    old = {"id": "130.1", "pr": 130, "text": "kept"}
    rf.write_jsonl(tmp_path / "verdicts.jsonl", [old])
    rf.write_jsonl(tmp_path / "raw.jsonl", [dict(old, id="130.1.1")])
    rf.write_jsonl(tmp_path / "labels.jsonl", [{"id": "130.1.1"}])
    rf.write_jsonl(tmp_path / "recovered.jsonl", [{"id": f"400.s{H1[:12]}.1", "pr": 400, "head": H1}])
    src = tmp_path / "c.jsonl"
    rf.write_jsonl(src, [
        comment(300, f"VERDICT: APPROVE\nHEAD: {H2}\n\n**Follow-ups**\n- a follow-up item that is long enough\n"),
        comment(400, f"VERDICT: APPROVE\nHEAD: {H1}\n\n**Follow-ups**\n- a summary of the recovered findings\n", 2),
    ])
    assert mod.main(["--offline", str(src), "--out", str(tmp_path)]) == 0
    first = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert mod.main(["--offline", str(src), "--out", str(tmp_path)]) == 0
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == first
    assert [f["id"] for f in rf.read_jsonl(tmp_path / "raw.jsonl")] == ["130.1.1"]
    assert [f["id"] for f in rf.read_jsonl(tmp_path / "later.jsonl")] == ["300.1.1"]
    verdicts = rf.read_jsonl(tmp_path / "verdicts.jsonl")
    assert [(v["id"], v.get("findings_block")) for v in verdicts] == [
        ("130.1", None), ("300.1", "missing"), ("400.1", "recovered")]


def trailing(head: str, verdict: str = "APPROVE", findings: str | None = None) -> str:
    """The shape of the verdict comments on #828 and #836: evidence, block, then verdict and head."""
    findings = json.dumps([{k: v for k, v in row(head).items() if k not in ("head", "at", "evidence")}
                           | {"evidence": ["a.py:1"]}]) if findings is None else findings
    return ("## Independent review (qa-judge), round 1\n\n- a main feature stopped at 76a1a940 continued.\n"
            + "- padding\n" * 80 + f"\n```json findings\n{findings}\n```\n\nVERDICT: {verdict}\nHEAD: {head}\n")


@pytest.mark.parametrize("verdict", ["APPROVE", "REQUEST_CHANGES", "CANNOT_JUDGE"])
def test_verdict_and_head_after_the_block_are_taken(verdict: str) -> None:
    parsed = rf.parse_comment(trailing(H1, verdict))
    assert parsed is not None
    assert (parsed["verdict"], parsed["head"], parsed["findings_block"]) == (verdict, H1, "present")
    assert [f["structured"]["id"] for f in parsed["findings"]] == ["F1"]


def test_a_quoted_report_is_not_a_verdict() -> None:
    quoted = "The qa-judge notes, answered.\n" + "padding\n" * 120 + f"```\nVERDICT: APPROVE\nHEAD: {H1}\n```\n"
    assert rf.parse_comment(quoted) is None
    assert rf.parse_comment("VERDICT: CANNOT_JUDGE\nno block here\n") is None


def test_findings_of_an_invalid_block_are_kept_without_labels() -> None:
    block = json.dumps([{"id": "F1", "severity": "blocking", "summary": "gate passes on a failed run",
                         "evidence": ["src/x.py:3", "docs/x.md", 7]},
                        {"severity": "follow-up", "title": "no test for the refusal", "class": "nonsense"}])
    parsed = rf.parse_comment(trailing(H1, findings=block))
    assert parsed["findings_block"] == "invalid"
    assert parsed["findings"] == [
        {"severity": "blocking", "text": "gate passes on a failed run", "refs": ["src/x.py:3"]},
        {"severity": "advisory", "text": "no test for the refusal", "refs": []}]


@pytest.mark.parametrize("block", ["[{]", '{"verdict": "APPROVE"}', '[{"severity": "blocking"}]', '["text"]'])
def test_an_unreadable_block_falls_back_to_the_text(block: str) -> None:
    body = f"VERDICT: APPROVE\nHEAD: {H1}\n\n```json findings\n{block}\n```\n\n"
    parsed = rf.parse_comment(body + "**Follow-ups**\n- a follow-up item that is long enough\n")
    assert parsed["findings_block"] == "invalid"
    assert [f["text"] for f in parsed["findings"]] == ["a follow-up item that is long enough"]


def test_missing_block_check(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    mod = script("harvest_review_findings")
    src = tmp_path / "c.jsonl"
    rf.write_jsonl(src, [
        comment(1, f"VERDICT: APPROVE\nHEAD: {H1}\n", 1, "2026-11-01T00:00:00Z"),
        comment(2, f"VERDICT: CANNOT_JUDGE\nHEAD: {H1}\n", 2),
        comment(3, f"VERDICT: APPROVE\nHEAD: {H1}\n```json findings\n[{{]\n```\n", 3),
        comment(4, f"VERDICT: APPROVE\nHEAD: {H1}\n```json findings\n[]\n```\n", 4),
        comment(5, "Thanks, merging.", 5),
    ])
    assert mod.main(["--offline", str(src), "--missing-since", "2026-12-01"]) == 1
    out = capsys.readouterr().out
    assert "pull/2#" in out and "missing" in out and "pull/3#" in out and "invalid" in out
    assert "pull/1#" not in out and "pull/4#" not in out and "pull/5#" not in out
    assert mod.main(["--offline", str(src), "--missing-since", "2027-01-01"]) == 0
    with pytest.raises(SystemExit):
        mod.main(["--offline", str(src), "--missing-since", "yesterday"])


def test_committed_dataset_is_valid_unique_and_has_no_private_text() -> None:
    findings = [f for n in ("raw", "manual", "later", "recovered") for f in rf.read_jsonl(DATA / f"{n}.jsonl")]
    ids = [f["id"] for f in findings]
    assert len(ids) == len(set(ids))
    verdict_ids = [v["id"] for v in rf.read_jsonl(DATA / "verdicts.jsonl")]
    assert len(verdict_ids) == len(set(verdict_ids))
    for f in findings:
        if "structured" in f:
            assert rf.validate_finding(f["structured"]) == [], f["id"]
    recovered = rf.read_jsonl(DATA / "recovered.jsonl")
    assert recovered and all(f["source"] == "session-log" and f["pr"] and len(f["head"]) == 12 for f in recovered)
    verdict_urls = {v["id"]: (v["pr"], v["url"]) for v in rf.read_jsonl(DATA / "verdicts.jsonl")}
    assert not [f["id"] for f in recovered if f["verdict"] and verdict_urls.get(f["verdict"]) != (f["pr"], f["url"])]
    # No finding is counted twice: a recovered row beside a posted block of its head is none of that block's findings.
    blocks = [f for f in findings if "structured" in f and f.get("source") != "session-log"]
    verdicts = rf.read_jsonl(DATA / "verdicts.jsonl")
    kept, matched, unsure = rf.split_posted(recovered, verdicts, blocks)
    assert (kept, matched, unsure) == (recovered, 0, 0)
    present = {v["id"]: v for v in verdicts if v.get("findings_block") == "present"}
    # A posted block whose comment names no head counts for every head of its pull request.
    said = {(f["pr"], (present[f["verdict"]]["head"] or "")[:7], f["text"]) for f in blocks if f["verdict"] in present}
    assert not [f["id"] for f in recovered
                if {(f["pr"], f["head"][:7], f["text"]), (f["pr"], "", f["text"])} & said]
    # The three the head-wide rule lost.
    assert {"575.s75c04385b398.5", "577.s8b03eb48fb1a.5", "580.sd72dd1b3a405.4"} <= set(ids)
    holding = {p.stem for p in DATA.glob("*.jsonl") if any("severity" in r for r in rf.read_jsonl(p))}
    assert holding == {"raw", "manual", "later", "recovered"}  # the files docs/review-findings.md names
    for path in DATA.glob("*.jsonl"):
        for r in rf.read_jsonl(path):
            assert not rf.private_text(json.dumps(r, ensure_ascii=False).replace("\\\\", "\\")), (path.name, r)
    assert rf.report_main(DATA, as_json=True) == 0
