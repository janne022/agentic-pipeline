"""The trial runbook cannot drift from the CLI: every `apipe` command in its code
blocks must name a real subcommand path and only real flags."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from agentic_pipeline.cli import main

RUNBOOK = Path(__file__).resolve().parents[1] / "docs" / "trial-runbook.md"
FENCE = re.compile(r"^```[a-z]*\n(.*?)^```", re.S | re.M)


def _commands(text: str) -> list[list[str]]:
    out: list[list[str]] = []
    for block in FENCE.findall(text):
        joined = block.replace("\\\n", " ")
        for line in joined.splitlines():
            line = line.strip()
            if line.startswith("$ "):
                line = line[2:]
            if line.startswith("uv run "):
                line = line[len("uv run "):]
            if line.startswith("apipe "):
                out.append(shlex.split(line)[1:])
    return out


def _help(capsys: pytest.CaptureFixture[str], path: list[str]) -> str:
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        main([*path, "--help"])
    assert exc.value.code in (0, None), f"--help failed for {path}"
    return capsys.readouterr().out


def _check(capsys: pytest.CaptureFixture[str], tokens: list[str]) -> None:
    path: list[str] = []
    helps: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith("-"):
            break
        text = _help(capsys, path)
        helps.append(text)
        if path and not re.search(r"\{[^}]*\b" + re.escape(tok) + r"\b[^}]*\}", text):
            break  # a positional argument, not a subcommand
        if not path and not re.search(r"\{[^}]*" + re.escape(tok) + r"[^}]*\}", text):
            # commands dispatched before argparse (install, run-trace, ...) print their own help
            if _help(capsys, [tok]) == text:
                raise AssertionError(f"unknown command {tok!r} in {tokens}")
        path.append(tok)
        i += 1
    helps.append(_help(capsys, path))
    combined = "\n".join(helps)
    for tok in tokens[i:]:
        if tok == "--":
            break
        if tok.startswith("--"):
            flag = tok.split("=", 1)[0]
            assert re.search(re.escape(flag) + r"(?![\w-])", combined), f"unknown flag {flag} for {path}"


def test_runbook_has_commands() -> None:
    cmds = _commands(RUNBOOK.read_text(encoding="utf-8"))
    joined = [" ".join(c) for c in cmds]
    assert len(cmds) >= 25
    for needle in ("install claude", "install doctor", "spec lint", "controller create-feature",
                   "controller approve-contract", "controller record-spec-verification",
                   "controller acquire-lease", "controller record-review", "run-trace note",
                   "run-trace report", "merge-decision", "merge-exec"):
        assert any(j.startswith(needle) for j in joined), needle


def test_runbook_commands_exist_in_cli(capsys: pytest.CaptureFixture[str]) -> None:
    for tokens in _commands(RUNBOOK.read_text(encoding="utf-8")):
        _check(capsys, tokens)


@pytest.mark.parametrize("bad", [
    ["controller", "no-such-step", "--feature", "x"],
    ["controller", "status", "--no-such-flag", "x"],
    ["nope"],
])
def test_drift_check_rejects_unknown_commands_and_flags(capsys: pytest.CaptureFixture[str], bad: list[str]) -> None:
    with pytest.raises((AssertionError, SystemExit)):
        _check(capsys, bad)
