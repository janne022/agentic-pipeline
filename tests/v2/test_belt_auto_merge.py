"""#829: ``apipe run`` merges an approved feature only when ``release.auto_merge`` allows it.

The Belt, the Controller, ``submit_release``, ``merge_exec``, ``verify_landing`` and ``ClaudeMerge`` are
real. GitHub is a fake behind ``gh_run.run``, the gate ladder and the conflict check are stubbed. No real
``gh`` command runs, so nothing is merged anywhere.
"""
from __future__ import annotations

import base64
import json
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

from agentic_pipeline import belt, belt_claude, cli, mergeauth, mergedecide
from agentic_pipeline.manifest import ManifestError, load_validate
from test_belt_real_e2e import FID, _QA, _rig
from test_controller import ATTESTING, TEST_REPO, _controller
from test_controller_merge_receipt import PR, GitHub, _comment, _HeadGitHub

pytestmark = pytest.mark.real_spec_verification
LANDED = "c" * 40
TIP = "e" * 40
OTHER = "d" * 40

ON = "release:\n  enabled: true\n  auto_merge: true\n"
OFF = "release:\n  enabled: true\n"


def _manifest(release: str, *, name: str = "agentic-pipeline") -> str:
    return f"version: 1\nrepo:\n  owner: janne022\n  name: {name}\n  default_branch: main\n{release}"


def _root(tmp_path: Path, release: str = ON, **kw) -> Path:
    root = tmp_path / "root"
    (root / ".apipe").mkdir(parents=True, exist_ok=True)
    (root / ".apipe" / "pipeline.yaml").write_text(_manifest(release, **kw), encoding="utf-8")
    return root


class Killed(BaseException):
    """The process dies: no ``except Exception`` handler sees it."""


class _Remote:
    """The pull request on the fake GitHub, with everything the merge and the landing read."""

    def _state(self) -> None:
        self.base = "main"
        self.merged = False
        self.pr_state = "OPEN"
        self.status = ("MERGEABLE", "CLEAN")
        self.files = [{"filename": "test_pages.py", "status": "modified"}]
        self.ci = ("completed", "success")
        self.on_merge = None  # replaces what the merge command does
        self.main_changed = []  # what main changed since the branch left it
        self.base_manifest = "version: 1\n"  # .apipe/pipeline.yaml on the base branch
        self.armed = None  # GitHub's autoMergeRequest
        self.merged_by = None  # the login GitHub names for a merge

    def answer(self, argv):
        text = " ".join(argv)
        done = lambda payload: subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")  # noqa: E731
        if argv[1:3] == ["pr", "merge"]:
            self.merges.append(argv)
            if self.on_merge is not None:
                return self.on_merge(argv)
            self.merged = True
            return done({})
        if argv[1] == "api" and f"/pulls/{PR}/files" in text:
            return done([[dict(row) for row in self.files]])
        if argv[1] == "api" and argv[2].endswith(f"/pulls/{PR}"):
            return done({"number": PR, "state": "closed" if self.merged else "open", "merged": self.merged,
                         "merge_commit_sha": LANDED if self.merged else None, "head": {"sha": self.head},
                         "base": {"ref": self.base, "repo": {"full_name": TEST_REPO}},
                         "changed_files": len(self.files),
                         "merged_by": {"login": self.merged_by} if self.merged_by else None})
        if "/branches/" in text:
            if not argv[2].endswith("/branches/main"):  # the PR's branch is deleted after a merge
                return subprocess.CompletedProcess(argv, 1, "", "HTTP 404")
            return done({"commit": {"sha": TIP}})
        if argv[1] == "api" and argv[2] == f"repos/{TEST_REPO}/contents/.apipe/pipeline.yaml?ref=main":
            content = base64.encodebytes(self.base_manifest.encode()).decode()
            return done({"encoding": "base64", "content": content})
        if f"/compare/{self.head}...main" in text:
            return done({"ahead_by": len(self.main_changed), "files": [dict(row) for row in self.main_changed]})
        if "/compare/" in text:
            return done({"status": "ahead", "base_commit": {"sha": LANDED}, "merge_base_commit": {"sha": LANDED}})
        if "/git/trees/" in text:
            ours = [row["filename"] for row in self.files if row["status"] != "removed"]
            tree = [{"path": name, "mode": "100644", "type": "blob", "sha": "a" * 40} for name in ours]
            if LANDED in text:  # the rebased commit also holds what main got meanwhile
                tree += [{"path": row["filename"], "mode": "100644", "type": "blob", "sha": "b" * 40}
                         for row in self.main_changed if row["filename"] not in ours]
            return done({"truncated": False, "tree": tree})
        if "baseRefName" in text:
            return done({"baseRefName": self.base})
        if "mergedAt" in text:
            state = "MERGED" if self.merged else self.pr_state
            return done({"state": state, "mergedAt": "t" if self.merged else None,
                         "mergeCommit": {"oid": LANDED} if self.merged else None,
                         "headRefOid": self.head, "autoMergeRequest": self.armed})
        if "mergeStateStatus" in text:
            return done({"mergeable": self.status[0], "mergeStateStatus": self.status[1]})
        if "/jobs" in text:
            return done([{"total_count": 1, "jobs": [
                {"id": 1, "run_id": 700, "head_sha": self.head, "name": "unit", "status": self.ci[0],
                 "conclusion": self.ci[1]}]}])
        return None


class Remote(_Remote, GitHub):
    def __init__(self, monkeypatch, head: str) -> None:
        GitHub.__init__(self, monkeypatch, head)
        self._state()
        _no_waiting(monkeypatch)

    def __call__(self, argv):
        return self.answer(argv) or GitHub.__call__(self, argv)


class CreatingRemote(_Remote, _HeadGitHub):
    """For a run that makes the commit itself."""

    def __init__(self, monkeypatch, worktree: Path) -> None:
        _HeadGitHub.__init__(self, monkeypatch, worktree)
        self._state()
        _no_waiting(monkeypatch)

    def __call__(self, argv):
        return self.answer(argv) or GitHub.__call__(self, argv)


