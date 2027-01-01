"""#838: merge condition d takes a command gate's CI job on the exact head instead of a second local run.

git and `apipe check` run for real against a small repository; only GitHub is scripted. The command gates
leave a marker file when they are started, so "not run locally" is observed and not assumed.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from agentic_pipeline import citemplate, gh_run, mergeauth, mergedecide, mergerepo
from agentic_pipeline.manifest import load_validate

REPO = "acme/app"
BRANCH = "claude/feature"
NUMBER = 7
WORKFLOW = ".github/workflows/pipeline.yml"
CREATED = "2026-12-23T18:15:28Z"
# Built at run time, so this file carries nothing the secrets gate reads as a token.
TOKEN = "gh" + "p_" + "Ab1" * 12


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class Project:
    """main with a manifest and its generated workflow, pushed to a bare origin, and a PR branch."""

    def __init__(self, tmp: Path, *, gates: dict | None = None, after_workflow: dict | None = None) -> None:
        self.marks = tmp / "marks"
        self.marks.mkdir()
        self.root = tmp / "repo"
        self.root.mkdir()
        _git(tmp, "init", "-q", "--bare", "-b", "main", "origin.git")
        _git(self.root, "init", "-q", "-b", "main")
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "t"), ("commit.gpgsign", "false")):
            _git(self.root, "config", key, value)
        gates = gates if gates is not None else self.default_gates()
        self.manifest(gates)
        _write(self.root, WORKFLOW,
               citemplate.generate_workflow(load_validate(self.root / ".apipe" / "pipeline.yaml"), self.root))
        if after_workflow is not None:  # the manifest moved on; the workflow was not generated again
            self.manifest({**gates, **after_workflow})
        _write(self.root, ".apipe/pipeline/run_gate.py", "# vendored\n")
        _write(self.root, ".gitignore", ".apipe/artifacts/\n")
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-qm", "base")
        _git(self.root, "remote", "add", "origin", str(tmp / "origin.git"))
        _git(self.root, "push", "-q", "origin", "main")
        _git(self.root, "checkout", "-qb", BRANCH)
        self.commit("src/thing.py", "VALUE = 1\n")

    def default_gates(self) -> dict:
        return {
            "unit": {"cmd": f"touch '{self.marks.as_posix()}/unit'"},
            "e2e": {"cmd": f"touch '{self.marks.as_posix()}/e2e'; pnpm exec playwright test",
                    "setup": "node", "journeys_precheck": False},
        }

    def manifest(self, gates: dict) -> None:
        _write(self.root, ".apipe/pipeline.yaml", yaml.safe_dump({
            "version": 1, "repo": {"owner": "acme", "name": "app", "default_branch": "main"},
            "stacks": ["python"], "gates": gates}, sort_keys=False))

    def commit(self, rel: str, text: str) -> None:
        _write(self.root, rel, text)
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-qm", f"change {rel}")

    @property
    def head(self) -> str:
        return _git(self.root, "rev-parse", "HEAD")

    def started(self) -> list[str]:
        return sorted(p.name for p in self.marks.iterdir())


def _done(payload=None, returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, "" if payload is None else json.dumps(payload), stderr)


class GitHub:
    """The reads of one decision, shaped like GitHub's answers. Every other command runs for real."""

    def __init__(self, monkeypatch, project: Project) -> None:
        self.head = head = project.head
        self.merges: list = []
        self.broken: dict[str, object] = {}  # endpoint fragment -> the answer given instead
        self.runs = [self.run()]
        self.jobs = {(700, 1): [self.job("unit"), self.job("e2e")]}
        self.pull = {"number": NUMBER, "head": {"sha": head, "ref": BRANCH, "repo": {"full_name": REPO}},
                     "base": {"ref": "main"}}
        self.siblings = [self.pull]
        self.events: list = []
        self.statuses: list = []
        self.checks: list = []
        real = gh_run.run

        def run(argv, **kw):
            return self(argv) if argv[0] == "gh" else real(argv, **kw)

        monkeypatch.setattr(gh_run, "run", run)
        monkeypatch.setattr(mergeauth, "required_checks_for_branch", lambda *a: ["unit"])
        monkeypatch.setattr(mergedecide, "_PULL_FETCH_HEAD", lambda *a, **k: self.head)
        monkeypatch.setattr(mergedecide, "_OVERRIDE_REPO", REPO)
        monkeypatch.setattr(mergedecide.mergeprovenance, "trusted_review", lambda *a: True)

    def run(self, run_id: int = 700, number: int = 1, **over) -> dict:
        row = {"id": run_id, "run_number": number, "run_attempt": 1, "name": "pipeline", "path": WORKFLOW,
               "event": "pull_request", "status": "completed", "conclusion": "success", "head_sha": self.head,
               "head_branch": BRANCH, "head_repository": {"full_name": REPO}, "repository": {"full_name": REPO},
               "created_at": CREATED}
        return {**row, **over}

    def job(self, name: str, run_id: int = 700, attempt: int = 1, ident: int | None = None, **over) -> dict:
        row = {"id": ident or run_id * 10 + attempt + sum(map(ord, name)), "run_id": run_id,
               "run_attempt": attempt, "head_sha": self.head, "name": name, "status": "completed",
               "conclusion": "success"}
        return {**row, **over}

    def set_job(self, name: str, **over) -> None:
        self.jobs[(700, 1)] = [self.job(name, **over) if j["name"] == name else j for j in self.jobs[(700, 1)]]

    def __call__(self, argv):
        text = " ".join(argv)
        for fragment, answer in self.broken.items():
            if fragment in text:
                return answer
        if argv[1:3] == ["pr", "merge"]:
            self.merges.append(argv)
            return _done()
        if argv[1:3] == ["pr", "view"]:
            field = argv[argv.index("--json") + 1]
            return _done({"headRefOid": {"headRefOid": self.head}, "baseRefName": {"baseRefName": "main"},
                          "author": {"author": {"login": "janne022"}},
                          "body": {"body": "## Requirements\nx\n\n## Acceptance\ny"},
                          }.get(field, {"mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}))
        endpoint = argv[2]
        if endpoint == f"repos/{REPO}/pulls/{NUMBER}":
            return _done(self.pull)
        if endpoint.startswith(f"repos/{REPO}/pulls?"):
            return _done([self.siblings])
        if f"/issues/{NUMBER}/events" in endpoint:
            return _done([self.events])
        if "/comments" in endpoint:
            return _done([[{"id": 1, "user": {"login": "qa-judge"},
                            "body": f"APPROVE, 0 blocking; reviewed {self.head}"}]])
        if "head_sha=" in endpoint:
            return _done([{"total_count": len(self.runs), "workflow_runs": self.runs}])
        if "/jobs" in endpoint:
            parts = endpoint.split("/")
            run_id = int(parts[parts.index("runs") + 1])
            if "attempts" in parts:
                rows = self.jobs.get((run_id, int(parts[parts.index("attempts") + 1])), [])
            else:
                rows = [j for (rid, _), js in self.jobs.items() if rid == run_id for j in js]
            return _done([{"total_count": len(rows), "jobs": rows}])
        if "/statuses?" in endpoint:
            return _done([self.statuses])
        if "/check-runs?" in endpoint:
            return _done([{"total_count": len(self.checks), "check_runs": self.checks}])
        raise AssertionError(f"unexpected gh command {argv}")


@pytest.fixture
def project(tmp_path):
    return Project(tmp_path)


@pytest.fixture
def github(project, monkeypatch):
    return GitHub(monkeypatch, project)


def _decide(project: Project) -> mergedecide.Verdict:
    return mergedecide.decide(REPO, NUMBER, repo_path=project.root, sleep=lambda _: None)


def _d(verdict: mergedecide.Verdict) -> mergedecide.Condition:
    return next(c for c in verdict.conditions if c.name == "d-ladder")


def _refused(project: Project, needle: str, *, blocked: bool = False) -> mergedecide.Condition:
    verdict = _decide(project)
    condition = _d(verdict)
    assert not verdict.mergeable and not condition.met, condition.evidence
    assert condition.blocked is blocked and needle in condition.evidence, condition.evidence
    assert "e2e" not in project.started(), "a command gate with a CI job was run locally"
    return condition


# -- the CI job counts ------------------------------------------------------------

def test_a_node_gate_is_mergeable_from_its_ci_job_and_is_not_started_locally(project, github):
    verdict = _decide(project)
    assert verdict.decision == mergedecide.MERGEABLE, verdict.lines()
    assert project.started() == []
    evidence = _d(verdict).evidence
    for part in ("unit: PASS (ci run 700)", "e2e: PASS (ci run 700)", "g0-laziness: PASS (local)",
                 "secrets: PASS (local)", "db-guard: PASS (local)", "supply-chain:", "pr-checklist:",
                 "decision-citation:"):
        assert part in evidence, evidence


def test_the_newest_attempt_of_a_rerun_counts(project, github):
    github.runs = [github.run(run_attempt=2)]
    github.jobs[(700, 1)] = [github.job("unit"), github.job("e2e", conclusion="failure")]
    github.jobs[(700, 2)] = [github.job("unit", attempt=2), github.job("e2e", attempt=2)]
    assert _d(_decide(project)).met


# -- the CI job does not count ----------------------------------------------------

def test_job_missing(project, github):
    github.jobs[(700, 1)] = [github.job("unit")]
    _refused(project, "e2e: FAIL (ci run 700: no job")


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "neutral", "failure", "timed_out",
                                        "action_required", None])
def test_job_without_success(project, github, conclusion):
    github.set_job("e2e", conclusion=conclusion)
    _refused(project, "e2e: FAIL (ci run 700")


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting"])
def test_job_pending_waits(project, github, status):
    github.runs = [github.run(status="in_progress", conclusion=None)]
    github.set_job("e2e", status=status, conclusion=None)
    condition = _refused(project, "waits")
    assert "e2e: PENDING" in condition.evidence


def test_job_from_another_head_blocks(project, github):
    github.set_job("e2e", head_sha="b" * 40)
    _refused(project, "e2e:", blocked=True)


def test_run_from_another_head_blocks(project, github):
    github.runs = [github.run(head_sha="b" * 40)]
    _refused(project, "e2e:", blocked=True)


@pytest.mark.parametrize("over", [{"path": ".github/workflows/other.yml"}, {"event": "push"},
                                  {"event": "pull_request_target"},
                                  {"path": WORKFLOW + "@refs/heads/x"}, {"head_branch": "other"}])
def test_a_run_of_another_workflow_event_or_branch_never_counts(project, github, over):
    github.runs = [github.run(**over)]
    _refused(project, "no pipeline run")


@pytest.mark.parametrize("field", ["head_repository", "repository"])
def test_a_run_from_a_fork_never_counts(project, github, field):
    github.runs = [github.run(**{field: {"full_name": "someone/app"}})]
    _refused(project, "fork")


def test_a_pull_request_from_a_fork_never_counts(project, github):
    github.pull["head"]["repo"] = {"full_name": "someone/app"}
    _refused(project, "fork")


def test_a_status_or_check_of_another_app_with_the_name_never_counts(project, github):
    github.jobs[(700, 1)] = [github.job("unit")]
    github.statuses = [{"id": 1, "context": "e2e", "state": "success"}]
    github.checks = [{"id": 2, "name": "e2e", "head_sha": github.head, "status": "completed",
                      "conclusion": "success", "app": {"id": 99}}]
    _refused(project, "e2e: FAIL (ci run 700: no job")


@pytest.mark.parametrize("newer", [{"status": "in_progress", "conclusion": None},
                                   {"status": "completed", "conclusion": "failure"}])
def test_an_older_green_run_does_not_count_while_a_newer_one_is_not(project, github, newer):
    github.runs = [github.run(701, 2, **newer), github.run()]
    done = newer["status"] == "completed"
    github.jobs[(701, 1)] = [github.job("unit", 701), github.job(
        "e2e", 701, status=newer["status"], conclusion=newer["conclusion"])]
    condition = _refused(project, "ci run 701")
    assert ("e2e: FAIL" if done else "e2e: PENDING") in condition.evidence


def test_the_newer_attempt_decides_although_the_older_one_was_green(project, github):
    github.runs = [github.run(run_attempt=2, status="in_progress", conclusion=None)]
    github.jobs[(700, 2)] = [github.job("unit", attempt=2)]
    _refused(project, "waits")


@pytest.mark.parametrize("fragment", ["head_sha=", "/attempts/1/jobs", f"pulls/{NUMBER}", "pulls?",
                                      "/events"])
def test_an_unreadable_read_blocks(project, github, fragment):
    github.broken[fragment] = _done(returncode=1, stderr="HTTP 500")
    if fragment == f"pulls/{NUMBER}":
        github.broken = {f"repos/{REPO}/pulls/{NUMBER}": _done(returncode=1, stderr="HTTP 500")}
    _refused(project, "e2e:", blocked=True)


@pytest.mark.parametrize("fragment,key", [("head_sha=", "workflow_runs"), ("/attempts/1/jobs", "jobs")])
def test_a_truncated_read_blocks(project, github, fragment, key):
    rows = github.runs if key == "workflow_runs" else github.jobs[(700, 1)]
    github.broken[fragment] = _done([{"total_count": len(rows) + 1, key: rows}])
    _refused(project, "e2e:", blocked=True)


def test_two_jobs_of_the_name_block(project, github):
    github.jobs[(700, 1)].append(github.job("e2e", ident=9))
    _refused(project, "more than one job", blocked=True)


def test_a_run_that_appears_during_the_read_blocks(project, github, monkeypatch):
    real = mergeauth.run_attempt_jobs

    def jobs(*args, **kwargs):
        rows = real(*args, **kwargs)
        github.runs = [github.run(701, 2, status="queued", conclusion=None), *github.runs]
        return rows

    monkeypatch.setattr(mergeauth, "run_attempt_jobs", jobs)
    _refused(project, "changed while", blocked=True)


def test_a_run_made_before_the_base_was_changed_does_not_count(project, github):
    github.events = [{"id": 5, "event": "base_ref_changed", "created_at": "2026-12-23T18:20:00Z"}]
    _refused(project, "base branch of the pull request was changed")


def test_a_run_made_after_the_base_was_changed_counts(project, github):
    github.events = [{"id": 5, "event": "base_ref_changed", "created_at": "2026-12-23T18:00:00Z"}]
    assert _d(_decide(project)).met


def test_another_pull_request_of_the_branch_on_the_same_head_blocks(project, github):
    github.siblings.append({**github.pull, "number": 8, "base": {"ref": "weak"}})
    _refused(project, "#8", blocked=True)


# -- what stays local --------------------------------------------------------------

def test_a_diff_gate_that_fails_locally_blocks_although_ci_is_green(project, monkeypatch):
    project.commit("src/leak.py", f'KEY = "{TOKEN}"\n')
    GitHub(monkeypatch, project)
    condition = _refused(project, "secrets: FAIL")
    assert "(local)" in condition.evidence and TOKEN not in condition.evidence


@pytest.mark.parametrize("rel,text", [
    (WORKFLOW, "name: pipeline\n"),
    (".github/workflows/extra.yml", "name: extra\n"),
    (".apipe/pipeline/run_gate.py", "# edited\n"),
    (".apipe/pipeline.yaml", None),
])
def test_a_pr_that_changes_what_ci_runs_is_judged_by_local_runs(project, monkeypatch, rel, text):
    if text is None:
        text = (project.root / rel).read_text(encoding="utf-8") + "# changed\n"
    project.commit(rel, text)
    GitHub(monkeypatch, project)
    condition = _d(_decide(project))
    assert project.started() == ["e2e", "unit"], condition.evidence
    assert not condition.met and "(ci run" not in condition.evidence
    assert "every gate runs locally" in condition.evidence and rel in condition.evidence


@pytest.mark.parametrize("rel", [".claude/hooks/check.py", ".claude/agents/a.md", ".claude/settings.json",
                                 ".claude/settings.local.json", ".mcp.json"])
def test_a_path_added_to_the_enforcement_list_means_more_local_runs_never_fewer(project, monkeypatch, rel):
    """#829 widened ``_is_enforcement_path``, which ``cievidence.split`` also reads: such a diff gets no CI
    evidence, so every gate runs locally."""
    project.commit(rel, "changed\n")
    GitHub(monkeypatch, project)
    condition = _d(_decide(project))
    assert project.started() == ["e2e", "unit"], condition.evidence
    assert "(ci run" not in condition.evidence and rel in condition.evidence


def test_a_workflow_that_a_pr_renames_away_is_a_change(project, monkeypatch):
    _git(project.root, "mv", WORKFLOW, "pipeline.yml.old")
    _git(project.root, "commit", "-qm", "rename")
    GitHub(monkeypatch, project)
    assert "every gate runs locally" in _d(_decide(project)).evidence


def test_a_gate_without_a_job_in_the_workflow_is_run_locally(tmp_path, monkeypatch):
    marks = (tmp_path / "marks").as_posix()
    project = Project(tmp_path, after_workflow={"lint": {"cmd": f"touch '{marks}/lint'"}})
    GitHub(monkeypatch, project)
    verdict = _decide(project)
    assert verdict.decision == mergedecide.MERGEABLE, verdict.lines()
    assert project.started() == ["lint"]
    assert "lint: PASS (local)" in _d(verdict).evidence


def test_a_job_that_runs_another_command_than_the_manifest_is_not_evidence(tmp_path, monkeypatch):
    marks = (tmp_path / "marks").as_posix()
    project = Project(tmp_path, gates={"unit": {"cmd": "true"}},
                      after_workflow={"unit": {"cmd": f"touch '{marks}/unit'"}})
    GitHub(monkeypatch, project)
    assert "unit: PASS (local)" in _d(_decide(project)).evidence and project.started() == ["unit"]


def test_a_gate_with_an_env_the_job_does_not_set_is_run_locally(tmp_path, monkeypatch):
    marks = (tmp_path / "marks").as_posix()
    project = Project(tmp_path, gates={"unit": {"cmd": f"touch '{marks}/unit'", "env": {"STRICT": "1"}}})
    GitHub(monkeypatch, project)
    assert "unit: PASS (local)" in _d(_decide(project)).evidence and project.started() == ["unit"]


# -- the evidence of a failed local gate --------------------------------------------

def test_a_failed_local_gate_shows_the_end_of_its_output_without_the_token(tmp_path, monkeypatch):
    filler = "seq 1 400; "
    project = Project(tmp_path, gates={
        "unit": {"cmd": filler + f"echo boom-at-the-end token {TOKEN}; exit 1", "env": {"LOCAL": "1"}}})
    GitHub(monkeypatch, project)
    evidence = _d(_decide(project)).evidence
    assert "unit: FAIL: " in evidence, evidence
    assert "boom-at-the-end" in evidence and TOKEN not in evidence, evidence
    assert len(evidence) < 2000, "the output is bounded"


def test_a_gate_that_was_asked_for_and_did_not_run_is_not_met(project, github, monkeypatch):
    monkeypatch.setattr(mergedecide, "_run_ladder_in_worktree", lambda *a: (0, [("g0-laziness", "PASS")]))
    _refused(project, "secrets: did not run (local)")


def test_the_synthetic_ladder_rows_show_the_end_of_the_output(project):
    code, rows = mergerepo._run_ladder_in_worktree(project.root, project.head, "main", ["nope"])
    assert code == 2 and rows[0][0] == "ladder" and "unknown or undeclared gate(s) requested: nope" in rows[0][1]


def test_a_missing_artifact_row_shows_the_end_of_the_output_without_the_token(project, monkeypatch):
    real = subprocess.run

    def run(argv, *args, **kwargs):
        if str(argv[0]).endswith("apipe"):
            return subprocess.CompletedProcess(argv, 3, b"", f"first\nit broke, token {TOKEN}\n".encode())
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    code, rows = mergerepo._run_ladder_in_worktree(project.root, project.head, "main")
    assert code == 3 and rows == [("artifact", rows[0][1])]
    assert rows[0][1].startswith("missing after exit 3: first | it broke") and TOKEN not in rows[0][1]


# -- the merge step ---------------------------------------------------------------

def test_merge_exec_refuses_when_a_ci_job_does_not_count(project, github):
    github.set_job("e2e", conclusion="failure")
    out = mergedecide.merge_exec(REPO, NUMBER, repo_path=project.root, confirm=True, sleep=lambda _: None)
    assert out["ok"] is False and out["refused"] == mergedecide.NOT_YET, out
    assert github.merges == [] and project.started() == []
