"""A second `apipe init` never destroys a file that the target changed (#786).

Everything goes through the CLI entry point, in temporary repositories.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import guard_hook, install_claude
from agentic_pipeline.cli import main
from agentic_pipeline.init import VENDORED_MODULES

FIXTURES = Path(__file__).parent / "fixtures" / "pr_template"
OLD_TEMPLATES = ("v0_1_0.md", "before_469.md")

PROPOSED = ".apipe/pipeline.yaml.proposed"
LABELS = ".apipe/labels.yaml.proposed"
TEMPLATE = ".github/pull_request_template.md"
GITIGNORE = ".gitignore"
VENDORED = tuple(f".apipe/pipeline/{n}" for n in (*VENDORED_MODULES, "run_gate.py"))
# Files init may replace only while the target has not changed them.
KEPT_WHEN_CHANGED = (PROPOSED, LABELS, TEMPLATE)

RELEASE = ["--gate-source", "release", "--version", "1.2.3", "--sha256", "a" * 64]


def _init(repo: Path, capsys, *extra: str) -> str:
    capsys.readouterr()
    assert main(["init", "--repo", str(repo), *extra]) == 0
    return capsys.readouterr().out


def _files(repo: Path) -> dict[str, bytes]:
    return {p.relative_to(repo).as_posix(): p.read_bytes()
            for p in sorted(repo.rglob("*")) if p.is_file()}


def _lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def _crlf(data: bytes) -> bytes:
    return _lf(data).replace(b"\n", b"\r\n")


def _kept_line(out: str, rel: str) -> bool:
    return any(line.startswith(f"kept {rel}:") and "--force" in line
               for line in out.splitlines())


def test_every_file_init_writes_is_covered_here(tmp_path, capsys):
    """A new file in init needs a "changed by the target" rule in this module."""
    _init(tmp_path, capsys)
    assert set(_files(tmp_path)) == {*KEPT_WHEN_CHANGED, GITIGNORE, *VENDORED}


def test_second_run_changes_nothing(tmp_path, capsys):
    _init(tmp_path, capsys)
    first = _files(tmp_path)
    out = _init(tmp_path, capsys)
    assert _files(tmp_path) == first
    assert "kept " not in out


@pytest.mark.parametrize("rel", KEPT_WHEN_CHANGED)
class TestChangedByTheTarget:
    def test_edit_is_kept_and_said(self, tmp_path, capsys, rel):
        _init(tmp_path, capsys)
        path = tmp_path / rel
        edited = path.read_bytes() + b"# ours\n"
        path.write_bytes(edited)
        out = _init(tmp_path, capsys)
        assert path.read_bytes() == edited
        assert _kept_line(out, rel)

    def test_a_file_the_target_had_before_is_kept(self, tmp_path, capsys, rel):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"ours\n")
        out = _init(tmp_path, capsys)
        assert path.read_bytes() == b"ours\n"
        assert _kept_line(out, rel)

    def test_not_utf8_is_kept(self, tmp_path, capsys, rel):
        _init(tmp_path, capsys)
        path = tmp_path / rel
        path.write_bytes(b"\xff\xfe\x00ours")
        _init(tmp_path, capsys)
        assert path.read_bytes() == b"\xff\xfe\x00ours"

    def test_crlf_edit_is_kept(self, tmp_path, capsys, rel):
        _init(tmp_path, capsys)
        path = tmp_path / rel
        edited = _crlf(path.read_bytes() + b"# ours\n")
        path.write_bytes(edited)
        out = _init(tmp_path, capsys)
        assert path.read_bytes() == edited
        assert _kept_line(out, rel)

    def test_crlf_without_an_edit_is_not_an_edit(self, tmp_path, capsys, rel):
        _init(tmp_path, capsys)
        path = tmp_path / rel
        checked_out = _crlf(path.read_bytes())
        path.write_bytes(checked_out)
        out = _init(tmp_path, capsys)
        assert path.read_bytes() == checked_out
        assert "kept " not in out

    def test_force_replaces_it(self, tmp_path, capsys, rel):
        _init(tmp_path, capsys)
        path = tmp_path / rel
        fresh = path.read_bytes()
        path.write_bytes(b"ours\n")
        out = _init(tmp_path, capsys, "--force")
        assert path.read_bytes() == fresh
        assert "kept " not in out


@pytest.mark.parametrize("old", OLD_TEMPLATES)
@pytest.mark.parametrize("eol", [_lf, _crlf], ids=["lf", "crlf"])
def test_an_older_template_of_the_station_is_replaced(tmp_path, capsys, old, eol):
    _init(tmp_path, capsys)
    path = tmp_path / TEMPLATE
    current = path.read_bytes()
    older = _lf((FIXTURES / old).read_bytes())
    assert older != current
    path.write_bytes(eol(older))
    out = _init(tmp_path, capsys)
    assert path.read_bytes() == current
    assert "kept " not in out


def test_the_current_template_is_registered_as_a_station_version(tmp_path, capsys):
    """Changing the template without adding its hash would make the next
    release keep today's untouched copy for ever."""
    import hashlib

    from agentic_pipeline.init import PR_TEMPLATE_SHA256

    _init(tmp_path, capsys)
    versions = [_lf((FIXTURES / n).read_bytes()) for n in OLD_TEMPLATES]
    versions.append((tmp_path / TEMPLATE).read_bytes())
    assert {hashlib.sha256(v).hexdigest() for v in versions} == set(PR_TEMPLATE_SHA256)


