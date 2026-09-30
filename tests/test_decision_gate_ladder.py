"""The `decision-citation` gate inside the full ladder and the vendored copy.

Two surfaces the gate test file does not reach: the gate's position in the
ladder (a FAIL must not be masked by an earlier gate, and the full run must
still be green with no records), and the vendored `.hermes/pipeline/` copy CI
actually executes.
"""

from __future__ import annotations

import json
import subprocess
import sys

from hermes_pipeline.cli import main
from hermes_pipeline.init import vendor_pipeline

PR_BODY = "## Requirements\nr\n\n## Acceptance\na\n\n## Decisions\n\nnone\n"
CLEAN = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n+++ b/src/app.py\n@@ -0,0 +1,2 @@\n"
    "+def parse():\n+    return 1\n"
)


def _repo(tmp_path):
    r = tmp_path / "repo"
    (r / ".hermes").mkdir(parents=True)
    (r / "src").mkdir()
    (r / "src/app.py").write_text("x = 1\n")
    return r


def _set(repo, key, **kwargs):
    args = [
        "decisions", "set", key,
        "--status", kwargs.pop("status", "accepted"),
        "--scope", kwargs.pop("scope", "src"),
        "--decided-by", "janne",
        "--decision", "One directory per use-case.",
        "--why", "w", "--rejected-because", "r", "--revisit-when", "Never",
        "--repo", str(repo),
    ]
    for flag, value in kwargs.items():
        args += [f"--{flag.replace('_', '-')}", value]
    return main(args)


def _run(repo, pr_body, gates=()):
    (repo / "d.patch").write_text(CLEAN, encoding="utf-8")
    (repo / "body.md").write_text(pr_body, encoding="utf-8")
    args = [
        "check", "--repo", str(repo), "--diff", str(repo / "d.patch"),
        "--pr-body", str(repo / "body.md"),
    ]
    code = main([*args, *gates])
    artifact = json.loads(
        (repo / ".hermes" / "artifacts" / "last-check.json").read_text()
    )
    return code, {g["name"]: g for g in artifact["gates"]}


class TestLadderIntegration:
    def test_the_gate_runs_in_the_full_ladder_with_no_records(self, tmp_path, capsys):
        repo = _repo(tmp_path)
        code, gates = _run(repo, PR_BODY)
        capsys.readouterr()
        assert code == 0
        assert gates["decision-citation"]["status"] == "PASS"

    def test_the_gate_is_ordered_after_pr_checklist_and_before_unit(self, tmp_path):
        repo = _repo(tmp_path)
        (repo / ".hermes" / "pipeline.yaml").write_text(
            'version: 1\ngates:\n  unit: { cmd: "true" }\n'
        )
        _run(repo, PR_BODY)
        artifact = json.loads(
            (repo / ".hermes" / "artifacts" / "last-check.json").read_text()
        )
        names = [g["name"] for g in artifact["gates"]]
        assert names.index("pr-checklist") < names.index("decision-citation")
        assert names.index("decision-citation") < names.index("unit")

    def test_an_earlier_failure_still_reports_the_citation_gate_as_skipped(self, tmp_path):
        repo = _repo(tmp_path)
        _set(repo, "architecture-style", scope="src")
        bad = (
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n+++ b/src/app.py\n@@ -0,0 +1 @@\n"
            "+# TODO finish this\n"  # g0:allow:TODO t_f74eff0b (fixture: g0 must be fed a TODO to catch one)
        )
        (repo / "d.patch").write_text(bad, encoding="utf-8")
        (repo / "body.md").write_text(PR_BODY, encoding="utf-8")
        code = main([
            "check", "--repo", str(repo), "--diff", str(repo / "d.patch"),
            "--pr-body", str(repo / "body.md"),
        ])
        gates = {
            g["name"]: g
            for g in json.loads(
                (repo / ".hermes" / "artifacts" / "last-check.json").read_text()
            )["gates"]
        }
        assert code == 1
        assert gates["g0-laziness"]["status"] == "FAIL"
        assert gates["decision-citation"]["status"] == "SKIP"

    def test_a_deleted_file_under_a_governed_scope_still_triggers(self, tmp_path, capsys):
        """D1.5 says a CHANGED file. A deletion is a change: removing code a
        decision governs is exactly when the decision's standing matters."""
        repo = _repo(tmp_path)
        _set(repo, "architecture-style", scope="src")
        deleted = (
            "diff --git a/src/old.py b/src/old.py\n"
            "deleted file mode 100644\n"
            "--- a/src/old.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n"
            "-x = 1\n-y = 2\n"
        )
        (repo / "d.patch").write_text(deleted, encoding="utf-8")
        (repo / "body.md").write_text(PR_BODY, encoding="utf-8")
        code = main([
            "check", "--repo", str(repo), "--diff", str(repo / "d.patch"),
            "--pr-body", str(repo / "body.md"), "decision-citation",
        ])
        out = capsys.readouterr()
        assert code == 1
        assert "architecture-style" in out.out

    def test_the_index_is_never_consulted_by_the_gate(self, tmp_path, capsys):
        """The gate reads the records on disk. A stale/missing index must not
        change its verdict — drift is `decisions check`'s job."""
        repo = _repo(tmp_path)
        _set(repo, "architecture-style", scope="src")
        capsys.readouterr()
        code, gates = _run(repo, PR_BODY)
        capsys.readouterr()
        assert code == 1
        assert gates["decision-citation"]["status"] == "FAIL"
        assert not (repo / ".hermes" / "decisions.json").exists()


class TestVendoredCopy:
    def test_vendored_gates_run_in_a_fresh_checkout(self, tmp_path):
        """CI executes .hermes/pipeline/run_gate.py with only pyyaml."""
        checkout = tmp_path / "checkout"
        checkout.mkdir()
        (checkout / ".hermes").mkdir()
        vendor_pipeline(checkout)
        (checkout / ".hermes" / "pipeline.yaml").write_text("version: 1\n")
        subprocess.run(["git", "init", "-q"], cwd=checkout, check=True)
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t",
             "commit", "-q", "--allow-empty", "-m", "init"],
            cwd=checkout, check=True,
        )
        env = {
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "HOME": str(tmp_path),
            # main names the diff (no HEAD~1 fallback); the generated
            # workflow sets this, the fresh checkout here must too.
            # A declared diff that names no files is EMPTY and runs no gate
            # (card t_f4729c55), so stage the vendored tree: `git diff HEAD`
            # must have something to scan for the gate to be planned.
            "HPIPE_DIFF_SOURCE": "HEAD",
        }
        subprocess.run(["git", "add", "-A"], cwd=checkout, check=True)
        proc = subprocess.run(
            [sys.executable, str(checkout / ".hermes" / "pipeline" / "run_gate.py"),
             "decision-citation"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        data = json.loads(
            (checkout / ".hermes" / "artifacts" / "last-check.json").read_text()
        )
        assert data["exit_code"] == 0
        assert [g["name"] for g in data["gates"]] == ["decision-citation"]

    def test_decisions_module_is_vendored(self, tmp_path):
        target = tmp_path / "target"
        names = {f.name for f in vendor_pipeline(target)}
        assert "decisions.py" in names
        text = (target / ".hermes" / "pipeline" / "decisions.py").read_text()
        assert "from ." not in text
        assert "hermes_pipeline" not in text
