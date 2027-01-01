"""`gate_source`: a target pins a released gate wheel instead of vendoring gate code.

Covers the manifest key (R1), the release-mode CI rendering and the byte-identical
vendored rendering (R3), push gates in the hook including the fail-closed fallback
(R4), and `apipe init` / `apipe install doctor` (R5). No network: the wheel the hook
verifies is a local file, `uvx` is a recording stub on PATH, and the download is
replaced by a function that copies a local file.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from posix_shell import SH

from agentic_pipeline import guard_adapter, install_claude
from agentic_pipeline import extensions as ext
from agentic_pipeline.citemplate import generate_workflow
from agentic_pipeline.cli import main
from agentic_pipeline.manifest import ManifestError, load_validate
from agentic_pipeline.secrets import scan_secrets

REPO = Path(__file__).resolve().parents[1]
SHA = "a" * 64
VERSION = "1.2.3"
DEFAULT_URL = ("https://github.com/janne022/agentic-pipeline/releases/download/"
               "v1.2.3/agentic_pipeline-1.2.3-py3-none-any.whl")


def _manifest(tmp_path: Path, body: str) -> Path:
    path = tmp_path / ".apipe" / "pipeline.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _release_block(extra: str = "") -> str:
    return (f"version: 1\nstacks: [python]\ngate_source:\n  mode: release\n"
            f"  version: \"{VERSION}\"\n  sha256: \"{SHA}\"\n{extra}")


# ---------------------------------------------------------------- R1: manifest


def test_gate_source_defaults_to_vendored(tmp_path):
    m = load_validate(_manifest(tmp_path, "version: 1\n"))
    assert m.gate_source.mode == "vendored"
    assert m.gate_source.version is None and m.gate_source.sha256 is None


def test_explicit_vendored_mode_is_accepted(tmp_path):
    m = load_validate(_manifest(tmp_path, "version: 1\ngate_source: {mode: vendored}\n"))
    assert m.gate_source.mode == "vendored"


def test_release_mode_with_default_url(tmp_path):
    m = load_validate(_manifest(tmp_path, _release_block()))
    gs = m.gate_source
    assert (gs.mode, gs.version, gs.sha256) == ("release", VERSION, SHA)
    assert gs.url == DEFAULT_URL
    assert gs.wheel_name == "agentic_pipeline-1.2.3-py3-none-any.whl"


def test_release_mode_with_explicit_https_url(tmp_path):
    url = "https://mirror.example.invalid/dl/agentic_pipeline-1.2.3-py3-none-any.whl"
    m = load_validate(_manifest(tmp_path, _release_block(f"  url: {url}\n")))
    assert m.gate_source.url == url
    assert m.gate_source.wheel_name == "agentic_pipeline-1.2.3-py3-none-any.whl"


def test_uppercase_sha_is_normalised(tmp_path):
    body = _release_block().replace(SHA, "AB" * 32)
    assert load_validate(_manifest(tmp_path, body)).gate_source.sha256 == "ab" * 32


@pytest.mark.parametrize("body, needle", [
    ("version: 1\ngate_source: {mode: other}\n", "gate_source.mode"),
    ("version: 1\ngate_source: {}\n", "gate_source.mode"),
    ("version: 1\ngate_source: vendored\n", "gate_source: must be a mapping"),
    ("version: 1\ngate_source: {mode: vendored, extra: 1}\n", "gate_source.extra"),
    ("version: 1\ngate_source: {mode: vendored, version: '1.2.3'}\n", "gate_source.version"),
    (f"version: 1\ngate_source: {{mode: vendored, sha256: '{SHA}'}}\n", "gate_source.sha256"),
    ("version: 1\ngate_source: {mode: vendored, url: 'https://x.invalid/a.whl'}", "gate_source.url"),
    (f"version: 1\ngate_source: {{mode: release, sha256: '{SHA}'}}\n", "gate_source.version"),
    ("version: 1\ngate_source: {mode: release, version: '1.2.3'}\n", "gate_source.sha256"),
    (f"version: 1\ngate_source: {{mode: release, version: 'latest', sha256: '{SHA}'}}\n",
     "gate_source.version"),
    (f"version: 1\ngate_source: {{mode: release, version: '1.2', sha256: '{SHA}'}}\n",
     "gate_source.version"),
    ("version: 1\ngate_source: {mode: release, version: '1.2.3', sha256: 'abc'}\n",
     "gate_source.sha256"),
    ("version: 1\ngate_source: {mode: release, version: '1.2.3', sha256: '" + "g" * 64 + "'}\n",
     "gate_source.sha256"),
    (f"version: 1\ngate_source: {{mode: release, version: '1.2.3', sha256: '{SHA}', "
     "url: 'http://x.invalid/a.whl'}\n", "gate_source.url"),
    (f"version: 1\ngate_source: {{mode: release, version: '1.2.3', sha256: '{SHA}', "
     "url: 'file:///tmp/a.whl'}\n", "gate_source.url"),
    (f"version: 1\ngate_source: {{mode: release, version: '1.2.3', sha256: '{SHA}', "
     "url: 'https://x.invalid/a.tar.gz'}\n", "gate_source.url"),
    (f"version: 1\ngate_source: {{mode: release, version: 123, sha256: '{SHA}'}}\n",
     "gate_source.version"),
])
def test_gate_source_rejections(tmp_path, body, needle):
    with pytest.raises(ManifestError) as exc:
        load_validate(_manifest(tmp_path, body))
    assert needle in str(exc.value)


def test_gate_source_is_not_a_gate_name(tmp_path):
    """The key is top level; under `gates:` it is an unknown gate, as before."""
    body = ("version: 1\ngates:\n  gate_source: {mode: vendored}\n")
    with pytest.raises(ManifestError):
        load_validate(_manifest(tmp_path, body))


def test_extensions_accepts_the_top_level_key():
    assert "gate_source" in ext._TOP_KEYS


def test_extensions_validate_a_release_manifest(tmp_path):
    _manifest(tmp_path, _release_block())
    ext.effective_flow(tmp_path)  # raises ExtensionError on an unknown top-level key


def test_vendored_manifest_module_stays_pyyaml_only():
    text = (REPO / ".apipe" / "pipeline" / "manifest.py").read_text(encoding="utf-8")
    assert "gate_source" in text
    assert "import agentic_pipeline" not in text and "from agentic_pipeline" not in text
    assert "from ." not in text


# ---------------------------------------------------------------- R3: ci-template


def _jobs(text: str) -> dict:
    return yaml.safe_load(text)["jobs"]


def _release_workflow(tmp_path: Path, runs_on: str = "ubuntu-latest", stacks="[python]") -> str:
    body = (f"version: 1\nstacks: {stacks}\nci:\n  runs_on: {runs_on}\n"
            f"gate_source:\n  mode: release\n  version: \"{VERSION}\"\n  sha256: \"{SHA}\"\n")
    return generate_workflow(load_validate(_manifest(tmp_path, body)), tmp_path)


def test_this_repos_vendored_rendering_is_byte_identical(tmp_path):
    manifest = load_validate(REPO / ".apipe" / "pipeline.yaml")
    assert manifest.gate_source.mode == "vendored"
    committed = (REPO / ".github" / "workflows" / "pipeline.yml").read_bytes().decode("utf-8")
    assert generate_workflow(manifest, REPO) == committed.replace("\r\n", "\n")


@pytest.mark.parametrize("runs_on", ["ubuntu-latest", "self-hosted"])
def test_release_mode_replaces_the_vendored_runner(tmp_path, runs_on):
    text = _release_workflow(tmp_path, runs_on)
    assert ".apipe/pipeline/run_gate.py" not in text
    for name in ("g0-laziness", "secrets", "db-guard", "supply-chain", "decision-citation"):
        steps = _jobs(text)[name]["steps"]
        runs = [s["run"] for s in steps if "run" in s]
        gate_runs = [r for r in runs if "apipe gate" in r]
        assert gate_runs == [
            f'uvx --from "$APIPE_GATE_WHEEL" --python 3.12 apipe gate {name}'], runs
        fetch = [s for s in steps if "sha256sum" in s.get("run", "")]
        assert len(fetch) == 1
        assert steps.index(fetch[0]) < steps.index(next(
            s for s in steps if "apipe gate" in s.get("run", "")))


def test_release_download_step_checks_the_pinned_sha(tmp_path):
    steps = _jobs(_release_workflow(tmp_path))["secrets"]["steps"]
    fetch = next(s for s in steps if "sha256sum" in s.get("run", ""))
    assert fetch["env"]["APIPE_GATE_URL"] == DEFAULT_URL
    assert fetch["env"]["APIPE_GATE_SHA256"] == SHA
    assert "set -euo pipefail" in fetch["run"]
    assert "sha256sum -c" in fetch["run"]
    assert "RUNNER_TEMP" in fetch["run"]
    run_step = next(s for s in steps if "apipe gate" in s.get("run", ""))
    assert run_step["env"]["APIPE_DIFF_SOURCE"] == "${{ steps.diff.outputs.source }}"
    assert run_step["env"]["APIPE_GATE_WHEEL"] == "${{ steps.gatewheel.outputs.wheel }}"
    assert fetch["id"] == "gatewheel"


def test_release_mode_hosted_job_without_python_stack_still_gets_uv(tmp_path):
    text = _release_workflow(tmp_path, "ubuntu-latest", stacks="[node]")
    uses = [s.get("uses", "") for s in _jobs(text)["secrets"]["steps"]]
    assert any(u.startswith("astral-sh/setup-uv@") for u in uses)
    assert "pip install" not in text


def test_release_mode_keeps_the_fork_guard_on_self_hosted(tmp_path):
    job = _jobs(_release_workflow(tmp_path, "self-hosted"))["secrets"]
    assert "head.repo.full_name == github.repository" in job["if"]


def test_release_mode_leaves_command_gates_alone(tmp_path):
    body = _release_block().replace("stacks: [python]\n",
                                    "stacks: [python]\ngates:\n  unit: { cmd: \"pytest -q\" }\n")
    text = generate_workflow(load_validate(_manifest(tmp_path, body)), tmp_path)
    assert _jobs(text)["unit"]["steps"][-1]["run"] == "pytest -q"


# ---------------------------------------------------------------- R4: hook


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   cwd=repo, check=True, capture_output=True)


@pytest.fixture
def hook_env(tmp_path, monkeypatch):
    """A recording `uvx` stub on PATH, a private wheel cache, and no real fetch."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "uvx.log"
    stub = bindir / "uvx"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        f"open({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "sys.stdout.write(os.environ.get('STUB_OUT', ''))\n"
        "sys.exit(int(os.environ.get('STUB_EXIT', '0')))\n", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("APIPE_GATE_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(guard_adapter, "_push_base", lambda cwd: "main")
    monkeypatch.delenv("APIPE_DIFF_SOURCE", raising=False)
    return log


def _wheel(tmp_path: Path) -> tuple[Path, str]:
    wheel = tmp_path / "src" / "agentic_pipeline-1.2.3-py3-none-any.whl"
    wheel.parent.mkdir(exist_ok=True)
    wheel.write_bytes(b"not a real wheel; only its bytes matter here\n")
    return wheel, hashlib.sha256(wheel.read_bytes()).hexdigest()


def _target(tmp_path: Path, manifest: str | None, *, vendored_copy: bool = False) -> Path:
    repo = tmp_path / "target"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "a.txt").write_text("x\n")
    if manifest is not None:
        (repo / ".apipe").mkdir()
        (repo / ".apipe" / "pipeline.yaml").write_text(manifest, encoding="utf-8")
    if vendored_copy:
        (repo / ".apipe" / "pipeline").mkdir(parents=True, exist_ok=True)
        (repo / ".apipe" / "pipeline" / "run_gate.py").write_text(
            "import sys\nsys.exit(0)\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _pin(sha: str) -> str:
    return (f"version: 1\ngate_source:\n  mode: release\n  version: '1.2.3'\n"
            f"  sha256: '{sha}'\n")


def test_release_push_runs_the_cached_wheel_through_uvx(tmp_path, hook_env):
    wheel, sha = _wheel(tmp_path)
    repo = _target(tmp_path, _pin(sha))
    cached = tmp_path / "cache" / sha / wheel.name
    cached.parent.mkdir(parents=True)
    cached.write_bytes(wheel.read_bytes())
    assert guard_adapter.push_gate_failures(str(repo), "HEAD") == []
    calls = hook_env.read_text().splitlines()
    assert [c.split()[-1] for c in calls] == list(guard_adapter.PUSH_GATES)
    for gate, call in zip(guard_adapter.PUSH_GATES, calls):
        # #429: uvx gets a private copy of the verified wheel, not the cache path.
        prefix, _, rest = call.partition(" --python ")
        copy = Path(prefix.removeprefix("--from "))
        assert copy.name == wheel.name and copy.parent != cached.parent
        assert rest == f"3.12 apipe gate {gate}"


def test_release_push_reports_a_failing_gate(tmp_path, hook_env, monkeypatch):
    wheel, sha = _wheel(tmp_path)
    repo = _target(tmp_path, _pin(sha))
    cached = tmp_path / "cache" / sha / wheel.name
    cached.parent.mkdir(parents=True)
    cached.write_bytes(wheel.read_bytes())
    monkeypatch.setenv("STUB_EXIT", "1")
    monkeypatch.setenv("STUB_OUT", "GATE: secrets FAIL")
    failures = guard_adapter.push_gate_failures(str(repo), "HEAD")
    assert len(failures) == len(guard_adapter.PUSH_GATES)
    assert "GATE: secrets FAIL" in failures[0]


def test_release_push_downloads_verifies_and_caches(tmp_path, hook_env, monkeypatch):
    wheel, sha = _wheel(tmp_path)
    repo = _target(tmp_path, _pin(sha))
    seen: list[str] = []

    def fake_download(url: str, dest: Path) -> None:
        seen.append(url)
        dest.write_bytes(wheel.read_bytes())

    monkeypatch.setattr(guard_adapter, "_download", fake_download)
    assert guard_adapter.push_gate_failures(str(repo), "HEAD") == []
    assert seen == [DEFAULT_URL]
    assert (tmp_path / "cache" / sha / wheel.name).read_bytes() == wheel.read_bytes()
    seen.clear()
    assert guard_adapter.push_gate_failures(str(repo), "HEAD") == []
    assert seen == []  # second push uses the cache


def test_release_push_with_a_sha_mismatch_blocks_and_caches_nothing(tmp_path, hook_env, monkeypatch):
    wheel, _real = _wheel(tmp_path)
    repo = _target(tmp_path, _pin("b" * 64))
    monkeypatch.setattr(guard_adapter, "_download",
                        lambda url, dest: dest.write_bytes(wheel.read_bytes()))
    failures = guard_adapter.push_gate_failures(str(repo), "HEAD")
    assert len(failures) == 1 and "sha256" in failures[0]
    assert not hook_env.exists()  # no gate ran on unverified code
    assert not (tmp_path / "cache" / ("b" * 64)).exists() or not any(
        (tmp_path / "cache" / ("b" * 64)).iterdir())


def test_release_push_rejects_a_tampered_cache_entry(tmp_path, hook_env, monkeypatch):
    wheel, sha = _wheel(tmp_path)
    repo = _target(tmp_path, _pin(sha))
    cached = tmp_path / "cache" / sha / wheel.name
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"tampered")
    monkeypatch.setattr(guard_adapter, "_download",
                        lambda url, dest: dest.write_bytes(wheel.read_bytes()))
    assert guard_adapter.push_gate_failures(str(repo), "HEAD") == []  # re-fetched
    assert cached.read_bytes() == wheel.read_bytes()


