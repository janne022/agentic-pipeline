"""Release workflow structure and scripts/release.py logic."""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def release() -> dict:
    return _load(WORKFLOWS / "release.yml")


@pytest.fixture(scope="module")
def helper():
    spec = importlib.util.spec_from_file_location("release_helper", ROOT / "scripts" / "release.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _steps(release: dict) -> list[dict]:
    return release["jobs"]["release"]["steps"]


def _uses(doc: dict) -> dict[str, str]:
    out = {}
    for job in doc["jobs"].values():
        for step in job.get("steps", []):
            if "uses" in step:
                name, _, ref = step["uses"].partition("@")
                out[name] = ref
    return out


def test_header_says_hand_maintained():
    head = (WORKFLOWS / "release.yml").read_text(encoding="utf-8").splitlines()[0]
    assert "Hand-maintained" in head and "NOT generated" in head


def test_triggers(release):
    on = release.get("on", release.get(True))
    assert on["push"]["tags"] == ["v*.*.*"]
    tag = on["workflow_dispatch"]["inputs"]["tag"]
    assert tag["required"] is True


def test_permissions_and_concurrency(release):
    assert release["permissions"] == {"contents": "read"}
    # checks: read is needed by the "unit check succeeded" step, which calls
    # the check-runs API with GITHUB_TOKEN (a 403 failed the v0.1.0 run).
    assert release["jobs"]["release"]["permissions"] == {"contents": "write", "checks": "read"}


def test_check_runs_api_calls_have_checks_permission(release):
    job = release["jobs"]["release"]
    calls = [s for s in job["steps"] if "check-runs" in s.get("run", "")]
    assert calls, "the release must verify the unit check on the tagged commit"
    assert job["permissions"].get("checks") in ("read", "write")
    assert release["concurrency"] == {"group": "release", "cancel-in-progress": False}


def test_runner_labels_match_pipeline_without_heavy(release):
    pipeline = _load(WORKFLOWS / "pipeline.yml")
    labels = release["jobs"]["release"]["runs-on"]
    assert labels == ["self-hosted", "Linux", "X64", "agentic-pipeline"]
    assert "hermes-heavy" not in labels
    assert any(j["runs-on"] == labels for j in pipeline["jobs"].values())


def test_no_expression_in_run_blocks(release):
    for step in _steps(release):
        assert "${{" not in step.get("run", ""), step.get("name")


def test_action_refs_equal_pipeline(release):
    pipeline = _load(WORKFLOWS / "pipeline.yml")
    used, ref = _uses(release), _uses(pipeline)
    assert used.keys() == {"actions/checkout", "astral-sh/setup-uv"}
    for name, version in used.items():
        assert ref[name] == version
    steps = _steps(release)
    assert steps[0]["with"]["fetch-depth"] == 0
    setup = next(s for s in steps if s.get("uses", "").startswith("astral-sh/setup-uv"))
    pipe_setup = next(
        s for j in pipeline["jobs"].values() for s in j["steps"]
        if s.get("uses", "").startswith("astral-sh/setup-uv")
    )
    assert setup["with"]["version"] == pipe_setup["with"]["version"]


def test_verification_steps_exist(release):
    runs = {s["name"]: s.get("run", "") for s in _steps(release) if "name" in s}
    joined = "\n".join(runs.values())
    assert "^v[0-9]+" in joined
    assert '"v$VERSION"' in joined and "pyproject.toml" in joined
    assert "merge-base --is-ancestor" in joined and "origin/main" in joined
    unit = next(s for s in _steps(release) if "unit" in s.get("name", ""))
    assert "check-runs" in unit["run"] and unit["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "success" in unit["run"]
    assert "release create" in joined and "--verify-tag" in joined and "--clobber" in joined
    assert "SHA256SUMS" in joined and "apipe\" --help" in joined and "import agentic_pipeline" in joined


def test_smoke_test_runs_the_guard_hook(release):
    smoke = next(s for s in _steps(release) if s.get("name") == "Smoke test the wheel")["run"]
    assert '"$SMOKE/venv/bin/python" -P -m agentic_pipeline.guard_hook' in smoke
    assert "unset APIPE_HOME" in smoke
    assert "git push origin main" in smoke and '"ls"' in smoke
    assert "git init" in smoke
    assert '-ne 2' in smoke and '-ne 0' in smoke


# --- scripts/release.py ----------------------------------------------------

def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    _git(work, "config", "commit.gpgsign", "false")
    _git(work, "config", "tag.gpgsign", "false")
    (work / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1.2.3"\n')
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "init")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "-q", "origin", "main")
    return work


def test_bump_version_math(helper):
    assert helper.bump_version("1.2.3", "patch") == "1.2.4"
    assert helper.bump_version("1.2.3", "minor") == "1.3.0"
    assert helper.bump_version("1.2.3", "major") == "2.0.0"
    with pytest.raises(helper.ReleaseError):
        helper.bump_version("1.2.3", "huge")


def _server_tree(root: Path, line: str = 'SERVER_VERSION = "0.2.0"') -> None:
    d = root / "src" / "agentic_pipeline"
    d.mkdir(parents=True, exist_ok=True)
    for name in ("mcp_server.py", "dev_mcp.py"):
        (d / name).write_text(f'X = 1\n{line}\nY = 2\n', encoding="utf-8")


def test_sync_server_versions_rewrites_both(helper, tmp_path):
    _server_tree(tmp_path)
    helper.sync_server_versions(tmp_path, "0.3.0")
    for name in ("mcp_server.py", "dev_mcp.py"):
        text = (tmp_path / "src" / "agentic_pipeline" / name).read_text(encoding="utf-8")
        assert text == 'X = 1\nSERVER_VERSION = "0.3.0"\nY = 2\n'


def test_sync_server_versions_refuses_missing_line(helper, tmp_path):
    _server_tree(tmp_path)
    d = tmp_path / "src" / "agentic_pipeline"
    (d / "dev_mcp.py").write_text("X = 1\n", encoding="utf-8")
    with pytest.raises(helper.ReleaseError, match="dev_mcp.py"):
        helper.sync_server_versions(tmp_path, "0.3.0")
    assert "0.2.0" in (d / "mcp_server.py").read_text(encoding="utf-8")  # nothing written


def test_bump_refuses_before_uv_when_line_missing(helper, tmp_path, capsys):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="x"\nversion="1.2.3"\n')
    _server_tree(tmp_path, line="# nothing")
    assert helper.main(["bump", "patch"], root=tmp_path) == 1
    assert "SERVER_VERSION" in capsys.readouterr().err


def test_read_version_rejects_non_semver(helper, tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="x"\nversion="1.2"\n')
    with pytest.raises(helper.ReleaseError):
        helper.read_version(tmp_path)


def test_tag_creates_annotated_tag(helper, repo, capsys):
    assert helper.main(["tag"], root=repo) == 0
    assert _git(repo, "cat-file", "-t", "v1.2.3") == "tag"
    assert "git push origin refs/tags/v1.2.3" in capsys.readouterr().out


def test_tag_refuses_existing_tag(helper, repo, capsys):
    _git(repo, "tag", "-a", "v1.2.3", "-m", "x")
    assert helper.main(["tag"], root=repo) == 1
    assert "already exists" in capsys.readouterr().err


def test_tag_refuses_dirty_tree(helper, repo, capsys):
    (repo / "junk").write_text("x")
    assert helper.main(["tag"], root=repo) == 1
    assert "not clean" in capsys.readouterr().err


def test_tag_refuses_other_branch(helper, repo, capsys):
    _git(repo, "switch", "-q", "-c", "feature")
    assert helper.main(["tag"], root=repo) == 1
    assert "feature" in capsys.readouterr().err


def test_tag_refuses_behind_origin(helper, repo, capsys):
    (repo / "a").write_text("a")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "local only")
    assert helper.main(["tag"], root=repo) == 1
    assert "not at origin/main" in capsys.readouterr().err
