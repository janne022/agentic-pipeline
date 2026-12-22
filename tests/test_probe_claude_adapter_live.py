"""Offline tests for the owner-run live probe (#136). No real ``claude`` is started."""
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent / "conformance"))

from claude_fake import FakeClaudeTransport  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "probe_claude_adapter_live.py"


def load_probe():
    spec = importlib.util.spec_from_file_location("probe_claude_adapter_live", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CompletingTransport(FakeClaudeTransport):
    def launch(self, argv, cwd, env=None):
        super().launch(argv, cwd, env)
        self.complete()


class StillRunningTransport(CompletingTransport):
    def launch(self, argv, cwd, env=None):
        super().launch(argv, cwd, env)
        self.code = None  # result event delivered, process not yet gone


class LockedTempDir:
    """Stands in for TemporaryDirectory when Windows refuses to remove the directory."""

    def __init__(self, prefix="", ignore_cleanup_errors=False):
        self.name = tempfile.mkdtemp(prefix=prefix)

    def cleanup(self):
        raise PermissionError("[WinError 32] being used by another process: " + self.name)


def test_report_survives_cleanup_failure(monkeypatch):
    probe = load_probe()
    created = []

    def factory(*a, **kw):
        d = LockedTempDir(*a, **kw)
        created.append(d.name)
        return d

    monkeypatch.setattr(probe.tempfile, "TemporaryDirectory", factory)
    try:
        report = probe.run_probe(5.0, transport_factory=CompletingTransport, exit_wait=1.0)
    finally:
        for name in created:
            shutil.rmtree(name, ignore_errors=True)
    assert report["status"] == "observed"
    assert "PermissionError" in report["cleanup_error"]
    assert report["leftover_path"] == created[0]
    for role in ("qa-judge", "backend-worker"):
        assert report["observed"][role]["process_exited_after_terminal"] is True
        assert report["observed"][role]["seconds_to_exit"] is not None
    json.dumps(report)


def test_clean_run_has_no_cleanup_error():
    report = load_probe().run_probe(5.0, transport_factory=CompletingTransport, exit_wait=1.0)
    assert report["status"] == "observed"
    assert "cleanup_error" not in report and "leftover_path" not in report


def test_process_that_does_not_exit_is_recorded_not_killed():
    report = load_probe().run_probe(5.0, transport_factory=StillRunningTransport, exit_wait=0.2)
    entry = report["observed"]["qa-judge"]
    assert entry["process_exited_after_terminal"] is False
    assert entry["seconds_to_exit"] is None


def test_dry_run_exits_zero(capsys, monkeypatch):
    probe = load_probe()
    monkeypatch.setattr(sys, "argv", ["probe"])
    assert probe.main() == 0
    assert "dry" in capsys.readouterr().out