def _no_waiting(monkeypatch) -> None:
    monkeypatch.setattr(time, "sleep", lambda _: None)  # the 4 s pauses between reads of the PR
    monkeypatch.setattr(mergedecide, "check_conflicts", lambda *a, **k: {"ok": True})


def _apipe(tmp_path, monkeypatch, capsys, ctrl, ports, *extra):
    """``apipe run`` through the real CLI; the merge port is the real Claude one."""
    class Supervisor:
        available = True

        def close(self):
            pass

        def capabilities(self):
            return {}

    def factory(project, *, review_source=None, **_):
        real = belt_claude.claude_ports(project, repo=TEST_REPO, review_source=review_source)
        return belt.Ports(*ports, real.merge)

    monkeypatch.setattr(belt, "Controller", lambda db, **kw: ctrl)
    monkeypatch.setattr(belt, "make_supervisor", Supervisor)
    monkeypatch.setattr(belt, "check_gh", lambda: None)
    monkeypatch.setattr(belt, "check_claude", lambda: None)
    monkeypatch.setattr(belt.agent_render, "validate", lambda *_: {"missing": [], "misconfigured": [], "unknown": []})
    monkeypatch.setattr(belt.agent_render, "accept_base_roles", lambda project, report, base: report)
    monkeypatch.setitem(belt.ADAPTERS, "claude", factory)
    monkeypatch.setattr(belt.ci_events, "start_gh", None)
    capsys.readouterr()
    code = cli.main(["run", "--feature", FID, "--harness", "claude", "--db", str(tmp_path / "c.db"), "--json", *extra])
    captured = capsys.readouterr()
    out = json.loads(captured.out) if captured.out.strip() else {}
    return code, out, captured.err


@pytest.fixture(scope="module")
def approved_run(tmp_path_factory):
    """One run that ended with a merge decision, before the setting: database, belt state and worktree."""
    tmp = tmp_path_factory.mktemp("auto")
    _, ctrl, run = _rig(tmp)
    run.qa = _QA()
    run.run(FID)
    assert ctrl.get_feature(FID)["feature_state"] == "QA_APPROVED"
    return tmp, ctrl.get_feature(FID)["head_sha"]


class Station:
    """A copy of the approved run, its GitHub and ``apipe run``."""

    def __init__(self, approved_run, tmp_path, monkeypatch, capsys, release=ON, **root_kw) -> None:
        source, self.head = approved_run
        self.tmp, self.monkeypatch, self.capsys = tmp_path, monkeypatch, capsys
        with sqlite3.connect(source / "c.db") as src, sqlite3.connect(tmp_path / "c.db") as dst:
            src.backup(dst)
        shutil.copytree(source / "belt", tmp_path / "belt")
        self.github = Remote(monkeypatch, self.head)
        self.ctrl = _controller().Controller(tmp_path / "c.db", supervisor=ATTESTING)
        self.ctrl.root = _root(tmp_path, release, **root_kw)
        self.worktree = Path(self.ctrl.get_feature(FID)["canonical_worktree"])

    def run(self, *extra):
        return _apipe(self.tmp, self.monkeypatch, self.capsys, self.ctrl, (None, None, None, None), *extra)

    @property
    def state(self) -> str:
        return self.ctrl.get_feature(FID)["feature_state"]

    def events(self) -> list[str]:
        return [e["event_type"] for e in self.ctrl.list_events(FID)]


@pytest.fixture
def station(approved_run, tmp_path, monkeypatch, capsys):
    return lambda release=ON, **kw: Station(approved_run, tmp_path, monkeypatch, capsys, release, **kw)


def _merged(s: Station, code: int, out: dict) -> None:
    assert code == 0 and out["outcome"] == "merged", out
    assert out["landing"]["landing_sha"] == LANDED and out["landing"]["head_sha"] == s.head
    assert s.state == "LANDED_VERIFIED" and s.ctrl.get_feature(FID)["landing_sha"] == LANDED


# -- the setting -----------------------------------------------------------------

def test_auto_merge_is_off_by_default_and_needs_release_enabled(tmp_path):
    p = tmp_path / "pipeline.yaml"
    for text in ("version: 1\n", "release:\n  enabled: true\n", "release:\n  enabled: true\n  auto_merge: false\n",
                 "release:\n  auto_merge: false\n"):
        p.write_text(text, encoding="utf-8")
        assert load_validate(p).release_auto_merge is False, text
    p.write_text(ON, encoding="utf-8")
    assert load_validate(p).release_auto_merge is True


@pytest.mark.parametrize("text", [
    "release:\n  auto_merge: true\n",
    "release:\n  enabled: false\n  auto_merge: true\n",
    "release:\n  enabled: true\n  auto_merge: 'yes'\n",
    "release:\n  enabled: true\n  auto_merge: 1\n",
    "release:\n  enabled: true\n  auto_merge:\n",
])
def test_auto_merge_without_enabled_or_of_another_type_is_a_config_error(tmp_path, text):
    p = tmp_path / "pipeline.yaml"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(ManifestError, match="release.auto_merge"):
        load_validate(p)


def test_this_repository_merges_itself():
    manifest = load_validate(Path(__file__).resolve().parents[2] / ".apipe" / "pipeline.yaml")
    assert manifest.release_enabled is True and manifest.release_auto_merge is True


def test_an_invalid_setting_stops_the_run_as_a_config_error(station):
    s = station("release:\n  auto_merge: true\n")
    code, out, err = s.run()
    assert code == 2 and "release_config_invalid" in err and not out
    assert s.github.merges == [] and s.state == "QA_APPROVED"


def test_an_unreadable_setting_stops_the_run_and_merges_nothing(station):
    s = station()
    (s.ctrl.root / ".apipe" / "pipeline.yaml").write_bytes(b"release: \xff\n")
    code, out, err = s.run()
    assert code == 2 and "release_config_invalid" in err and not out
    assert s.github.merges == [] and s.state == "QA_APPROVED"


# -- merged once, or not at all --------------------------------------------------

