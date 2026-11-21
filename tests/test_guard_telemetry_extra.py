"""Extra guard-telemetry cases (#314 item 3): shape edge cases and report input handling."""

from __future__ import annotations

import pytest

from hermes_pipeline import activity_ledger as al
from hermes_pipeline.cli import main as cli_main


@pytest.mark.parametrize("command, shape", [
    ("git --git-dir=/x --work-tree /y -C /z commit -m hi", "Bash: git commit"),
    ("git", "Bash: git"),
    ("git status ; git status", "Bash: git status"),
    ("A=1 B=2", "Bash"),
    ("a;b;c;d;e;f", "Bash: a ; b ; c ; d"),
])
def test_command_shape_edges(command, shape):
    assert al.command_shape("Bash", {"command": command}) == shape


def test_command_shape_non_dict_input():
    assert al.command_shape("Bash", None) == "Bash"
    assert al.command_shape(None, None) == "?"


def test_report_guard_invalid_session(tmp_path, capsys):
    assert cli_main(["report", "guard", "--repo", str(tmp_path), "--session", "../x"]) == 2
    assert "invalid session" in capsys.readouterr().err


def test_report_guard_skips_corrupt_lines(tmp_path, capsys):
    runs = tmp_path / ".hermes" / "runs"
    runs.mkdir(parents=True)
    (runs / "s.jsonl").write_text(
        'not json\n{"event":"guard_refusal","rule_id":"G-A","shape":"Bash: git push"}\n',
        encoding="utf-8")
    assert cli_main(["report", "guard", "--repo", str(tmp_path)]) == 0
    assert "G-A  1" in capsys.readouterr().out
