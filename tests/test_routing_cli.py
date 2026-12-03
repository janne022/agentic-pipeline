"""``apipe routing show``: read-only view of the effective model policy (#360)."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline.cli import main
from agentic_pipeline.model_routing import validate_model_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE = REPO_ROOT / "tests/fixtures/model-policy-plan-vs-implement.json"


def _repo(tmp_path: Path, text: str | None) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    if text is not None:
        (root / ".apipe").mkdir()
        (root / ".apipe/model-policy.json").write_text(text, encoding="utf-8")
    return root


@pytest.fixture
def repo(tmp_path):
    return _repo(tmp_path, FIXTURE.read_text(encoding="utf-8"))


def _rows(capsys, *argv: str) -> tuple[int, list[dict]]:
    code = main(["routing", "show", "--json", *argv])
    return code, json.loads(capsys.readouterr().out)["rows"]


def test_fixture_is_valid_and_plan_differs_from_implement():
    validate_model_policy(json.loads(FIXTURE.read_text(encoding="utf-8")))


def test_json_shows_different_models_for_plan_and_implement(repo, capsys):
    code, rows = _rows(capsys, "--repo", str(repo))
    assert code == 0
    by = {(r["stage"], r["role"]): r for r in rows}
    assert by[("plan", None)]["model"] != by[("implement", None)]["model"]
    assert by[("plan", None)]["route_layer"] == "global"
    assert ("review", "qa-judge") in by
    assert by[("review", "qa-judge")]["route_layer"] == "project"
    assert {"stage", "role", "tier", "provider", "model", "route_layer", "binding_layer"} <= set(rows[0])


def test_text_output_shows_both_models(repo, capsys):
    assert main(["routing", "show", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    plan = next(line for line in out.splitlines() if line.startswith("plan"))
    impl = next(line for line in out.splitlines() if line.startswith("implement"))
    assert "gpt-6.1-sol" in plan and "gpt-6-luna" in impl


def test_harness_override_reports_harness_layer(repo, capsys):
    code, rows = _rows(capsys, "--repo", str(repo), "--harness", "codex", "--stage", "implement")
    assert code == 0 and len(rows) == 1
    assert rows[0]["route_layer"] == "harness" and rows[0]["model"] == "gpt-6.1-sol"


@pytest.mark.parametrize("flag,value,code_name", [
    ("--stage", "bogus", "unknown_stage"),
    ("--role", "bogus", "unknown_role"),
    ("--harness", "bogus", "unknown_harness"),
])
def test_unknown_filter_exits_1_with_typed_code(repo, capsys, flag, value, code_name):
    args = ["routing", "show", "--repo", str(repo), flag, value]
    if flag == "--role":
        args += ["--stage", "plan"]
    assert main(args) == 1
    assert code_name in capsys.readouterr().err


def test_listing_row_error_is_shown_and_exit_is_1(tmp_path, capsys):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    data["tiers"]["cheap"] = {"provider": "", "model": ""}
    repo = _repo(tmp_path, json.dumps(data))
    code, rows = _rows(capsys, "--repo", str(repo))
    assert code == 1
    research = next(r for r in rows if r["stage"] == "research")
    assert research["error"] == "model_unconfigured"
    assert any("error" not in r for r in rows)


def test_missing_policy_exits_2(tmp_path, capsys):
    repo = _repo(tmp_path, None)
    assert main(["routing", "show", "--repo", str(repo)]) == 2
    assert "model-policy.json" in capsys.readouterr().err


def test_invalid_policy_exits_2(tmp_path, capsys):
    repo = _repo(tmp_path, '{"schema_version": 1}')
    assert main(["routing", "show", "--repo", str(repo)]) == 2
    assert capsys.readouterr().err.strip()


def test_untrusted_root_exits_2(tmp_path, capsys):
    assert main(["routing", "show", "--repo", str(tmp_path)]) == 2
    assert "untrusted" in capsys.readouterr().err


def test_command_writes_no_file(repo, capsys):
    def snapshot():
        return {p: p.stat().st_mtime_ns for p in repo.rglob("*") if ".git" not in p.parts and p.is_file()}

    before = snapshot()
    main(["routing", "show", "--repo", str(repo)])
    main(["routing", "show", "--repo", str(repo), "--json", "--harness", "codex"])
    capsys.readouterr()
    assert snapshot() == before


def test_docs_json_examples_validate():
    text = (REPO_ROOT / "docs/model-routing.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```json\n(.*?)```", text, flags=re.S)
    assert len(blocks) >= 3
    harnesses = set()
    for block in blocks:
        policy = validate_model_policy(json.loads(block))
        harnesses |= set(policy["harnesses"])
    assert {"claude", "codex", "opencode"} <= harnesses