def test_release_push_blocks_when_the_download_fails(tmp_path, hook_env, monkeypatch):
    _wheel(tmp_path)
    repo = _target(tmp_path, _pin(SHA))

    def boom(url, dest):
        raise OSError("no network")

    monkeypatch.setattr(guard_adapter, "_download", boom)
    failures = guard_adapter.push_gate_failures(str(repo), "HEAD")
    assert len(failures) == 1 and "no network" in failures[0]


def test_vendored_push_is_unchanged(tmp_path, hook_env, monkeypatch):
    repo = _target(tmp_path, "version: 1\n", vendored_copy=True)
    calls: list[list[str]] = []
    real = subprocess.run

    def spy(cmd, *a, **k):
        calls.append(list(cmd))
        return real(cmd, *a, **k)

    monkeypatch.setattr(subprocess, "run", spy)
    assert guard_adapter.push_gate_failures(str(repo), "HEAD") == []
    uv_calls = [c for c in calls if c[:2] == ["uv", "run"]]
    assert len(uv_calls) == len(guard_adapter.PUSH_GATES)
    assert uv_calls[0][-2].endswith("run_gate.py")
    assert not hook_env.exists()  # uvx never used


def test_repo_without_manifest_or_runner_has_no_gates(tmp_path, hook_env):
    repo = _target(tmp_path, None)
    assert guard_adapter.push_gate_failures(str(repo), "HEAD") == []


