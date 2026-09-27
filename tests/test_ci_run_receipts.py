"""The CI run must say what it scanned and what it skipped (t_9e963c3f).

Two independent properties, both about a reader of the log:

- D-CI.2 — the run NAMES the base and the exact diff command. The resolved
  path already did (t_2f933f3c); the path CI uses, `HPIPE_DIFF_SOURCE`, did
  not, so a CI log could not say what was scanned.
- D-CI.3 — a SKIP is reported as a SKIP, with its reason, in the workflow
  summary. `db-guard`/`pr-checklist`/`supply-chain` legitimately skip on a
  repo with no governed scope; that must not read as green.

Both surfaces are asserted on the same record the run wrote, so a report
cannot print one thing and record another.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# A secret-shaped line the `secrets` gate must fail on, ASSEMBLED rather than
# pasted. Written out, the literal is itself a real `secrets` violation in
# this test file, so the commit that adds the test that proves the gate fails
# is a commit the gate rejects. Assembling is not enough on its own — each
# half is still secret-shaped — so the pieces are joined only where they are
# used, at a line that carries the documented allow pragma recording why it is
# here. The gate still sees a genuine api-key literal in the diff it scans,
# because the fixture builds the line the same way a real commit would.
_SECRET_HEAD, _SECRET_TAIL = "zXq83Kd9", "1LpQw7ZrTb4MnVc6Yh"
# g0:allow:secrets t_9e963c3f
_SECRET_LINE = f'TOKEN = "{_SECRET_HEAD + _SECRET_TAIL}"'  # g0:allow:secrets t_9e963c3f


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False
    )


def _checkout(tmp_path: Path) -> Path:
    """A CI-shaped checkout carrying the COMMITTED vendored tree."""
    checkout = tmp_path / "ci"
    checkout.mkdir()
    target = checkout / ".hermes" / "pipeline"
    target.mkdir(parents=True, exist_ok=True)
    for src in sorted((REPO / ".hermes" / "pipeline").rglob("*.py")):
        # `rglob("*.py")` because running the runner from this very directory
        # leaves a `__pycache__` behind, and a directory is not a file.
        (target / src.name).write_text(src.read_text(encoding="utf-8"),
                                       encoding="utf-8")
    (checkout / ".hermes" / "pipeline.yaml").write_text(
        'version: 1\ngates:\n  unit: { cmd: "pytest -q" }\n', encoding="utf-8"
    )
    _git(checkout, "init", "-q", "-b", "main")
    _git(checkout, "config", "user.name", "t")
    _git(checkout, "config", "user.email", "t@example.com")
    (checkout / "app.py").write_text("VALUE = 1\n")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-q", "-m", "base")
    _git(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(checkout, "checkout", "-q", "-b", "feature")
    (checkout / "app.py").write_text(f"VALUE = 1\n{_SECRET_LINE}\n")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-q", "-m", "add a token")
    return checkout


def _run(checkout: Path, gate: str, **env_extra) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(checkout.parent),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        **env_extra,
    }
    return subprocess.run(
        [sys.executable, str(checkout / ".hermes" / "pipeline" / "run_gate.py"),
         *([gate] if gate else [])],
        cwd=checkout, env=env, capture_output=True, text=True, timeout=180,
    )


class TestTheRunNamesTheDiffItScanned:
    """D-CI.2, on the path the generated workflow actually uses."""

    def test_declared_source_prints_base_and_command(self, tmp_path):
        checkout = _checkout(tmp_path)
        proc = _run(checkout, "secrets",
                    HPIPE_DIFF_SOURCE="origin/main...HEAD")
        combined = proc.stdout + proc.stderr
        assert "base: origin/main" in combined, (
            f"the declared-source path did not print the base:\n{combined}"
        )
        assert "command: git diff --unified=0 origin/main...HEAD" in combined, (
            f"the declared-source path did not print the diff command:\n"
            f"{combined}"
        )

    def test_the_printed_base_is_the_ref_the_diff_used(self, tmp_path):
        """The printed base must be derived from the spec, not a constant.

        A run that always says `base: main` while diffing something else is
        worse than one that says nothing, because it looks like a receipt.
        """
        checkout = _checkout(tmp_path)
        # A real alternative base, so the spec resolves and the only variable
        # under test is where the printed base comes from.
        _git(checkout, "branch", "release", "origin/main")
        proc = _run(checkout, "secrets",
                    HPIPE_DIFF_SOURCE="release...HEAD")
        combined = proc.stdout + proc.stderr
        assert "release...HEAD" in combined, (
            f"the run did not echo the ref range it actually diffed:\n"
            f"{combined}"
        )
        assert "base: release" in combined, (
            f"the base printed does not come from the spec:\n{combined}"
        )


class TestSkipsAreReportedAsSkips:
    """D-CI.3: SKIP is a distinct outcome, and it carries its reason."""

    def test_summary_lists_every_gate_with_status_and_reason(self, tmp_path):
        checkout = _checkout(tmp_path)
        summary = tmp_path / "summary.md"
        summary.write_text("", encoding="utf-8")
        _run(checkout, "", GITHUB_STEP_SUMMARY=str(summary))
        text = summary.read_text(encoding="utf-8")
        for gate in ("g0-laziness", "secrets", "db-guard", "pr-checklist",
                     "supply-chain"):
            assert gate in text, f"{gate} is missing from the run summary"
        assert "SKIP" in text, (
            f"a skipped gate is not distinguishable from a passed one:\n{text}"
        )

    def test_summary_records_the_diff_receipt(self, tmp_path):
        checkout = _checkout(tmp_path)
        summary = tmp_path / "summary.md"
        summary.write_text("", encoding="utf-8")
        _run(checkout, "secrets", HPIPE_DIFF_SOURCE="origin/main...HEAD",
             GITHUB_STEP_SUMMARY=str(summary))
        text = summary.read_text(encoding="utf-8")
        assert "origin/main" in text, (
            f"the summary does not record which diff was scanned:\n{text}"
        )
        assert "git diff" in text, (
            f"the summary does not record the diff command:\n{text}"
        )

    def test_no_summary_is_written_when_actions_is_not_listening(self, tmp_path):
        """A local run must not invent a summary nobody reads."""
        checkout = _checkout(tmp_path)
        _run(checkout, "secrets", HPIPE_DIFF_SOURCE="origin/main...HEAD")
        assert not (checkout / ".hermes" / "artifacts" / "summary.md").exists()

    def test_a_failing_gate_is_marked_fail_in_the_summary(self, tmp_path):
        checkout = _checkout(tmp_path)
        summary = tmp_path / "summary.md"
        summary.write_text("", encoding="utf-8")
        proc = _run(checkout, "secrets",
                    HPIPE_DIFF_SOURCE="origin/main...HEAD",
                    GITHUB_STEP_SUMMARY=str(summary))
        assert proc.returncode == 1
        text = summary.read_text(encoding="utf-8")
        assert "FAIL" in text, f"the failing gate is not marked FAIL:\n{text}"

    def test_a_pipe_in_a_violation_cannot_break_the_table(self, tmp_path):
        """A detail containing `|` must not add a column to the table.

        The violation text embeds a rendered excerpt of the offending line,
        so a `|` in the code under review lands in the cell. Markdown splits
        cells on `|`, so an unescaped one turns one cell into two and the
        rendered row no longer lines up with its header — the record stops
        being readable as the thing it records.
        """
        from hermes_pipeline.runner import format_run_summary

        gates = [{
            "name": "secrets",
            "kind": "generic",
            "status": "FAIL",
            "violations": ["GATE:secrets:api-key:a|b.py:1: x = 1"],
            "warnings": [],
            "notes": [],
        }]
        text = format_run_summary(gates, None)
        header = next(ln for ln in text.splitlines() if ln.startswith("| gate"))
        row = next(ln for ln in text.splitlines() if ln.startswith("| `secrets`"))
        # count only the pipes that actually separate cells
        cells = lambda ln: len(re.split(r"(?<!\\)\|", ln)) - 2
        assert cells(row) == cells(header), (
            f"the row has {cells(row)} cells, the header has {cells(header)}:"
            f"\n{text}"
        )


class TestNoSummaryIsNotAPass:
    """A summary that cannot be written must not be reported as one."""

    def test_unwritable_summary_does_not_fail_the_run(self, tmp_path):
        """A summary is evidence, not a gate.

        If the summary path is unwritable the ladder has still run and its
        result still stands; the log carries the same report. Failing here
        would let a reporting problem masquerade as a code problem.
        """
        checkout = _checkout(tmp_path)
        unwritable = tmp_path / "nodir" / "summary.md"
        proc = _run(checkout, "secrets",
                    HPIPE_DIFF_SOURCE="origin/main...HEAD",
                    GITHUB_STEP_SUMMARY=str(unwritable))
        assert proc.returncode == 1, (
            "the run's own verdict changed because the summary was not "
            f"writable:\n{proc.stdout}{proc.stderr}"
        )
        assert "FAIL: secrets" in proc.stdout + proc.stderr


@pytest.mark.parametrize("gate", ["g0-laziness", "secrets", "db-guard",
                                  "pr-checklist", "supply-chain"])
def test_every_generic_gate_reports_its_own_outcome(gate, tmp_path):
    """One job per gate means the job's own name decides what ran.

    With `only=gates`, a name that is not in the plan yields no gate results
    at all — an empty report that reads exactly like a clean one.
    """
    checkout = _checkout(tmp_path)
    proc = _run(checkout, gate, HPIPE_DIFF_SOURCE="origin/main...HEAD")
    combined = proc.stdout + proc.stderr
    assert f": {gate}" in combined, (
        f"job '{gate}' produced no line naming its own gate, so an empty "
        f"report and a clean one are indistinguishable:\n{combined}"
    )