@pytest.mark.parametrize("eol", [_lf, _crlf], ids=["lf", "crlf"])
def test_an_untouched_proposal_follows_the_repository(tmp_path, capsys, eol):
    _init(tmp_path, capsys)
    proposed, labels = tmp_path / PROPOSED, tmp_path / LABELS
    proposed.write_bytes(eol(proposed.read_bytes()))
    labels.write_bytes(eol(labels.read_bytes()))
    (tmp_path / "package.json").write_text('{"scripts": {"test": "x"}}', encoding="utf-8")
    (tmp_path / "packages" / "billing").mkdir(parents=True)
    (tmp_path / "packages" / "billing" / "a.js").write_text("1\n", encoding="utf-8")
    out = _init(tmp_path, capsys)
    assert "npm test" in proposed.read_text(encoding="utf-8")
    assert "billing" in labels.read_text(encoding="utf-8")
    assert "kept " not in out


def test_an_untouched_proposal_takes_a_new_release_pin(tmp_path, capsys):
    _init(tmp_path, capsys)
    out = _init(tmp_path, capsys, *RELEASE)
    assert "mode: release" in (tmp_path / PROPOSED).read_text(encoding="utf-8")
    assert "kept " not in out


def test_an_edited_proposal_keeps_its_text_when_a_pin_is_asked_for(tmp_path, capsys):
    _init(tmp_path, capsys)
    path = tmp_path / PROPOSED
    edited = path.read_bytes() + b"# ours\n"
    path.write_bytes(edited)
    out = _init(tmp_path, capsys, *RELEASE)
    assert path.read_bytes() == edited
    assert _kept_line(out, PROPOSED)


@pytest.mark.parametrize("rel", VENDORED)
def test_a_vendored_file_is_refreshed(tmp_path, capsys, rel):
    """Vendored code is replaced: a stale gate copy is worse than a lost edit."""
    _init(tmp_path, capsys)
    path = tmp_path / rel
    fresh = path.read_bytes()
    path.write_bytes(b"stale\n")
    _init(tmp_path, capsys)
    assert path.read_bytes() == fresh


def test_the_targets_own_script_is_not_touched(tmp_path, capsys):
    own = tmp_path / ".apipe" / "pipeline" / "ownstep.py"
    own.parent.mkdir(parents=True)
    own.write_bytes(b"print(1)\r\n")
    _init(tmp_path, capsys)
    _init(tmp_path, capsys, "--force")
    assert own.read_bytes() == b"print(1)\r\n"


@pytest.mark.parametrize("before", [
    b"dist/\nours\n", b"dist/\r\nours\r\n", b"dist/\r\nours", b"\xef\xbb\xbfdist/\n",
    b"caf\xe9/\n",
], ids=["lf", "crlf", "no-final-newline", "bom", "latin-1"])
def test_gitignore_keeps_every_byte_the_target_had(tmp_path, capsys, before):
    path = tmp_path / GITIGNORE
    path.write_bytes(before)
    _init(tmp_path, capsys)
    after = path.read_bytes()
    assert after.startswith(before)
    assert b".apipe/artifacts/" in after and b".apipe/pipeline/__pycache__/" in after
    if b"\r\n" in before:
        assert b"\n" not in after.replace(b"\r\n", b"")
    else:
        assert b"\r" not in after
    _init(tmp_path, capsys, "--force")
    assert path.read_bytes() == after


def test_force_is_refused_with_json(tmp_path, capsys):
    assert main(["init", "--repo", str(tmp_path), "--json", "--force"]) == 2
    assert "--force" in capsys.readouterr().err
    assert _files(tmp_path) == {}


def test_the_proposals_pass_the_targets_secrets_gate(tmp_path, capsys, monkeypatch):
    """The hash line must not fail the first PR that commits a proposal."""
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t",
                        "-c", "user.email=t@example.invalid", *args], check=True)

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "base")
    _init(tmp_path, capsys)
    git("add", "--", *KEPT_WHEN_CHANGED)
    git("commit", "-q", "-m", "proposals")
    monkeypatch.setenv("APIPE_DIFF_SOURCE", "HEAD~1...HEAD")
    monkeypatch.chdir(tmp_path)
    assert main(["gate", "secrets"]) == 0, capsys.readouterr().out


def _missing_warnings(repo: Path, capsys) -> dict[str, str]:
    manifest = repo / ".apipe" / "pipeline.yaml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        "version: 1\nstacks: [python]\ngates:\n"
        "  unit: { cmd: python -B .apipe/pipeline/ownstep.py }\n", encoding="utf-8")
    capsys.readouterr()
    assert main(["ci-template", "--repo", str(repo)]) == 0
    lines = capsys.readouterr().err.splitlines()
    return {name: line for line in lines for name in ("run_gate.py", "ownstep.py")
            if f".apipe/pipeline/{name} is missing" in line}