def test_unreadable_manifest_falls_back_to_the_vendored_copy(tmp_path, hook_env):
    repo = _target(tmp_path, "version: 1\ngate_source: {mode: bogus}\n", vendored_copy=True)
    assert guard_adapter.push_gate_failures(str(repo), "HEAD") == []
    assert not hook_env.exists()


def test_unreadable_manifest_without_a_vendored_copy_blocks(tmp_path, hook_env):
    repo = _target(tmp_path, "version: 1\ngate_source: {mode: bogus}\n")
    failures = guard_adapter.push_gate_failures(str(repo), "HEAD")
    assert len(failures) == 1
    assert "pipeline.yaml" in failures[0] and "gate_source" in failures[0]
    assert not hook_env.exists()


def test_broken_yaml_without_a_vendored_copy_blocks(tmp_path, hook_env):
    repo = _target(tmp_path, "version: [unclosed\n")
    failures = guard_adapter.push_gate_failures(str(repo), "HEAD")
    assert len(failures) == 1 and "pipeline.yaml" in failures[0]


def test_missing_uvx_blocks_in_release_mode(tmp_path, hook_env, monkeypatch):
    wheel, sha = _wheel(tmp_path)
    repo = _target(tmp_path, _pin(sha))
    cached = tmp_path / "cache" / sha / wheel.name
    cached.parent.mkdir(parents=True)
    cached.write_bytes(wheel.read_bytes())
    import shutil

    only_git = tmp_path / "only-git"
    only_git.mkdir()
    (only_git / "git").symlink_to(shutil.which("git"))
    monkeypatch.setenv("PATH", str(only_git))
    failures = guard_adapter.push_gate_failures(str(repo), "HEAD")
    assert len(failures) == 1 and "uvx" in failures[0]


