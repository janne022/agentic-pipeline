"""`load_decisions` ignores records inside separate git work trees below the root."""

from __future__ import annotations

from agentic_pipeline.cli import main
from agentic_pipeline.decisions import load_decisions, record_paths


def _make_record(repo, key, decision="Use vertical slices."):
    code = main([
        "decisions", "set", key, "--status", "accepted", "--scope", "src/*",
        "--decided-by", "janne", "--decision", decision, "--why", "w",
        "--rejected-because", "r", "--revisit-when", "later", "--repo", str(repo),
    ])
    assert code == 0


def _copy_records(src, dst, marker=True):
    target = dst / "docs" / "decisions"
    target.mkdir(parents=True)
    for p in (src / "src" / "docs" / "decisions").glob("*.md"):
        (target / p.name).write_text(
            p.read_text(encoding="utf-8").replace("vertical slices", "STALE"),
            encoding="utf-8",
        )
    if marker:
        (dst / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")


def test_worktree_copy_under_dot_worktrees_is_skipped(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_record(repo, "alpha")
    _copy_records(repo, repo / ".worktrees" / "x")
    records, errors = load_decisions(repo)
    assert errors == []
    assert [r.key for r in records] == ["alpha"]
    assert "STALE" not in records[0].decision


def test_nested_worktree_outside_named_dirs_is_skipped(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_record(repo, "alpha")
    _copy_records(repo, repo / "elsewhere" / "wt")
    records, errors = load_decisions(repo)
    assert errors == []
    assert [r.key for r in records] == ["alpha"]


def test_worktrees_dir_skipped_by_name_without_git_marker(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_record(repo, "alpha")
    _copy_records(repo, repo / ".claude" / "worktrees" / "y", marker=False)
    records, errors = load_decisions(repo)
    assert errors == []
    assert len(records) == 1


def test_genuine_duplicate_inside_repo_still_errors(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_record(repo, "alpha")
    # A plain nested directory (no .git, not a worktree dir) is part of the repo.
    _copy_records(repo, repo / "pkg", marker=False)
    _, errors = load_decisions(repo)
    assert any("duplicate key 'alpha'" in e for e in errors)


def test_record_paths_are_sorted(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_record(repo, "beta")
    _make_record(repo, "alpha")
    paths = record_paths(repo)
    assert paths == sorted(paths)


def test_dir_merely_ending_in_worktrees_is_not_skipped(tmp_path):
    # #326 / #320: the skip compares path components, so `foo.worktrees`
    # (and `my.claude/worktrees`) are ordinary directories whose records count.
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_record(repo, "alpha")
    for parent, key in (("foo.worktrees", "beta"), ("my.claude/worktrees", "gamma")):
        (repo / parent).mkdir(parents=True)
        _make_record(repo / parent, key)
    paths = [p.relative_to(repo).as_posix() for p in record_paths(repo)]
    assert any(p.startswith("foo.worktrees/") for p in paths), paths
    assert any(p.startswith("my.claude/worktrees/") for p in paths), paths


def test_vendored_decisions_copy_matches_except_import(tmp_path):
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    src = (root / "src" / "agentic_pipeline" / "decisions.py").read_text(encoding="utf-8")
    vendored = (root / ".apipe" / "pipeline" / "decisions.py").read_text(encoding="utf-8")
    assert vendored == src.replace("from .g0 import", "from g0 import")
