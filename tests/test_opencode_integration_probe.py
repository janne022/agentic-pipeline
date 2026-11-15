import importlib.util
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    "opencode_integration_probe",
    Path(__file__).resolve().parents[1] / "scripts" / "probe_opencode_integration.py",
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def test_scratch_rejects_ancestor_repo_or_agent_configuration(tmp_path):
    scratch = tmp_path / "project" / "scratch"
    scratch.mkdir(parents=True)
    (scratch.parent / "opencode.json").write_text("{}", encoding="utf-8")
    assert probe.safe_scratch(scratch) is False
    (scratch.parent / "opencode.json").unlink()
    (scratch.parent / ".git").mkdir()
    assert probe.safe_scratch(scratch) is False
    (scratch.parent / ".git").rmdir()
    assert probe.safe_scratch(scratch) is True


def test_tool_names_are_structural_only():
    observation = {"tool_calls": [{"tool": "read"}, {"tool": "write"}, {"tool": None}]}
    assert probe.tool_names(observation) == ["read", "write"]
    assert probe.tool_names({}) == []
