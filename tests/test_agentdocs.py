"""Per-service agent docs generator (agentdocs) and `apipe docs agents`."""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path

import pytest

from agentic_pipeline import agentdocs as ad
from agentic_pipeline.cli import main

DECISIONS = [
    {"id": "d-root", "title": "everywhere", "scope": "*"},
    {"id": "d-x", "title": "only x", "scope": "src/x"},
    {"id": "d-api", "title": "api only", "scope": "api"},
]


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _svc(root: Path, rel: str, marker: str = "package.json", text: str = "{}") -> None:
    (root / rel).mkdir(parents=True, exist_ok=True)
    (root / rel / marker).write_text(text, encoding="utf-8")


def _gen(root: Path, decisions=DECISIONS, graph=None, vendored=()):
    services = ad.service_dirs(root, ad.EXCLUDED_DIRS)
    return ad.write(root, services, decisions, graph, list(vendored)), services


def test_write_twice_is_byte_identical(tmp_path):
    _svc(tmp_path, "web")
    _svc(tmp_path, "api", "pyproject.toml", "[project]\nname='a'\n")
    (tmp_path / "web" / "README.md").write_text("# Web\n\nThe UI.\n", encoding="utf-8")
    (res, probs), _ = _gen(tmp_path)
    assert probs == [] and all(s == "changed" for _, s in res)
    first = _files(tmp_path)
    (res, probs), _ = _gen(tmp_path)
    assert all(s == "unchanged" for _, s in res)
    assert _files(tmp_path) == first


def test_output_independent_of_location_and_decision_order(tmp_path):
    a, b = tmp_path / "one", tmp_path / "two" / "deeper"
    _svc(a, "web", text='{"description": "ui", "scripts": {"test": "vitest", "build": "vite"}}')
    shutil.copytree(a, b)
    shuffled = list(DECISIONS)
    random.Random(3).shuffle(shuffled)
    _gen(a)
    _gen(b, shuffled)
    assert _files(a) == _files(b)
    text = (a / "web" / "AGENTS.md").read_text(encoding="utf-8")
    assert str(tmp_path) not in text and "\r" not in text
    assert text.index("npm run build") < text.index("npm run test")
    assert "Purpose: ui" in text


def test_service_less_repo_only_root(tmp_path):
    (res, _), _ = _gen(tmp_path)
    assert sorted(r for r, _ in res) == ["AGENTS.md", "CLAUDE.md"]


def test_monorepo_three_agents_md(tmp_path):
    _svc(tmp_path, "web")
    _svc(tmp_path, "api", "pyproject.toml", "[project]\nname='a'\n")
    _gen(tmp_path)
    found = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("AGENTS.md"))
    assert found == ["AGENTS.md", "api/AGENTS.md", "web/AGENTS.md"]
    assert not (tmp_path / "web" / "CLAUDE.md").exists()
    assert not (tmp_path / "api" / "CLAUDE.md").exists()


def test_two_services_agents_only_root_claude_is_bare_import(tmp_path):
    _svc(tmp_path, "svc-a", "pyproject.toml", "[project]\nname='a'\n")
    _svc(tmp_path, "svc-b")
    _gen(tmp_path)
    assert (tmp_path / "svc-a" / "AGENTS.md").is_file()
    assert (tmp_path / "svc-b" / "AGENTS.md").is_file()
    assert not (tmp_path / "svc-a" / "CLAUDE.md").exists()
    assert not (tmp_path / "svc-b" / "CLAUDE.md").exists()
    assert (tmp_path / "CLAUDE.md").read_bytes() == b"@AGENTS.md\n"
    services = ad.service_dirs(tmp_path, ad.EXCLUDED_DIRS)
    assert ad.check(tmp_path, services, DECISIONS) == []


def test_service_claude_md_hides_agents_md(tmp_path):
    _svc(tmp_path, "svc-a")
    _gen(tmp_path)
    services = ad.service_dirs(tmp_path, ad.EXCLUDED_DIRS)
    p = tmp_path / "svc-a" / "CLAUDE.md"
    p.write_text("plain rules\n", encoding="utf-8")
    assert ad.check(tmp_path, services, DECISIONS) == [
        "svc-a/CLAUDE.md: hides AGENTS.md; delete it or import @AGENTS.md"]
    (res, probs), _ = _gen(tmp_path)
    assert probs == [] and p.read_text(encoding="utf-8") == "plain rules\n"
    p.write_text("rules\n@AGENTS.md\n", encoding="utf-8")
    assert ad.check(tmp_path, services, DECISIONS) == []
    _gen(tmp_path)
    assert p.read_text(encoding="utf-8") == "rules\n@AGENTS.md\n"


def test_excluded_and_vendored_dirs_get_no_files(tmp_path):
    for d in ("node_modules/x", ".worktrees/w", ".apipe/h", ".claude/c", "third/lib"):
        _svc(tmp_path, d)
    _gen(tmp_path, vendored=["third/lib"])
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("AGENTS.md")) == ["AGENTS.md"]
    # even when handed in directly
    res, _ = ad.write(tmp_path, [".worktrees/w", "third/lib/sub"], [], None, ["third/lib"])
    assert sorted(r for r, _ in res) == ["AGENTS.md", "CLAUDE.md"]


def test_hand_text_survives_regeneration(tmp_path):
    _gen(tmp_path)
    p = tmp_path / "AGENTS.md"
    p.write_text("above\n\n" + p.read_text(encoding="utf-8") + "\nbelow\n", encoding="utf-8")
    _gen(tmp_path, decisions=[{"id": "n", "title": "new", "scope": "*"}])
    text = p.read_text(encoding="utf-8")
    assert text.startswith("above\n\n") and text.endswith("\nbelow\n") and "n — new" in text


