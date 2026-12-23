"""stations, patterns, list, show, trace, export and refresh of `apipe analytics` (#831)."""
from __future__ import annotations

import csv
import io
import json
import shlex
import shutil
import sqlite3
import time
from pathlib import Path

from agentic_pipeline import cli
from agentic_pipeline.analytics.command import analytics_main

ROOT = Path(__file__).resolve().parents[1]


def _jsonl(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def dataset(repo: Path, prs: list[int], per_pr: int = 1, day: int = 10, text: str = "stale") -> None:
    verdicts, findings, labels = [], [], []
    for pr in prs:
        url = f"https://github.com/o/r/pull/{pr}#issuecomment-1"
        verdicts.append({"id": f"{pr}.1", "pr": pr, "ordinal": 1, "head": "abc123def456", "url": url,
                         "verdict": "REQUEST_CHANGES", "created_at": f"2026-12-{day:02d}T00:00:00Z"})
        for n in range(1, per_pr + 1):
            findings.append({"id": f"{pr}.1.{n}", "pr": pr, "verdict": f"{pr}.1", "severity": "blocking",
                             "text": text, "refs": ["src/a.py:1"], "url": url})
            labels.append({"id": f"{pr}.1.{n}", "class": "fail-open", "escaped_from": "worker",
                           "found_at": "qa-review", "disposition": "sent-back", "rationale": "r"})
    directory = repo / "data" / "review-findings"
    _jsonl(directory / "verdicts.jsonl", verdicts)
    _jsonl(directory / "raw.jsonl", findings)
    _jsonl(directory / "labels.jsonl", labels)


def run(capsys, repo: Path, *args: str) -> dict:
    assert analytics_main([*args, "--repo", str(repo), "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def counts(node):
    """Every {"count", "list"} object in the output; a count without its command fails."""
    if isinstance(node, dict):
        if "count" in node or "list" in node:
            assert isinstance(node.get("count"), int) and node.get("list", "").startswith("apipe analytics list")
            yield node
        for value in node.values():
            yield from counts(value)
    elif isinstance(node, list):
        for value in node:
            yield from counts(value)


def test_no_source_at_all_is_no_data_yet_and_every_source_is_named(tmp_path, capsys):
    for command in (["stations"], ["patterns"], ["list"], ["trace", "7"], ["export"], ["refresh"]):
        assert analytics_main([*command, "--repo", str(tmp_path)]) == 0
        captured = capsys.readouterr()
        assert "no data yet" in captured.out + captured.err, command
    report = run(capsys, tmp_path, "stations")
    assert report["version"] == 1
    assert {(s["name"], s["status"]) for s in report["sources"]} == {
        ("findings", "missing"), ("controller", "missing"), ("ledger", "missing")}


def test_ten_findings_on_one_pr_are_one_sample_and_three_prs_are_a_pattern(tmp_path, capsys):
    dataset(tmp_path, [1], per_pr=10)
    one = run(capsys, tmp_path, "patterns", "--until", "2026-12-20")
    assert one["patterns"] == []
    (below,) = one["not_enough_evidence"]
    assert (below["units"]["count"], below["events"]["count"]) == (1, 10)

    dataset(tmp_path, [1, 2, 3])
    three = run(capsys, tmp_path, "patterns", "--until", "2026-12-20")
    (pattern,) = three["patterns"]
    assert (pattern["station"], pattern["kind"], pattern["key"]) == ("worker", "finding", "fail-open")
    assert pattern["units"]["count"] == 3 == pattern["share"]["n"]["count"] and pattern["share"]["share"] == 1.0
    assert pattern["trend"] == "new" and pattern["previous"]["count"] == 0
    assert pattern["files"][0]["file"] == "src/a.py"
    assert any(s["name"] == "controller" and s["status"] == "missing" for s in three["sources"])
    assert "not recorded" in three["never_fired"]["gates"]
    assert three["never_fired"]["refusal_codes"]["codes"] is None, "without a controller database nothing is 'never'"


def test_mark_seen_names_only_what_is_new(tmp_path, capsys):
    dataset(tmp_path, [1, 2, 3])
    args = ("patterns", "--until", "2026-12-20")
    assert run(capsys, tmp_path, *args, "--mark-seen")["patterns"][0]["new"] is None
    assert run(capsys, tmp_path, *args)["patterns"][0]["new"] is False


def mixed(tmp_path: Path) -> Path:
    """The committed dataset, a journal of an older version and a ledger."""
    from test_analytics_controller import old_database

    shutil.copytree(ROOT / "data" / "review-findings", tmp_path / "data" / "review-findings")
    db = tmp_path / ".apipe" / "artifacts" / "pipeline-v2" / "controller.db"
    db.parent.mkdir(parents=True)
    old_database(db, [
        {"event_type": "MILESTONE_LEASE_ACQUIRED", "milestone_id": "M1", "lease_id": "l1"},
        {"event_type": "REQUEST_MILESTONE_VERIFICATION", "milestone_id": "M1", "lease_id": "l1"},
        {"event_type": "CI_NOTIFICATION_PROCESSED", "details": {"ci_state": "FAILED"}},
        {"event_type": "RUN_TRACE_NOTE", "details": {"kind": "intervention", "station": "gate:secrets",
                                                     "reason": "by hand"}},
    ])
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE refusals (refusal_id INTEGER PRIMARY KEY, occurred_at TEXT, code TEXT, method TEXT,"
                 " field_path TEXT, category TEXT, feature_id TEXT)")
    conn.executemany("INSERT INTO refusals VALUES (?, '2026-12-01T00:00:00Z', 'stale_head', 'record_review_verdict',"
                     " '$', 'ACCEPTANCE_GAP', ?)", [(n, f"f{n}") for n in range(1, 5)])
    conn.commit()
    conn.close()
    _jsonl(tmp_path / ".apipe" / "runs" / "s1.jsonl",
           [{"ts": "2026-12-01T00:00:00Z", "event": "guard_refusal", "actor": "main", "rule_id": "G-P"}])
    return db


def test_every_count_opens_to_exactly_that_many_cases(tmp_path, capsys):
    mixed(tmp_path)
    seen = 0
    for command in (["stations"], ["stations", "--since", "2026-11-15", "--until", "2026-12-20"],
                    ["patterns", "--since", "2026-09-01", "--until", "2026-12-20"], ["patterns", "--until", "2026-12-20"]):
        for count in counts(run(capsys, tmp_path, *command)):
            words = shlex.split(count["list"])
            assert words[:2] == ["apipe", "analytics"]
            assert analytics_main([*words[2:], "--json"]) == 0
            listed = json.loads(capsys.readouterr().out)
            assert listed["total"] == len(listed["cases"]) == count["count"], count["list"]
            seen += count["count"] > 0
    assert seen > 20
    assert analytics_main(["stations", "--repo", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert "apipe analytics list" in text and "partial" in text and "index built" in text


def test_show_links_a_case_to_its_evidence_and_trace_says_when_it_cut(tmp_path, capsys):
    dataset(tmp_path, [5], per_pr=10)
    shown = run(capsys, tmp_path, "show", "finding:5.1.1")
    assert shown["event"]["evidence"].startswith("https://github.com/o/r/pull/5")
    assert {"direction": "out", "type": "found-in", "id": "review:5.1"} in shown["links"]
    assert analytics_main(["trace", "PR#5", "--limit", "3", "--repo", str(tmp_path)]) == 0
    assert "cut: 8 more" in capsys.readouterr().out
    assert analytics_main(["show", "finding:nope", "--repo", str(tmp_path)]) == 2
    assert analytics_main(["trace", "no-such-thing", "--repo", str(tmp_path)]) == 2
    assert analytics_main(["list", "--since", "yesterday-ish", "--repo", str(tmp_path)]) == 2


def test_export_makes_formulas_and_control_characters_harmless(tmp_path, capsys):
    dataset(tmp_path, [1], text='=HYPERLINK("x")\x1b[2J')
    assert analytics_main(["export", "--kind", "finding", "--repo", str(tmp_path)]) == 0
    (row,) = csv.DictReader(io.StringIO(capsys.readouterr().out))
    assert row["summary"].startswith("'=HYPERLINK") and "\x1b" not in row["summary"]
    out = tmp_path / "export.json"
    assert analytics_main(["export", "--format", "json", "--out", str(out), "--repo", str(tmp_path)]) == 0
    assert len(json.loads(out.read_text(encoding="utf-8"))["events"]) == 2
    source = tmp_path / "data" / "review-findings" / "raw.jsonl"
    before = source.read_bytes()
    assert analytics_main(["export", "--out", str(source), "--repo", str(tmp_path)]) == 2
    assert source.read_bytes() == before


def test_a_rebuild_gives_the_same_output_and_the_sources_are_untouched(tmp_path, capsys):
    db = mixed(tmp_path)
    files = [db, *sorted((tmp_path / "data" / "review-findings").iterdir()), tmp_path / ".apipe" / "runs" / "s1.jsonl"]
    before = [f.read_bytes() for f in files]
    first = run(capsys, tmp_path, "export", "--format", "json")
    shutil.rmtree(tmp_path / ".apipe" / "artifacts" / "analytics")
    assert analytics_main(["refresh", "--repo", str(tmp_path)]) == 0
    capsys.readouterr()
    second = run(capsys, tmp_path, "export", "--format", "json")
    assert (first["events"], first["links"]) == (second["events"], second["links"])
    assert [f.read_bytes() for f in files] == before


def test_fifty_thousand_events_refresh_and_answer_in_time(tmp_path, capsys):
    from test_analytics_controller import old_database

    db = tmp_path / ".apipe" / "artifacts" / "pipeline-v2" / "controller.db"
    db.parent.mkdir(parents=True)
    old_database(db, [{"event_type": "CI_NOTIFICATION_PROCESSED", "feature_id": f"f{n % 500}",
                       "occurred_at": "2026-12-01T00:00:00Z", "details": {"ci_state": "FAILED"}}
                      for n in range(50_000)])
    took = {}
    for command in (["refresh"], ["stations"], ["patterns", "--until", "2026-12-20"], ["trace", "f1"]):
        start = time.monotonic()
        assert analytics_main([*command, "--repo", str(tmp_path)]) == 0
        took[command[0]] = time.monotonic() - start
        capsys.readouterr()
    print({k: round(v, 1) for k, v in took.items()})
    assert max(took.values()) < 60, took  # docs/analytics.md states the measured times


def test_the_cli_has_one_entry(tmp_path, capsys):
    assert cli.main(["analytics", "stations", "--repo", str(tmp_path)]) == 0
    assert "no data yet" in capsys.readouterr().out
