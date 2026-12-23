"""Tests for `apipe handoff` (#314 item 8): the next-session brief.

The brief is built from open PRs and issues (via `gh`, injected here as a fake
runner), git worktrees (`worktrees.collect`, read-only, no fetch, no gh) and
the guard refusals recorded in the activity ledger (`.apipe/runs/*.jsonl`
lines that carry a string `rule_id`). Output is bounded by a byte cap.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import activity_ledger, handoff
from agentic_pipeline.cli import main as apipe_main

SHA_A = "a" * 40
SHA_B = "b" * 40


def git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=str(cwd), capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    main = tmp_path / "main"
    subprocess.run(["git", "clone", str(origin), str(main)], check=True, capture_output=True)
    git(main, "checkout", "-B", "main")
    (main / "base.txt").write_text("base", encoding="utf-8")
    git(main, "add", "base.txt")
    git(main, "commit", "-m", "base")
    git(main, "push", "origin", "main")
    return main


def add_worktree(main: Path, name: str) -> Path:
    path = main / ".worktrees" / name
    git(main, "worktree", "add", str(path), "-b", name, "origin/main")
    return path


class FakeGh:
    """Records argv; answers `gh pr list` and `gh issue list` with canned JSON."""

    def __init__(self, prs=None, issues=None, fail: str | None = None):
        self.prs = prs if prs is not None else []
        self.issues = issues if issues is not None else []
        self.fail = fail
        self.calls: list[list[str]] = []

    def __call__(self, argv, cwd):
        self.calls.append(list(argv))
        if self.fail == "missing":
            raise FileNotFoundError("gh")
        if self.fail == "error":
            return subprocess.CompletedProcess(argv, 1, "", "gh: not logged in")
        if argv[:3] == ["gh", "pr", "list"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.prs), "")
        if argv[:3] == ["gh", "issue", "list"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.issues), "")
        return subprocess.CompletedProcess(argv, 1, "", "unexpected call")


def pr(number, title, branch, sha, draft=False):
    return {"number": number, "title": title, "headRefName": branch,
            "headRefOid": sha, "isDraft": draft, "url": f"https://x/pull/{number}"}


def write_ledger(repo: Path, session: str, entries: list[dict | str]) -> None:
    """Append lines the writer never produces (noise, foreign events)."""
    runs = repo / ".apipe" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    lines = [e if isinstance(e, str) else json.dumps(e) for e in entries]
    with open(runs / f"{session}.jsonl", "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def refuse(repo: Path, session: str, rule_id: str, command: str) -> str:
    """Record one refusal as the guard does; returns the shape that was stored."""
    tool_input = {"command": command}
    shape = activity_ledger.command_shape("Bash", tool_input)
    activity_ledger.record_refusal(
        {"session_id": session, "tool_name": "Bash", "tool_input": tool_input}, rule_id, shape, repo)
    return shape


# --- collect -----------------------------------------------------------------


def test_collect_lists_open_prs_with_head_sha(repo):
    fake = FakeGh(prs=[pr(12, "Fix guard", "fix-guard", SHA_A), pr(15, "Add brief", "brief", SHA_B, True)])
    brief = handoff.collect(repo, runner=fake)
    assert [p["number"] for p in brief["prs"]] == [12, 15]
    assert brief["prs"][0] == {"number": 12, "title": "Fix guard", "branch": "fix-guard",
                               "head_sha": SHA_A, "draft": False}
    assert brief["prs"][1]["draft"] is True
    assert brief["errors"] == []


def test_collect_asks_gh_for_open_items_with_a_limit(repo):
    fake = FakeGh()
    handoff.collect(repo, runner=fake)
    pr_call = next(c for c in fake.calls if c[:3] == ["gh", "pr", "list"])
    issue_call = next(c for c in fake.calls if c[:3] == ["gh", "issue", "list"])
    for call in (pr_call, issue_call):
        assert "--state" in call and call[call.index("--state") + 1] == "open"
        assert "--limit" in call
        assert "--json" in call
    fields = pr_call[pr_call.index("--json") + 1].split(",")
    assert {"number", "title", "headRefName", "headRefOid", "isDraft"} <= set(fields)


def test_collect_lists_issues(repo):
    fake = FakeGh(issues=[{"number": 314, "title": "Roadmap", "labels": []}])
    brief = handoff.collect(repo, runner=fake)
    assert brief["issues"] == [{"number": 314, "title": "Roadmap"}]


def test_collect_lists_worktrees_without_fetch_or_gh(repo, monkeypatch):
    add_worktree(repo, "feature-x")
    seen = {}
    real = handoff.worktrees.collect

    def spy(path, base, fetch=True, use_gh=True):
        seen.update(fetch=fetch, use_gh=use_gh)
        return real(path, base, fetch=fetch, use_gh=use_gh)

    monkeypatch.setattr(handoff.worktrees, "collect", spy)
    brief = handoff.collect(repo, runner=FakeGh())
    assert seen == {"fetch": False, "use_gh": False}
    names = {w["branch"]: w for w in brief["worktrees"]}
    assert "feature-x" in names
    assert set(names["feature-x"]) >= {"path", "branch", "head", "status"}


def test_collect_reports_current_branch_and_head(repo):
    brief = handoff.collect(repo, runner=FakeGh())
    assert brief["branch"] == "main"
    assert brief["head"] == git(repo, "rev-parse", "HEAD")


def test_refusals_counted_per_rule_sorted(repo):
    push = refuse(repo, "s1", "G-A", "git push origin main")
    refuse(repo, "s1", "G-B3", "git -C /elsewhere status")
    write_ledger(repo, "s1", [
        {"ts": "x", "event": "PostToolUse", "actor": "main", "tool": "Edit", "path": "a.py"},
        "not json at all",
    ])
    refuse(repo, "s1", "G-A", "git push origin main")
    refuse(repo, "s2", "G-A", "git commit -m x")
    write_ledger(repo, "s2", [{"rule_id": 7}, ["list"]])
    brief = handoff.collect(repo, runner=FakeGh())
    assert [(r["rule_id"], r["count"]) for r in brief["refusals"]] == [("G-A", 3), ("G-B3", 1)]
    assert brief["refusals"][0]["top_shapes"][0] == {"shape": push, "count": 2}


def test_brief_names_the_refused_command(repo):
    shape = refuse(repo, "s1", "G-A", "git push origin main")
    assert "git push" in shape
    text = handoff.render(handoff.collect(repo, runner=FakeGh()))
    assert f"- G-A 1: {shape} (1)" in text


def test_no_ledger_is_not_an_error(repo):
    brief = handoff.collect(repo, runner=FakeGh())
    assert brief["refusals"] == []
    assert brief["errors"] == []
    assert "no refusals recorded" in handoff.render(brief)


@pytest.mark.parametrize("mode", ["missing", "error"])
def test_gh_failure_is_reported_not_fatal(repo, mode):
    add_worktree(repo, "still-listed")
    brief = handoff.collect(repo, runner=FakeGh(fail=mode))
    assert brief["prs"] == [] and brief["issues"] == []
    assert any("gh" in e for e in brief["errors"])
    text = handoff.render(brief)
    assert "still-listed" in text


def test_ledger_never_leaks_unlisted_fields_and_caps_shape(repo):
    refuse(repo, "s1", "G-A", "git push origin main")
    path = repo / ".apipe" / "runs" / "s1.jsonl"
    entry = json.loads(path.read_text(encoding="utf-8"))
    entry["shape"] = "git push " + "x" * 500  # longer than the writer's own cap
    entry["command"] = "curl -H 'Authorization: SECRET_TOKEN_abc123'"
    path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    brief = handoff.collect(repo, runner=FakeGh())
    shape = brief["refusals"][0]["top_shapes"][0]["shape"]
    assert shape.startswith("git push ")
    assert len(shape) <= handoff.MAX_SHAPE_CHARS <= 120
    for out in (handoff.render(brief), json.dumps(brief)):
        assert "SECRET_TOKEN_abc123" not in out


# --- render ------------------------------------------------------------------


def test_render_shows_prs_worktrees_refusals(repo):
    add_worktree(repo, "feature-y")
    refuse(repo, "s1", "G-A", "git push origin main")
    fake = FakeGh(prs=[pr(12, "Fix guard", "fix-guard", SHA_B)],
                  issues=[{"number": 314, "title": "Roadmap", "labels": []}])
    text = handoff.render(handoff.collect(repo, runner=fake))
    assert "#12" in text and "Fix guard" in text and SHA_B[:12] in text
    assert "#314" in text and "Roadmap" in text
    assert "feature-y" in text
    assert "G-A" in text


def test_render_keeps_each_item_on_one_line(repo):
    fake = FakeGh(prs=[pr(1, "line one\nline two\r\n## injected heading", "b", SHA_A)])
    text = handoff.render(handoff.collect(repo, runner=fake))
    assert "\n## injected heading" not in text
    assert "\r" not in text


@pytest.mark.parametrize("cap", [200, 512, 1024, 4096, handoff.DEFAULT_MAX_BYTES])
def test_render_never_exceeds_cap(repo, cap):
    prs = [pr(n, "é" * 150 + f" title {n}", f"branch-{n}", SHA_A) for n in range(400)]
    issues = [{"number": n, "title": "issue " + "ü" * 120, "labels": []} for n in range(400)]
    for i in range(30):
        for j in range(5):
            refuse(repo, "s1", f"G-{i}", f"tool{j} run")
    text = handoff.render(handoff.collect(repo, runner=FakeGh(prs=prs, issues=issues)), max_bytes=cap)
    assert len(text.encode("utf-8")) <= cap
    text.encode("utf-8").decode("utf-8")  # never cut inside a multi-byte character


def test_render_marks_truncation(repo):
    prs = [pr(n, f"title {n}", f"b{n}", SHA_A) for n in range(400)]
    text = handoff.render(handoff.collect(repo, runner=FakeGh(prs=prs)), max_bytes=2048)
    assert "more" in text and "truncated" in text


def test_render_small_input_is_not_truncated(repo):
    text = handoff.render(handoff.collect(repo, runner=FakeGh(prs=[pr(1, "t", "b", SHA_A)])))
    assert "truncated" not in text


# --- CLI ---------------------------------------------------------------------


def test_cli_prints_brief(repo, monkeypatch, capsys):
    monkeypatch.setattr(handoff, "_default_runner", FakeGh(prs=[pr(9, "Nine", "nine", SHA_A)]))
    assert apipe_main(["handoff", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "#9" in out and "Nine" in out


def test_cli_json(repo, monkeypatch, capsys):
    monkeypatch.setattr(handoff, "_default_runner", FakeGh(prs=[pr(9, "Nine", "nine", SHA_A)]))
    assert apipe_main(["handoff", "--repo", str(repo), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["prs"][0]["head_sha"] == SHA_A
    assert set(data) >= {"repo", "base", "branch", "head", "prs", "issues", "worktrees",
                         "refusals", "errors"}


def test_cli_max_bytes(repo, monkeypatch, capsys):
    prs = [pr(n, f"title {n}", f"b{n}", SHA_A) for n in range(300)]
    monkeypatch.setattr(handoff, "_default_runner", FakeGh(prs=prs))
    assert apipe_main(["handoff", "--repo", str(repo), "--max-bytes", "1000"]) == 0
    out = capsys.readouterr().out
    assert len(out.rstrip("\n").encode("utf-8")) <= 1000


def test_cli_out_file_is_utf8_lf(repo, monkeypatch, tmp_path):
    monkeypatch.setattr(handoff, "_default_runner", FakeGh(prs=[pr(9, "Ünïcode — dash", "n", SHA_A)]))
    out = tmp_path / "brief.md"
    assert apipe_main(["handoff", "--repo", str(repo), "--out", str(out)]) == 0
    data = out.read_bytes()
    assert "Ünïcode — dash".encode("utf-8") in data
    assert b"\r\n" not in data


def test_cli_gh_missing_still_exits_zero(repo, monkeypatch, capsys):
    monkeypatch.setattr(handoff, "_default_runner", FakeGh(fail="missing"))
    assert apipe_main(["handoff", "--repo", str(repo)]) == 0


def test_cli_not_a_git_repo_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(handoff, "_default_runner", FakeGh())
    assert apipe_main(["handoff", "--repo", str(tmp_path)]) == 2
    assert "apipe handoff" in capsys.readouterr().err
