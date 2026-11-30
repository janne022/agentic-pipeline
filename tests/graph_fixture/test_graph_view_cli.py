"""Behavior tests for the `apipe graph view` command.

The export path must be a real command whose output the view reads, so these
tests drive the CLI exactly as a person or an agent would and assert on what
comes back.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from agentic_pipeline.cli import main


def _commit(repo: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Graph Test",
            "-c",
            "user.email=graph@example.invalid",
            "commit",
            "-q",
            "-m",
            "seed",
        ],
        cwd=repo,
        check=True,
    )
    return repo


@pytest.fixture
def seeded(tmp_path: Path) -> Path:
    repo = tmp_path / "cli-repo"
    src = repo / "src"
    src.mkdir(parents=True)
    (src / "app.py").write_text(
        "from .service import make_greeting\n\n"
        "def greet(name: str) -> str:\n"
        "    return make_greeting(name)\n",
        encoding="utf-8",
    )
    (src / "service.py").write_text(
        "def make_greeting(name: str) -> str:\n    return f'Hi {name}'\n",
        encoding="utf-8",
    )
    (src / "README.md").write_text("# Service\n", encoding="utf-8")
    return _commit(repo)


class TestGraphViewCommand:
    def test_view_without_a_snapshot_fails_with_the_build_command(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        repo = tmp_path / "bare"
        repo.mkdir()

        exit_code = main(["graph", "view", "--repo", str(repo)])

        assert exit_code == 2
        err = capsys.readouterr().err
        assert "no graph snapshot" in err
        assert "apipe graph build" in err

    def test_view_builds_the_snapshot_on_request(
        self, seeded: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        exit_code = main(["graph", "view", "--repo", str(seeded), "--build"])

        assert exit_code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["repo"] == "cli-repo"

    def test_view_emits_the_four_views_from_one_command(
        self, seeded: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["graph", "view", "--repo", str(seeded), "--build"])

        payload = json.loads(capsys.readouterr().out)
        assert payload["system_tree"]["kind"] == "service"
        assert payload["service_interior"]["service"] == "cli-repo"
        assert isinstance(payload["contracts"], list)
        assert payload["provenance"]["syntactic"]["verified"] is False

    def test_out_writes_a_file_the_view_can_read(
        self, seeded: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        target = tmp_path / "artifacts" / "graph.json"

        exit_code = main(
            ["graph", "view", "--repo", str(seeded), "--build", "--out", str(target)]
        )

        assert exit_code == 0
        payload = json.loads(target.read_text(encoding="utf-8"))
        assert payload["repo"] == "cli-repo"
        assert "wrote" in capsys.readouterr().err

    def test_stdout_is_json_only_so_a_pipe_cannot_capture_prose(
        self, seeded: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["graph", "view", "--repo", str(seeded), "--build"])

        out = capsys.readouterr().out
        json.loads(out)

    def test_projection_reports_no_snapshot_build_when_one_already_exists(
        self, seeded: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["graph", "view", "--repo", str(seeded), "--build"])
        capsys.readouterr()

        exit_code = main(["graph", "view", "--repo", str(seeded)])

        assert exit_code == 0
        json.loads(capsys.readouterr().out)

    def test_existing_query_kinds_are_untouched_by_the_view_command(
        self, seeded: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["graph", "build", "--repo", str(seeded)])
        capsys.readouterr()

        exit_code = main(
            ["graph", "query", "--repo", str(seeded), "definition", "greet"]
        )

        assert exit_code == 0
        rows = json.loads(capsys.readouterr().out)
        assert rows and rows[0]["name"] == "greet"
