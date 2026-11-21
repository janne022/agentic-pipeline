"""Affected-test selection for PR CI (tools/affected_tests.py).

Fake repos live under tmp_path. Git is only ever run with cwd inside tmp_path.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "affected_tests.py"

PR = {"GITHUB_EVENT_NAME": "pull_request"}


def _load():
    spec = importlib.util.spec_from_file_location("affected_tests_under_test", TOOL)
    assert spec and spec.loader, "tools/affected_tests.py is missing"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def at():
    return _load()


def write(repo: Path, rel: str, text: str = "") -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


PYPROJECT = '[project]\nname = "pkg"\n[project.scripts]\nmytool = "pkg.cli:main"\n'


@pytest.fixture
def repo(tmp_path) -> Path:
    """A fake repo with a small package, a few tests and 10 unrelated tests."""
    write(tmp_path, "pyproject.toml", PYPROJECT)
    write(tmp_path, "src/pkg/__init__.py")
    write(tmp_path, "src/pkg/core.py", "def x():\n    return 1\n")
    write(tmp_path, "src/pkg/mid.py", "from pkg import core\n")
    write(tmp_path, "src/pkg/top.py", "import pkg.mid\n")
    write(tmp_path, "src/pkg/cli.py", "def main():\n    pass\n")
    write(tmp_path, "src/pkg/lonely.py", "VALUE = 3\n")
    write(tmp_path, "tests/test_core.py", "from pkg.core import x\n")
    write(tmp_path, "tests/test_top.py", "from pkg.top import y\n")
    for i in range(10):
        write(tmp_path, f"tests/test_unrelated_{i}.py", "VALUE = 1\n")
    return tmp_path


def sel(at, repo, changed, env=PR, **kw):
    return at.decide(repo, env=env, changed=list(changed), **kw)


def selected(decision) -> set[str]:
    assert decision.mode == "selected", (decision.mode, decision.reason)
    return set(decision.selected)


# --- mode decision ---------------------------------------------------------


def test_full_when_not_pull_request_or_forced(at, repo):
    for env in ({}, {"GITHUB_EVENT_NAME": "push"}, {**PR, "HPIPE_TESTS_FULL": "1"}):
        d = sel(at, repo, ["src/pkg/lonely.py"], env=env)
        assert d.mode == "full", env
        assert d.reason
        assert len(d.selected) == len(d.universe) == 12


@pytest.mark.parametrize(
    "path",
    [
        "tests/conftest.py",
        "tests/sub/conftest.py",
        "conftest.py",
        "tests/__init__.py",
        "tests/sub/__init__.py",
        "pyproject.toml",
        "uv.lock",
        ".python-version",
        "pytest.ini",
        "setup.cfg",
        "tox.ini",
        ".github/workflows/pipeline.yml",
        ".github/CODEOWNERS",
        ".hermes/pipeline.yaml",
        ".hermes/pipeline/g0.py",
        "tools/affected_tests.py",
        "tools/graph_cache.py",
        "src/hermes_pipeline/repo_graph/extract.py",
        "tests/fixtures/data.json",
        "src/hermes_pipeline/__init__.py",
    ],
)
def test_full_triggers(at, repo, path):
    d = sel(at, repo, ["src/pkg/lonely.py", path])
    assert d.mode == "full"
    assert path in d.reason


def test_full_on_empty_or_huge_changed_set(at, repo):
    assert sel(at, repo, []).mode == "full"
    many = [f"docs/f{i}.md" for i in range(151)]
    d = sel(at, repo, many)
    assert d.mode == "full"
    assert "151" in d.reason
    assert sel(at, repo, many[:150]).mode == "selected"


def test_full_when_changed_python_does_not_parse(at, repo):
    write(repo, "src/pkg/bad.py", "def (:\n")
    d = sel(at, repo, ["src/pkg/bad.py"])
    assert d.mode == "full"
    assert "src/pkg/bad.py" in d.reason


def test_full_when_selection_reaches_threshold(tmp_path, at):
    write(tmp_path, "src/pkg/__init__.py")
    write(tmp_path, "src/pkg/core.py")
    for i in range(10):
        write(tmp_path, f"tests/test_t{i}.py", "import pkg.core\n")
    d = sel(at, tmp_path, ["src/pkg/core.py"])
    assert d.mode == "full"
    assert "70%" in d.reason
    # 6 of 10 selected is below the threshold and stays selected.
    for i in range(6, 10):
        write(tmp_path, f"tests/test_t{i}.py", "VALUE = 1\n")
    assert len(selected(sel(at, tmp_path, ["src/pkg/core.py"]))) == 6


def test_any_internal_exception_is_full_with_reason(at, repo, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(at, "_select", boom)
    d = sel(at, repo, ["src/pkg/lonely.py"])
    assert d.mode == "full"
    assert "kaboom" in d.reason


# --- selection ---------------------------------------------------------------


def test_src_change_selects_direct_and_transitive_importers_only(at, repo):
    chosen = selected(sel(at, repo, ["src/pkg/core.py"]))
    assert chosen == {"tests/test_core.py", "tests/test_top.py"}
    assert selected(sel(at, repo, ["src/pkg/lonely.py"])) == set()


def test_changed_test_file_selects_itself(at, repo):
    assert selected(sel(at, repo, ["tests/test_unrelated_3.py"])) == {"tests/test_unrelated_3.py"}


def test_relative_and_function_local_imports(at, repo):
    write(repo, "src/pkg/b.py", "VALUE = 1\n")
    write(repo, "src/pkg/c.py", "VALUE = 1\n")
    write(repo, "src/pkg/d.py", "VALUE = 1\n")
    write(repo, "src/pkg/a.py", "from .b import VALUE\nfrom . import c\n\n\ndef f():\n    from .d import VALUE\n")
    write(repo, "src/pkg/sub/__init__.py")
    write(repo, "src/pkg/sub/e.py", "from ..d import VALUE\n")
    write(repo, "tests/test_a.py", "import pkg.a\n")
    write(repo, "tests/test_e.py", "def test():\n    import pkg.sub.e\n")
    for changed, expect in {
        "src/pkg/b.py": {"tests/test_a.py"},
        "src/pkg/c.py": {"tests/test_a.py"},
        "src/pkg/d.py": {"tests/test_a.py", "tests/test_e.py"},
    }.items():
        assert selected(sel(at, repo, [changed])) == expect, changed


def test_helper_modules_imported_by_bare_name(at, repo):
    write(repo, "tests/helper_fixtures.py", "VALUE = 1\n")
    write(repo, "tests/conformance/fake_adapter.py", "VALUE = 1\n")
    write(repo, "tests/test_uses_helper.py", "from helper_fixtures import VALUE\n")
    write(
        repo,
        "tests/test_uses_fake.py",
        "import sys\nsys.path.insert(0, 'tests/conformance')\nimport fake_adapter\n",
    )
    assert selected(sel(at, repo, ["tests/helper_fixtures.py"])) == {
        "tests/test_uses_helper.py"
    }
    assert selected(sel(at, repo, ["tests/conformance/fake_adapter.py"])) == {
        "tests/test_uses_fake.py"
    }


def test_string_constant_dynamic_import_edge(at, repo):
    write(repo, "tests/test_dyn.py", "import importlib\nm = importlib.import_module('pkg.lonely')\n")
    assert selected(sel(at, repo, ["src/pkg/lonely.py"])) == {"tests/test_dyn.py"}


def test_module_named_inside_a_code_string_is_an_edge(at, repo):
    # cli-like module reaches `inner` only through a function-local import; the
    # test runs the cli via a `python -c` code string, never importing it.
    write(repo, "src/pkg/inner.py", "VALUE = 1\n")
    write(repo, "src/pkg/climod.py", "def main():\n    from pkg.inner import VALUE\n    return VALUE\n")
    write(
        repo,
        "tests/test_code_string.py",
        "CODE = ('import sys; from pkg.climod import main; '\n        'sys.exit(main())')\n",
    )
    write(repo, "tests/test_dash_m.py", "CMD = 'python -m pkg.lonely --x'\n")
    write(repo, "tests/test_bare_import.py", "CODE = 'import lonely_bare; print(1)'\n")
    write(repo, "src/lonely_bare.py", "X = 1\n")
    assert selected(sel(at, repo, ["src/pkg/inner.py"])) == {"tests/test_code_string.py"}
    assert selected(sel(at, repo, ["src/pkg/lonely.py"])) == {"tests/test_dash_m.py"}
    assert selected(sel(at, repo, ["src/lonely_bare.py"])) == {"tests/test_bare_import.py"}


def test_console_script_name_edge(at, repo):
    write(repo, "tests/test_cli.py", "import subprocess\nsubprocess.run(['mytool', '--help'])\n")
    assert selected(sel(at, repo, ["src/pkg/cli.py"])) == {"tests/test_cli.py"}


def test_non_py_file_selected_by_path_component_and_glob(at, repo):
    write(repo, "tests/test_path.py", "P = 'see docs/guide.md for more'\n")
    write(repo, "tests/test_comp.py", "N = 'SKILL.md'\n")
    write(repo, "tests/test_glob.py", "G = 'skills/*/SKILL.md'\n")
    write(repo, "tests/test_dir.py", "D = 'templates'\n")
    assert selected(sel(at, repo, ["docs/guide.md"])) == {"tests/test_path.py"}
    assert selected(sel(at, repo, ["skills/foo/SKILL.md"])) == {
        "tests/test_comp.py",
        "tests/test_glob.py",
    }
    assert selected(sel(at, repo, ["templates/x/y.txt"])) == {"tests/test_dir.py"}
    # Windows separators and ./ prefixes are normalised.
    write(repo, "tests/test_win.py", "W = '.\\\\docs\\\\guide.md'\n")
    assert "tests/test_win.py" in selected(sel(at, repo, ["docs/guide.md"]))


def test_pure_wildcard_strings_are_not_mentions(at, repo):
    write(repo, "tests/test_wild.py", "A = '*'\nB = '**'\nC = '*/*'\n")
    assert selected(sel(at, repo, ["docs/anything.md"])) == set()
    write(repo, "tests/test_ext.py", "E = '*.md'\n")
    assert selected(sel(at, repo, ["docs/anything.md"])) == {"tests/test_ext.py"}


def test_mentioning_module_pulls_in_its_importers(at, repo):
    write(repo, "src/pkg/reader.py", "PATH = 'data/table.csv'\n")
    write(repo, "tests/test_reader.py", "import pkg.reader\n")
    assert selected(sel(at, repo, ["data/table.csv"])) == {"tests/test_reader.py"}


def test_bare_first_component_does_not_count_for_py_under_src_or_tests(at, repo):
    write(repo, "tests/test_walks.py", "ROOTS = ['src', 'tests']\n")
    assert selected(sel(at, repo, ["src/pkg/lonely.py"])) == set()
    # ... but it does count for a non-py file under src.
    assert selected(sel(at, repo, ["src/pkg2/data.yaml"])) == {"tests/test_walks.py"}


def test_packaged_data_file_selects_loader_in_ancestor_dir(at, repo):
    write(repo, "src/pkg/loader.py", "SUFFIX = '.yaml'\n")
    write(repo, "tests/test_loader.py", "import pkg.loader\n")
    write(repo, "src/pkg/data/table.yaml", "a: 1\n")
    assert selected(sel(at, repo, ["src/pkg/data/table.yaml"])) == {"tests/test_loader.py"}
    # Package-resource style lookups by dotted package name also count.
    write(repo, "tests/test_res.py", "R = 'pkg.data'\n")
    assert "tests/test_res.py" in selected(sel(at, repo, ["src/pkg/data/table.yaml"]))


def test_doc_mentioned_by_nobody_selects_nothing_and_command_is_not_run(at, repo, tmp_path_factory):
    marker = tmp_path_factory.mktemp("marker") / "ran"
    d = sel(at, repo, ["docs/unmentioned.md"])
    assert selected(d) == set()
    code = at.main(
        [
            "run", "--repo", str(repo), "--changed", "docs/unmentioned.md", "--",
            sys.executable, "-c", f"open({str(marker)!r}, 'w')",
        ],
        env=PR,
    )
    assert code == 0
    assert not marker.exists()


def test_run_passes_exit_status_and_appends_selection(at, repo, tmp_path_factory):
    out = tmp_path_factory.mktemp("out") / "argv"
    script = out.parent / "s.py"
    script.write_text(
        "import sys\nopen(sys.argv[1], 'w').write('\\n'.join(sys.argv[2:]))\nsys.exit(7)\n",
        encoding="utf-8",
    )
    cmd = [sys.executable, str(script), str(out)]
    code = at.main(
        ["run", "--repo", str(repo), "--changed", "src/pkg/core.py", "--", *cmd], env=PR
    )
    assert code == 7
    assert set(out.read_text().split()) == {"tests/test_core.py", "tests/test_top.py"}
    code = at.main(["run", "--repo", str(repo), "--", *cmd], env={})  # full
    assert code == 7
    assert len(out.read_text().split()) == 12


def test_explain_and_dry_run_do_not_run_the_command(at, repo, capsys, tmp_path_factory):
    marker = tmp_path_factory.mktemp("m") / "ran"
    for flag in ("--explain", "--dry-run"):
        code = at.main(
            [
                "run", flag, "--repo", str(repo), "--changed", "src/pkg/core.py", "--",
                sys.executable, "-c", f"open({str(marker)!r}, 'w')",
            ],
            env=PR,
        )
        assert code == 0
        out = capsys.readouterr().out
        assert "mode: selected" in out
        assert "tests/test_core.py" in out
        assert "2/12" in out
    assert not marker.exists()


def test_summary_is_appended_to_step_summary(at, repo, tmp_path_factory):
    summary = tmp_path_factory.mktemp("s") / "summary.md"
    at.main(
        ["run", "--explain", "--repo", str(repo), "--changed", "src/pkg/core.py", "--", "true"],
        env={**PR, "GITHUB_STEP_SUMMARY": str(summary)},
    )
    assert "mode: selected" in summary.read_text()


# --- universe / exclude --------------------------------------------------------


def test_universe_and_exclude_globs(at, tmp_path):
    for rel in (
        "tests/test_a.py",
        "tests/test_graph_x.py",
        "tests/test_repo_graph.py",
        "tests/v2/test_graph_nested.py",
        "tests/v2/test_b.py",
        "tests/helper.py",
        "tests/conformance/fake.py",
        "tests/thing_test.py",
    ):
        write(tmp_path, rel)
    graph = ["tests/test_graph_*.py", "tests/test_repo_graph*.py"]
    unit = at.list_universe(tmp_path, universe=[], exclude=graph)
    gr = at.list_universe(tmp_path, universe=graph, exclude=[])
    allf = at.list_universe(tmp_path, universe=[], exclude=[])
    assert set(allf) == {
        "tests/test_a.py", "tests/test_graph_x.py", "tests/test_repo_graph.py",
        "tests/v2/test_graph_nested.py", "tests/v2/test_b.py", "tests/thing_test.py",
    }
    assert set(gr) == {"tests/test_graph_x.py", "tests/test_repo_graph.py"}
    assert not set(unit) & set(gr)
    assert set(unit) | set(gr) == set(allf)


def test_universe_parity_with_pytest_collection(at):
    graph = ["tests/test_graph_*.py", "tests/test_repo_graph*.py"]
    unit = set(at.list_universe(REPO, universe=[], exclude=graph))
    gr = set(at.list_universe(REPO, universe=graph, exclude=[]))
    assert unit and gr and not unit & gr
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
        cwd=REPO, capture_output=True, text=True, timeout=900,
    )
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    collected = {
        line.split("::", 1)[0] for line in proc.stdout.splitlines() if "::" in line
    }
    assert collected == unit | gr


# --- git ---------------------------------------------------------------------


def git(cwd: Path, *args: str) -> str:
    env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
        "PATH": __import__("os").environ["PATH"], "HOME": str(cwd),
    }
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def git_repo(repo) -> Path:
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "feature")
    return repo


def test_git_rename_counts_both_sides_and_deletion_selects_importers(at, git_repo):
    repo = git_repo
    write(repo, "src/pkg/old.py", "VALUE = 'long enough content for rename detection'\n" * 5)
    write(repo, "src/pkg/gone.py", "VALUE = 2\n")
    write(repo, "tests/test_old.py", "import pkg.old\n")
    write(repo, "tests/test_gone.py", "import pkg.gone\n")
    write(repo, "tests/test_newpath.py", "P = 'src/pkg/new.py'\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more base")
    git(repo, "checkout", "-q", "-B", "main")
    git(repo, "checkout", "-q", "-b", "feature2")
    git(repo, "mv", "src/pkg/old.py", "src/pkg/new.py")
    git(repo, "rm", "-q", "src/pkg/gone.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    changed = at.git_changed(repo, "main")
    assert {"src/pkg/old.py", "src/pkg/new.py", "src/pkg/gone.py"} <= set(changed)
    d = at.decide(repo, env=PR, base="main")
    assert selected(d) == {"tests/test_old.py", "tests/test_gone.py", "tests/test_newpath.py"}


def test_git_diff_uses_merge_base(at, git_repo):
    repo = git_repo
    write(repo, "src/pkg/lonely.py", "VALUE = 4\n")
    git(repo, "commit", "-q", "-am", "feature change")
    git(repo, "checkout", "-q", "main")
    write(repo, "docs/other.md", "x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "main moved")
    git(repo, "checkout", "-q", "feature")
    assert at.git_changed(repo, "main") == ["src/pkg/lonely.py"]


def test_git_failure_is_full(at, git_repo, tmp_path_factory):
    d = at.decide(git_repo, env=PR, base="no-such-ref")
    assert d.mode == "full"
    assert "no-such-ref" in d.reason or "git" in d.reason
    nogit = tmp_path_factory.mktemp("nogit")
    write(nogit, "tests/test_a.py")
    d = at.decide(nogit, env=PR, base="main")
    assert d.mode == "full"


def test_head_option_diffs_base_to_head_without_checkout(at, git_repo):
    repo = git_repo
    write(repo, "src/pkg/core.py", "def x():\n    return 2\n")
    git(repo, "commit", "-q", "-am", "edit core")
    git(repo, "checkout", "-q", "main")
    d = at.decide(repo, env=PR, base="main", head="feature")
    assert selected(d) == {"tests/test_core.py", "tests/test_top.py"}


def test_ci_fetches_base_ref_from_origin(at, git_repo, tmp_path_factory):
    repo = git_repo
    bare = tmp_path_factory.mktemp("origin") / "o.git"
    git(repo, "init", "-q", "--bare", "-b", "main", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main")
    write(repo, "src/pkg/lonely.py", "VALUE = 5\n")
    git(repo, "commit", "-q", "-am", "feature change")
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert not git(repo, "branch", "-r").strip()
    env = {**PR, "GITHUB_BASE_REF": "main"}
    d = at.decide(repo, env=env)
    assert selected(d) == set()
    assert git(repo, "rev-parse", "--verify", "refs/remotes/origin/main").strip()
    # A fetch failure fails closed.
    git(repo, "remote", "set-url", "origin", str(bare) + "-missing")
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert at.decide(repo, env=env).mode == "full"
