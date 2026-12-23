from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import install_claude, station_update as su
from agentic_pipeline.cli import main

REAL_ROOT = Path(__file__).resolve().parents[1]


def git(cwd: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                           *a], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, version: str, tag: str | None = None) -> None:
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "agentic-pipeline"\nversion = "{version}"\n')
    (repo / "src" / "agentic_pipeline").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "agentic_pipeline" / "__init__.py").write_text("")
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
        (root / "src" / "agentic_pipeline").mkdir(parents=True)
        (root / "src" / "agentic_pipeline" / "__init__.py").write_text("")
    return root


def test_wheel_in_other_projects_venv_is_not_a_station(tmp_path, monkeypatch):
    proj = fake_repo(tmp_path / "proj", "someone-elses-app")
    pkg = proj / ".venv" / "lib" / "python3.12" / "site-packages" / "agentic_pipeline"
    pkg.mkdir(parents=True)
    monkeypatch.delenv("APIPE_HOME", raising=False)
    monkeypatch.setattr(su, "__file__", str(pkg / "station_update.py"))
    root, problem = su.resolve_station(None)
    assert root is None and "APIPE_HOME" in problem


def test_dev_checkout_fallback_needs_identity(tmp_path, monkeypatch):
    st = fake_repo(tmp_path / "st", "agentic-pipeline")
    monkeypatch.delenv("APIPE_HOME", raising=False)
    monkeypatch.setattr(su, "__file__", str(st / "src" / "agentic_pipeline" / "station_update.py"))
    assert su.resolve_station(None) == (st.resolve(), None)
    other = fake_repo(tmp_path / "o", "not-hermes")
    monkeypatch.setattr(su, "__file__", str(other / "src" / "agentic_pipeline" / "x.py"))
    assert su.resolve_station(None)[0] is None


def test_explicit_non_hermes_repo_rejected(tmp_path, monkeypatch, capsys):
    other = fake_repo(tmp_path / "other", "not-hermes")
    monkeypatch.setenv("APIPE_HOME", str(other))
    root, problem = su.resolve_station(None)
    assert root is None and "not-hermes" in problem
    assert up("--check") == 2
    assert "not a agentic-pipeline checkout" in capsys.readouterr().err
    assert up("--check", "--station", str(other)) == 2


def test_station_missing_package_named(tmp_path):
    bare = fake_repo(tmp_path / "bare", "agentic-pipeline", with_pkg=False)
    root, problem = su.resolve_station(bare)
    assert root is None and "src/agentic_pipeline/__init__.py" in problem


def test_correct_fake_station_passes(tmp_path):
    st = fake_repo(tmp_path / "ok", "agentic-pipeline")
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
    assert "apipe install claude --force --repo" in capsys.readouterr().out


@pytest.mark.parametrize("var,val", [("CLAUDECODE", "1"), ("CLAUDE_CODE_ENTRYPOINT", "cli")])  # g0:allow:secrets env var name, not a secret
def test_session_blocks_apply(station, tmp_path, monkeypatch, capsys, var, val):
    ran: list = []
    monkeypatch.setattr(su, "_run_install", lambda *a: ran.append(a) or 0)
    monkeypatch.setenv(var, val)
    rc = up("--station", str(station), "--target", str(tmp_path), "--apply")
    assert rc == su.EXIT_IN_SESSION
    assert not ran and "apipe install claude --force" in capsys.readouterr().out


def test_apply_outside_session_runs_install(station, tmp_path, monkeypatch):
    ran: list = []
    monkeypatch.setattr(su, "_run_install", lambda *a: ran.append(a) or 0)
    assert up("--station", str(station), "--target", str(tmp_path), "--apply") == 0
    assert len(ran) == 1


def test_apply_keeps_the_targets_own_skill(station, target, monkeypatch, capsys):
    """`apipe update --apply` runs `install claude --force`: a skill of the user's stays (#335)."""
    monkeypatch.setattr(install_claude, "build_snapshot", lambda _target: None)
    mine = target / ".claude" / "skills" / "testing-unit" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"mine\n")
    real_run = subprocess.run

    def run(argv, *a, **kw):
        if list(argv[:2]) != ["uv", "run"]:
            return real_run(argv, *a, **kw)
        return subprocess.CompletedProcess(argv, main(list(argv[argv.index("apipe") + 1:])))

    monkeypatch.setattr(su.subprocess, "run", run)
    assert up("--station", str(station), "--target", str(target), "--apply") == 0
    assert mine.read_bytes() == b"mine\n"
    assert "kept your own .claude/skills/testing-unit (SKILL.md)" in capsys.readouterr().out
    assert (target / ".claude" / "skills" / "pipeline-init" / "SKILL.md").is_file()


# station.json: written by install, compared by doctor

