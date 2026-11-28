"""#429: no fallback downgrade for a release pin, and no TOCTOU on the cached wheel."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_pipeline import guard_adapter

WHEEL_NAME = "hermes_pipeline-0.1.1-py3-none-any.whl"
BAD_PIN = ("version: 1\ngate_source:\n  mode: release\n  version: \"0.1.1\"\n"
           "  sha256: \"zz\"\n")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   cwd=repo, check=True, capture_output=True)


def _target(tmp_path: Path, manifest: str, *, vendored_copy: bool = True) -> Path:
    repo = tmp_path / "target"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "a.txt").write_text("x\n")
    (repo / ".hermes").mkdir()
    (repo / ".hermes" / "pipeline.yaml").write_text(manifest, encoding="utf-8")
    if vendored_copy:
        (repo / ".hermes" / "pipeline").mkdir()
        (repo / ".hermes" / "pipeline" / "run_gate.py").write_text("import sys\nsys.exit(0)\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


@pytest.fixture
def env(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "uvx.log"
    stub = bindir / "uvx"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"open({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HPIPE_GATE_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(guard_adapter, "_push_base", lambda cwd: "main")
    monkeypatch.delenv("HPIPE_DIFF_SOURCE", raising=False)
    return log


def _record_runs(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []
    real = subprocess.run

    def spy(cmd, *a, **k):
        calls.append(list(cmd))
        return real(cmd, *a, **k)

    monkeypatch.setattr(subprocess, "run", spy)
    return calls


# ------------------------------------------------------------ R1


def test_invalid_release_pin_blocks_instead_of_running_the_vendored_runner(
        tmp_path, env, monkeypatch):
    repo = _target(tmp_path, BAD_PIN)
    calls = _record_runs(monkeypatch)
    failures = guard_adapter.push_gate_failures(str(repo), "HEAD")
    assert len(failures) == 1
    assert failures[0].startswith("[gate-source] .hermes/pipeline.yaml pins release gates "
                                  "but does not validate (")
    assert failures[0].endswith("); refusing to fall back to the vendored copy. "
                                "Fix the manifest.")
    assert "gate_source.sha256" in failures[0]
    assert not any("run_gate.py" in part for c in calls for part in c)
    assert not env.exists()


def test_broken_yaml_still_falls_back_to_the_vendored_runner(tmp_path, env, monkeypatch):
    repo = _target(tmp_path, "version: [unclosed\n")
    calls = _record_runs(monkeypatch)
    assert guard_adapter.push_gate_failures(str(repo), "HEAD") == []
    assert any(c[:2] == ["uv", "run"] and c[-2].endswith("run_gate.py") for c in calls)


def test_non_release_invalid_manifest_still_falls_back(tmp_path, env):
    repo = _target(tmp_path, "version: 1\ngate_source: {mode: bogus}\n")
    assert guard_adapter.push_gate_failures(str(repo), "HEAD") == []


def test_unparseable_raw_yaml_helper_is_not_a_release_pin(tmp_path):
    repo = _target(tmp_path, "- just\n- a list\n")
    assert guard_adapter._pins_release(repo) is False
    repo2 = tmp_path / "none"
    repo2.mkdir()
    assert guard_adapter._pins_release(repo2) is False


# ------------------------------------------------------------ R2


def _source(tmp_path: Path):
    payload = b"fake wheel bytes\n"
    sha = hashlib.sha256(payload).hexdigest()
    src = SimpleNamespace(sha256=sha, wheel_name=WHEEL_NAME, url="https://x.invalid/w.whl")
    return src, payload, sha


def _cleanup(path: Path) -> None:
    import shutil

    shutil.rmtree(path.parent, ignore_errors=True)


def test_cached_wheel_is_returned_as_a_private_copy(tmp_path, env, monkeypatch):
    src, payload, sha = _source(tmp_path)
    cached = tmp_path / "cache" / sha / WHEEL_NAME
    cached.parent.mkdir(parents=True)
    cached.write_bytes(payload)
    monkeypatch.setattr(guard_adapter, "_download",
                        lambda u, d: pytest.fail("no network expected"))
    path = guard_adapter.ensure_gate_wheel(src)
    try:
        cached.write_bytes(b"swapped after verification")
        assert path.read_bytes() == payload
        assert path.name == WHEEL_NAME
        assert path.parent != cached.parent
        assert (tmp_path / "cache") not in path.parents
        if os.name == "posix":
            assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    finally:
        _cleanup(path)


def test_downloaded_wheel_is_cached_but_a_private_copy_is_returned(tmp_path, env, monkeypatch):
    src, payload, sha = _source(tmp_path)
    monkeypatch.setattr(guard_adapter, "_download", lambda u, d: d.write_bytes(payload))
    path = guard_adapter.ensure_gate_wheel(src)
    try:
        cached = tmp_path / "cache" / sha / WHEEL_NAME
        assert cached.read_bytes() == payload
        assert path.parent != cached.parent
        cached.write_bytes(b"other")
        assert path.read_bytes() == payload
    finally:
        _cleanup(path)


def test_a_bad_download_is_not_cached_and_leaves_no_temp_dir(tmp_path, env, monkeypatch):
    src, _payload, sha = _source(tmp_path)
    monkeypatch.setattr(guard_adapter, "_download", lambda u, d: d.write_bytes(b"evil"))
    with pytest.raises(guard_adapter.GateSourceError):
        guard_adapter.ensure_gate_wheel(src)
    assert not (tmp_path / "cache" / sha / WHEEL_NAME).exists()


def test_push_removes_the_private_wheel_dir(tmp_path, env, monkeypatch):
    payload = b"fake wheel bytes for push\n"
    sha = hashlib.sha256(payload).hexdigest()
    manifest = (f"version: 1\ngate_source:\n  mode: release\n  version: \"0.1.1\"\n"
                f"  sha256: \"{sha}\"\n")
    repo = _target(tmp_path, manifest, vendored_copy=False)
    monkeypatch.setattr(guard_adapter, "_download", lambda u, d: d.write_bytes(payload))
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(private))
    assert guard_adapter.push_gate_failures(str(repo), "HEAD") == []
    used = env.read_text().splitlines()
    assert len(used) == len(guard_adapter.PUSH_GATES)
    assert str(private) in used[0]  # uvx ran against the private copy
    assert list(private.iterdir()) == []  # and it is gone afterwards


def test_private_dir_is_removed_when_a_gate_run_raises(tmp_path, env, monkeypatch):
    payload = b"fake wheel bytes for raise\n"
    sha = hashlib.sha256(payload).hexdigest()
    manifest = (f"version: 1\ngate_source:\n  mode: release\n  version: \"0.1.1\"\n"
                f"  sha256: \"{sha}\"\n")
    repo = _target(tmp_path, manifest, vendored_copy=False)
    monkeypatch.setattr(guard_adapter, "_download", lambda u, d: d.write_bytes(payload))
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(private))
    real = subprocess.run

    def boom(cmd, *a, **k):
        if cmd[0] == "uvx":
            raise subprocess.TimeoutExpired(cmd, 1)
        return real(cmd, *a, **k)

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(subprocess.TimeoutExpired):
        guard_adapter.push_gate_failures(str(repo), "HEAD")
    assert list(private.iterdir()) == []
