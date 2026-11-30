import json
import subprocess
from types import SimpleNamespace

from agentic_pipeline import harness_inventory


def test_inventory_runs_only_version_and_never_claims_delegation(monkeypatch):
    calls = []
    monkeypatch.setattr(harness_inventory.shutil, "which", lambda name: f"/bin/{name}")

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="tool 1.2.3\n")

    monkeypatch.setattr(harness_inventory.subprocess, "run", run)
    rows = harness_inventory.inventory()
    assert [row["harness"] for row in rows] == ["codex", "opencode", "claude"]
    assert all(row["status"] == "available" and row["version"] == "tool 1.2.3" for row in rows)
    assert all(row["delegation"] == "unverified" for row in rows)
    assert [argv for argv, _ in calls] == [[f"/bin/{name}", "--version"] for name in harness_inventory.HARNESSES]
    assert all(kwargs["timeout"] == 5 and kwargs["stdin"] == subprocess.DEVNULL for _, kwargs in calls)


def test_missing_timeout_and_failed_version_are_distinct(monkeypatch):
    monkeypatch.setattr(harness_inventory.shutil, "which", lambda name: None if name == "codex" else name)

    def run(argv, **kwargs):
        if argv[0] == "opencode":
            raise subprocess.TimeoutExpired(argv, 5)
        raise OSError("executable could not be started")

    monkeypatch.setattr(harness_inventory.subprocess, "run", run)
    rows = harness_inventory.inventory()
    assert [row["status"] for row in rows] == ["missing", "timeout", "error"]
    assert all(row["version"] is None and row["delegation"] == "unverified" for row in rows)


def test_invalid_output_and_nonzero_exit_are_not_versions(monkeypatch):
    monkeypatch.setattr(harness_inventory.shutil, "which", lambda name: name)
    responses = iter([SimpleNamespace(returncode=0, stdout="not a version"),
                      SimpleNamespace(returncode=1, stdout="1.2.3"),
                      SimpleNamespace(returncode=0, stdout="")])
    monkeypatch.setattr(harness_inventory.subprocess, "run", lambda *a, **kw: next(responses))
    assert all(row["status"] == "error" for row in harness_inventory.inventory())


def test_main_emits_json(monkeypatch, capsys):
    monkeypatch.setattr(harness_inventory.shutil, "which", lambda name: None)
    harness_inventory.main()
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 3 and all(row["status"] == "missing" for row in rows)