def test_setting_on_merges_once_and_verifies_the_landing(station):
    """Also the feature that ended with a merge decision before the change."""
    s = station()
    code, out, err = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1
    assert s.github.merges[0][-2:] == ["--match-head-commit", s.head]
    assert "this run merges" in err and s.events()[-3:] == [
        "RELEASE_MERGE_REQUESTED", "RELEASE_MERGED", "LANDING_VERIFIED"]

    code, out, _ = s.run()  # a run after the landing says so and does nothing
    _merged(s, code, out)
    assert len(s.github.merges) == 1


def test_a_run_from_the_start_merges(tmp_path, monkeypatch, capsys):
    _, ctrl, run = _rig(tmp_path)
    github = CreatingRemote(monkeypatch, run.implementer.worktree)
    ctrl.root = _root(tmp_path)
    ports = (run.implementer, run.verifier, run.ci, run.qa)
    code, out, _ = _apipe(tmp_path, monkeypatch, capsys, ctrl, ports)
    assert code == 0 and out["outcome"] == "merged", out
    assert len(github.merges) == 1 and ctrl.get_feature(FID)["feature_state"] == "LANDED_VERIFIED"


def test_a_controller_without_a_root_does_not_merge_under_the_tests(station, monkeypatch):
    """Its root is this checkout, which has auto merge on; no test reads that setting (tests/conftest.py)."""
    s = station()
    s.ctrl = _controller().Controller(s.tmp / "c.db", supervisor=ATTESTING)  # no root given
    feature = s.ctrl.get_feature(FID)
    assert feature["repository"] == TEST_REPO and "agentic-pipeline" in TEST_REPO
    submitted = []
    monkeypatch.setattr(s.ctrl, "submit_release", lambda *a, **k: submitted.append(a))
    code, out, err = s.run()
    assert code == 0 and out["outcome"] == "merge_decision", out
    assert out["merge_verdict"]["decision"] == mergedecide.MERGEABLE
    assert "does not merge: release.auto_merge is not set" in err, err
    assert submitted == [] and s.github.merges == []


@pytest.mark.parametrize("release", [OFF, "release:\n  enabled: false\n", ""], ids=["enabled", "disabled", "none"])
def test_setting_off_runs_no_merge_command(station, release):
    s = station(release)
    code, out, err = s.run()
    assert code == 0 and out["outcome"] == "merge_decision" and "does not merge" in err
    assert out["merge_verdict"]["decision"] == mergedecide.MERGEABLE
    assert s.github.merges == [] and s.state == "QA_APPROVED" and "RELEASE_MERGE_REQUESTED" not in s.events()


def test_no_merge_ends_one_run_with_the_decision(station):
    s = station()
    code, out, err = s.run("--no-merge")
    assert code == 0 and out["outcome"] == "merge_decision" and "--no-merge" in err
    assert s.github.merges == [] and s.state == "QA_APPROVED"


def test_there_is_no_flag_that_turns_merging_on(station, capsys):
    s = station(OFF)
    with pytest.raises(SystemExit):
        s.run("--merge")


def test_the_setting_in_the_candidate_worktree_counts_for_nothing(station):
    s = station(OFF)
    candidate = s.worktree / ".apipe" / "pipeline.yaml"
    before = candidate.read_bytes() if candidate.exists() else None  # the worktree is shared by the module
    made = not candidate.parent.exists()
    candidate.parent.mkdir(exist_ok=True)
    candidate.write_text(_manifest(ON), encoding="utf-8")
    try:
        code, out, _ = s.run()
        assert code == 0 and out["outcome"] == "merge_decision" and s.github.merges == []
        s.ctrl.root = s.worktree  # an installation that runs from the worktree reads the candidate's file
        code, out, err = s.run()
        assert code == 0 and out["outcome"] == "merge_decision" and "worktree" in err
        assert s.github.merges == []
    finally:
        if before is None:
            candidate.unlink()
        else:
            candidate.write_bytes(before)
        if made:
            candidate.parent.rmdir()