# ---------------------------------------------------------------- R5: init / doctor


def test_init_release_proposes_the_key_and_skips_vendoring(tmp_path, capsys):
    repo = tmp_path / "t"
    repo.mkdir()
    assert main(["init", "--repo", str(repo), "--gate-source", "release",
                 "--version", VERSION, "--sha256", SHA]) == 0
    assert not (repo / ".apipe" / "pipeline").exists()
    proposed = yaml.safe_load((repo / ".apipe" / "pipeline.yaml.proposed").read_text())
    assert proposed["gate_source"] == {"mode": "release", "version": VERSION, "sha256": SHA}
    (repo / ".apipe" / "pipeline.yaml").write_text(
        (repo / ".apipe" / "pipeline.yaml.proposed").read_text())
    assert load_validate(repo / ".apipe" / "pipeline.yaml").gate_source.mode == "release"
    assert "skipped vendoring" in capsys.readouterr().out


def test_init_release_with_url(tmp_path):
    repo = tmp_path / "t"
    repo.mkdir()
    url = "https://mirror.example.invalid/agentic_pipeline-1.2.3-py3-none-any.whl"
    assert main(["init", "--repo", str(repo), "--gate-source", "release", "--version",
                 VERSION, "--sha256", SHA, "--url", url]) == 0
    proposed = yaml.safe_load((repo / ".apipe" / "pipeline.yaml.proposed").read_text())
    assert proposed["gate_source"]["url"] == url