def test_apipe_init_is_advised_only_for_files_it_creates(tmp_path, capsys):
    warnings = _missing_warnings(tmp_path, capsys)
    assert "apipe init" in warnings["run_gate.py"]
    assert "apipe init" not in warnings["ownstep.py"]
    assert "commit" in warnings["ownstep.py"]


def _install(repo: Path, capsys, *extra: str) -> str:
    capsys.readouterr()
    assert main(["install", "claude", "--repo", str(repo), "--no-graph", *extra]) == 0
    return capsys.readouterr().out


@pytest.fixture
def station(monkeypatch):
    """What an install needs from this machine."""
    monkeypatch.setattr(install_claude.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("APIPE_HOME", str(guard_hook.pipeline_root()))


def _kept_by_install(out: str) -> bool:
    return any(line.startswith(f"kept {PROPOSED}:") and "apipe install claude --force" in line
               for line in out.splitlines())


def _grow(repo: Path) -> None:
    (repo / "package.json").write_text('{"scripts": {"test": "x"}}', encoding="utf-8")


@pytest.mark.usefixtures("station")
class TestInstallAndInitShareTheProposalRule:
    def test_install_writes_the_bytes_init_writes(self, tmp_path, capsys):
        one, two = tmp_path / "one", tmp_path / "two"
        one.mkdir()
        two.mkdir()
        _init(one, capsys)
        _install(two, capsys)
        assert (two / PROPOSED).read_bytes() == (one / PROPOSED).read_bytes()

    @pytest.mark.parametrize("first", [_init, _install], ids=["init-first", "install-first"])
    def test_an_edited_proposal_stays(self, tmp_path, capsys, first):
        first(tmp_path, capsys)
        path = tmp_path / PROPOSED
        edited = path.read_bytes() + b"# ours\n"
        path.write_bytes(edited)
        _grow(tmp_path)
        assert _kept_by_install(_install(tmp_path, capsys))
        assert _kept_line(_init(tmp_path, capsys), PROPOSED)
        assert path.read_bytes() == edited

    @pytest.mark.parametrize("first, second", [(_init, _install), (_install, _init)],
                             ids=["init-then-install", "install-then-init"])
    def test_an_untouched_proposal_is_renewed(self, tmp_path, capsys, first, second):
        first(tmp_path, capsys)
        _grow(tmp_path)
        out = second(tmp_path, capsys)
        assert b"npm test" in (tmp_path / PROPOSED).read_bytes()
        assert f"kept {PROPOSED}" not in out

    def test_force_replaces_it(self, tmp_path, capsys):
        _install(tmp_path, capsys)
        path = tmp_path / PROPOSED
        fresh = path.read_bytes()
        path.write_bytes(b"ours\n")
        out = _install(tmp_path, capsys, "--force")
        assert path.read_bytes() == fresh
        assert f"kept {PROPOSED}" not in out

    def test_a_dry_run_says_what_would_be_kept(self, tmp_path, capsys):
        path = tmp_path / PROPOSED
        path.parent.mkdir(parents=True)
        path.write_bytes(b"ours\n")
        out = _install(tmp_path, capsys, "--dry-run")
        assert _kept_by_install(out)
        assert "would propose" not in out
        assert path.read_bytes() == b"ours\n"


@pytest.mark.parametrize("rel", KEPT_WHEN_CHANGED)
def test_a_kept_file_says_how_to_renew_only_that_one(tmp_path, capsys, rel):
    """An untouched proposal from before the hash line cannot be told from an edited one."""
    _init(tmp_path, capsys)
    path = tmp_path / rel
    fresh = path.read_bytes()
    path.write_bytes(b"version: 1\n\n# PROPOSED by an older apipe\n")
    out = _init(tmp_path, capsys)
    line = next(ln for ln in out.splitlines() if ln.startswith(f"kept {rel}:"))
    assert "delete it and run `apipe init`" in line
    path.unlink()
    _init(tmp_path, capsys)
    assert path.read_bytes() == fresh


def test_a_kept_proposal_says_the_release_pin_was_not_recorded(tmp_path, capsys):
    _init(tmp_path, capsys)
    path = tmp_path / PROPOSED
    path.write_bytes(path.read_bytes() + b"# ours\n")
    out = _init(tmp_path, capsys, *RELEASE)
    assert f"sha256 was not recorded in {PROPOSED}" in out
    assert "sha256 pinned" not in out


@pytest.mark.parametrize("edit", [b"", b"# ours\n"], ids=["written", "kept-with-the-pin"])
def test_a_proposal_holding_the_release_pin_says_pinned(tmp_path, capsys, edit):
    _init(tmp_path, capsys, *RELEASE)
    path = tmp_path / PROPOSED
    path.write_bytes(path.read_bytes() + edit)
    out = _init(tmp_path, capsys, *RELEASE)
    assert "sha256 pinned" in out
    assert "not recorded" not in out
