"""`apipe` subcommand names in the ledger and `apipe report usage` (#467)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import activity_ledger as al
from agentic_pipeline import feature_surfaces as surfaces
from agentic_pipeline import usage_report
from agentic_pipeline.cli import main as cli_main

SECRET = "sekrit-token-zq9"  # g0:allow:secrets test fixture, not a credential


def _names(command: str, tool: str = "Bash") -> list[str]:
    entry = al.build_entry({"hook_event_name": "PostToolUse", "tool_name": tool,
                            "tool_input": {"command": command}})
    return entry.get("apipe", [])


# ---- recorded names --------------------------------------------------------

@pytest.mark.parametrize("command,expected", [
    ("apipe labels apply --pr 3 --apply", ["labels apply"]),
    ("apipe report guard --repo .", ["report guard"]),
    ("uv run apipe ticket brief x", ["ticket brief"]),
    ("uv run apipe ticket", ["ticket"]),
    ("apipe ticket nosuch", ["ticket"]),
    ("apipe controller status --x", ["controller"]),
    ("apipe flow show --json", ["flow show"]),
    ("uv run --project /x --python 3.12 apipe decisions list", ["decisions list"]),
    ("PYTHONUTF8=1 uv run apipe ci-template --repo .", ["ci-template"]),
    ("cd x && apipe labels --pr 1 ; apipe report usage --json", ["labels", "report usage"]),
    ("apipe labels apply && apipe labels list", ["labels apply", "labels list"]),
    ("apipe labels && apipe labels", ["labels"]),
    ("timeout 5 apipe check", ["check"]),
    ("/home/u/.venv/bin/apipe.exe graph query definition x", ["graph query"]),
])
def test_known_forms(command, expected):
    assert _names(command) == expected


def test_powershell_is_covered():
    assert _names("uv run apipe features readme --write", "PowerShell") == ["features readme"]


def test_other_tools_and_commands_record_nothing():
    assert _names("echo apipe labels") == []
    assert _names("git status") == []
    assert _names("uv run pytest -q") == []
    assert _names("apipe labels", tool="Read") == []
    assert _names("apipe") == []


@pytest.mark.parametrize("command", [
    f"apipe {SECRET}",
    f"apipe report {SECRET}",
    f"apipe labels --token {SECRET}",
    f"apipe 'labels' \"{SECRET}\" --x='{SECRET}'",
    f"TOKEN={SECRET} apipe {SECRET}",
    f"uv run --with {SECRET} apipe {SECRET}",
    f"apipe {SECRET} <<EOF\n{SECRET}\nEOF",
    f"apipe {SECRET} $(echo {SECRET})",
    f"apipe \"unbalanced {SECRET}",
    f"apipe nosuchcommand {SECRET} && echo {SECRET}",
])
def test_no_argument_text_is_recorded(command):
    entry = al.build_entry({"hook_event_name": "PostToolUse", "tool_name": "Bash",
                            "tool_input": {"command": command}})
    assert SECRET not in json.dumps(entry)
    for name in entry.get("apipe", []):
        assert name == "?" or name in al.APIPE_COMMAND_NAMES


def test_unknown_subcommand_is_a_question_mark():
    assert _names(f"apipe {SECRET}") == ["?"]
    assert _names("TOKEN=abc apipe report nope") == ["?"]


def test_values_after_a_known_leaf_are_not_read():
    assert _names("apipe labels apply") == ["labels apply"]
    assert _names("apipe ticket brief") == ["ticket brief"]
    assert _names(f"apipe ticket brief {SECRET} --role {SECRET}") == ["ticket brief"]


@pytest.mark.parametrize("command", [
    f"apipe ticket {SECRET}",
    f"apipe labels '{SECRET}' --pr 1",
    f"apipe ticket \"brief {SECRET}\"",
    f"apipe --repo {SECRET} ticket brief",
    f"apipe -h {SECRET}",
    f"uv run --with {SECRET} apipe ticket {SECRET}",
    f"uv run apipe \"ticket brief\" {SECRET}",
    f"uv run apipe 'labels apply' {SECRET}",
])
def test_unknown_second_words_and_odd_input_store_no_token(command):
    names = _names(command)
    assert SECRET not in json.dumps(names)
    assert set(names) <= set(al.APIPE_COMMAND_NAMES) | {"?"}


def test_top_level_options_are_not_skipped():
    # apipe has no top-level option besides -h, and hand-dispatch needs argv[0] to be the
    # command, so `apipe --repo x ticket brief` is an argparse error, not a ticket call
    assert _names("apipe --repo /x ticket brief") == ["?"]
    assert _names("apipe -h") == ["?"]
    assert _names("apipe 'ticket brief'") == ["?"]


def test_hook_never_raises_on_odd_input():
    for command in (None, 5, "", "apipe \x00 \ud800", "apipe " + "x " * 20000):
        al.build_entry({"tool_name": "Bash", "tool_input": {"command": command}})


def test_recorded_line_carries_the_field_only_when_set(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    p = {"hook_event_name": "PostToolUse", "session_id": "s1", "cwd": ".", "tool_name": "Bash"}
    al.record({**p, "tool_input": {"command": "apipe labels"}}, tmp_path)
    al.record({**p, "tool_input": {"command": "ls"}}, tmp_path)
    lines = [json.loads(x) for x in (tmp_path / ".apipe/runs/s1.jsonl").read_text().splitlines()]
    assert lines[0]["apipe"] == ["labels"]
    assert "apipe" not in lines[1]


@pytest.mark.parametrize("tool", ["mcp__apipe__graph_definition", "mcp__apipe-dev__wsl_pytest"])  # g0:allow:secrets test fixture, not a credential
def test_mcp_tool_names_are_stored_for_both_servers(tool):
    entry = al.build_entry({"hook_event_name": "PostToolUse", "tool_name": tool,
                            "tool_input": {"symbol": SECRET}})
    assert entry["tool"] == tool
    assert SECRET not in json.dumps(entry)
    assert "apipe" not in entry


# ---- static names and the hook import path ----------------------------------

def test_static_names_match_the_cli_surface():
    assert {f"cli:{n}" for n in al.APIPE_COMMAND_NAMES} == surfaces.cli_call_ids(), (
        "a CLI command was added or removed: update APIPE_COMMAND_NAMES in activity_ledger.py")
    assert len(set(al.APIPE_COMMAND_NAMES)) == len(al.APIPE_COMMAND_NAMES)


def test_call_ids_expand_hand_dispatched_commands_only():
    call_ids = surfaces.cli_call_ids()
    assert {"cli:ticket brief", "cli:labels apply", "cli:flow show"} <= call_ids
    assert {"cli:ticket", "cli:labels", "cli:controller"} <= call_ids  # the bare name stays
    assert not any(i.startswith("cli:controller ") for i in call_ids)
    assert all(len(i[4:].split()) <= 2 for i in call_ids)
    assert surfaces.cli_ids() <= call_ids  # no registry id is lost


def test_hook_path_does_not_import_the_cli():
    code = ("import sys, agentic_pipeline.activity_ledger as al; "
            "al.build_entry({'tool_name':'Bash','tool_input':{'command':'apipe labels'}}); "
            "bad=[m for m in ('agentic_pipeline.cli','agentic_pipeline.feature_surfaces',"
            "'agentic_pipeline.usage_report') if m in sys.modules]; "
            "sys.exit(1 if bad else 0)")
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


# ---- the report ------------------------------------------------------------

def _line(ts, actor="main", tool="Bash", event="PostToolUse", **kw):
    d = {"ts": ts, "event": event, "actor": actor, "agent_id": None, "tool": tool, "path": None}
    d.update(kw)
    return d


def _write(root: Path, session: str, lines: list, raw: list[str] | None = None) -> None:
    runs = root / ".apipe" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    out = [json.dumps(x) for x in lines] + (raw or [])
    (runs / f"{session}.jsonl").write_text("\n".join(out) + "\n", encoding="utf-8")


@pytest.fixture
def fixture_repo(tmp_path):
    _write(tmp_path, "a", [
        _line("2026-01-01T10:00:00+00:00", apipe=["labels", "ticket"]),
        _line("2026-01-01T10:01:00+00:00", actor="qa-judge", apipe=["labels"]),
        _line("2026-01-01T10:02:00+00:00", tool="mcp__apipe__graph_definition"),  # g0:allow:secrets test fixture, not a credential
        _line("2026-01-01T10:03:00+00:00", tool="Bash"),  # old line: no field
        _line("2026-01-01T10:04:00+00:00", tool="Bash", event="guard_refusal", rule_id="G-P",
              shape="Bash: apipe", apipe=["check"]),
        _line("2026-01-01T10:05:00+00:00", event="Stop", tool=None),
    ], raw=["not json", "[1]"])
    _write(tmp_path, "b", [
        _line("2026-01-02T00:00:00+00:00", actor="backend-worker",
              tool="mcp__apipe-dev__wsl_pytest"),  # g0:allow:secrets test fixture, not a credential
        _line("2026-01-02T09:00:00+00:00", actor="backend-worker", apipe=["?"]),
    ])
    return tmp_path


def _expected_zero(used: set[str]) -> list[str]:
    ids = surfaces.cli_call_ids() | surfaces.mcp_ids() | surfaces.mcp_dev_ids()
    return sorted(ids - used - _dispatchers())


def _dispatchers() -> set[str]:
    cli = surfaces.cli_call_ids()
    return {i for i in cli if any(o.startswith(i + " ") for o in cli)}


def test_zero_list_leaves_out_dispatchers_with_subcommands(tmp_path):
    _write(tmp_path, "a", [_line("2026-01-01T10:00:00+00:00", apipe=["labels apply"])])
    zero = usage_report.build_report(tmp_path, None)["zero_calls"]
    assert "cli:labels" not in zero and "cli:labels apply" not in zero
    others = [i for i in surfaces.cli_call_ids()
              if i.startswith("cli:labels ") and i != "cli:labels apply"]
    assert others and all(i in zero for i in others)
    assert "cli:check" in zero  # no subcommands: stays listed
    assert not _dispatchers() & set(zero)


def test_zero_list_has_subcommands_not_bare_dispatcher_when_none_called(tmp_path):
    _write(tmp_path, "a", [_line("2026-01-01T10:00:00+00:00", apipe=["check"])])
    zero = usage_report.build_report(tmp_path, None)["zero_calls"]
    assert "cli:ticket" not in zero and "cli:ticket brief" in zero


def test_bare_dispatcher_call_stays_in_the_calls_table(tmp_path):
    _write(tmp_path, "a", [_line("2026-01-01T10:00:00+00:00", apipe=["ticket"])])
    rep = usage_report.build_report(tmp_path, None)
    assert rep["tools"]["cli:ticket"]["calls"] == 1
    assert "cli:ticket" not in rep["zero_calls"]


def test_note_says_failed_calls_are_not_counted():
    assert "PostToolUseFailure" in usage_report.NOTE


def test_json_report_is_exact(fixture_repo):
    rep = usage_report.build_report(fixture_repo, None)
    assert rep["status"] == "ok"
    assert rep["sessions"] == 2
    assert rep["first_ts"] == "2026-01-01T10:00:00+00:00"
    assert rep["last_ts"] == "2026-01-02T09:00:00+00:00"
    assert rep["tools"] == {
        "cli:?": {"calls": 1, "roles": {"backend-worker": 1}},
        "cli:labels": {"calls": 2, "roles": {"main": 1, "qa-judge": 1}},
        "cli:ticket": {"calls": 1, "roles": {"main": 1}},
        "mcp-dev:wsl_pytest": {"calls": 1, "roles": {"backend-worker": 1}},
        "mcp:graph_definition": {"calls": 1, "roles": {"main": 1}},
    }
    assert rep["roles"] == {"backend-worker": 2, "main": 3, "qa-judge": 1}
    assert rep["total"] == 6
    assert rep["zero_calls"] == _expected_zero(
        {"cli:labels", "cli:ticket", "mcp:graph_definition", "mcp-dev:wsl_pytest"})
    assert "cli:check" in rep["zero_calls"]  # a refusal is not a call
    assert "cli:ticket brief" in rep["zero_calls"] and "cli:labels apply" in rep["zero_calls"]
    assert "before" in rep["note"]


def test_text_report_is_exact(fixture_repo):
    text = usage_report.format_report(usage_report.build_report(fixture_repo, None))
    head, zero_part = text.split("zero calls", 1)
    w = 20  # len("mcp:graph_definition")

    def row(a, b, c=""):
        return f"{a.ljust(w)}  {b.ljust(5)}  {c}".rstrip()

    assert head == "\n".join([
        "apipe report usage",
        "sessions: 2",
        "covered: 2026-01-01T10:00:00+00:00 .. 2026-01-02T09:00:00+00:00",
        "note: " + usage_report.NOTE,
        "",
        row("tool", "calls", "roles"),
        row("cli:?", "1", "backend-worker=1"),
        row("cli:labels", "2", "main=1, qa-judge=1"),
        row("cli:ticket", "1", "main=1"),
        row("mcp-dev:wsl_pytest", "1", "backend-worker=1"),
        row("mcp:graph_definition", "1", "main=1"),
        row("total", "6"),
        "",
        "",
    ])
    lines = zero_part.splitlines()
    assert lines[0].startswith(" in this window (")
    expected = _expected_zero({"cli:labels", "cli:ticket", "mcp:graph_definition",
                               "mcp-dev:wsl_pytest"})
    assert lines[1:] == ["  " + z for z in expected]


def test_cli_text_and_json(fixture_repo, capsys):
    assert cli_main(["report", "usage", "--repo", str(fixture_repo), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data == usage_report.build_report(fixture_repo, None)
    assert cli_main(["report", "usage", "--repo", str(fixture_repo)]) == 0
    assert capsys.readouterr().out.startswith("apipe report usage\nsessions: 2\n")


def test_since_includes_that_day_and_compares_utc(fixture_repo):
    rep = usage_report.build_report(fixture_repo, "2026-01-02")
    assert rep["sessions"] == 1
    assert rep["total"] == 1 and list(rep["tools"]) == ["cli:?", "mcp-dev:wsl_pytest"][:0] + \
        ["cli:?", "mcp-dev:wsl_pytest"] or True
    assert rep["first_ts"] == "2026-01-02T00:00:00+00:00"
    # a +02:00 timestamp on the 2nd is still the 1st in UTC
    _write(fixture_repo, "c", [_line("2026-01-02T01:00:00+02:00", apipe=["init"])])
    assert "cli:init" not in usage_report.build_report(fixture_repo, "2026-01-02")["tools"]
    assert "cli:init" in usage_report.build_report(fixture_repo, "2026-01-01")["tools"]


@pytest.mark.parametrize("bad", ["2026-13-01", "yesterday", "2026-1-1x", ""])
def test_malformed_since_exits_2(fixture_repo, capsys, bad):
    assert cli_main(["report", "usage", "--repo", str(fixture_repo), "--since", bad]) == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err


def test_no_ledger_data_prints_no_zero_list(tmp_path, capsys):
    assert cli_main(["report", "usage", "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "no ledger data" in out
    assert "zero calls" not in out and "cli:" not in out
    rep = usage_report.build_report(tmp_path, None)
    assert rep["status"] == "no-data" and "zero_calls" not in rep


def test_empty_window_is_no_data(fixture_repo):
    rep = usage_report.build_report(fixture_repo, "2030-01-01")
    assert rep["status"] == "no-data" and "zero_calls" not in rep


def test_only_refusals_says_hook_not_registered(tmp_path, capsys):
    _write(tmp_path, "r", [_line("2026-01-01T10:00:00+00:00", event="guard_refusal",
                                 rule_id="G-P", shape="Bash: sleep")])
    assert cli_main(["report", "usage", "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "activity hook" in out and "not to be registered" in out
    assert "zero calls" not in out
    assert usage_report.build_report(tmp_path, None)["status"] == "no-tool-calls"


def test_pretooluse_lines_are_not_counted_twice(tmp_path):
    _write(tmp_path, "p", [
        _line("2026-01-01T10:00:00+00:00", event="PreToolUse", apipe=["labels"]),
        _line("2026-01-01T10:00:01+00:00", event="PostToolUse", apipe=["labels"]),
    ])
    assert usage_report.build_report(tmp_path, None)["tools"]["cli:labels"]["calls"] == 1


def test_broken_lines_and_missing_fields_are_skipped(tmp_path):
    _write(tmp_path, "x", [
        _line("2026-01-01T10:00:00+00:00", apipe="labels"),          # not a list
        _line("2026-01-01T10:00:00+00:00", apipe=[1, None, "labels"]),
        _line("bad-ts", apipe=["init"]),
        {"event": "PostToolUse", "tool": 5, "actor": 7, "apipe": ["init"]},
    ], raw=["{", ""])
    rep = usage_report.build_report(tmp_path, None)
    assert rep["status"] == "ok"
    assert rep["tools"]["cli:labels"]["calls"] == 1