@pytest.mark.parametrize("extra", [
    [], ["--version", VERSION], ["--sha256", SHA],
    ["--version", "latest", "--sha256", SHA], ["--version", VERSION, "--sha256", "zz"],
])
def test_init_release_with_a_bad_pin_is_refused_and_writes_nothing(tmp_path, capsys, extra):
    repo = tmp_path / "t"
    repo.mkdir()
    assert main(["init", "--repo", str(repo), "--gate-source", "release", *extra]) == 2
    assert not (repo / ".apipe").exists()
    assert "gate" in capsys.readouterr().err


def test_init_pin_flags_without_release_are_refused(tmp_path):
    repo = tmp_path / "t"
    repo.mkdir()
    assert main(["init", "--repo", str(repo), "--version", VERSION]) == 2


def test_init_default_still_vendors(tmp_path):
    repo = tmp_path / "t"
    repo.mkdir()
    assert main(["init", "--repo", str(repo)]) == 0
    assert (repo / ".apipe" / "pipeline" / "run_gate.py").is_file()
    assert "gate_source" not in (repo / ".apipe" / "pipeline.yaml.proposed").read_text()


@pytest.fixture
def installed(tmp_path, monkeypatch):
    from agentic_pipeline import guard_hook

    monkeypatch.setattr(install_claude, "build_snapshot", lambda p: None)
    monkeypatch.setattr(install_claude.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("APIPE_HOME", str(guard_hook.pipeline_root()))
    repo = tmp_path / "target"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


def _doctor(repo: Path) -> int:
    return main(["install", "doctor", "--harness", "claude", "--repo", str(repo)])


def test_doctor_release_mode_needs_no_vendored_copy_and_reports_one_as_unused(
        installed, capsys):
    repo = installed
    assert main(["install", "claude", "--repo", str(repo)]) == 0
    (repo / ".apipe" / "pipeline.yaml").write_text(_pin(SHA), encoding="utf-8")
    assert main(["install", "claude", "--repo", str(repo), "--force"]) == 0
    capsys.readouterr()
    assert _doctor(repo) == 0
    out = capsys.readouterr().out
    assert "unused" in out and ".apipe/pipeline/" in out
    assert "gate ladder file differs" not in out


def test_doctor_release_mode_without_a_copy_is_clean(installed, capsys):
    repo = installed
    assert main(["install", "claude", "--repo", str(repo)]) == 0
    (repo / ".apipe" / "pipeline.yaml").write_text(_pin(SHA), encoding="utf-8")
    assert main(["install", "claude", "--repo", str(repo), "--force"]) == 0
    import shutil
    shutil.rmtree(repo / ".apipe" / "pipeline")
    capsys.readouterr()
    assert _doctor(repo) == 0
    out = capsys.readouterr().out
    assert "gate ladder file missing" not in out and "unused" not in out


def test_doctor_release_mode_flags_a_malformed_pin(installed, capsys):
    repo = installed
    assert main(["install", "claude", "--repo", str(repo)]) == 0
    (repo / ".apipe" / "pipeline.yaml").write_text(
        "version: 1\ngate_source: {mode: release, version: '1.2.3', sha256: 'abc'}\n")
    capsys.readouterr()
    # Like any invalid manifest, a malformed pin makes the doctor exit 2 and say why.
    assert _doctor(repo) == 2
    assert "gate_source.sha256" in capsys.readouterr().err


def test_doctor_vendored_mode_is_unchanged(installed, capsys):
    repo = installed
    assert main(["install", "claude", "--repo", str(repo)]) == 0
    (repo / ".apipe" / "pipeline.yaml").write_text("version: 1\n", encoding="utf-8")
    (repo / ".apipe" / "pipeline" / "run_gate.py").write_text("# local edit\n")
    capsys.readouterr()
    assert _doctor(repo) == 1
    assert "gate ladder file differs: .apipe/pipeline/run_gate.py" in capsys.readouterr().out


def test_install_claude_in_release_mode_does_not_vendor(installed, capsys):
    repo = installed
    (repo / ".apipe").mkdir()
    (repo / ".apipe" / "pipeline.yaml").write_text(_pin(SHA), encoding="utf-8")
    assert main(["install", "claude", "--repo", str(repo)]) == 0
    assert not (repo / ".apipe" / "pipeline").exists()


# ---------------------------------------------------------------- #876: rules block

VENDORED_COMMAND = "python -B .apipe/pipeline/run_gate.py <gate>"
RELEASE_COMMAND = 'APIPE_DIFF_SOURCE="refs/remotes/origin/<base>...HEAD" apipe gate <gate>'


def _install(repo: Path, *extra: str) -> int:
    return main(["install", "claude", "--repo", str(repo), *extra])


def _agents(repo: Path) -> str:
    return (repo / "AGENTS.md").read_bytes().decode("utf-8")


def _assert_release_block(text: str) -> None:
    assert RELEASE_COMMAND in text and "run_gate.py" not in text


def _assert_vendored_block(text: str) -> None:
    assert VENDORED_COMMAND in text and "apipe gate" not in text


@pytest.mark.parametrize("manifest", [None, "version: 1\n",
                                      "version: 1\ngate_source: {mode: vendored}\n"],
                         ids=["none", "default", "vendored"])
def test_a_vendored_target_gets_the_vendored_block(installed, manifest):
    if manifest is not None:
        _manifest(installed, manifest)
    assert _install(installed) == 0
    assert install_claude.rules_block() in _agents(installed)
    _assert_vendored_block(_agents(installed))


def test_a_release_target_gets_apipe_gate(installed, capsys):
    _manifest(installed, _pin(SHA))
    capsys.readouterr()
    assert _install(installed, "--dry-run") == 0
    assert "would write AGENTS.md rules block" in capsys.readouterr().out
    assert not (installed / "AGENTS.md").exists()
    assert _install(installed) == 0
    _assert_release_block(_agents(installed))
    capsys.readouterr()
    assert _install(installed, "--dry-run") == 0
    assert "unchanged AGENTS.md rules block" in capsys.readouterr().out
    assert _doctor(installed) == 0


@pytest.mark.parametrize("first,then,check", [
    ("version: 1\n", _release_block(), _assert_release_block),
    (_release_block(), "version: 1\n", _assert_vendored_block),
], ids=["to-release", "to-vendored"])
def test_changing_the_mode_changes_the_line(installed, capsys, first, then, check):
    _manifest(installed, first)
    assert _install(installed) == 0
    before = _agents(installed)
    _manifest(installed, then)
    capsys.readouterr()
    assert _doctor(installed) == 1
    assert "AGENTS.md rules block differs from this version" in capsys.readouterr().out
    # like any block of an earlier version: not overwritten without --force
    assert _install(installed, "--dry-run") == 1
    assert _install(installed) == 1
    assert "AGENTS.md: managed rules block differs" in capsys.readouterr().err
    assert _agents(installed) == before
    assert _install(installed, "--force") == 0
    check(_agents(installed))


def test_an_unreadable_manifest_writes_no_block(installed, capsys):
    _manifest(installed, "version: 1\ngate_source: {mode: release, version: '1.2.3'}\n")
    assert _install(installed) == 2
    assert "gate_source.sha256" in capsys.readouterr().err
    assert not (installed / "AGENTS.md").exists()


@pytest.mark.skipif(SH is None, reason="runs the written command under POSIX sh")
def test_the_release_command_of_the_block_runs(installed, tmp_path):
    repo = installed
    _manifest(repo, _pin(SHA))
    assert _install(repo) == 0
    command = _agents(repo).split("Run a gate locally with\n  `", 1)[1].split("`", 1)[0]
    assert command == RELEASE_COMMAND
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    subprocess.run([*git, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
    (repo / "a.txt").write_text("hello\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "change"], check=True)
    # `apipe` on PATH, as `uv tool install` puts it there
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "apipe"
    shim.write_text("#!/bin/sh\nexec " + shlex.quote(Path(sys.executable).as_posix())
                    + ' -c "import sys; from agentic_pipeline.cli import main; '
                    'sys.exit(main(sys.argv[1:]))" "$@"\n')
    shim.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
           "PYTHONPATH": str(REPO / "src")}
    env.pop("GITHUB_EVENT_NAME", None)
    done = subprocess.run([SH, "-c", command.replace("<base>", "main").replace("<gate>", "secrets")],
                          cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "secrets" in done.stdout


# ---------------------------------------------------------------- #876: the checksum

#: 64 hex characters that the secrets gate flags as high-entropy when quoted.
NOISY = hashlib.sha256(b"apipe-876").hexdigest()
OTHER = hashlib.sha256(b"someone else's").hexdigest()


def _init_release(repo: Path, sha: str = NOISY) -> int:
    return main(["init", "--repo", str(repo), "--gate-source", "release",
                 "--version", VERSION, "--sha256", sha])


def _secret_findings(repo: Path) -> list[tuple[str, int]]:
    """(path, line) the real secrets gate reports for the whole of `repo`'s HEAD."""
    empty = subprocess.run(["git", "-C", str(repo), "hash-object", "-t", "tree", os.devnull],
                           capture_output=True, text=True, check=True).stdout.strip()
    diff = subprocess.run(["git", "-C", str(repo), "diff", "--unified=0", empty, "HEAD"],
                          capture_output=True, text=True, check=True).stdout
    return [(v.path, v.line) for v in scan_secrets(diff)]


def _commit_all(repo: Path) -> None:
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "c"], check=True)


def test_the_proposed_manifest_and_workflow_pass_the_secrets_gate(installed):
    repo = installed
    assert _init_release(repo) == 0
    proposed = repo / ".apipe" / "pipeline.yaml.proposed"
    (repo / ".apipe" / "pipeline.yaml").write_bytes(proposed.read_bytes())
    assert main(["ci-template", "--repo", str(repo)]) == 0
    assert NOISY in (repo / ".github" / "workflows" / "pipeline.yml").read_text()
    _commit_all(repo)
    assert _secret_findings(repo) == []

    manifest = repo / ".apipe" / "pipeline.yaml"
    lines = manifest.read_text(encoding="utf-8").splitlines()
    marked = [ln for ln in lines if NOISY in ln]
    assert marked == [f'  sha256: "{NOISY}"  # g0:allow:secrets public wheel checksum, '
                      f"see SHA256SUMS of agentic-pipeline v{VERSION}"]
    # the marker covers its own line only
    manifest.write_text("\n".join([*lines, f'other: "{OTHER}"']) + "\n", encoding="utf-8")
    _commit_all(repo)
    assert _secret_findings(repo) == [(".apipe/pipeline.yaml", len(lines) + 1)]


@pytest.mark.parametrize("sealed", [True, False], ids=["sealed", "before-the-seal"])
def test_a_release_proposal_of_an_earlier_version_takes_the_marker(tmp_path, capsys, sealed):
    assert _init_release(tmp_path) == 0
    path = tmp_path / ".apipe" / "pipeline.yaml.proposed"
    new = path.read_bytes()
    body = new.rpartition(b"# apipe-sha256: ")[0]
    old = re.sub(rb"  # g0:allow:secrets[^\n]*", b"", body)
    assert old != body
    if sealed:
        old += b"# apipe-sha256: " + hashlib.sha256(old).hexdigest().encode() + b"\n"
    path.write_bytes(old)
    capsys.readouterr()
    assert _init_release(tmp_path) == 0
    assert path.read_bytes() == new
    assert "kept " not in capsys.readouterr().out
