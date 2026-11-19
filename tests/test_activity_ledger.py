from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_pipeline import activity_ledger as al
from hermes_pipeline.cli import main as cli_main

CMD_TEXT = "echo marker-command-text-zq"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return tmp_path


def ledger(root: Path, session: str = "s1") -> list[dict]:
    p = root / ".hermes" / "runs" / f"{session}.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def payload(event="PostToolUse", tool=None, tool_input=None, **kw):
    d = {"hook_event_name": event, "session_id": "s1", "cwd": "."}
    if tool:
        d["tool_name"] = tool
        d["tool_input"] = tool_input or {}
    d.update(kw)
    return d


def test_main_write_is_attributed_to_main(repo):
    al.record(payload(tool="Write", tool_input={"file_path": "a.py", "content": "TOP"}), repo)
    (e,) = ledger(repo)
    assert e["actor"] == "main" and e["tool"] == "Write" and e["path"] == "a.py"
    assert e["agent_id"] is None
    assert set(e) == {"ts", "event", "actor", "agent_id", "tool", "path"}
    assert "TOP" not in (repo / ".hermes/runs/s1.jsonl").read_text()


def test_subagent_edit_is_attributed_to_agent_type(repo):
    al.record(payload(tool="Edit", tool_input={"file_path": "b.py"},
                      agent_id="ag1", agent_type="frontend-worker"), repo)
    (e,) = ledger(repo)
    assert e["actor"] == "frontend-worker" and e["agent_id"] == "ag1" and e["path"] == "b.py"


def test_agent_spawn_defaults_to_general_purpose(repo):
    al.record(payload(tool="Agent", tool_input={"prompt": "CMD_TEXT PROMPT"}), repo)
    al.record(payload(tool="Task", tool_input={"subagent_type": "qa-judge", "model": "sonnet"}), repo)
    a, b = ledger(repo)
    assert a["spawn"] == "general-purpose" and a["model"] is None
    assert b["spawn"] == "qa-judge" and b["model"] == "sonnet"
    assert "CMD_TEXT PROMPT" not in (repo / ".hermes/runs/s1.jsonl").read_text()


def test_bash_command_text_never_stored(repo):
    al.record(payload(tool="Bash", tool_input={"command": CMD_TEXT}), repo)
    text = (repo / ".hermes/runs/s1.jsonl").read_text()
    assert "marker-command-text" not in text and "echo" not in text
    assert ledger(repo)[0]["path"] is None


@pytest.mark.parametrize("sid", ["../x", "a/b", "", "a b", None, 5])
def test_bad_session_id_refused(repo, sid):
    al.record(payload(tool="Bash", session_id=sid), repo)
    assert not (repo / ".hermes").exists()


def test_gitignore_created(repo):
    al.record(payload(tool="Bash"), repo)
    assert (repo / ".hermes/runs/.gitignore").read_text().strip() == "*"
    al.record(payload(tool="Bash"), repo)
    assert len(ledger(repo)) == 2


def test_turn_line_counts_only_since_last_stop(repo):
    for _ in range(3):
        al.record(payload(tool="Edit", tool_input={"file_path": "x"}), repo)
    al.record(payload(event="Stop"), repo)
    al.record(payload(tool="Edit", tool_input={"file_path": "x"},
                      agent_id="a", agent_type="frontend-worker"), repo)
    al.record(payload(tool="Agent", tool_input={"subagent_type": "qa-judge"}), repo)
    al.record(payload(event="Stop"), repo)
    line = al.turn_line(al.since_last_stop(ledger(repo)))
    assert line == "this turn: main 0 edits · frontend-worker 1 edit · spawned: qa-judge×1"


def test_hook_main_stop_prints_system_message(repo, monkeypatch):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    out = io.StringIO()
    p1 = payload(tool="Write", tool_input={"file_path": "x"})
    assert al.hook_main(io.StringIO(json.dumps(p1)), out) == 0
    assert out.getvalue() == ""
    assert al.hook_main(io.StringIO(json.dumps(payload(event="Stop"))), out) == 0
    assert json.loads(out.getvalue()) == {"systemMessage": "this turn: main 1 edit"}


