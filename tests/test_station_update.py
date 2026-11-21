from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hermes_pipeline import install_claude, station_update as su
from hermes_pipeline.cli import main

REAL_ROOT = Path(__file__).resolve().parents[1]


def git(cwd: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                           *a], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, version: str, tag: str | None = None) -> None:
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "hermes-pipeline"\nversion = "{version}"\n')
    (repo / "src" / "hermes_pipeline").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "hermes_pipeline" / "__init__.py").write_text("")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", version)
    if tag:
        git(repo, "tag", tag)


@pytest.fixture
def work(tmp_path) -> Path:
    """The pusher's clone; origin is a bare repo with tags v0.1.0 and v0.2.0."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    w = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(w)], check=True)
    git(w, "remote", "add", "origin", str(origin))
    commit(w, "0.1.0", "v0.1.0")
    commit(w, "0.2.0", "v0.2.0")
    git(w, "push", "-q", "origin", "main", "--tags")
    return w


@pytest.fixture
def synced(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(su, "_uv_sync", lambda root: calls.append(root) or 0)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)  # g0:allow:secrets env var name, not a secret
    return calls


@pytest.fixture
def station(tmp_path, work, synced) -> Path:
    st = tmp_path / "station"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(st)], check=True)
    git(st, "checkout", "-q", "--detach", "v0.1.0")
    return st


def up(*a: str) -> int:
    return main(["update", *a])


def fake_repo(root: Path, name: str, with_pkg: bool = True) -> Path:
    root.mkdir(parents=True)
    (root / ".git").mkdir()
    (root / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "1.0.0"\n')
    if with_pkg:
        (root / "src" / "hermes_pipeline").mkdir(parents=True)
        (root / "src" / "hermes_pipeline" / "__init__.py").write_text("")
    return root


def test_wheel_in_other_projects_venv_is_not_a_station(tmp_path, monkeypatch):
    proj = fake_repo(tmp_path / "proj", "someone-elses-app")
    pkg = proj / ".venv" / "lib" / "python3.12" / "site-packages" / "hermes_pipeline"
    pkg.mkdir(parents=True)
    monkeypatch.delenv("HPIPE_HOME", raising=False)
    monkeypatch.setattr(su, "__file__", str(pkg / "station_update.py"))
    root, problem = su.resolve_station(None)
    assert root is None and "HPIPE_HOME" in problem


def test_dev_checkout_fallback_needs_identity(tmp_path, monkeypatch):
    st = fake_repo(tmp_path / "st", "hermes-pipeline")
    monkeypatch.delenv("HPIPE_HOME", raising=False)
    monkeypatch.setattr(su, "__file__", str(st / "src" / "hermes_pipeline" / "station_update.py"))
    assert su.resolve_station(None) == (st.resolve(), None)
    other = fake_repo(tmp_path / "o", "not-hermes")
    monkeypatch.setattr(su, "__file__", str(other / "src" / "hermes_pipeline" / "x.py"))
    assert su.resolve_station(None)[0] is None


def test_explicit_non_hermes_repo_rejected(tmp_path, monkeypatch, capsys):
    other = fake_repo(tmp_path / "other", "not-hermes")
    monkeypatch.setenv("HPIPE_HOME", str(other))
    root, problem = su.resolve_station(None)
    assert root is None and "not-hermes" in problem
    assert up("--check") == 2
    assert "not a hermes-pipeline checkout" in capsys.readouterr().err
    assert up("--check", "--station", str(other)) == 2


def test_station_missing_package_named(tmp_path):
    bare = fake_repo(tmp_path / "bare", "hermes-pipeline", with_pkg=False)
    root, problem = su.resolve_station(bare)
    assert root is None and "src/hermes_pipeline/__init__.py" in problem


def test_correct_fake_station_passes(tmp_path):
    st = fake_repo(tmp_path / "ok", "hermes-pipeline")
    assert su.resolve_station(st) == (st.resolve(), None)


def test_check_reports_and_exits_10(station, capsys):
    assert up("--check", "--station", str(station)) == su.EXIT_UPDATE_AVAILABLE
    out = capsys.readouterr().out
    assert "station version: 0.1.0" in out and "latest release: v0.2.0" in out
    assert "update available (release channel): yes" in out


def test_check_exit_0_when_current(station, capsys):
    git(station, "checkout", "-q", "--detach", "v0.2.0")
    assert up("--check", "--station", str(station)) == 0
    assert "behind origin/main: 0" in capsys.readouterr().out


def test_release_update_moves_to_latest_tag(station, synced):
    assert up("--station", str(station)) == 0
    assert git(station, "describe", "--tags", "--exact-match") == "v0.2.0"
    assert su.station_version(station) == "0.2.0"
    assert synced == [station.resolve()]


def test_dirty_tree_refused(station, synced, capsys):
    (station / "junk.txt").write_text("dirty")
    assert up("--station", str(station)) == 1
    assert "not clean" in capsys.readouterr().err
    assert git(station, "describe", "--tags", "--exact-match") == "v0.1.0"
    assert synced == []


def test_main_channel_is_fast_forward_only(station, work):
    git(station, "checkout", "-q", "main")
    git(station, "reset", "-q", "--hard", "v0.1.0")
    assert up("--channel", "main", "--station", str(station)) == 0
    assert su.station_version(station) == "0.2.0"
    # diverge locally while origin moves on: ff-only must refuse
    git(station, "reset", "-q", "--hard", "v0.1.0")
    commit(station, "0.1.1")
    commit(work, "0.3.0")
    git(work, "push", "-q", "origin", "main")
    before = git(station, "rev-parse", "HEAD")
    assert up("--channel", "main", "--station", str(station)) == 1
    assert git(station, "rev-parse", "HEAD") == before


def test_main_channel_needs_branch_main(station):
    assert up("--channel", "main", "--station", str(station)) == 1


def test_target_prints_command(station, tmp_path, capsys):
    assert up("--station", str(station), "--target", str(tmp_path)) == 0
    assert "hpipe install claude --force --repo" in capsys.readouterr().out


@pytest.mark.parametrize("var,val", [("CLAUDECODE", "1"), ("CLAUDE_CODE_ENTRYPOINT", "cli")])  # g0:allow:secrets env var name, not a secret
def test_session_blocks_apply(station, tmp_path, monkeypatch, capsys, var, val):
    ran: list = []
    monkeypatch.setattr(su, "_run_install", lambda *a: ran.append(a) or 0)
    monkeypatch.setenv(var, val)
    rc = up("--station", str(station), "--target", str(tmp_path), "--apply")
    assert rc == su.EXIT_IN_SESSION
    assert not ran and "hpipe install claude --force" in capsys.readouterr().out


def test_apply_outside_session_runs_install(station, tmp_path, monkeypatch):
    ran: list = []
    monkeypatch.setattr(su, "_run_install", lambda *a: ran.append(a) or 0)
    assert up("--station", str(station), "--target", str(tmp_path), "--apply") == 0
    assert len(ran) == 1


# station.json: written by install, compared by doctor

@pytest.fixture
def target(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(install_claude.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setenv("HPIPE_HOME", str(REAL_ROOT))
    t = tmp_path / "target"
    t.mkdir()
    subprocess.run(["git", "init", "-q", str(t)], check=True)
    return t


def test_install_writes_station_json_and_doctor_compares(target, station, capsys):
    assert install_claude.install(target, root=REAL_ROOT) == 0
    rec = json.loads((target / ".hermes" / "station.json").read_text())
    assert list(rec) == ["version", "commit", "channel", "installed_at"]
    assert rec["version"] == su.station_version(REAL_ROOT)
    capsys.readouterr()
    install_claude.install(target, root=REAL_ROOT, force=True)
    assert "unchanged .hermes/station.json" in capsys.readouterr().out
    findings, notes = su.doctor_lines(target, REAL_ROOT)
    assert findings == [] and notes[0].startswith("ok:")
    findings, _ = su.doctor_lines(target, station)  # a different station
    assert len(findings) == 1
    assert "run hpipe install claude --force outside the session" in findings[0]
    (target / ".hermes" / "station.json").unlink()
    findings, notes = su.doctor_lines(target, REAL_ROOT)
    assert findings == [] and notes[0].startswith("note: no station.json")


def test_doctor_prints_finding_on_mismatch(target, station, capsys):
    install_claude.install(target, root=REAL_ROOT)
    capsys.readouterr()
    assert install_claude.doctor(target, root=station) == 1
    assert "finding: target installed from station" in capsys.readouterr().out