def test_a_linked_worktree_as_the_installation_does_not_merge(station):
    s = station()
    (s.ctrl.root / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    code, out, err = s.run()
    assert out["outcome"] == "merge_decision" and "linked worktree" in err and s.github.merges == []


@pytest.mark.parametrize("name, root_text", [("another", None), ("agentic-pipeline", "release:\n  enabled: true\n"
                                                                   "  auto_merge: true\n")],
                         ids=["another-repository", "no-repo-block"])
def test_the_setting_covers_only_the_repository_that_holds_it(station, name, root_text):
    s = station(name=name)
    if root_text is not None:
        (s.ctrl.root / ".apipe" / "pipeline.yaml").write_text(root_text, encoding="utf-8")
    code, out, err = s.run()
    assert out["outcome"] == "merge_decision" and "does not merge" in err and s.github.merges == []


def test_a_setting_switched_on_during_the_run_does_not_merge(station, monkeypatch):
    s = station(OFF)
    real = belt_claude.ClaudeMerge.decide

    def decide(self, *a, **k):
        _root(s.tmp, ON)
        return real(self, *a, **k)

    monkeypatch.setattr(belt_claude.ClaudeMerge, "decide", decide)
    code, out, _ = s.run()
    assert out["outcome"] == "merge_decision" and s.github.merges == []


def test_a_setting_switched_off_during_the_run_does_not_merge(station, monkeypatch):
    s = station()
    real = belt_claude.ClaudeMerge.decide

    def decide(self, *a, **k):
        _root(s.tmp, OFF)
        return real(self, *a, **k)

    monkeypatch.setattr(belt_claude.ClaudeMerge, "decide", decide)
    code, out, _ = s.run()
    assert out["outcome"] == "merge_decision" and s.github.merges == []
    _says_nothing_was_merged(out, "changed during the run")


def _negative_review_record(s: Station) -> None:
    conn = sqlite3.connect(s.tmp / "c.db")
    with conn:
        conn.execute("INSERT INTO journal_events (event_id, feature_id, event_type, occurred_at, actor_role, "
                     "expected_revision, new_revision, source_head_sha, contract_hash, evidence_ids_json, "
                     "idempotency_key, payload_sha256, details_json, result_snapshot_json) "
                     "VALUES ('neg', ?, 'SUBSTANTIVE_DEFECT_RECORDED', 't', 'x', 1, 2, ?, 'h', '[]', 'neg', 'h', "  # g0:allow:secrets public event enum, not a credential
                     "'{}', '{}')", (FID, s.head))
    conn.close()


def _no_review_record(s: Station) -> None:
    conn = sqlite3.connect(s.tmp / "c.db")
    with conn:
        conn.execute("DELETE FROM journal_events WHERE event_type = 'REVIEW_APPROVED'")
    conn.close()


def _set(**attributes):
    def change(s: Station) -> None:
        for name, value in attributes.items():
            setattr(s.github, name, value)
    return change


NOT_MERGEABLE = {
    "moved-head": _set(head=OTHER),
    "red-ci": _set(ci=("completed", "failure")),
    "pending-ci": _set(ci=("in_progress", None)),
    "no-review": _no_review_record,
    "later-negative-review": _negative_review_record,
    "negative-comment": lambda s: s.github.comments.append(_comment(f"REQUEST CHANGES at {s.head}", "reviewer")),
    "conflict": _set(status=("CONFLICTING", "DIRTY")),
    "draft": _set(status=("MERGEABLE", "DRAFT")),
    "closed": _set(pr_state="CLOSED", status=("UNKNOWN", "UNKNOWN")),
}


@pytest.mark.parametrize("case", [c for c in NOT_MERGEABLE if c != "closed"])  # closed: a stop (#855)
def test_a_decision_that_is_not_mergeable_ends_as_before(station, case):
    s = station()
    NOT_MERGEABLE[case](s)
    code, out, _ = s.run()
    assert code == 0 and out["outcome"] == "merge_decision", out
    assert out["merge_verdict"]["decision"] != mergedecide.MERGEABLE
    assert s.github.merges == [] and "RELEASE_MERGE_REQUESTED" not in s.events()
    _says_nothing_was_merged(out, out["merge_verdict"]["decision"])
    unmet = [c for c in out["merge_verdict"]["conditions"] if not c["met"]]
    assert unmet and all(c["name"] in out["notes"][-1] for c in unmet), out["notes"]


def _says_nothing_was_merged(out: dict, why: str) -> None:
    note = out["notes"][-1]
    assert "this run merged nothing" in note and why in note, out["notes"]
    assert f"apipe run --feature {FID}" in note and "CI" in note, note


def test_without_the_setting_a_not_yet_decision_says_nothing_about_merging(station):
    s = station(OFF)
    s.github.ci = ("in_progress", None)
    code, out, _ = s.run()
    assert code == 0 and not any("merged" in note for note in out["notes"]), out["notes"]


def _refused(s: Station, code: int, out: dict, needle: str) -> None:
    assert code == 1 and out["outcome"] == "decision", out
    assert needle in out["decision"]["evidence"]["summary"], out["decision"]
    assert out["decision"]["needed"] and s.github.merges == [] and s.state == "QA_APPROVED"


@pytest.mark.parametrize("case", ["moved-head", "red-ci", "pending-ci", "negative-comment", "conflict", "draft",
                                  "closed"])
def test_evidence_that_changed_after_the_decision_is_read_again_and_refused(station, monkeypatch, case):
    """The decision was ``mergeable``; merge-exec reads GitHub again and no merge command is run."""
    s = station()
    real = belt_claude.ClaudeMerge.decide

    def decide(self, *a, **k):
        verdict = real(self, *a, **k)
        assert verdict["decision"] == mergedecide.MERGEABLE
        NOT_MERGEABLE[case](s)
        return verdict

    monkeypatch.setattr(belt_claude.ClaudeMerge, "decide", decide)
    code, out, _ = s.run()
    _refused(s, code, out, "this run merged nothing")
    assert "RELEASE_MERGE_REFUSED" in s.events()


def test_a_changed_base_is_refused(station):
    s = station()
    s.github.base = "release-1"
    _refused(s, *s.run()[:2], needle="release-1")


@pytest.mark.parametrize("path", [
    ".github/workflows/pipeline.yml", ".apipe/pipeline.yaml", ".apipe/pipeline/run_gate.py",
    ".apipe/roles/x.md", ".apipe/steps/x.py", ".apipe/extensions/x/y.py", ".claude/settings.json",
    ".claude/hooks/guard.py", ".claude/agents/qa-judge.md", ".mcp.json",
])
def test_a_change_to_the_line_needs_the_owner(station, path):
    """``.apipe/pipeline.yaml`` is where a ``release:`` change is."""
    s = station()
    s.github.files = [{"filename": path, "status": "modified"}]
    code, out, _ = s.run()
    _refused(s, code, out, "D-M2")
    assert path in out["decision"]["evidence"]["summary"] and "owner" in out["decision"]["needed"]

    code, out, _ = s.run()  # the next run asks again with a new key and is refused again
    _refused(s, code, out, "D-M2")


def test_a_rename_out_of_the_line_needs_the_owner(station):
    s = station()
    s.github.files = [{"filename": "docs/old.yml", "previous_filename": ".github/workflows/ci.yml",
                       "status": "renamed"}]
    _refused(s, *s.run()[:2], needle="D-M2")


def test_after_a_refusal_is_fixed_a_later_run_merges(station):
    s = station()
    s.github.base = "release-1"
    _refused(s, *s.run()[:2], needle="release-1")
    s.github.base = "main"
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1


# -- unknown outcomes and kills --------------------------------------------------

def _timeout(argv):
    raise subprocess.TimeoutExpired(argv, 60)


def _resolve_stop(s: Station, code: int, out: dict) -> None:
    assert code == 1 and out["outcome"] == "decision" and s.state == "MERGING", out
    needed = out["decision"]["needed"]
    assert "resolve-unmerged" in needed and FID in needed and "--expected-revision" in needed


def test_a_timeout_of_a_merge_that_did_not_happen_is_never_repeated(station):
    s = station()
    s.github.on_merge = _timeout
    for _ in range(3):
        _resolve_stop(s, *s.run()[:2])
    assert len(s.github.merges) == 1

    s.github.merged = True  # GitHub performed it after all
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1


def test_a_timeout_of_a_merge_that_happened_is_verified(station):
    s = station()

    def merge_then_timeout(argv):
        s.github.merged = True
        _timeout(argv)

    s.github.on_merge = merge_then_timeout
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1


def _queued(argv):
    return subprocess.CompletedProcess(argv, 0, "", "Pull request will be added to the merge queue")


def _bad_gateway(argv):
    return subprocess.CompletedProcess(argv, 1, "", "HTTP 502: Bad Gateway")


@pytest.mark.parametrize("merge, armed", [(_queued, None), (_queued, {"mergeMethod": "REBASE"}), (_bad_gateway, None)],
                         ids=["queued", "auto-merge-armed", "exit-1"])
def test_a_merge_that_github_may_still_perform_is_unresolved_not_refused(station, merge, armed):
    s = station()
    s.github.on_merge, s.github.armed = merge, armed
    for _ in range(2):
        code, out, _ = s.run()
        _resolve_stop(s, code, out)
        summary = out["decision"]["evidence"]["summary"]
        assert "not known" in summary and "merged nothing" not in summary, summary
    assert len(s.github.merges) == 1 and "RELEASE_MERGE_REFUSED" not in s.events()

    s.github.merged = True  # GitHub performs it later
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1


def test_an_armed_auto_merge_cannot_be_resolved_as_unmerged(station):
    s = station()
    s.github.on_merge, s.github.armed = _queued, {"mergeMethod": "REBASE"}
    _resolve_stop(s, *s.run()[:2])
    with pytest.raises(belt.ControllerError, match="release_unmerged_unproven"):
        s.ctrl.resolve_unmerged(FID, expected_revision=s.ctrl.get_feature(FID)["revision"], approver="owner",
                                idempotency_key="resolve", sleep=lambda _: None)
    assert s.state == "MERGING"


def test_an_unreadable_pr_after_a_restart_stops(station, monkeypatch):
    s = station()
    s.github.on_merge = _timeout
    _resolve_stop(s, *s.run()[:2])

    def unreadable(*a, **k):
        raise mergeauth.MergeStateUnknown("HTTP 500")

    monkeypatch.setattr(mergeauth, "merge_sha_after_rebase", unreadable)
    _resolve_stop(s, *s.run()[:2])
    assert len(s.github.merges) == 1


def test_kill_before_the_request(station, monkeypatch):
    s = station()

    def die(*a, **k):
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(s.ctrl, "submit_release", die)
        with pytest.raises(Killed):
            s.run()
    assert s.github.merges == [] and s.state == "QA_APPROVED"
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1


def test_kill_between_the_request_and_the_merge(station):
    s = station()

    def die(argv):
        s.github.merges.pop()  # the process died before gh ran
        raise Killed

    s.github.on_merge = die
    with pytest.raises(Killed):
        s.run()
    assert s.state == "MERGING"
    s.github.on_merge = None
    for _ in range(2):
        _resolve_stop(s, *s.run()[:2])
    assert s.github.merges == []

    s.ctrl.resolve_unmerged(FID, expected_revision=s.ctrl.get_feature(FID)["revision"], approver="owner",
                            idempotency_key="resolve", sleep=lambda _: None)
    code, out, _ = s.run()  # proven unmerged: the next run passes every check again
    _merged(s, code, out)
    assert len(s.github.merges) == 1


def test_kill_between_the_merge_and_the_record(station):
    s = station()

    def merge_then_die(argv):
        s.github.merged = True
        raise Killed

    s.github.on_merge = merge_then_die
    with pytest.raises(Killed):
        s.run()
    assert s.state == "MERGING" and "RELEASE_MERGED" not in s.events()
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1


def test_kill_before_verify_landing(station, monkeypatch):
    s = station()

    def die(*a, **k):
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(s.ctrl, "verify_landing", die)
        with pytest.raises(Killed):
            s.run()
    assert s.state == "MERGING" and s.events()[-1] == "RELEASE_MERGED"
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1


def test_a_landing_that_cannot_be_verified_stops_and_is_verified_later(station):
    s = station()
    real, broken = s.github.answer, [True]

    def answer(argv):
        if broken and f"/compare/{LANDED}" in " ".join(argv):
            return subprocess.CompletedProcess(argv, 1, "", "HTTP 500")
        return real(argv)

    s.github.answer = answer
    code, out, _ = s.run()
    assert code == 1 and s.state == "MERGING", out
    assert "verify-landing" in out["decision"]["needed"] and LANDED in out["decision"]["needed"]
    broken.clear()
    code, out, _ = s.run("--no-merge")  # verifying a landing merges nothing
    _merged(s, code, out)
    assert len(s.github.merges) == 1


def test_a_running_release_operation_is_waited_for(station):
    from agentic_pipeline._controller_release import _release_lock
    s = station()
    s.github.on_merge = _timeout
    _resolve_stop(s, *s.run()[:2])
    with _release_lock(s.ctrl.db_path, FID):
        code, out, _ = s.run()
    assert code == 3 and out["outcome"] == "waiting" and len(s.github.merges) == 1


def test_a_manual_release_is_not_touched_while_the_setting_is_off(station):
    s = station(OFF)
    s.github.on_merge = _timeout
    with pytest.raises(belt.ControllerError):
        s.ctrl.submit_release(FID, expected_head_sha=s.head, idempotency_key="manual")
    code, out, _ = s.run()
    assert code == 1 and "unhandled state MERGING" in out["decision"]["evidence"]["summary"], out


# -- main moved on ---------------------------------------------------------------

def test_main_that_moved_elsewhere_is_merged_and_the_landing_verified(station):
    s = station()
    s.github.main_changed = [{"filename": "other.py", "status": "added"}]
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1


@pytest.mark.parametrize("changed", [
    [{"filename": "test_pages.py", "status": "modified"}],
    [{"filename": "new.py", "previous_filename": "test_pages.py", "status": "renamed"}],
], ids=["modified", "renamed"])
def test_main_that_moved_on_a_path_of_the_pr_is_not_merged(station, changed):
    """The landed file would differ from the reviewed one and ``verify_landing`` would refuse it for good."""
    s = station()
    s.github.main_changed = changed
    code, out, _ = s.run()
    _refused(s, code, out, "could not be verified")
    assert "owner" in out["decision"]["needed"]


@pytest.mark.parametrize("answer", [
    {}, {"ahead_by": 1}, {"ahead_by": 1, "files": [{}]},
    {"ahead_by": 1, "files": [{"filename": f"f{i}"} for i in range(300)]},
], ids=["empty", "no-files", "no-name", "cut"])
def test_an_incomplete_comparison_with_main_is_not_merged(station, answer):
    s = station()
    real = s.github.answer

    def fake(argv):
        if f"/compare/{s.head}...main" in " ".join(argv):
            return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")
        return real(argv)

    s.github.answer = fake
    _refused(s, *s.run()[:2], needle="unreadable")


def test_a_base_retargeted_under_the_merge_command_is_not_taken_for_a_landing(station):
    """GitHub has no expected base: a later run verifies against the base the request pinned."""
    s = station()

    def retarget_then_merge(argv):
        s.github.base, s.github.merged = "release-1", True
        _timeout(argv)

    s.github.on_merge = retarget_then_merge
    for extra in ((), ("--no-merge",)):
        code, out, _ = s.run(*extra)
        assert code == 1 and s.state == "MERGING", out
        assert "not verified" in out["decision"]["evidence"]["summary"]
    assert len(s.github.merges) == 1


def test_a_default_branch_changed_during_the_run_does_not_merge(station, monkeypatch):
    s = station()
    real = belt_claude.ClaudeMerge.decide

    def decide(self, *a, **k):
        manifest = s.ctrl.root / ".apipe" / "pipeline.yaml"
        manifest.write_text(_manifest(ON).replace("default_branch: main", "default_branch: release-1"),
                            encoding="utf-8")
        s.github.base = "release-1"
        return real(self, *a, **k)

    monkeypatch.setattr(belt_claude.ClaudeMerge, "decide", decide)
    code, out, _ = s.run()
    assert out["outcome"] == "merge_decision" and s.github.merges == []
    _says_nothing_was_merged(out, "changed during the run")


# -- release.owner_paths: what the merge nobody watches leaves to the owner -------

DEFAULTS = ["CLAUDE.md", "AGENTS.md", "CLAUDE.local.md", ".claude/skills/", ".claude/commands/", "skills/"]
OWN = ON + "  owner_paths: ['docs/', 'NOTES.md', 'src/policy.py']\n"
NONE_LEFT = ON + "  owner_paths: []\n"


def _touch(s: Station, path: str, **row) -> None:
    s.github.files = [{"filename": "test_pages.py", "status": "modified"},
                      {"filename": path, "status": "modified", **row}]


def _left(s: Station, path: str) -> None:
    code, out, _ = s.run()
    _refused(s, code, out, "release.owner_paths")
    assert path in out["decision"]["evidence"]["summary"], out["decision"]
    assert "the owner checks" in out["decision"]["needed"]


def _requested(s: Station) -> dict:
    return [e for e in s.ctrl.list_events(FID) if e["event_type"] == "RELEASE_MERGE_REQUESTED"][-1]["details"]


@pytest.mark.parametrize("path", [
    "CLAUDE.md", "AGENTS.md", "CLAUDE.local.md", ".claude/skills/a/SKILL.md", ".claude/commands/a.md",
    "skills/a/SKILL.md", ".claude/skills", "skills", "docs/deep/CLAUDE.md", "src/AGENTS.md",
    # other spellings: Windows and macOS open them as the listed file
    "claude.md", "Sub/Claude.MD", "agents.MD", "claude.LOCAL.md", ".Claude/Skills/a.md", ".claude/COMMANDS/a.md",
    "SKILLS/a.md",
])
def test_the_default_list_leaves_the_agent_instructions_to_the_owner(station, path):
    s = station()
    _touch(s, path)
    _left(s, path)


@pytest.mark.parametrize("path", [
    ".claude/Settings.local.json", ".Claude/settings.json", ".MCP.json", ".apipe/Pipeline.yaml",
    ".GitHub/Workflows/ci.yml", ".claude/Hooks/guard.py", ".claude/AGENTS/qa-judge.md", ".Apipe/roles/x.md",
])
@pytest.mark.parametrize("release", [ON, NONE_LEFT], ids=["default", "empty-list"])
def test_another_spelling_of_the_fixed_list_is_left_to_the_owner(station, release, path):
    s = station(release)
    _touch(s, path)
    _left(s, path)


@pytest.mark.parametrize("path", [
    "docs/CLAUDE.md.bak", "MYCLAUDE.md", "myskills/a.md", "skills.md", ".claude/notes.md",
    "plugins/x/skills/a.md",  # a nested skill folder: an accepted gap
])
def test_a_path_the_default_list_does_not_name_is_merged(station, path):
    s = station()
    _touch(s, path)
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1


@pytest.mark.parametrize("row", [
    {"filename": "docs/old.md", "previous_filename": "CLAUDE.md", "status": "renamed"},
    {"filename": "attic/a.md", "previous_filename": "skills/a/SKILL.md", "status": "renamed"},
    {"filename": "AGENTS.md", "status": "removed"},
], ids=["renamed-away", "renamed-out-of-a-folder", "deleted"])
def test_taking_an_owner_path_away_is_left_to_the_owner(station, row):
    s = station()
    s.github.files = [row]
    _left(s, row.get("previous_filename", row["filename"]))


@pytest.mark.parametrize("path", ["CLAUDE.md", "skills/a/SKILL.md"])
def test_an_empty_list_turns_it_off(station, path):
    s = station(NONE_LEFT)
    _touch(s, path)
    code, out, _ = s.run()
    _merged(s, code, out)
    assert _requested(s)["owner_paths"] == []


@pytest.mark.parametrize("path", ["docs/a.md", "Docs/b.md", "docs", "NOTES.md", "deep/notes.md", "src/Policy.py"])
def test_an_own_list_names_folders_file_names_and_exact_paths(station, path):
    s = station(OWN)
    _touch(s, path)
    _left(s, path)


@pytest.mark.parametrize("path", ["CLAUDE.md", "lib/docs/a.md", "lib/src/policy.py"])
def test_an_own_list_replaces_the_default(station, path):
    s = station(OWN)
    _touch(s, path)
    code, out, _ = s.run()
    _merged(s, code, out)


NO_SLASH = ON + "  owner_paths: ['.claude/skills', 'docs', 'src/policy']\n"


@pytest.mark.parametrize("path", [".claude/skills/a/SKILL.md", ".Claude/Skills/a.md", "docs/deep/a.md",
                                  "src/policy/rules.py"])
def test_a_folder_without_the_trailing_slash_protects_its_files(station, path):
    s = station(NO_SLASH)
    _touch(s, path)
    _left(s, path)


@pytest.mark.parametrize("path", [".claude/skills-old/a.md", "lib/src/policy/a.py", "docsite/a.md"])
def test_a_folder_without_the_trailing_slash_protects_nothing_else(station, path):
    s = station(NO_SLASH)
    _touch(s, path)
    code, out, _ = s.run()
    _merged(s, code, out)


# -- a file that a gate command names, on the base's manifest ---------------------

GATES = """version: 1
gates:
  unit:
    cmd: "PYTHONPATH=src uv run python tools/run.py --config=./ci/conf.toml -- pytest 'tests/*.py'"
  lint:
    cmd: "./check.sh&&echo ok >report.txt"
    workdir: web
  contract_drift:
    spec: api.json
    gen_cmd: "sh gen/make.sh"
    check_cmd: "sh gen/check.sh"
"""


def _left_as_a_gate_file(s: Station, path: str) -> None:
    code, out, _ = s.run()
    _refused(s, code, out, "gate command")
    assert path in out["decision"]["evidence"]["summary"], out["decision"]
    assert "the owner checks" in out["decision"]["needed"]


@pytest.mark.parametrize("path", ["tools/run.py", "Tools/Run.py", "ci/conf.toml", "web/check.sh", "gen/make.sh",
                                  "gen/check.sh", "tools"])
def test_a_file_a_gate_command_names_is_left_to_the_owner_with_an_empty_list(station, path):
    s = station(NONE_LEFT)
    s.github.base_manifest = GATES
    _touch(s, path)
    _left_as_a_gate_file(s, path)


@pytest.mark.parametrize("command, named", [
    ("pytest tests/x.py::test_a", "tests/x.py"),
    ("docker run -v ./scripts/x.sh:/x.sh image", "scripts/x.sh"),
    ("tool @args.txt", "args.txt"),
    ("tool --files=a.py,b.py", "b.py"),
    ("tool a@b.cfg", "a@b.cfg"),  # the whole word stays a name too
])
def test_a_gate_word_with_a_colon_comma_or_at_sign_names_its_parts(command, named):
    assert named in mergedecide._gate_words({"gates": {"g": {"cmd": command}}})


@pytest.mark.parametrize("command", [r"C:\tools\run.exe --out D:\a,b", "curl https://user@host:8080/a?b=1,2",
                                     ": :: , @ @@ x:"])
def test_a_windows_path_or_a_url_in_a_gate_command_does_not_raise(command):
    words = mergedecide._gate_words({"gates": {"g": {"cmd": command, "workdir": "web"}}})
    assert "" not in words and "." not in words


def test_a_gate_file_renamed_away_is_left_to_the_owner(station):
    s = station(NONE_LEFT)
    s.github.base_manifest = GATES
    s.github.files = [{"filename": "attic/run.py", "previous_filename": "tools/run.py", "status": "renamed"}]
    _left_as_a_gate_file(s, "tools/run.py")


@pytest.mark.parametrize("path", ["tools/other.py", "api.py", "tests/test_a.py", "lib/tools/run.py"])
def test_a_file_no_gate_command_names_is_merged(station, path):
    """Also what such a script imports, and what only a pattern of the command matches: the rule's limit."""
    s = station(NONE_LEFT)
    s.github.base_manifest = GATES
    _touch(s, path)
    code, out, _ = s.run()
    _merged(s, code, out)


@pytest.mark.parametrize("answer", [
    (1, ""), (0, "{}"), (0, '{"encoding": "none", "content": ""}'),
    (0, json.dumps({"encoding": "base64", "content": base64.b64encode(b"gates: [").decode()})),
    (0, json.dumps({"encoding": "base64", "content": base64.b64encode(b"- a list").decode()})),
    (0, json.dumps({"encoding": "base64", "content": base64.b64encode(b"gates: [unit]").decode()})),
], ids=["http-error", "no-content", "too-large", "bad-yaml", "not-a-mapping", "gates-not-a-mapping"])
def test_gate_commands_that_cannot_be_read_on_the_base_are_not_merged(station, answer):
    s = station()
    real = s.github.answer

    def fake(argv):
        if "contents/.apipe/pipeline.yaml?ref=main" in " ".join(argv):
            return subprocess.CompletedProcess(argv, answer[0], answer[1], "HTTP 500")
        return real(argv)

    s.github.answer = fake
    _refused(s, *s.run()[:2], needle="gate commands")


def test_every_script_this_repositorys_gates_name_is_in_owner_paths():
    """A new gate script must be added to ``release.owner_paths``, so that the list says what is left."""
    repo = Path(__file__).resolve().parents[2]
    manifest = load_validate(repo / ".apipe" / "pipeline.yaml")
    words = mergedecide._gate_words(manifest.raw)
    scripts = sorted(w for w in words if (repo / w).is_file())
    assert {"tools/affected_tests.py", "tools/graph_cache.py", "scripts/doc-stale.py"} <= set(scripts)
    assert mergedecide._left_to_owner(scripts, manifest.release_owner_paths) == scripts
    entries = manifest.release_owner_paths
    # every default entry is listed, or lies in a listed folder
    assert all(d in entries or any(e.endswith("/") and d.startswith(e) for e in entries) for d in DEFAULTS)
    # settings files of the test run: listed by bare name so that adding one is left to the owner too
    may_be_absent = {"conftest.py", "pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg"}
    for entry in set(entries) - set(DEFAULTS) - may_be_absent:  # a misspelt entry protects nothing
        assert (repo / entry).is_dir() if entry.endswith("/") else (repo / entry).is_file(), entry


#: What controls how this repository's tests run (owner decision of 1 January 2027).
TEST_SETTINGS = ["conftest.py", "pyproject.toml", "uv.lock", "pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg"]


def _own_list() -> str:
    repo = Path(__file__).resolve().parents[2]
    entries = load_validate(repo / ".apipe" / "pipeline.yaml").release_owner_paths
    return ON + f"  owner_paths: {json.dumps(entries)}\n"


def test_this_repository_lists_its_test_settings_files():
    repo = Path(__file__).resolve().parents[2]
    entries = load_validate(repo / ".apipe" / "pipeline.yaml").release_owner_paths
    assert set(TEST_SETTINGS) <= set(entries)
    assert "tests/" not in entries and "tests" not in entries


@pytest.mark.parametrize("path, status", [
    ("tests/conftest.py", "modified"), ("pytest.ini", "added"), ("uv.lock", "modified"),
    ("pyproject.toml", "modified"), ("tests/v2/conftest.py", "added"), (".pytest.ini", "added"),
    ("tox.ini", "added"), ("setup.cfg", "added"),
])
def test_this_repository_leaves_a_change_to_its_test_settings_to_the_owner(station, path, status):
    s = station(_own_list())
    _touch(s, path, status=status)
    _left(s, path)


def test_this_repository_still_merges_a_change_to_an_ordinary_test_file(station):
    s = station(_own_list())
    _touch(s, "tests/test_a.py")
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1


def test_this_repository_leaves_its_whole_root_claude_folder_to_the_owner():
    """#787, owner decision of 1 January 2027. Nested ``.claude/`` folders are not covered."""
    repo = Path(__file__).resolve().parents[2]
    entries = load_validate(repo / ".apipe" / "pipeline.yaml").release_owner_paths
    left = [".claude/rules/x.md", ".claude/output-styles/x.md", ".claude/skills/a/SKILL.md",
            ".claude/commands/a.md", ".Claude/rules/x.md"]
    assert mergedecide._left_to_owner(left + ["src/agentic_pipeline/board.py"], entries) == left


def test_the_list_in_the_candidate_worktree_counts_for_nothing(station):
    s = station()
    _touch(s, "CLAUDE.md")
    candidate = s.worktree / ".apipe" / "pipeline.yaml"
    before = candidate.read_bytes() if candidate.exists() else None  # the worktree is shared by the module
    made = not candidate.parent.exists()
    candidate.parent.mkdir(exist_ok=True)
    candidate.write_text(_manifest(NONE_LEFT), encoding="utf-8")
    try:
        _left(s, "CLAUDE.md")
    finally:
        if before is None:
            candidate.unlink()
        else:
            candidate.write_bytes(before)
        if made:
            candidate.parent.rmdir()


def _rewrite_during_the_run(s: Station, monkeypatch, release: str) -> None:
    real = belt_claude.ClaudeMerge.decide

    def decide(self, *a, **k):
        _root(s.tmp, release)
        return real(self, *a, **k)

    monkeypatch.setattr(belt_claude.ClaudeMerge, "decide", decide)


def test_a_list_shortened_during_the_run_still_counts_and_a_restart_reads_it_anew(station, monkeypatch):
    s = station()
    _touch(s, "CLAUDE.md")
    with monkeypatch.context() as patch:
        _rewrite_during_the_run(s, patch, NONE_LEFT)
        _left(s, "CLAUDE.md")
    assert _requested(s)["owner_paths"] == DEFAULTS
    code, out, _ = s.run()  # the owner's main checkout now says []: this run started with it
    _merged(s, code, out)
    assert len(s.github.merges) == 1 and _requested(s)["owner_paths"] == []


def test_a_list_lengthened_during_the_run_counts(station, monkeypatch):
    s = station(NONE_LEFT)
    _touch(s, "CLAUDE.md")
    _rewrite_during_the_run(s, monkeypatch, ON)
    _left(s, "CLAUDE.md")


def test_a_restart_after_the_stop_is_refused_again(station):
    s = station()
    _touch(s, "CLAUDE.md")
    for _ in range(3):
        _left(s, "CLAUDE.md")
    assert s.events().count("RELEASE_MERGE_REFUSED") == 3


def test_the_merge_request_journals_the_list(station):
    s = station(OWN)
    code, out, _ = s.run()
    _merged(s, code, out)
    assert _requested(s)["owner_paths"] == ["docs/", "NOTES.md", "src/policy.py"]
    assert _requested(s)["expected_base"] == "main"


def test_a_merge_by_hand_is_unchanged(station):
    s = station()
    _touch(s, "CLAUDE.md")
    s.ctrl.submit_release(FID, expected_head_sha=s.head, idempotency_key="manual")
    assert len(s.github.merges) == 1 and "RELEASE_MERGED" in s.events()
    assert "owner_paths" not in _requested(s) and "expected_base" not in _requested(s)


def test_a_pinned_base_without_a_list_uses_the_default(station):
    s = station(NONE_LEFT)
    _touch(s, "CLAUDE.md")
    with pytest.raises(belt.ControllerError, match="release_merge_refused"):
        s.ctrl.submit_release(FID, expected_head_sha=s.head, idempotency_key="pinned", expected_base="main")
    assert s.github.merges == [] and _requested(s)["owner_paths"] == DEFAULTS


def test_the_release_block_is_not_part_of_the_frozen_harness(tmp_path):
    """A feature that is already running keeps its harness although the manifest gained ``release:``."""
    from agentic_pipeline.acceptance_executor import freeze
    base = "version: 1\ngates: {}\n"
    (tmp_path / ".apipe").mkdir()
    (tmp_path / ".apipe" / "pipeline.yaml").write_text(base, encoding="utf-8")
    before = freeze(tmp_path)
    (tmp_path / ".apipe" / "pipeline.yaml").write_text(base + ON, encoding="utf-8")
    assert freeze(tmp_path) == before