@pytest.fixture
def target(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(install_claude.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setenv("APIPE_HOME", str(REAL_ROOT))
    t = tmp_path / "target"
    t.mkdir()
    subprocess.run(["git", "init", "-q", str(t)], check=True)
    return t


def test_install_writes_station_json_and_doctor_compares(target, station, capsys):
    assert install_claude.install(target, root=REAL_ROOT) == 0
    rec = json.loads((target / ".apipe" / "station.json").read_text())
    assert list(rec) == ["version", "commit", "channel", "source", "installed_at", "skills"]
    assert rec["source"] == "checkout"
    assert rec["version"] == su.station_version(REAL_ROOT)
    capsys.readouterr()
    install_claude.install(target, root=REAL_ROOT, force=True)
    assert "unchanged .apipe/station.json" in capsys.readouterr().out
    findings, notes = su.doctor_lines(target, REAL_ROOT)
    assert findings == [] and notes[0].startswith("ok:")
    findings, _ = su.doctor_lines(target, station)  # a different station
    assert len(findings) == 1
    assert "run apipe install claude --force outside the session" in findings[0]
    (target / ".apipe" / "station.json").unlink()
    findings, notes = su.doctor_lines(target, REAL_ROOT)
    assert findings == [] and notes[0].startswith("note: no station.json")


def test_doctor_prints_finding_on_mismatch(target, station, capsys):
    install_claude.install(target, root=REAL_ROOT)
    capsys.readouterr()
    assert install_claude.doctor(target, root=station) == 1
    assert "finding: target installed from station" in capsys.readouterr().out


# --- release mode: no station checkout, update from the GitHub release ---

import hashlib


API = "https://api.github.com/repos/janne022/agentic-pipeline/releases?per_page=30"
DL = "https://github.com/janne022/agentic-pipeline/releases/download"


class FakeRelease:
    """A fake release server: URL -> bytes, never the network."""

    def __init__(self, version="0.2.0", wheel=b"fake wheel bytes", sums_hash=None):
        self.tag = f"v{version}"
        self.wheel_name = f"agentic_pipeline-{version}-py3-none-any.whl"
        self.wheel = wheel
        digest = sums_hash or hashlib.sha256(wheel).hexdigest()
        self.urls = {
            f"{DL}/{self.tag}/{self.wheel_name}": wheel,
            f"{DL}/{self.tag}/SHA256SUMS": f"{digest}  {self.wheel_name}\n".encode(),
        }
        assets = [{"name": n.rsplit("/", 1)[1], "browser_download_url": n} for n in self.urls]
        old = {"tag_name": "v0.1.0", "draft": False, "prerelease": False, "assets": []}
        junk = {"tag_name": "nightly", "draft": False, "prerelease": False, "assets": []}
        new = {"tag_name": self.tag, "draft": False, "prerelease": False, "assets": assets}
        self.urls[API] = json.dumps([old, junk, new]).encode()
        self.fetched: list[str] = []

    def fetch(self, url, token=None):
        self.fetched.append(url)
        if url not in self.urls:
            raise OSError(f"no such url {url}")
        return self.urls[url]


@pytest.fixture
def rel(monkeypatch):
    monkeypatch.delenv("APIPE_HOME", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setattr(su, "_dev_checkout", lambda here: None)
    monkeypatch.setattr(su, "package_version", lambda: "0.1.0")
    installs: list[Path] = []

    def fake_install(wheel):
        installs.append(Path(wheel))
        assert Path(wheel).read_bytes() == b"fake wheel bytes"
        return 0

    monkeypatch.setattr(su, "_uv_tool_install", fake_install)
    server = FakeRelease()
    monkeypatch.setattr(su, "_fetch", server.fetch)
    return server, installs


def test_release_check_prints_versions_and_exits_10(rel, capsys):
    _server, installs = rel
    assert up("--check") == 10
    out = capsys.readouterr().out
    assert "0.1.0" in out and "v0.2.0" in out
    assert installs == []


def test_release_check_exit_0_when_current(rel, monkeypatch, capsys):
    monkeypatch.setattr(su, "package_version", lambda: "0.2.0")
    assert up("--check") == 0
    assert "no" in capsys.readouterr().out.lower()


def test_release_update_verifies_and_installs_the_wheel(rel, capsys):
    server, installs = rel
    assert up() == 0
    assert len(installs) == 1 and installs[0].name == server.wheel_name
    assert "apipe install claude --force" in capsys.readouterr().out


def test_release_update_refuses_a_sha_mismatch(rel, monkeypatch, capsys):
    server = FakeRelease(sums_hash="0" * 64)
    monkeypatch.setattr(su, "_fetch", server.fetch)
    installs = rel[1]
    assert up() != 0
    assert installs == []
    assert "sha256" in capsys.readouterr().err.lower()


def test_release_update_refuses_a_wheel_missing_from_sha256sums(rel, monkeypatch, capsys):
    server = FakeRelease()
    sums = f"{DL}/v0.2.0/SHA256SUMS"
    server.urls[sums] = b"abc123  other-file.whl\n"
    monkeypatch.setattr(su, "_fetch", server.fetch)
    assert up() != 0
    assert rel[1] == []


def test_release_update_when_current_installs_nothing(rel, monkeypatch, capsys):
    monkeypatch.setattr(su, "package_version", lambda: "0.2.0")
    assert up() == 0
    assert rel[1] == []


def test_release_update_passes_github_token_when_set(rel, monkeypatch):
    seen = []
    server = rel[0]

    def fetch(url, token=None):
        seen.append(token)
        return server.fetch(url, token)

    monkeypatch.setattr(su, "_fetch", fetch)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    assert up("--check") == 10
    assert set(seen) == {"tok"}


def test_release_update_network_error_exits_nonzero(rel, monkeypatch, capsys):
    def boom(url, token=None):
        raise OSError("offline")

    monkeypatch.setattr(su, "_fetch", boom)
    assert up("--check") == 2
    assert "offline" in capsys.readouterr().err


def test_release_update_refuses_a_foreign_download_url(rel, monkeypatch, capsys):
    server = FakeRelease()
    listing = json.loads(server.urls[API])
    for a in listing[-1]["assets"]:
        a["browser_download_url"] = "https://evil.example/" + a["name"]
    server.urls[API] = json.dumps(listing).encode()
    monkeypatch.setattr(su, "_fetch", server.fetch)
    assert up() != 0
    assert rel[1] == []


def test_release_update_channel_main_needs_a_checkout(rel, capsys):
    assert up("--channel", "main") == 2
    assert "checkout" in capsys.readouterr().err


def test_release_update_apply_is_not_supported(rel, tmp_path, capsys):
    assert up("--target", str(tmp_path), "--apply") == 2
    assert rel[1] == []


def test_release_state_has_no_commit(monkeypatch):
    monkeypatch.setattr(su, "package_version", lambda: "0.3.0")
    s = su.station_state(None)
    assert s == {"version": "0.3.0", "commit": None, "channel": "release", "source": "release"}


def test_checkout_state_names_its_source():
    assert su.station_state(REAL_ROOT)["source"] == "checkout"


def test_doctor_lines_compare_a_release_record_with_the_running_version(tmp_path, monkeypatch):
    rec = {"version": "0.1.0", "commit": None, "channel": "release", "source": "release",
           "installed_at": "2026-01-01T00:00:00Z"}
    (tmp_path / ".apipe").mkdir()
    (tmp_path / ".apipe" / "station.json").write_text(json.dumps(rec))
    monkeypatch.setattr(su, "package_version", lambda: "0.1.0")
    findings, notes = su.doctor_lines(tmp_path, None)
    assert findings == [] and notes[0].startswith("ok:")
    monkeypatch.setattr(su, "package_version", lambda: "0.2.0")
    findings, _ = su.doctor_lines(tmp_path, None)
    assert len(findings) == 1 and "apipe install claude --force" in findings[0]


def test_downloads_carry_no_token_even_when_github_token_is_set(rel, monkeypatch):
    server = rel[0]
    seen = []

    def fetch(url, token=None):
        seen.append((url, token))
        return server.fetch(url, token)

    monkeypatch.setattr(su, "_fetch", fetch)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    assert up() == 0
    api = [t for u, t in seen if u == API]
    downloads = [t for u, t in seen if u != API]
    assert api == ["tok"] and len(downloads) == 2 and downloads == [None, None]


def test_fetch_sends_the_token_only_to_the_api_host(monkeypatch):
    sent = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"x"

    class Opener:
        def open(self, req, timeout=None):
            sent["auth"] = req.get_header("Authorization")
            return Resp()

    monkeypatch.setattr(su.urllib.request, "build_opener", lambda *h: Opener())
    su._fetch(API, "tok")
    assert sent["auth"] == "Bearer tok"
    su._fetch(f"{DL}/v0.2.0/SHA256SUMS", "tok")
    assert sent["auth"] is None


def test_redirect_to_another_host_drops_authorization():
    import urllib.request as ur

    handler = su._DropAuthOnHostChange()
    req = ur.Request(f"{DL}/v0.2.0/x.whl", headers={"Authorization": "Bearer tok"})
    cross = handler.redirect_request(req, None, 302, "Found", {},
                                     "https://objects.githubusercontent.com/x.whl")
    assert cross is not None and cross.get_header("Authorization") is None
    same = handler.redirect_request(req, None, 302, "Found", {}, f"{DL}/v0.2.0/y.whl")
    assert same.get_header("Authorization") == "Bearer tok"
