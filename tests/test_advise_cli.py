"""`apipe advise` CLI: both signals, both renderings, read-only, exit codes."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline.cli import main


def _run(*args):
    return main([*args])


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _capture(capsys):
    return capsys.readouterr().out


@pytest.fixture
def js_repo(tmp_path):
    repo = tmp_path / "jsrepo"
    _write(repo / "src" / "index.js", "module.exports = {};\n")
    _write(repo / "package.json", '{"dependencies": {"left-pad": "^1.0.0"}}\n')
    return repo


class TestCliContract:
    def test_json_rendering_is_valid_json_with_the_contract_keys(self, js_repo, capsys):
        assert _run(
            "advise", "--signal", "typescript", "--repo", str(js_repo), "--json"
        ) == 0
        bundle = json.loads(_capture(capsys))
        assert set(bundle) >= {
            "signal", "detected", "verdict", "options", "recommendation",
            "as_of", "evidence_age_hours",
        }

    def test_human_rendering_is_not_json_but_reads(self, js_repo, capsys):
        assert _run("advise", "--signal", "typescript", "--repo", str(js_repo)) == 0
        out = _capture(capsys)
        assert "signal: typescript" in out
        assert "verdict:" in out
        assert "advisory" in out

    def test_human_rendering_ends_with_the_advisory_not_a_bare_boolean(self, js_repo, capsys):
        """`advisory` is both a flag and the sentence; the rendering must read it."""
        assert _run("advise", "--signal", "typescript", "--repo", str(js_repo)) == 0
        out = _capture(capsys).strip().splitlines()
        assert out[-1].strip() == (
            "Advisory evidence only: a human decides. Confidence is capped at 0.8 "
            "because this tool measures, it does not choose."
        )

    def test_human_rendering_shows_evidence_for_every_claim(self, js_repo, capsys):
        assert _run("advise", "--signal", "typescript", "--repo", str(js_repo)) == 0
        lines = _capture(capsys).splitlines()
        for index, line in enumerate(lines):
            if line.strip().startswith(("+ benefit:", "+ cost:", "! blocked by")):
                assert lines[index + 1].strip().startswith("evidence:"), line

    def test_both_renderings_describe_the_same_verdict(self, js_repo, capsys):
        _run("advise", "--signal", "typescript", "--repo", str(js_repo), "--json")
        as_json = json.loads(_capture(capsys))
        _run("advise", "--signal", "typescript", "--repo", str(js_repo))
        human = _capture(capsys)
        assert f"verdict: {as_json['verdict']}" in human

    def test_architecture_signal_runs_from_the_cli(self, js_repo, capsys):
        assert _run(
            "advise", "--signal", "architecture", "--repo", str(js_repo), "--json"
        ) == 0
        assert json.loads(_capture(capsys))["signal"] == "architecture"

    def test_signal_is_required(self, js_repo):
        with pytest.raises(SystemExit) as excinfo:
            _run("advise", "--repo", str(js_repo))
        assert excinfo.value.code != 0

    def test_unknown_signal_exits_two(self, js_repo):
        """Exit 2 is the repo-wide 'config error' code, at the process boundary."""
        import subprocess
        import sys

        argv = ["advise", "--signal", "rust", "--repo", str(js_repo)]
        proc = subprocess.run(
            [
                sys.executable, "-c",
                "import sys; from agentic_pipeline.cli import main; "
                "sys.exit(main(sys.argv[1:]))",
                *argv,
            ],
            capture_output=True, text=True,
            cwd=str(Path(__file__).resolve().parents[1]),
        )
        assert proc.returncode == 2
        assert "rust" in proc.stderr

    def test_missing_repo_exits_two(self, tmp_path, capsys):
        assert _run(
            "advise", "--signal", "architecture", "--repo", str(tmp_path / "nope")
        ) == 2
        assert "does not exist" in capsys.readouterr().err

    def test_offline_is_the_default_so_no_run_needs_a_network(self, js_repo, capsys):
        assert _run(
            "advise", "--signal", "typescript", "--repo", str(js_repo), "--json"
        ) == 0
        bundle = json.loads(_capture(capsys))
        blocked = bundle["options"][0]["blocked_by"]
        assert blocked and "offline" in blocked[0]["reason"]


class TestCliIsReadOnly:
    def test_working_tree_is_byte_identical_after_a_run(self, js_repo, capsys):
        def git(*args):
            return subprocess.run(
                ["git", *args], cwd=js_repo, check=True, capture_output=True, text=True
            )

        git("init", "-b", "main")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        _write(js_repo / ".gitignore", ".apipe/\n")
        git("add", "-A")
        git("commit", "-m", "init")

        def snapshot():
            files = {
                p.relative_to(js_repo).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(js_repo.rglob("*"))
                if p.is_file() and ".git/" not in f"{p.relative_to(js_repo)}/"
            }
            status = git("status", "--porcelain").stdout
            return files, status

        before = snapshot()
        for signal in ("typescript", "architecture"):
            assert _run(
                "advise", "--signal", signal, "--repo", str(js_repo), "--json"
            ) == 0
        capsys.readouterr()
        after = snapshot()
        assert after[0] == before[0], "advise modified a file in the working tree"
        assert after[1] == before[1] == "", "advise dirtied the git working tree"

    def test_graph_snapshot_mtime_is_untouched(self, tmp_path, capsys):
        """A missing snapshot stays missing; advise never creates one."""
        repo = tmp_path / "jsrepo"
        _write(repo / "src" / "index.js", "module.exports = {};\n")
        _write(repo / "package.json", '{"dependencies": {"left-pad": "^1.0.0"}}\n')
        assert _run(
            "advise", "--signal", "typescript", "--repo", str(repo), "--json"
        ) == 0
        assert not (repo / ".apipe" / "graph" / "repo.duckdb").exists()

    def test_an_existing_snapshot_keeps_its_mtime(self, tmp_path, capsys):
        """A real snapshot is read, never rewritten, never re-indexed."""
        from agentic_pipeline.repo_graph import build_graph

        repo = tmp_path / "pyrepo"
        _write(repo / "src" / "app.py", "def greet():\n    return 'hi'\n")
        report = build_graph(repo)
        before = (report.store_path.stat().st_mtime_ns, report.store_path.stat().st_size)

        assert _run(
            "advise", "--signal", "typescript", "--repo", str(repo), "--json"
        ) == 0
        capsys.readouterr()
        after = (report.store_path.stat().st_mtime_ns, report.store_path.stat().st_size)
        assert after == before
