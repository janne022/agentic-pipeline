"""The review findings dataset and activity ledger readers (#831)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from agentic_pipeline.analytics import events, readers

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "data" / "review-findings"


def _jsonl(path: Path, rows: list, raw: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows) + raw, encoding="utf-8")


def test_the_committed_dataset_is_read_without_loss(tmp_path):
    copy = tmp_path / "data"
    shutil.copytree(DATASET, copy)
    before = {p.name: p.read_bytes() for p in copy.iterdir()}
    result = readers.FindingsReader(copy).read()
    def rows(name: str) -> list[dict]:
        return [json.loads(ln) for ln in before.get(f"{name}.jsonl", b"").decode("utf-8").splitlines() if ln.strip()]

    written = [row for name in ("raw", "manual", "later", "recovered") for row in rows(name)]
    labels = {f"finding:{row['id']}" for row in rows("labels")}
    findings = [e for e in result.events if e.kind == "finding"]
    reviews = [e for e in result.events if e.kind == "review"]
    assert len(findings) == len(written) >= 318 == len(labels)
    assert len(reviews) == len(rows("verdicts"))
    labelled = [e for e in findings if e.id in labels]
    assert len(labelled) == 318 and not [e for e in labelled if e.station == "unknown" or e.key == "unlabelled"]
    assert all(e.unit.startswith("pr:") and e.pr for e in findings)
    assert result.status == "ok"
    who = {e.id.startswith("finding:manual"): set() for e in labelled}
    for e in labelled:
        who[e.id.startswith("finding:manual")].add(e.attribution)
    assert who == {False: {"reviewer"}, True: {"person"}}, "the labels are a reviewer's, the manual findings a person's"
    assert {p.name: p.read_bytes() for p in copy.iterdir()} == before


def test_dataset_rows_and_links(tmp_path):
    url = "https://github.com/o/r/pull/7#issuecomment-1"
    _jsonl(tmp_path / "verdicts.jsonl", [
        {"id": "7.1", "pr": 7, "ordinal": 1, "head": "abc123def456", "verdict": "REQUEST_CHANGES", "url": url,
         "created_at": "2026-12-01T00:00:00Z"},
        {"id": "7.2", "pr": 7, "ordinal": 2, "head": "fff123def456", "verdict": "APPROVE", "url": url,
         "created_at": "2026-12-02T00:00:00Z"}], raw="{broken\n")
    _jsonl(tmp_path / "raw.jsonl", [{"id": "7.1.1", "pr": 7, "verdict": "7.1", "severity": "blocking",
                                     "text": "t", "refs": ["src/a.py:3-4"], "url": url}])
    _jsonl(tmp_path / "labels.jsonl", [])
    result = readers.FindingsReader(tmp_path).read()
    by_id = {e.id: e for e in result.events}
    finding = by_id["finding:7.1.1"]
    assert (finding.key, finding.station, finding.found_at, finding.attribution) == (
        "unlabelled", "unknown", "qa-review", "derived")
    assert finding.files == ("src/a.py",) and finding.commit == "abc123def456" and finding.unit == "pr:o/r#7"
    assert finding.at == by_id["review:7.1"].at
    links = {(x.src, x.type, x.dst) for x in result.links}
    assert ("finding:7.1.1", "found-in", "review:7.1") in links
    assert ("review:7.1", "followed-by", "review:7.2") in links
    assert result.skipped["verdicts.jsonl: a line that is not a JSON object"] == 1 and result.status == "partial"


def test_a_missing_dataset_is_named(tmp_path):
    result = readers.FindingsReader(tmp_path / "none").read()
    assert result.status == "missing" and not result.events


def test_the_ledger_gives_refusals_spawns_edits_and_misuse_but_no_command_text(tmp_path):
    runs = tmp_path / ".apipe" / "runs"
    base = {"ts": "2026-12-01T00:00:00+00:00", "event": "PostToolUse", "actor": "main", "agent_id": None, "path": None}
    _jsonl(runs / "s1.jsonl", [
        {**base, "event": "guard_refusal", "tool": "Bash", "rule_id": "G-P", "shape": "Bash: sleep"},
        {**base, "tool": "Agent", "spawn": "qa-judge", "model": "sonnet"},
        {**base, "tool": "Edit", "actor": "backend-worker", "path": str(tmp_path / "src" / "a.py")},
        {**base, "tool": "Bash", "misuse": ["poll"]},
        {**base, "tool": "Read"},
    ], raw="garbage\n")
    result = readers.LedgerReader(tmp_path).read()
    found = {e.kind: e for e in result.events}
    assert (found["refusal"].station, found["refusal"].key, found["refusal"].outcome) == ("gate", "G-P", "refused")
    assert (found["spawn"].station, found["spawn"].key) == ("qa-review", "qa-judge")
    assert found["edit"].files == ("src/a.py",) and found["edit"].station == "worker"
    _jsonl(runs / "s2.jsonl", [{**base, "tool": "Edit", "path": "b.py"}])
    both = readers.LedgerReader(tmp_path).read().events
    by_main = [e for e in both if e.run == events.digest("s2")]
    assert [e.station for e in by_main] == ["unknown"], "who edits is recorded; a station for the main session is not"
    assert found["misuse"].key == "poll"
    assert all(not e.unit and e.run == events.digest("s1") for e in result.events), "a session is not a PR or a feature"
    assert found["refusal"].id == f"ledger:{events.digest('s1', 1)}", "the id is a hash of session and line"
    assert by_main[0].id == f"ledger:{events.digest('s2', 1)}/edit"
    assert by_main[0].evidence == ".apipe/runs: file 2 of 2 in name order, line 1"
    assert result.skipped == {"a tool call with nothing to analyse (see `apipe report usage`)": 1,
                              "a line that is not a JSON object": 1}
    assert readers.LedgerReader(tmp_path / "other").read().status == "missing"
