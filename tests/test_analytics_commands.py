"""stations, patterns, list, show, trace, export and refresh of `apipe analytics` (#831)."""
from __future__ import annotations

import contextlib
import csv
import io
import json
import shlex
import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from agentic_pipeline import cli, run_trace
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
        {"event_type": "MILESTONE_LEASE_ACQUIRED", "milestone_id": "M1", "lease_id": "l1"},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
        {"event_type": "REQUEST_MILESTONE_VERIFICATION", "milestone_id": "M1", "lease_id": "l1"},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
        {"event_type": "CI_NOTIFICATION_PROCESSED", "details": {"ci_state": "FAILED"}},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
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


def duplicate(repo: Path, of: str, pr: int = 1, day: int = 10) -> None:
    """A recovered row that says it may repeat a posted finding (#830); no committed row does today."""
    _jsonl(repo / "data" / "review-findings" / "recovered.jsonl",
           [{"id": f"{pr}.sabc.1", "pr": pr, "head": "c" * 40, "reviewed_on": f"2026-12-{day:02d}", "url": "",
             "verdict": None, "severity": "blocking", "text": "again", "refs": ["src/a.py:1"], "maybe_posted_as": of,
             "structured": {"id": "F1", "severity": "blocking", "class": "fail-open", "escaped_from": "worker",
                            "found_at": "qa-review", "disposition": "sent-back", "summary": "again",
                            "evidence": ["src/a.py:1"]}}])


