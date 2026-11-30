"""Extra guard-telemetry cases (#314 item 3): shape edge cases and report input handling."""

from __future__ import annotations

import pytest

from agentic_pipeline import activity_ledger as al
from agentic_pipeline.cli import main as cli_main


@pytest.mark.parametrize("command, shape", [
    ("git --git-dir=/x --work-tree /y -C /z commit -m hi", "Bash: git commit"),
    ("git", "Bash: git"),
    ("git status ; git status", "Bash: git status"),
    ("A=1 B=2", "Bash"),
    ("ls;pwd;cat;echo;rm;mv", "Bash: ls ; ? ; cat ; echo"),
])
def test_command_shape_edges(command, shape):
    assert al.command_shape("Bash", {"command": command}) == shape


@pytest.mark.parametrize("command, shape", [
    ("TOK" + 'EN="a hunter2 b" git push', "Bash: git push"),
    ("cat <<EOF\nhunter2\nEOF", "Bash: cat ; ?"),
    ("ls # a; hunter2 b", "Bash: ls ; ?"),
    ("echo $(x; hunter2 y)", "Bash: echo ; ?"),
    ("echo `x; hunter2 y`", "Bash: echo ; ?"),
    ('echo "$(x; hunter2 y)"', "Bash: echo ; ?"),
    ("x=$(echo a); hunter2", "Bash: ?"),
    ("echo '$(x; hunter2)' 'a # b'", "Bash: echo"),
    ("hunter2 --x", "Bash: ?"),
    ("git hunter2", "Bash: git ?"),
    ('git commit -m "msg; hunter2 stuff"', "Bash: git commit"),
    ('echo "x; hunter2 y"', "Bash: echo"),
    ("echo 'a | hunter2' && ls", "Bash: echo ; ls"),
    ('X="a; hunter2" git status', "Bash: git status"),
    ("C:\\Program Files\\Git\\bin\\git.exe status", "Bash: ?"),
    ('git push "origin main', "Bash: ?"),
    ("https://evil.example/x --token abc", "Bash: ?"),
])
def test_command_shape_is_quote_aware(command, shape):
    assert al.command_shape("Bash", {"command": command}) == shape


def test_command_shape_powershell_backslash_is_a_path_char():
    shape = al.command_shape("PowerShell", {"command": "C:\\Git\\cmd\\git.exe push -f"})
    assert shape == "PowerShell: git push"


def test_command_shape_large_input_is_bounded():
    shape = al.command_shape("Bash", {"command": "a " * 600_000})
    assert shape.startswith("Bash:") and len(shape) <= 200


def test_command_shape_non_dict_input():
    assert al.command_shape("Bash", None) == "Bash"
    assert al.command_shape(None, None) == "?"


def test_report_guard_invalid_session(tmp_path, capsys):
    assert cli_main(["report", "guard", "--repo", str(tmp_path), "--session", "../x"]) == 2
    assert "invalid session" in capsys.readouterr().err


def test_report_guard_skips_corrupt_lines(tmp_path, capsys):
    runs = tmp_path / ".apipe" / "runs"
    runs.mkdir(parents=True)
    (runs / "s.jsonl").write_text(
        'not json\n{"event":"guard_refusal","rule_id":"G-A","shape":"Bash: git push"}\n',
        encoding="utf-8")
    assert cli_main(["report", "guard", "--repo", str(tmp_path)]) == 0
    assert "G-A  1" in capsys.readouterr().out
