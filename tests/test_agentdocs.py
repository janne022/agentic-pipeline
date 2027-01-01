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
    assert sorted(r for r, _ in res) == ["AGENTS.md"]


def test_monorepo_three_agents_md(tmp_path):
    _svc(tmp_path, "web")
    _svc(tmp_path, "api", "pyproject.toml", "[project]\nname='a'\n")
    _gen(tmp_path)
    found = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("AGENTS.md"))
    assert found == ["AGENTS.md", "api/AGENTS.md", "web/AGENTS.md"]
    assert not (tmp_path / "web" / "CLAUDE.md").exists()
    assert not (tmp_path / "api" / "CLAUDE.md").exists()


def test_two_services_get_agents_md_and_no_claude_md_anywhere(tmp_path):
    _svc(tmp_path, "svc-a", "pyproject.toml", "[project]\nname='a'\n")
    _svc(tmp_path, "svc-b")
    _gen(tmp_path)
    assert (tmp_path / "svc-a" / "AGENTS.md").is_file()
    assert (tmp_path / "svc-b" / "AGENTS.md").is_file()
    assert not (tmp_path / "svc-a" / "CLAUDE.md").exists()
    assert not (tmp_path / "svc-b" / "CLAUDE.md").exists()
    assert not (tmp_path / "CLAUDE.md").exists()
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
    assert sorted(r for r, _ in res) == ["AGENTS.md"]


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
    assert ad.check(tmp_path, services, DECISIONS) == ["AGENTS.md: missing"]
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


# --- files that hide AGENTS.md from Claude Code ------------------------------

_HIDING = (".claude/CLAUDE.md", "CLAUDE.local.md")


def _hiding_file(root: Path, name: str, data: str | bytes) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    return path


@pytest.mark.parametrize("name,text", [
    (".claude/CLAUDE.md", "@../AGENTS.md\n"),
    (".claude/CLAUDE.md", "mine\n\nSee @../AGENTS.md for the rules.\n"),
    (".claude/CLAUDE.md", "- @../AGENTS.md\n"),
    (".claude/CLAUDE.md", "\ufeff@../AGENTS.md\r\nmore\r\n"),
    (".claude/CLAUDE.md", "Read @../AGENTS.md.\n"),
    ("CLAUDE.local.md", "@AGENTS.md\n"),
    ("CLAUDE.local.md", "@./AGENTS.md"),
    ("CLAUDE.local.md", "See @AGENTS.md for the rules.\n"),
    ("CLAUDE.local.md", "- @AGENTS.md\n"),
    ("CLAUDE.local.md", "\ufeff@AGENTS.md\r\n"),
    ("CLAUDE.local.md", "@AGENTS.md.\n"),
    ("CLAUDE.local.md", "```\ncode\n```\n@AGENTS.md\n"),
    ("CLAUDE.local.md", "a `span` then @AGENTS.md\n"),
])
def test_an_import_of_the_root_agents_md_counts(tmp_path, name, text):
    _hiding_file(tmp_path, name, text)
    assert ad.hiding_agents_md(tmp_path) == []


@pytest.mark.parametrize("name,text", [
    (".claude/CLAUDE.md", "@AGENTS.md\n"),  # resolves to .claude/AGENTS.md
    (".claude/CLAUDE.md", "mine\n"),
    ("CLAUDE.local.md", ""),
    ("CLAUDE.local.md", "@docs/AGENTS.md\n"),
    ("CLAUDE.local.md", "@OLD_AGENTS.md\n"),
    ("CLAUDE.local.md", "@../AGENTS.md\n"),
    ("CLAUDE.local.md", "foo@AGENTS.md\n"),
    ("CLAUDE.local.md", "```\n@AGENTS.md\n```\n"),
    ("CLAUDE.local.md", "~~~md\n@AGENTS.md\n~~~\n"),
    ("CLAUDE.local.md", "- item\n\n      ```\n      @AGENTS.md\n      ```\n"),
    ("CLAUDE.local.md", "````\n```\n@AGENTS.md\n````\n"),
    ("CLAUDE.local.md", "```\n@AGENTS.md\n"),  # never closed
    ("CLAUDE.local.md", "`@AGENTS.md`\n"),
    ("CLAUDE.local.md", "use `` @AGENTS.md `` here\n"),
    ("CLAUDE.local.md", "a `span over\n@AGENTS.md lines` end\n"),
    ("CLAUDE.local.md", "text\n\n    @AGENTS.md\n"),
    ("CLAUDE.local.md", "<!--\n@AGENTS.md\n-->\n"),
    ("CLAUDE.local.md", "@other.md\n"),  # transitive imports are not followed
])
def test_anything_else_hides_agents_md(tmp_path, name, text):
    (tmp_path / "other.md").write_text("@AGENTS.md\n", encoding="utf-8")
    _hiding_file(tmp_path, name, text)
    assert ad.hiding_agents_md(tmp_path) == [name]