def test_existing_claude_md_appended_not_modified(tmp_path):
    original = b"# mine\r\nrules\r\n"
    (tmp_path / "CLAUDE.md").write_bytes(original)
    _gen(tmp_path)
    got = (tmp_path / "CLAUDE.md").read_bytes()
    assert got.startswith(original) and b"@AGENTS.md" in got[len(original):]
    _gen(tmp_path)
    assert (tmp_path / "CLAUDE.md").read_bytes() == got


def test_existing_import_line_is_respected_but_fenced_one_is_not(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    _gen(tmp_path)
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "@AGENTS.md\n"
    (tmp_path / "CLAUDE.md").write_text("```\n@AGENTS.md\n```\n", encoding="utf-8")
    _gen(tmp_path)
    assert "apipe:agents-import BEGIN" in (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")


def test_unbalanced_markers_error_and_nothing_written(tmp_path):
    _svc(tmp_path, "web")
    (tmp_path / "AGENTS.md").write_text(ad.BEGIN + "\nno end\n", encoding="utf-8")
    (res, probs), _ = _gen(tmp_path)
    assert res == [] and probs and "unbalanced" in probs[0]
    assert not (tmp_path / "web" / "AGENTS.md").exists()
    assert not (tmp_path / "CLAUDE.md").exists()
    assert ad.check(tmp_path, [], []) != []


def test_symlink_outside_repo_refused(tmp_path):
    outside = tmp_path / "out"
    outside.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    try:
        (repo / "AGENTS.md").symlink_to(outside / "target.md")
    except OSError:
        pytest.skip("symlinks unavailable")
    (res, probs), _ = _gen(repo)
    assert res == [] and "outside" in probs[0]
    assert not (outside / "target.md").exists()


def test_decision_scope_filtering(tmp_path):
    _svc(tmp_path, "src/x")
    _svc(tmp_path, "api")
    _gen(tmp_path)
    x = (tmp_path / "src" / "x" / "AGENTS.md").read_text(encoding="utf-8")
    api = (tmp_path / "api" / "AGENTS.md").read_text(encoding="utf-8")
    root = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "d-x" in x and "d-root" in x and "d-api" not in x
    assert "d-api" in api and "d-x" not in api and "d-root" in api
    assert "d-root" in root and "d-x" not in root


def test_no_graph_omission_note_and_check_passes_and_ignores_graph(tmp_path):
    _svc(tmp_path, "web")
    _gen(tmp_path)
    assert ad.GRAPH_OMITTED in (tmp_path / "web" / "AGENTS.md").read_text(encoding="utf-8")
    services = ad.service_dirs(tmp_path, ad.EXCLUDED_DIRS)
    assert ad.check(tmp_path, services, DECISIONS) == []
    _gen(tmp_path, graph={"web": {"entry_points": ["web/index.ts"], "imports": ["react"]}})
    assert "`react`" in (tmp_path / "web" / "AGENTS.md").read_text(encoding="utf-8")
    assert ad.check(tmp_path, services, DECISIONS) == []


def test_check_reports_missing_and_stale(tmp_path):
    services: list[str] = []
    assert ad.check(tmp_path, services, DECISIONS) == ["AGENTS.md: missing", "CLAUDE.md: missing"]
    _gen(tmp_path)
    assert ad.check(tmp_path, services, DECISIONS + [{"id": "z", "title": "t", "scope": "*"}]) \
        == ["AGENTS.md: managed block differs"]


def test_service_dirs_are_posix(tmp_path):
    _svc(tmp_path, "svc/a/b", "pyproject.toml", "[project]\nname='a'\n")
    assert ad.service_dirs(tmp_path) == ["svc/a/b"]
    (res, _), _ = _gen(tmp_path)
    assert "svc/a/b/AGENTS.md" in [r for r, _ in res]


def test_pyproject_commands_and_purpose(tmp_path):
    _svc(tmp_path, "svc", "pyproject.toml",
         '[project]\nname="s"\ndescription="A svc"\n[dependency-groups]\ndev=["pytest>=8","ruff"]\n')
    _gen(tmp_path)
    text = (tmp_path / "svc" / "AGENTS.md").read_text(encoding="utf-8")
    assert "Purpose: A svc" in text and "`pytest`" in text and "`ruff check .`" in text


def test_cli_check_and_write(tmp_path, capsys):
    _svc(tmp_path, "web")
    assert main(["docs", "agents", "--repo", str(tmp_path), "--check"]) == 1
    out = capsys.readouterr().out
    assert "web/AGENTS.md: missing" in out and ad.FIX_COMMAND in out
    assert main(["docs", "agents", "--repo", str(tmp_path), "--write"]) == 0
    assert "changed: web/AGENTS.md" in capsys.readouterr().out
    assert main(["docs", "agents", "--repo", str(tmp_path), "--write"]) == 0
    assert "unchanged: web/AGENTS.md" in capsys.readouterr().out
    assert main(["docs", "agents", "--repo", str(tmp_path), "--check"]) == 0


def test_cli_write_unbalanced_exits_1_writes_nothing(tmp_path, capsys):
    (tmp_path / "AGENTS.md").write_text(ad.END + "\n", encoding="utf-8")
    assert main(["docs", "agents", "--repo", str(tmp_path), "--write"]) == 1
    assert not (tmp_path / "CLAUDE.md").exists()
    assert "nothing written" in capsys.readouterr().err
