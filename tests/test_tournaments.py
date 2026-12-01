from __future__ import annotations

import json
from datetime import date

import pytest

from agentic_pipeline.cli import main as cli_main
from agentic_pipeline.tournaments import LOG, log_tournament, summarise

OK = dict(ticket="t-1", issue=5, options=["a", "b"], prior="a", judge="b", owner="b")


def test_valid_log_appends_one_line(tmp_path):
    rec = log_tournament(tmp_path, **OK, note="hi")
    lines = (tmp_path / LOG).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0]) == rec
    assert set(rec) == {"ts", "ticket", "issue", "options", "prior", "judge", "owner", "note"}
    log_tournament(tmp_path, **OK)
    assert len((tmp_path / LOG).read_text().splitlines()) == 2


@pytest.mark.parametrize("change", [
    {"prior": "z"},
    {"options": ["a"], "prior": "a", "judge": "NONE", "owner": "a"},
    {"options": ["a", "a"]},
    {"judge": "z"},
    {"ticket": "Bad Id"},
    {"note": "x" * 200},
    {"owner": "z"},
])
def test_invalid_input_raises_and_writes_nothing(tmp_path, change):
    with pytest.raises(ValueError):
        log_tournament(tmp_path, **{**OK, **change})
    assert not (tmp_path / LOG).exists()


def _fixture(tmp_path):
    p = tmp_path / LOG
    p.parent.mkdir(parents=True)
    def row(ts, prior, judge, owner):
        return json.dumps({"ts": ts, "ticket": "t", "issue": None, "options": ["a", "b"],
                           "prior": prior, "judge": judge, "owner": owner, "note": None})
    p.write_text("\n".join([
        row("2026-01-01T00:00:00Z", "a", "b", "b"),
        row("2026-02-01T00:00:00Z", "a", "a", "b"),
        row("2026-03-01T00:00:00Z", "a", "NONE", "a"),
        "not json",
        row("2026-04-01T00:00:00Z", "b", "a", "a"),
    ]) + "\n", encoding="utf-8")


def test_summarise(tmp_path):
    _fixture(tmp_path)
    s = summarise(tmp_path)
    assert s["runs"] == 4 and s["malformed"] == 1
    assert s["judge_differs_from_prior"] == {"count": 3, "rate": 0.75}
    assert s["owner_took_judge"] == {"count": 2, "rate": 2 / 3}
    assert s["owner_overrode_prior"] == {"count": 3, "rate": 0.75}
    assert s["last"] == "2026-04-01T00:00:00Z"
    assert summarise(tmp_path, date(2026, 3, 1))["runs"] == 2


def test_summarise_missing_file(tmp_path):
    s = summarise(tmp_path)
    assert s["runs"] == 0 and s["owner_took_judge"]["rate"] is None and s["last"] is None


def test_cli(tmp_path, capsys):
    base = ["tournament", "log", "--repo", str(tmp_path), "--ticket", "t-1",
            "--options", "a,b", "--prior", "a", "--judge", "NONE", "--owner", "a"]
    assert cli_main(base) == 0
    assert json.loads(capsys.readouterr().out)["owner"] == "a"
    assert cli_main(base[:-1] + ["z"]) == 2
    assert "owner" in capsys.readouterr().err
    assert cli_main(["report", "tournaments", "--repo", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["runs"] == 1
    assert cli_main(["report", "tournaments", "--repo", str(tmp_path)]) == 0
    assert "1 run" in capsys.readouterr().out