def test_every_count_opens_to_exactly_that_many_cases(tmp_path, capsys):
    mixed(tmp_path)
    duplicate(tmp_path, "235.1.1", pr=235, day=1)
    seen = 0
    for command in (["stations"], ["stations", "--since", "2026-11-15", "--until", "2026-12-20"],
                    ["stations", "--since", "2030-01-01"], ["list"], ["list", "--since", "2026-12-01"],
                    ["list", "--kind", "finding", "--distinct", "unit", "--until", "2026-11-15"],
                    ["export", "--format", "json", "--since", "2026-11-15", "--until", "2026-12-20"],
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
    old_database(db, [{"event_type": "CI_NOTIFICATION_PROCESSED", "feature_id": f"f{n % 500}",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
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


def test_files_are_counted_by_their_exact_path_and_partial_paths_apart(tmp_path, capsys):
    dataset(tmp_path, [1, 2, 3, 4])
    raw = tmp_path / "data" / "review-findings" / "raw.jsonl"
    rows = [json.loads(line) for line in raw.read_text(encoding="utf-8").splitlines()]
    for row, ref in zip(rows, ["src/a.py:1", "vendor/src/a.py:2", "a.py:3", "README.md"], strict=True):
        row["refs"] = [ref]
    _jsonl(raw, rows)
    for name in ("vendor/src/a.py", "README.md"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x", encoding="utf-8")
    args = ("patterns", "--until", "2026-12-20")
    (pattern,) = run(capsys, tmp_path, *args)["patterns"]
    # src/a.py is not there and another record ends a longer path with it, so it may be that one
    assert [(f["file"], f["count"]) for f in pattern["files"]] == [("README.md", 1), ("vendor/src/a.py", 1)]
    apart = pattern["files_not_in_full"]
    assert (apart["paths"], apart["count"]) == (["a.py", "src/a.py"], 2)
    for number in (*pattern["files"], apart):
        assert len(opened(capsys, number)["cases"]) == number["count"]
    assert analytics_main([*args, "--repo", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert "paths not known in full, counted apart from the files: a.py, src/a.py; 2 events" in text


def test_the_cli_has_one_entry(tmp_path, capsys):
    assert cli.main(["analytics", "stations", "--repo", str(tmp_path)]) == 0
    assert "no data yet" in capsys.readouterr().out


def test_every_place_that_blames_a_station_says_who_placed_the_blame(tmp_path, capsys):
    dataset(tmp_path, [1, 2, 3])
    _jsonl(tmp_path / "data" / "review-findings" / "manual.jsonl",
           [{"id": "manual.1", "pr": 4, "severity": "blocking", "text": "main went red", "refs": []}])
    labels = tmp_path / "data" / "review-findings" / "labels.jsonl"
    with labels.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"id": "manual.1", "class": "integration-regression", "escaped_from": "worker",
                                 "found_at": "ci", "disposition": "sent-back", "rationale": "r"}) + "\n")
    worker = next(s for s in run(capsys, tmp_path, "stations")["stations"] if s["station"] == "worker")
    assert {who: c["count"] for who, c in worker["escaped_by_attribution"].items()} == {"person": 1, "reviewer": 3}
    assert worker["blamed"]["count"] == 4
    pattern = run(capsys, tmp_path, "patterns", "--until", "2026-12-20")["patterns"][0]
    assert {who: c["count"] for who, c in pattern["attribution"].items()} == {"reviewer": 3}
    for command, expected in (("stations", "blame placed by: person 1, reviewer 3"),
                              ("patterns", "blame placed by: reviewer 3")):
        assert analytics_main([command, "--until", "2026-12-20", "--repo", str(tmp_path)]) == 0
        text = capsys.readouterr().out
        assert expected in text if command == "patterns" else "blame placed by: " in text
    assert analytics_main(["show", "finding:1.1.1", "--repo", str(tmp_path)]) == 0
    assert "blame placed by: a reviewer" in capsys.readouterr().out


def test_an_unlabelled_finding_is_not_lost_from_stations(tmp_path, capsys):
    dataset(tmp_path, [1])
    (tmp_path / "data" / "review-findings" / "labels.jsonl").write_text("", encoding="utf-8")
    unknown = next(s for s in run(capsys, tmp_path, "stations")["stations"] if s["station"] == "unknown")
    assert unknown["blamed"]["count"] == 1 and unknown["escaped"]["count"] == 0
    assert analytics_main(["stations", "--repo", str(tmp_path)]) == 0
    assert "unknown: entered -, passed -, sent back - (-, n=-), found here 0, blamed 1" in capsys.readouterr().out


def test_findings_without_a_time_are_in_no_window_and_are_said_so(tmp_path, capsys):
    dataset(tmp_path, [1])
    _jsonl(tmp_path / "data" / "review-findings" / "manual.jsonl",
           [{"id": "manual.1", "pr": 4, "severity": "blocking", "text": "main went red", "refs": []}])
    report = run(capsys, tmp_path, "patterns", "--until", "2026-12-20")
    assert report["without_time"]["count"] == 1
    words = shlex.split(report["without_time"]["list"])
    assert analytics_main([*words[2:], "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["cases"][0]["id"] == "finding:manual.1"


def test_later_and_recovered_files_are_read_and_share_the_pull_request_as_sample(tmp_path, capsys):
    dataset(tmp_path, [1])
    structured = {"id": "F1", "severity": "advisory", "class": "fail-open", "escaped_from": "worker",
                  "found_at": "qa-review", "disposition": "follow-up", "summary": "recovered", "evidence": ["b.py:2"]}
    _jsonl(tmp_path / "data" / "review-findings" / "later.jsonl",
           [{"id": "1.2.1", "pr": 1, "severity": "advisory", "text": "later", "refs": [], "verdict": None, "url": ""}])
    _jsonl(tmp_path / "data" / "review-findings" / "recovered.jsonl",
           [{"id": "1.sabc.1", "pr": 1, "head": "c" * 40, "reviewed_on": "2026-12-11", "url": "", "verdict": None,
             "severity": "advisory", "text": "recovered", "refs": ["b.py:2"], "structured": structured}])
    _jsonl(tmp_path / "data" / "review-findings" / "recovered-unmapped.jsonl",
           [{"head": "d" * 40, "reviewed_on": "2026-12-11", "findings": 4}])
    report = run(capsys, tmp_path, "list", "--kind", "finding")
    cases = {c["id"]: c for c in report["cases"]}
    assert set(cases) == {"finding:1.1.1", "finding:1.2.1", "finding:1.sabc.1"}
    assert {c["unit"] for c in cases.values()} == {"pr:o/r#1"}
    recovered = cases["finding:1.sabc.1"]
    assert recovered["commit"] == "c" * 40 and recovered["at"].startswith("2026-12-11")
    assert recovered["attribution"] == "reviewer"
    (source,) = [s for s in report["sources"] if s["name"] == "findings"]
    assert source["skipped"]["findings of reviews that have no pull request (recovered-unmapped.jsonl)"] == 4


def test_a_finding_of_the_dataset_shows_what_happened_after_its_review(tmp_path, capsys):
    dataset(tmp_path, [1])
    verdicts = tmp_path / "data" / "review-findings" / "verdicts.jsonl"
    with verdicts.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"id": "1.2", "pr": 1, "ordinal": 2, "head": "fff123def456", "verdict": "APPROVE",
                                 "url": "", "created_at": "2026-12-11T00:00:00Z"}) + "\n")
    after = run(capsys, tmp_path, "trace", "finding:1.1.1")["after"]
    assert [(n["link"], n["event"]["id"]) for n in after] == [("followed-by", "review:1.2")]


def test_a_long_chain_of_reviews_is_traced_without_recursion(tmp_path, capsys):
    directory = tmp_path / "data" / "review-findings"
    _jsonl(directory / "verdicts.jsonl", [
        {"id": f"1.{n}", "pr": 1, "ordinal": n, "head": "abc123def456", "verdict": "APPROVE", "url": "",
         "created_at": f"2026-12-01T{n // 3600:02d}:{n // 60 % 60:02d}:{n % 60:02d}Z"} for n in range(1, 2001)])
    report = run(capsys, tmp_path, "trace", "review:1.1", "--limit", "5")
    assert len(report["after"]) == 5 and report["cut"] == 1994
    assert run(capsys, tmp_path, "trace", "PR#1", "--limit", "5")["cut"] == 1995


def test_json_stays_json_when_there_is_nothing_and_a_wrong_repo_is_refused(tmp_path, capsys):
    for command in (["show", "finding:x"], ["trace", "7"], ["trace", "finding:x"]):
        report = run(capsys, tmp_path, *command)
        assert report["found"] is False and report["version"] == 1
    missing = tmp_path / "typo"
    assert analytics_main(["stations", "--repo", str(missing)]) == 2
    assert not missing.exists()


def test_a_key_that_starts_with_a_dash_still_opens(tmp_path, capsys):
    runs = tmp_path / ".apipe" / "runs"
    _jsonl(runs / "s1.jsonl", [{"ts": "2026-12-01T00:00:00Z", "event": "guard_refusal", "actor": "main",
                                "rule_id": "--odd rule"}])
    report = run(capsys, tmp_path, "patterns", "--until", "2026-12-20")
    (below,) = report["not_enough_evidence"]
    words = shlex.split(below["events"]["list"])
    assert analytics_main([*words[2:], "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 1


def test_the_text_of_patterns_prints_the_command_of_every_number(tmp_path, capsys):
    dataset(tmp_path, [1, 2, 3], day=12)
    earlier = tmp_path / "earlier"
    dataset(earlier, [4], day=1)
    for name in ("verdicts", "raw", "labels"):
        path = tmp_path / "data" / "review-findings" / f"{name}.jsonl"
        path.write_bytes(path.read_bytes() + (earlier / "data" / "review-findings" / f"{name}.jsonl").read_bytes())
    args = ("patterns", "--until", "2026-12-20", "--days", "10")
    (pattern,) = run(capsys, tmp_path, *args)["patterns"]
    assert pattern["previous"]["count"] == 1
    assert analytics_main([*args, "--repo", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    for number in (pattern["units"], pattern["events"], pattern["previous"], pattern["share"]["n"]):
        assert number["list"] in text


def test_unlabelled_findings_are_counted_apart_and_are_no_pattern(tmp_path, capsys):
    dataset(tmp_path, [1, 2, 3])
    (tmp_path / "data" / "review-findings" / "labels.jsonl").write_text("", encoding="utf-8")
    report = run(capsys, tmp_path, "patterns", "--until", "2026-12-20")
    assert report["patterns"] == [] == report["not_enough_evidence"]
    assert report["without_label"]["unlabelled"]["count"] == 3
    for count in counts(report["without_label"]):
        assert analytics_main([*shlex.split(count["list"])[2:], "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["total"] == count["count"]
    assert analytics_main(["patterns", "--until", "2026-12-20", "--repo", str(tmp_path)]) == 0
    assert "3 findings in the window are unlabelled and in no pattern: apipe analytics list" in capsys.readouterr().out


def test_what_no_source_records_is_not_shown_as_zero(tmp_path, capsys):
    dataset(tmp_path, [1])
    rows = {s["station"]: s for s in run(capsys, tmp_path, "stations")["stations"]}
    assert {"entered", "repairs", "stops", "interventions"} <= set(rows["worker"]["not_recorded"])
    assert "entered" not in rows["qa-review"]["not_recorded"], "the dataset records the reviews"
    assert rows["worker"]["blamed_by_attribution"]["reviewer"]["count"] == 1
    assert analytics_main(["stations", "--repo", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert "worker: entered -, passed -, sent back -" in text and "it is not a zero" in text
    assert "blamed, blame placed by: reviewer 1" in text


def test_a_grouped_list_shows_the_evidence_of_each_case(tmp_path, capsys):
    dataset(tmp_path, [1])
    assert analytics_main(["list", "--kind", "finding", "--distinct", "unit", "--repo", str(tmp_path)]) == 0
    assert "evidence: https://github.com/o/r/pull/1" in capsys.readouterr().out


def opened(capsys, count: dict, **stand_for) -> dict:
    words = [stand_for.get(w.strip("<>"), w) if w.startswith("<") else w for w in shlex.split(count["list"])]
    assert analytics_main([*words[2:], "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total"] == count["count"], count["list"]
    return report


def test_an_empty_window_says_so_and_how_to_see_the_data(tmp_path, capsys):
    dataset(tmp_path, [1, 2, 3])  # reviews and findings of 10 December
    late = ["--since", "2027-03-01"]
    for command in (["patterns", "--until", "2027-04-01"], ["stations", *late], ["list", *late], ["export", *late],
                    ["trace", "PR#1", *late], ["trace", "review:1.1", "--until", "2026-01-01"]):
        assert analytics_main([*command, "--repo", str(tmp_path)]) == 0, command
        captured = capsys.readouterr()
        said = captured.out + captured.err
        assert "outside the window" in said or "outside it" in said, command
        assert "patterns: 0" not in said and "0 cases\n" not in said and "worker:" not in said, command
    assert analytics_main(["patterns", "--until", "2027-04-01", "--repo", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert "the window is empty, the data is not" in text and "newest of 2026-12-10" in text
    assert "`--since 2026-12-10 --until 2026-12-10` shows them" in text

    window = run(capsys, tmp_path, "patterns", "--until", "2027-04-01")["window"]
    assert window["empty"] is True and window["newest"].startswith("2026-12-10")
    assert window["outside"]["count"] == 3, "three findings; a passed or other kind is no case of patterns"
    opened(capsys, window["outside"])
    shown = run(capsys, tmp_path, "patterns", "--since", "2026-12-10", "--until", "2026-12-10")
    assert len(shown["patterns"]) == 1 and shown["window"]["outside"]["count"] == 0


def test_a_window_with_cases_says_the_newest_and_how_many_are_outside(tmp_path, capsys):
    dataset(tmp_path, [1, 2], day=1)
    earlier = tmp_path / "later"
    dataset(earlier, [3], day=20)
    for name in ("verdicts", "raw", "labels"):
        path = tmp_path / "data" / "review-findings" / f"{name}.jsonl"
        path.write_bytes(path.read_bytes() + (earlier / "data" / "review-findings" / f"{name}.jsonl").read_bytes())
    window = run(capsys, tmp_path, "list", "--kind", "finding", "--until", "2026-12-05")["window"]
    assert window["empty"] is False and window["newest"].startswith("2026-12-20") and window["outside"]["count"] == 1
    assert opened(capsys, window["outside"])["cases"][0]["id"] == "finding:3.1.1"
    assert analytics_main(["stations", "--until", "2026-12-05", "--repo", str(tmp_path)]) == 0
    assert "newest case 2026-12-20; 2 cases are outside the window: apipe analytics list" in capsys.readouterr().out


def test_a_possible_duplicate_is_counted_apart_and_can_be_listed(tmp_path, capsys):
    dataset(tmp_path, [1, 2])
    duplicate(tmp_path, "1.1.1", pr=9)  # a third PR, which would make a pattern if it counted
    report = run(capsys, tmp_path, "patterns", "--until", "2026-12-20")
    assert report["patterns"] == [] and report["not_enough_evidence"][0]["units"]["count"] == 2
    assert report["possible_duplicates"]["count"] == 1
    (case,) = opened(capsys, report["possible_duplicates"])["cases"]
    assert (case["id"], case["duplicate_of"]) == ("finding:9.sabc.1", "finding:1.1.1")
    stations = run(capsys, tmp_path, "stations")
    worker = next(s for s in stations["stations"] if s["station"] == "worker")
    assert worker["blamed"]["count"] == 2 and stations["possible_duplicates"]["count"] == 1
    listed = run(capsys, tmp_path, "list", "--kind", "finding")
    assert listed["total"] == 2 and listed["possible_duplicates"]["count"] == 1
    for command in (["stations"], ["patterns", "--until", "2026-12-20"], ["list"], ["export"]):
        assert analytics_main([*command, "--repo", str(tmp_path)]) == 0
        captured = capsys.readouterr()
        assert "possible duplicates: 1" in captured.out + captured.err, command
    assert analytics_main(["show", "finding:9.sabc.1", "--repo", str(tmp_path)]) == 0
    assert "counted apart" in capsys.readouterr().out


def test_a_database_elsewhere_and_a_home_directory_are_not_printed(tmp_path, capsys, monkeypatch):
    from test_analytics_controller import old_database

    home = tmp_path / "home" / "somebody"
    repo = home / "work" / "repo"
    repo.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    db = old_database(home / "kept.db", [
        {"event_type": "REVIEW_APPROVED", "details": {"reviewer": "Somebody Real"}},
        {"event_type": "REVIEW_APPROVED", "details": {"reviewer": "qa-judge"}},
        {"event_type": "CI_NOTIFICATION_PROCESSED", "details": {"ci_state": "FAILED"}},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    ])
    args = ["--repo", str(repo), "--db", str(db)]
    out = ""
    for command in (["stations"], ["patterns", "--until", "2026-12-20"], ["list"], ["show", "journal:evt-1"],
                    ["trace", "f1"], ["export"], ["export", "--format", "json"], ["refresh"]):
        for form in ([], ["--json"]):
            assert analytics_main([*command, *form, *args]) == 0
            captured = capsys.readouterr()
            out += captured.out + captured.err
    assert "somebody" not in out.lower().replace("\\\\", "/"), "neither the home directory nor the reviewer"
    assert "kept.db: journal_events seq 1" in out and "--db '<db>'" in out and "--repo '<repo>'" in out
    assert "REVIEW_APPROVED by a person" in out and "REVIEW_APPROVED by qa-judge" in out
    assert analytics_main(["stations", "--json", *args]) == 0
    count = next(counts(json.loads(capsys.readouterr().out)["stations"]))
    opened(capsys, count, repo=str(repo), db=str(db))


def test_no_output_carries_a_session_run_reservation_or_lease_id(tmp_path, capsys):
    from test_analytics_controller import old_database

    session = "0f9c2d4e-1111-4222-8333-444455556666"
    ids = {"session": session, "run": "exec-77771111-2222-4333-8444-555566667777",
           "lease": "lease-88881111-2222-4333-8444-555566667777",
           "reservation": "vres-99991111-2222-4333-8444-555566667777"}
    db = old_database(_default_db(tmp_path), [
        {"event_type": "MILESTONE_LEASE_ACQUIRED", "milestone_id": "M1", "lease_id": ids["lease"],  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
         "run_id": ids["run"]},
        {"event_type": "RUN_TRACE_NOTE", "details": {"kind": "intervention", "station": "worker",
                                                     "reason": f"released {ids['lease']} of {session} by hand"}},
    ])
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE verification_runs (reservation_id, feature_id, milestone_id)")
        conn.execute("INSERT INTO verification_runs VALUES (?, 'f1', 'M1')", (ids["reservation"],))
        conn.commit()
    _jsonl(tmp_path / ".apipe" / "runs" / f"{session}.jsonl",
           [{"ts": "2026-12-01T00:00:00Z", "event": "guard_refusal", "actor": "main", "rule_id": "G-P"}])
    listed = run(capsys, tmp_path, "list")["cases"]
    out = ""
    commands = [["stations"], ["patterns", "--until", "2026-12-20"], ["list"], ["trace", "f1"], ["export"],
                ["export", "--format", "json"], ["refresh"]]
    commands += [["show", case["id"]] for case in listed] + [["trace", case["id"]] for case in listed]
    for command in commands:
        for form in ([], ["--json"]):
            assert analytics_main([*command, *form, "--repo", str(tmp_path)]) == 0, command
            captured = capsys.readouterr()
            out += captured.out + captured.err
    for kind, value in ids.items():
        assert value not in out and value.split("-", 1)[1] not in out, kind
    assert ".apipe/runs: file 1 of 1 in name order, line 1" in out, "show names the file and the line"
    assert "journal_events seq 1" in out and "verification_runs row 1" in out
    assert [c["id"] for c in run(capsys, tmp_path, "list")["cases"]] == [c["id"] for c in listed]


def test_an_unreadable_source_is_named_and_its_columns_are_not_zero(tmp_path, capsys):
    db = tmp_path / ".apipe" / "artifacts" / "pipeline-v2" / "controller.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"x" * 200)
    _jsonl(tmp_path / ".apipe" / "runs" / "s1.jsonl",
           [{"ts": "2026-12-01T00:00:00Z", "event": "guard_refusal", "actor": "main", "rule_id": "G-P"}])
    report = run(capsys, tmp_path, "stations")
    assert {s["name"]: s["status"] for s in report["sources"]} == {
        "findings": "missing", "controller": "unreadable", "ledger": "ok"}
    for row in report["stations"]:
        assert {"found_here", "blamed", "escaped", "repairs", "interventions"} <= set(row["not_recorded"])
    assert analytics_main(["stations", "--repo", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert "controller: unreadable" in text and "found here -, blamed -, escaped -, repairs -" in text


def _default_db(repo: Path) -> Path:
    db = repo / ".apipe" / "artifacts" / "pipeline-v2" / "controller.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    return db


def _three_forms(capsys, repo: Path) -> tuple[dict, str, str]:
    """(stations of --json by name, the text of stations, what the CSV export says beside the data)."""
    rows = {s["station"]: s for s in run(capsys, repo, "stations")["stations"]}
    assert analytics_main(["stations", "--repo", str(repo)]) == 0
    text = capsys.readouterr().out
    assert analytics_main(["export", "--repo", str(repo)]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("id,at,source,")
    return rows, text, captured.err


def _line_of(text: str, station: str) -> str:
    return next(line for line in text.splitlines() if line.startswith(f"{station}: "))


@pytest.mark.parametrize("kind", ["zero bytes", "another program"])
def test_a_database_without_a_journal_shows_no_zero(tmp_path, capsys, kind):
    dataset(tmp_path, [1])
    db = _default_db(tmp_path)
    if kind == "zero bytes":
        db.write_bytes(b"")
    else:
        with contextlib.closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE notes (body TEXT)")
            conn.commit()
    rows, text, beside = _three_forms(capsys, tmp_path)
    assert {"entered", "repairs", "stops", "interventions"} <= set(rows["worker"]["not_recorded"])
    assert "repairs -, stops -, interventions -" in _line_of(text, "worker")
    assert "source controller: partial" in beside and "the table journal_events is absent" in beside


def test_a_journal_without_the_refusals_table_shows_no_stops_of_zero(tmp_path, capsys):
    from test_analytics_controller import old_database

    old_database(_default_db(tmp_path), [{"event_type": "FEATURE_CREATED"}])
    rows, text, beside = _three_forms(capsys, tmp_path)
    worker = rows["worker"]
    assert "stops" in worker["not_recorded"] and "repairs" not in worker["not_recorded"]
    assert "repairs 0, stops -, interventions 0" in _line_of(text, "worker")
    assert "the table refusals is absent" in beside


def test_a_dataset_without_a_readable_line_shows_no_zero(tmp_path, capsys):
    directory = tmp_path / "data" / "review-findings"
    directory.mkdir(parents=True)
    for name in ("verdicts", "raw", "labels"):
        (directory / f"{name}.jsonl").write_text("{broken\n", encoding="utf-8")
    (directory / "manual.jsonl").write_text("", encoding="utf-8")
    _jsonl(tmp_path / ".apipe" / "runs" / "s1.jsonl",
           [{"ts": "2026-12-01T00:00:00Z", "event": "guard_refusal", "actor": "main", "rule_id": "G-P"}])
    rows, text, beside = _three_forms(capsys, tmp_path)
    for station in ("worker", "qa-review"):
        assert {"entered", "found_here", "blamed", "escaped"} <= set(rows[station]["not_recorded"])
        assert "found here -, blamed -, escaped -" in _line_of(text, station)
    assert "stops" not in rows["gate"]["not_recorded"] and "stops 1" in _line_of(text, "gate")
    assert "source findings: partial" in beside and "not a JSON object" in beside


def test_sources_that_were_read_and_are_empty_show_zero(tmp_path, capsys):
    from test_analytics_controller import old_database

    directory = tmp_path / "data" / "review-findings"
    directory.mkdir(parents=True)
    for name in ("verdicts", "raw", "labels"):
        (directory / f"{name}.jsonl").write_text("", encoding="utf-8")
    db = old_database(_default_db(tmp_path), [])
    with contextlib.closing(sqlite3.connect(db)) as conn:
        for table in ("refusals (refusal_id)", "failure_attempts (attempt_id)", "spec_verifications (feature_id)",
                      "verification_runs (reservation_id)", "features (feature_id)"):
            conn.execute(f"CREATE TABLE {table}")
        conn.commit()
    _jsonl(tmp_path / ".apipe" / "runs" / "s1.jsonl",
           [{"ts": "2026-12-01T00:00:00Z", "event": "guard_refusal", "actor": "main", "rule_id": "G-P"}])
    rows, text, beside = _three_forms(capsys, tmp_path)
    assert rows["worker"]["not_recorded"] == []
    assert rows["worker"]["blamed"]["count"] == 0
    assert "entered 0, passed 0, sent back 0 (-, n=0), found here 0, blamed 0, escaped 0, repairs 0, stops 0, " \
           "interventions 0" in _line_of(text, "worker")
    assert "source " not in beside


def test_new_names_what_the_last_mark_did_not_hold_and_unfired_codes_are_listed(tmp_path, capsys):
    dataset(tmp_path, [1, 2, 3])
    args = ("patterns", "--until", "2026-12-20")
    run(capsys, tmp_path, *args, "--mark-seen")
    db = tmp_path / ".apipe" / "artifacts" / "pipeline-v2" / "controller.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE refusals (refusal_id INTEGER PRIMARY KEY, occurred_at TEXT, code TEXT, method TEXT,"
                 " field_path TEXT, category TEXT, feature_id TEXT)")
    code = run_trace.defined_refusal_codes()[0]
    conn.executemany("INSERT INTO refusals VALUES (?, '2026-12-01T00:00:00Z', ?, 'm', '$', 'c', ?)",
                     [(n, code, f"f{n}") for n in range(1, 4)])
    conn.commit()
    conn.close()
    report = run(capsys, tmp_path, *args)
    assert {p["key"]: p["new"] for p in report["patterns"]} == {"fail-open": False, code: True}
    never = report["never_fired"]["refusal_codes"]
    assert code not in never["codes"] and len(never["codes"]) == never["defined"] - 1
    assert (tmp_path / ".apipe" / "artifacts" / ".gitignore").read_text(encoding="utf-8") == "*\n", "git-ignored"


def _full_journal(repo: Path, rows: list) -> Path:
    """A database with every table the columns need."""
    from test_analytics_controller import old_database

    db = old_database(_default_db(repo), rows)
    with contextlib.closing(sqlite3.connect(db)) as conn:
        for table in ("refusals (refusal_id, occurred_at, code, method, field_path, category, feature_id)",
                      "failure_attempts (attempt_id)", "spec_verifications (feature_id)",
                      "verification_runs (reservation_id)", "features (feature_id)"):
            conn.execute(f"CREATE TABLE {table}")
        conn.commit()
    return db


_LEDGER_ROW = {"ts": "2026-12-01T00:00:00Z", "event": "guard_refusal", "actor": "main", "rule_id": "G-P"}


def _beside_rows(repo: Path, raw: str, other: str) -> None:
    """``raw.jsonl`` absent or without a readable line, beside a row in an optional file."""
    directory = repo / "data" / "review-findings"
    _jsonl(directory / "verdicts.jsonl", [])
    _jsonl(directory / "labels.jsonl", [])
    if raw == "unreadable":
        (directory / "raw.jsonl").write_text("{broken\n", encoding="utf-8")
    _jsonl(directory / f"{other}.jsonl",
           [{"id": f"{other}.1", "pr": 1, "severity": "blocking", "text": "t", "refs": [], "url": ""}])


def _journal_beside_unreadable_dataset(repo: Path) -> None:
    _full_journal(repo, [{"event_type": "FEATURE_CREATED"}])
    directory = repo / "data" / "review-findings"
    directory.mkdir(parents=True)
    for name in ("verdicts", "raw", "labels"):
        (directory / f"{name}.jsonl").write_text("{broken\n", encoding="utf-8")


def _skipped_journal_row(repo: Path) -> None:
    db = _full_journal(repo, [{"event_type": "FEATURE_CREATED"}, {"event_type": "REPAIR_RECORDED"}])
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE journal_events SET details_json = '[' WHERE seq = 2")
        conn.commit()


def _missing_named_beside_a_healthy_one(repo: Path) -> list[str]:
    db = _full_journal(repo, [{"event_type": "FEATURE_CREATED"}])
    return ["--db", str(db), "--db", str(repo / "typo.db")]


def _second_without_a_table(repo: Path) -> list[str]:
    from test_analytics_controller import old_database

    db = _full_journal(repo, [{"event_type": "FEATURE_CREATED"}])
    return ["--db", str(db), "--db", str(old_database(repo / "old.db", []))]


def _ledger_with_a_bad_line(repo: Path) -> None:
    runs = repo / ".apipe" / "runs"
    runs.mkdir(parents=True)
    (runs / "s1.jsonl").write_text(json.dumps({**_LEDGER_ROW, "event": "PostToolUse", "misuse": ["poll"]})
                                   + "\ngarbage\n", encoding="utf-8")


_WORKER_FOUND = ["found_here", "blamed", "escaped"]


@pytest.mark.parametrize(("build", "station", "unknown"), [
    pytest.param(lambda r: _beside_rows(r, "absent", "later"), "worker", _WORKER_FOUND, id="raw absent, later"),
    pytest.param(lambda r: _beside_rows(r, "absent", "manual"), "worker", _WORKER_FOUND, id="raw absent, manual"),
    pytest.param(lambda r: _beside_rows(r, "absent", "recovered"), "worker", _WORKER_FOUND,
                 id="raw absent, recovered"),
    pytest.param(lambda r: _beside_rows(r, "unreadable", "later"), "worker", _WORKER_FOUND,
                 id="raw unreadable, later"),
    pytest.param(_journal_beside_unreadable_dataset, "worker", _WORKER_FOUND, id="dataset unreadable, journal"),
    pytest.param(_skipped_journal_row, "worker", ["repairs", "interventions", "blamed", "escaped", "entered"],
                 id="skipped journal row"),
    pytest.param(_missing_named_beside_a_healthy_one, "worker", ["repairs", "stops", "blamed"],
                 id="a named database is missing"),
    pytest.param(_second_without_a_table, "worker", ["stops", "sent_back", "entered"],
                 id="a second database lacks tables"),
    pytest.param(_ledger_with_a_bad_line, "gate", ["stops"], id="ledger line not read"),
])
def test_a_zero_is_unknown_when_a_source_was_not_read_in_full(tmp_path, capsys, build, station, unknown):
    args = build(tmp_path) or []
    report = run(capsys, tmp_path, "stations", *args)
    row = next(s for s in report["stations"] if s["station"] == station)
    assert set(unknown) <= set(row["not_recorded"])
    assert all(row[name]["count"] == 0 for name in unknown)
    if "sent_back" in unknown:
        assert row["sent_back_rate"]["share"] is None
    assert any(s["status"] != "ok" for s in report["sources"]), "and the source is named"
    assert analytics_main(["stations", *args, "--repo", str(tmp_path)]) == 0
    line = _line_of(capsys.readouterr().out, station)
    for name in unknown:
        assert f"{name.replace('_', ' ')} -" in line
    assert "0%" not in line or "sent_back" not in unknown


def test_a_count_above_zero_is_shown_although_its_source_was_read_in_part(tmp_path, capsys):
    dataset(tmp_path, [1])
    with (tmp_path / "data" / "review-findings" / "raw.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("{broken\n")
    report = run(capsys, tmp_path, "stations")
    worker = next(s for s in report["stations"] if s["station"] == "worker")
    assert worker["blamed"]["count"] == 1 and "blamed" not in worker["not_recorded"]
    assert next(s for s in report["sources"] if s["name"] == "findings")["status"] == "partial"


@pytest.mark.parametrize("unreadable", ["dataset", "nothing"])
def test_no_pattern_is_not_zero_patterns_when_a_source_was_not_read(tmp_path, capsys, unreadable):
    directory = tmp_path / "data" / "review-findings"
    directory.mkdir(parents=True)
    for name in ("verdicts", "raw", "labels"):
        (directory / f"{name}.jsonl").write_text("{broken\n" if unreadable == "dataset" else "", encoding="utf-8")
    _jsonl(tmp_path / ".apipe" / "runs" / "s1.jsonl", [_LEDGER_ROW])
    args = ("patterns", "--until", "2026-12-20")
    report = run(capsys, tmp_path, *args)
    assert report["patterns"] == []
    assert report["not_recorded"] == (["patterns"] if unreadable == "dataset" else [])
    assert analytics_main([*args, "--repo", str(tmp_path)]) == 0
    assert f"patterns: {'-' if unreadable == 'dataset' else 0}\n" in capsys.readouterr().out


def test_a_skipped_journal_row_leaves_no_refusal_code_never_fired(tmp_path, capsys):
    _skipped_journal_row(tmp_path)
    never = run(capsys, tmp_path, "patterns", "--until", "2026-12-20")["never_fired"]["refusal_codes"]
    assert never["codes"] is None and never["note"] == "a controller record was not read in full"


_SESSIONS = ("0f9c2d4e-1111-4222-8333-444455556666", "1a2b3c4d-5555-4666-8777-888899990000")  # g0:allow:secrets docs/analytics.md made-up session ids the output must not show


def test_an_id_in_a_path_or_in_dataset_text_is_not_printed(tmp_path, capsys):
    first, second = _SESSIONS
    dataset(tmp_path, [1, 2, 3])
    directory = tmp_path / "data" / "review-findings"
    raw = [json.loads(ln) for ln in (directory / "raw.jsonl").read_text(encoding="utf-8").splitlines()]
    for number, row in enumerate(raw):
        session = _SESSIONS[number % 2]
        row["refs"] = [f".apipe/scratch/{session}/note.md:3", f"logs/run_{session}.txt"]
        row["text"] = "x" * 280 + f" session_{session}"  # the cut falls inside the id
        row["severity"] = session
        row["url"] = f"https://github.com/o/r/pull/{row['pr']}#{session}"
    raw[0]["text"] = f"left by {first.upper()}"
    _jsonl(directory / "raw.jsonl", raw)
    _jsonl(tmp_path / ".apipe" / "runs" / "s1.jsonl", [
        {"ts": "2026-12-01T00:00:00Z", "event": "PostToolUse", "actor": "main", "tool": "Write",
         "path": str(tmp_path / ".apipe" / "scratch" / session / "note.md"), "misuse": [f"poll-{session}"]}
        for session in _SESSIONS])
    listed = run(capsys, tmp_path, "list")["cases"]
    commands = [["stations"], ["patterns", "--until", "2026-12-20"], ["list"], ["export"],
                ["export", "--format", "json"], ["trace", "PR#1"], ["trace", ".apipe/scratch/<id>/note.md"]]
    commands += [["show", case["id"]] for case in listed] + [["trace", case["id"]] for case in listed]
    out = ""
    for command in commands:
        for form in ([], ["--json"]):
            assert analytics_main([*command, *form, "--repo", str(tmp_path)]) == 0, command
            captured = capsys.readouterr()
            out += captured.out + captured.err
    for session in _SESSIONS:
        assert session[:13] not in out.lower(), "not the id and not the start of one"
    assert ".apipe/scratch/<id>/note.md" in out and "logs/run_<id>.txt" in out, "the path keeps its shape"
    edits = [c for c in listed if c["kind"] == "edit"]
    assert [c["files"] for c in edits] == [[".apipe/scratch/<id>/note.md"]] * 2 and edits[0]["id"] != edits[1]["id"]
    shown = run(capsys, tmp_path, "show", edits[1]["id"])["event"]
    assert shown["evidence"] == ".apipe/runs: file 1 of 1 in name order, line 2"
    # two session folders are not counted as one file: a path with an id is apart, under its shape
    (pattern,) = [p for p in run(capsys, tmp_path, "patterns", "--until", "2026-12-20")["patterns"]
                  if p["key"] == "fail-open"]
    assert pattern["files"] == []
    apart = pattern["files_not_in_full"]
    assert apart["paths"] == [".apipe/scratch/<id>/note.md", "logs/run_<id>.txt"] and apart["count"] == 3
    assert len(opened(capsys, apart)["cases"]) == 3