def test_hook_main_exits_zero_on_garbage(repo, monkeypatch):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    err = io.StringIO()
    assert al.hook_main(io.StringIO("not json{"), io.StringIO(), err) == 0
    assert "activity-ledger" in err.getvalue()
    assert al.hook_main(io.StringIO("[1]"), io.StringIO(), io.StringIO()) == 0


def test_hook_main_exits_zero_on_unwritable_root(repo, monkeypatch):
    (repo / ".hermes").write_text("a file, so mkdir fails")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    err = io.StringIO()
    rc = al.hook_main(io.StringIO(json.dumps(payload(tool="Bash"))), io.StringIO(), err)
    assert rc == 0 and "activity-ledger" in err.getvalue()


def test_hook_main_outside_git_repo_does_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    p = payload(tool="Bash", cwd=str(tmp_path))
    assert al.hook_main(io.StringIO(json.dumps(p)), io.StringIO(), io.StringIO()) == 0
    assert not (tmp_path / ".hermes").exists()


def test_module_entry_point_runs_as_script(repo):
    r = subprocess.run([sys.executable, "-m", "hermes_pipeline.activity_ledger"],
                       input="garbage", capture_output=True, text=True)
    assert r.returncode == 0


def _synthetic_30() -> list[dict]:
    rows = []
    rows += [{"actor": "main", "tool": "Bash"}] * 10
    rows += [{"actor": "main", "tool": "Write"}] * 4
    rows += [{"actor": "main", "tool": "Agent", "spawn": "frontend-worker"}]
    rows += [{"actor": "frontend-worker", "tool": "Edit"}] * 8
    rows += [{"actor": "frontend-worker", "tool": "Read"}] * 2
    rows += [{"actor": "qa-judge", "tool": "Read"}] * 5
    assert len(rows) == 30
    return rows


def test_table_from_synthetic_ledger_exact():
    expected = "\n".join([
        "actor            calls  writes  tools                      spawned",
        "main             15     4       Agent=1, Bash=10, Write=4  frontend-worker=1",
        "frontend-worker  10     8       Edit=8, Read=2             -",
        "qa-judge         5      0       Read=5                     -",
    ])
    assert al.format_table(al.summarize(_synthetic_30())) == expected


def test_empty_table():
    assert al.format_table({}) == "no activity recorded"


def _write_session(root: Path, session: str, rows: list[dict]) -> Path:
    d = root / ".hermes" / "runs"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{session}.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return p


def test_cli_report_delegation(repo, capsys):
    import os

    old = _write_session(repo, "old", [{"actor": "main", "tool": "Bash"}])
    _write_session(repo, "new", _synthetic_30())
    os.utime(old, (1, 1))
    assert cli_main(["report", "delegation", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "frontend-worker" in out and "Bash=10" in out
    assert cli_main(["report", "delegation", "--repo", str(repo), "--session", "old"]) == 0
    assert "Bash=1" in capsys.readouterr().out
    assert cli_main(["report", "delegation", "--repo", str(repo), "--all"]) == 0
    assert "Bash=11" in capsys.readouterr().out


def test_cli_report_errors(repo, capsys):
    assert cli_main(["report", "delegation", "--repo", str(repo)]) == 2
    _write_session(repo, "s", [{"actor": "main", "tool": "Bash"}])
    assert cli_main(["report", "delegation", "--repo", str(repo), "--session", "nope"]) == 2
    assert cli_main(["report", "delegation", "--repo", str(repo), "--session", "../x"]) == 2


def test_read_tail_keeps_exactly_last_limit_lines(repo):
    rows = [{"event": "PostToolUse", "actor": "main", "tool": "Bash", "n": i} for i in range(7000)]
    rows[6000] = {"event": "Stop", "actor": "main"}
    rows += [{"event": "PostToolUse", "actor": "main", "tool": "Edit"}] * 2
    rows.append({"event": "Stop", "actor": "main"})
    p = _write_session(repo, "big", rows)
    tail = al.read_tail(p)
    assert len(tail) == al.MAX_STOP_LINES
    assert tail[0]["n"] == len(rows) - al.MAX_STOP_LINES
    assert tail[-1]["event"] == "Stop"
    assert al.turn_line(al.since_last_stop(tail)) == "this turn: main 2 edits"
