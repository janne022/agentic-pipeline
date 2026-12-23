"""Generated CI says when the decision check's file or step is missing (#762).

Everything goes through the CLI entry point, in temporary repositories.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from agentic_pipeline.cli import main
from agentic_pipeline.decisions import index_text, write_record

STEP = "Check decision records"
MANIFEST = "version: 1\nstacks: [python]\n"
RELEASE = ("gate_source:\n  mode: release\n  version: \"1.2.3\"\n"
           f"  sha256: \"{'a' * 64}\"\n")


def _repo(root: Path, extra: str = "") -> Path:
    manifest = root / ".apipe" / "pipeline.yaml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(MANIFEST + extra, encoding="utf-8")
    return root


def _record(root: Path) -> None:
    write_record(
        root, "one-thing", status="proposed", decided_by="owner",
        decided_at="2026-01-02", scope="*", decision="Do it.", why="Because.",
        rejected_because="Nothing.", revisit_when="Never.",
    )


def _index(root: Path) -> None:
    (root / ".apipe" / "decisions.json").write_text(index_text(root), encoding="utf-8")


def _workflow(root: Path) -> Path:
    return root / ".github" / "workflows" / "pipeline.yml"


def _steps(root: Path) -> list[str]:
    jobs = yaml.safe_load(_workflow(root).read_text(encoding="utf-8"))["jobs"]
    return [s.get("name") for s in jobs["decision-citation"]["steps"]]


def _ci_template(root: Path, capsys) -> str:
    capsys.readouterr()
    assert main(["ci-template", "--repo", str(root)]) == 0
    assert _workflow(root).is_file()
    return capsys.readouterr().err


def _init(root: Path) -> None:
    assert main(["init", "--repo", str(root)]) == 0


class TestMissingVendoredFile:
    def test_every_called_file_that_is_missing_is_named(self, tmp_path, capsys):
        _record(_repo(tmp_path))
        err = _ci_template(tmp_path, capsys)
        for name in ("run_gate.py", "decisionscheck.py"):
            assert f".apipe/pipeline/{name}" in err
        assert "apipe init" in err

    def test_only_the_missing_file_is_named(self, tmp_path, capsys):
        _record(_repo(tmp_path))
        _init(tmp_path)
        (tmp_path / ".apipe" / "pipeline" / "decisionscheck.py").unlink()
        err = _ci_template(tmp_path, capsys)
        assert ".apipe/pipeline/decisionscheck.py" in err
        assert "apipe init" in err
        assert "run_gate.py" not in err

    def test_the_list_comes_from_the_generated_workflow(self, tmp_path, capsys):
        """A step nobody listed anywhere is covered: a command gate's own call."""
        _repo(tmp_path, "gates:\n  unit: { cmd: python -B .apipe/pipeline/ownstep.py }\n")
        _init(tmp_path)
        err = _ci_template(tmp_path, capsys)
        assert ".apipe/pipeline/ownstep.py" in err
        assert "apipe init" not in err
        assert "run_gate.py" not in err

    def test_no_warning_when_the_files_are_there(self, tmp_path, capsys):
        _record(_repo(tmp_path))
        _init(tmp_path)
        assert _ci_template(tmp_path, capsys) == ""

    def test_no_records_no_index_no_warning(self, tmp_path, capsys):
        _repo(tmp_path)
        _init(tmp_path)
        (tmp_path / ".apipe" / "pipeline" / "decisionscheck.py").unlink()
        assert _ci_template(tmp_path, capsys) == ""
        assert STEP not in _steps(tmp_path)

    def test_release_mode_calls_no_vendored_file(self, tmp_path, capsys):
        _record(_repo(tmp_path, RELEASE))
        assert _ci_template(tmp_path, capsys) == ""


def _decisions_check(root: Path, capsys) -> tuple[int, str]:
    capsys.readouterr()
    code = main(["decisions", "check", "--repo", str(root)])
    return code, capsys.readouterr().err


def _doctor(root: Path, capsys) -> str:
    capsys.readouterr()
    assert main(["install", "doctor", "--harness", "claude", "--repo", str(root)]) == 1
    return capsys.readouterr().out


def _stale_workflow(root: Path, capsys) -> None:
    """A workflow generated before the repository had records or an index."""
    _repo(root)
    _init(root)
    _ci_template(root, capsys)
    assert STEP not in _steps(root)


class TestMissingStep:
    def test_a_record_added_later_is_reported_and_repaired(self, tmp_path, capsys):
        _stale_workflow(tmp_path, capsys)
        _record(tmp_path)
        _index(tmp_path)

        code, err = _decisions_check(tmp_path, capsys)
        assert code == 1
        assert STEP in err and "apipe ci-template" in err
        out = _doctor(tmp_path, capsys)
        assert STEP in out and "apipe ci-template" in out

        _ci_template(tmp_path, capsys)
        assert STEP in _steps(tmp_path)
        assert _decisions_check(tmp_path, capsys) == (0, "")
        assert STEP not in _doctor(tmp_path, capsys)

    def test_an_index_without_records_is_reported_and_repaired(self, tmp_path, capsys):
        _stale_workflow(tmp_path, capsys)
        _index(tmp_path)

        code, err = _decisions_check(tmp_path, capsys)
        assert code == 1
        assert STEP in err and "apipe ci-template" in err
        assert STEP in _doctor(tmp_path, capsys)

        _ci_template(tmp_path, capsys)
        assert STEP in _steps(tmp_path)
        assert _decisions_check(tmp_path, capsys)[0] == 0

    def test_json_report_carries_the_finding_and_no_index_drift(self, tmp_path, capsys):
        _stale_workflow(tmp_path, capsys)
        _record(tmp_path)
        _index(tmp_path)
        capsys.readouterr()
        assert main(["decisions", "check", "--repo", str(tmp_path), "--json"]) == 1
        report = json.loads(capsys.readouterr().out)
        assert report["ok"] is False and report["drift"] is False
        assert any(STEP in e for e in report["errors"])

    def test_an_unparsable_generated_workflow_is_reported(self, tmp_path, capsys):
        _stale_workflow(tmp_path, capsys)
        _record(tmp_path)
        _index(tmp_path)
        header = _workflow(tmp_path).read_text(encoding="utf-8").splitlines()[0]
        _workflow(tmp_path).write_text(header + "\njobs: [\n", encoding="utf-8")
        code, err = _decisions_check(tmp_path, capsys)
        assert code == 1
        assert "apipe ci-template" in err

    def test_without_records_or_index_nothing_is_reported(self, tmp_path, capsys):
        _stale_workflow(tmp_path, capsys)
        assert _decisions_check(tmp_path, capsys) == (0, "")
        assert STEP not in _doctor(tmp_path, capsys)

    @pytest.mark.parametrize("own", [None, "on: push\njobs: {}\n"])
    def test_a_workflow_apipe_did_not_generate_is_not_reported(self, tmp_path, capsys, own):
        _record(_repo(tmp_path))
        _index(tmp_path)
        if own is not None:
            _workflow(tmp_path).parent.mkdir(parents=True)
            _workflow(tmp_path).write_text(own, encoding="utf-8")
        assert _decisions_check(tmp_path, capsys) == (0, "")
