import json

from agentic_pipeline import cli, harness_inventory, local_board


def test_board_arguments_reach_board_entrypoint(monkeypatch):
    calls = []
    monkeypatch.setattr(local_board, "main", lambda argv: calls.append(argv) or 0)
    assert cli.main(["board", "--init-db", "board.db", "--port", "9000"]) == 0
    assert calls == [["--init-db", "board.db", "--port", "9000"]]


def test_harnesses_command_returns_inventory(monkeypatch, capsys):
    monkeypatch.setattr(harness_inventory, "inventory", lambda: [{"harness": "codex", "delegation": "unverified"}])
    assert cli.main(["harnesses"]) == 0
    assert json.loads(capsys.readouterr().out) == [{"harness": "codex", "delegation": "unverified"}]