def test_hiding_files_are_listed_together_and_absent_ones_are_not(tmp_path):
    assert ad.hiding_agents_md(tmp_path) == []
    for name in _HIDING:
        _hiding_file(tmp_path, name, "mine\n")
    assert ad.hiding_agents_md(tmp_path) == list(_HIDING)


def test_a_hiding_file_that_is_a_link_to_agents_md_does_not_hide_it(tmp_path):
    (tmp_path / "AGENTS.md").write_text("rules\n", encoding="utf-8")
    try:
        (tmp_path / "CLAUDE.local.md").symlink_to("AGENTS.md")
    except OSError:
        pytest.skip("no symlinks here")
    assert ad.hiding_agents_md(tmp_path) == []


@pytest.mark.parametrize("bad", ["not-utf8", "a-directory"])
def test_an_unreadable_hiding_file_is_named(tmp_path, bad):
    if bad == "not-utf8":
        _hiding_file(tmp_path, "CLAUDE.local.md", b"\xff\xfe bad")
    else:
        (tmp_path / "CLAUDE.local.md").mkdir()
    with pytest.raises(ad.UnreadableError, match="CLAUDE.local.md"):
        ad.hiding_agents_md(tmp_path)


def test_docs_agents_reports_a_hiding_nested_file_and_creates_no_claude_md(tmp_path, capsys):
    mine = _hiding_file(tmp_path, ".claude/CLAUDE.md", "mine\n")
    args = ["docs", "agents", "--repo", str(tmp_path)]
    says = ".claude/CLAUDE.md: hides AGENTS.md from Claude Code; add `@../AGENTS.md` to it"
    assert main([*args, "--write"]) == 1
    assert says in capsys.readouterr().err
    assert not (tmp_path / "AGENTS.md").exists() and not (tmp_path / "CLAUDE.md").exists()
    assert main([*args, "--check"]) == 1
    assert says in capsys.readouterr().out
    assert mine.read_bytes() == b"mine\n"
    mine.write_text("@../AGENTS.md\n", encoding="utf-8")
    assert main([*args, "--write"]) == 0
    assert main([*args, "--check"]) == 0
    assert not (tmp_path / "CLAUDE.md").exists()
    # an existing root CLAUDE.md loads AGENTS.md, so nothing is hidden then
    mine.write_text("mine\n", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    assert main([*args, "--write"]) == 0
    assert main([*args, "--check"]) == 0


def test_docs_agents_only_warns_about_a_hiding_private_file(tmp_path, capsys):
    mine = _hiding_file(tmp_path, "CLAUDE.local.md", "PRIVATE-MARKER\n")
    args = ["docs", "agents", "--repo", str(tmp_path)]
    assert main([*args, "--write"]) == 0
    out, err = capsys.readouterr()
    assert "warning: CLAUDE.local.md hides AGENTS.md" in err and "`@AGENTS.md`" in err
    assert (tmp_path / "AGENTS.md").is_file() and not (tmp_path / "CLAUDE.md").exists()
    assert "PRIVATE-MARKER" not in out + err + (tmp_path / "AGENTS.md").read_text("utf-8")
    assert main([*args, "--check"]) == 0
    assert "note: CLAUDE.local.md hides AGENTS.md" in capsys.readouterr().out
    assert mine.read_bytes() == b"PRIVATE-MARKER\n"
    mine.write_text("@AGENTS.md\n", encoding="utf-8")
    assert main([*args, "--check"]) == 0
    assert "CLAUDE.local.md" not in capsys.readouterr().out


@pytest.mark.parametrize("text,names", [
    ("see @docs/a.md and @b.md.\n", ["docs/a.md", "b.md"]),
    ("- item\n\n    - @nested.md\n", ["nested.md"]),
    ("@AGENTS.md @../x.md @../x.md\n", ["AGENTS.md", "../x.md"]),
    ("@~/me.md @/etc/a.md @C:/a.md a@b.com `@span.md`\n```\n@fenced.md\n```\n<!-- @c.md -->\n", []),
])
def test_relative_imports(text, names):
    assert ad.relative_imports(text) == names


def test_docs_agents_reports_an_unreadable_hiding_file(tmp_path, capsys):
    _hiding_file(tmp_path, "CLAUDE.local.md", b"\xff")
    args = ["docs", "agents", "--repo", str(tmp_path)]
    assert main([*args, "--write"]) == 1
    assert "CLAUDE.local.md" in capsys.readouterr().err
    assert not (tmp_path / "AGENTS.md").exists() and not (tmp_path / "CLAUDE.md").exists()
    assert main([*args, "--check"]) == 1
    assert "CLAUDE.local.md" in capsys.readouterr().out
