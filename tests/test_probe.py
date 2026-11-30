"""Behaviour tests for `apipe probe facts` (card t_a6a9deed, D6.1/D6.4).

Every test drives the real CLI through `main()`. Nothing here reads a `.py`
file's text to check what the module contains: the assertions are about the
bytes a caller receives, because that is the contract.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentic_pipeline.cli import main


def _run(argv: list[str], capsys) -> tuple[int, str, str]:
    code = main(argv)
    out, err = capsys.readouterr()
    return code, out, err


def _facts(out: str) -> list[dict]:
    return json.loads(out)["facts"]


@pytest.fixture
def js_repo(tmp_path: Path) -> Path:
    """A JavaScript surface with no TypeScript anywhere: the D6.1 example."""
    (tmp_path / "web" / "src").mkdir(parents=True)
    for name in ("a.js", "b.js", "c.js"):
        (tmp_path / "web" / "src" / name).write_text("export const x = 1;\n")
    (tmp_path / "web" / "package.json").write_text(
        json.dumps({"name": "web", "dependencies": {"left-pad": "^1.3.0"}}), encoding="utf-8"
    )
    return tmp_path


def test_facts_reports_js_without_ts_with_evidence(js_repo: Path, capsys):
    code, out, _ = _run(
        ["probe", "facts", "--repo", str(js_repo), "--scope", "web", "--json"], capsys
    )
    assert code == 0
    found = {f["id"]: f for f in _facts(out)}
    assert "js-without-ts" in found
    fact = found["js-without-ts"]
    assert fact["severity"] == "blocking"
    assert "3" in fact["evidence"]
    assert fact["path_prefix"] == "web"


def test_facts_carries_no_recommendation_and_no_imperative(js_repo: Path, capsys):
    """D6.1: a fact is a fact. No verdict, no advice, no second person.

    `advise` already exists to render conclusions; this command must not
    blur into it, so the test asserts the shape is absent rather than
    asserting some wording is present.
    """
    code, out, _ = _run(
        ["probe", "facts", "--repo", str(js_repo), "--scope", "web", "--json"], capsys
    )
    assert code == 0
    payload = json.loads(out)
    assert set(payload["facts"][0]) == {"id", "severity", "evidence", "path_prefix"}
    banned = ("recommend", "should", "must", "you ", "consider", "suggest", "prefer")
    blob = out.lower()
    for word in banned:
        assert word not in blob, f"fact output carries non-factual text: {word!r}"


def _install(package_dir: Path, name: str, *, types: bool) -> None:
    """Write the minimum installed-tree shape the detector reads.

    A dependency that is not on disk cannot be measured, and an unmeasured
    dependency is not an untyped one — so a fixture claiming two untyped
    packages has to actually put two untyped packages on disk.
    """
    pkg = package_dir / "node_modules" / name
    pkg.mkdir(parents=True)
    manifest: dict[str, object] = {"name": name, "version": "1.0.0"}
    if types:
        manifest["types"] = "index.d.ts"
        (pkg / "index.d.ts").write_text("export {};\n", encoding="utf-8")
    else:
        (pkg / "index.js").write_text("module.exports = {};\n", encoding="utf-8")
    (pkg / "package.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_untyped_deps_names_every_offending_package(tmp_path: Path, capsys):
    """Acceptance: a fixture with two untyped deps shows two named entries."""
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text(
        json.dumps(
            {
                "name": "web",
                "dependencies": {"left-pad": "^1.3.0", "underscore": "^1.13.0"},
            }
        ),
        encoding="utf-8",
    )
    _install(tmp_path / "web", "left-pad", types=False)
    _install(tmp_path / "web", "underscore", types=False)
    code, out, _ = _run(
        ["probe", "facts", "--repo", str(tmp_path), "--scope", "web", "--json"], capsys
    )
    assert code == 0
    fact = next(f for f in _facts(out) if f["id"] == "untyped-deps")
    assert "left-pad" in fact["evidence"] and "underscore" in fact["evidence"]
    assert fact["severity"] == "blocking"
    # Named with the reason, not just the name: the reader must be able to
    # check the claim without running anything themselves.
    assert fact["evidence"].count("[untyped]") == 2


def test_a_typed_dependency_produces_no_finding(tmp_path: Path, capsys):
    """The control leg: with types shipped, the same manifest reports nothing."""
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text(
        json.dumps({"name": "web", "dependencies": {"react": "^18.0.0"}}), encoding="utf-8"
    )
    _install(tmp_path / "web", "react", types=True)
    code, out, _ = _run(
        ["probe", "facts", "--repo", str(tmp_path), "--scope", "web", "--json"], capsys
    )
    assert code == 0
    assert [f for f in _facts(out) if f["id"] == "untyped-deps"] == []


def test_a_dependency_that_is_not_installed_is_advisory_not_blocking(tmp_path: Path, capsys):
    """Absent is not untyped. The severity carries the difference."""
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text(
        json.dumps({"name": "web", "dependencies": {"left-pad": "^1.3.0"}}), encoding="utf-8"
    )
    code, out, _ = _run(
        ["probe", "facts", "--repo", str(tmp_path), "--scope", "web", "--json"], capsys
    )
    assert code == 0
    fact = next(f for f in _facts(out) if f["id"] == "untyped-deps")
    assert fact["severity"] == "advisory"
    assert "[unknown]" in fact["evidence"]


def test_a_root_tsconfig_governs_a_package_in_a_subdirectory(tmp_path: Path, capsys):
    """A monorepo keeps one tsconfig at the root. Reporting a typed package as
    untyped because the config sits above the scope would be a false fact."""
    (tmp_path / "tsconfig.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.js").write_text("1;\n", encoding="utf-8")
    code, out, _ = _run(
        ["probe", "facts", "--repo", str(tmp_path), "--scope", "web", "--json"], capsys
    )
    assert code == 0
    assert [f for f in _facts(out) if f["id"] == "js-without-ts"] == []


def test_facts_human_output_renders_without_json(js_repo: Path, capsys):
    code, out, _ = _run(["probe", "facts", "--repo", str(js_repo), "--scope", "web"], capsys)
    assert code == 0
    assert "js-without-ts" in out
    assert "blocking" in out
    assert "{" not in out.splitlines()[0]


def test_facts_is_empty_and_zero_for_a_clean_python_scope(tmp_path: Path, capsys):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    code, out, _ = _run(
        ["probe", "facts", "--repo", str(tmp_path), "--scope", "src", "--json"], capsys
    )
    assert code == 0
    assert _facts(out) == []


def test_facts_confines_itself_to_the_scope(tmp_path: Path, capsys):
    """A fact about `web/` is not a fact about `src/`."""
    (tmp_path / "web" / "src").mkdir(parents=True)
    (tmp_path / "web" / "src" / "a.js").write_text("1;\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    code, out, _ = _run(
        ["probe", "facts", "--repo", str(tmp_path), "--scope", "src", "--json"], capsys
    )
    assert code == 0
    assert _facts(out) == []


def test_facts_rejects_scope_outside_repo_without_reading_it(tmp_path: Path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "index.js").write_text("1;\n", encoding="utf-8")
    code, out, err = _run(
        ["probe", "facts", "--repo", str(repo), "--scope", "../outside", "--json"], capsys
    )
    assert code == 2
    assert out == ""
    assert "scope" in err.lower()


def test_facts_rejects_symlink_scope_escaping_repo(tmp_path: Path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "index.js").write_text("1;\n", encoding="utf-8")
    (repo / "linked").symlink_to(outside, target_is_directory=True)
    code, out, err = _run(
        ["probe", "facts", "--repo", str(repo), "--scope", "linked", "--json"], capsys
    )
    assert code == 2
    assert out == ""
    assert "scope" in err.lower()


def test_probe_makes_no_network_call_and_spawns_no_subprocess(
    monkeypatch, capsys, js_repo: Path
):
    """D6.4: the probe reports; it never asks, and it never leaves the host.

    Patching the socket and process constructors to explode is the honest
    version of this test: a module that reaches for the network at all trips
    it, whether or not the call would have succeeded.
    """
    import socket
    import subprocess

    def _no(*_args, **_kwargs):
        raise AssertionError("probe attempted a network call or spawned a process")

    monkeypatch.setattr(socket, "create_connection", _no)
    monkeypatch.setattr(socket, "socket", _no)
    monkeypatch.setattr(socket, "getaddrinfo", _no)
    monkeypatch.setattr(subprocess, "Popen", _no)
    monkeypatch.setattr(subprocess, "run", _no)

    code, out, _ = _run(
        ["probe", "facts", "--repo", str(js_repo), "--scope", "web", "--json"], capsys
    )
    assert code == 0
    assert "js-without-ts" in out
