"""cievidence: which planned gates merge condition d takes from CI, and whether their jobs count (#838).

``split`` says, from the commit under decision, which gates have a CI job that runs the command
``apipe check`` would run. ``judge`` reads GitHub live and is the one place that decides whether such a
job counts. Anything it cannot show is not met or blocked; nothing is assumed from a name.

A diff that changes a workflow, the manifest, an extension or the vendored gates gets no CI evidence.
Accepted, and not covered by that rule:

- Files in the tree that a gate command reads or calls (test code, ``conftest.py``, ``pyproject.toml``,
  lock files, ``package.json``, a project's own test scripts). A local run would execute the head's own
  copy too, so it is no second opinion on them; the independent review reads them as part of the diff.
- A job runs what the command does under ``pull_request``. A command that runs fewer tests there (this
  repository's ``tools/affected_tests.py``) is taken at that: the local run used to run all of them.
- A ``pull_request`` job checks out the head merged into the base of that moment, not the head alone,
  and a later base commit does not start it again (the same holds for a required check).
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import yaml

from . import citemplate, mergeauth
from .manifest import ManifestError, load_validate, plan_gates

PASS = "PASS"
FAIL = "FAIL"
PENDING = "PENDING"
BLOCKED = "BLOCKED"

_EVENT = "pull_request"
_BASE_CHANGES = ("base_ref_changed", "automatic_base_change_succeeded")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


@dataclass(frozen=True)
class Split:
    """``planned`` is None when the commit's plan cannot be read; ``ci`` are the gates a CI job answers."""

    planned: tuple[str, ...] | None = None
    ci: tuple[str, ...] = ()
    why: str = ""

    @property
    def local(self) -> list[str]:
        return [name for name in self.planned or () if name not in self.ci]


@dataclass(frozen=True)
class GateResult:
    status: str  # PASS | FAIL | PENDING | BLOCKED
    detail: str


# -- what CI may answer -------------------------------------------------------------

def _git(repo: Path, *args: str) -> str | None:
    """stdout of one git read, or None when it did not succeed."""
    try:
        proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, check=False)
        out = proc.stdout
        return (out.decode("utf-8") if isinstance(out, bytes) else out) if proc.returncode == 0 else None
    except (OSError, ValueError):
        return None


def _changed_paths(repo: Path, base: str, head: str) -> list[str] | None:
    """Every path ``head`` changed since it left the fetched base, deletions and both names of a rename."""
    ref = f"refs/remotes/origin/{base}"
    if _git(repo, "fetch", "--quiet", "origin", f"+refs/heads/{base}:{ref}") is None:
        return None
    forks = _git(repo, "merge-base", "--all", ref, head)
    if not forks or not forks.split():
        return None
    paths: set[str] = set()
    for fork in forks.split():  # every merge base: a criss-cross history must not hide a change
        out = _git(repo, "diff", "--name-only", "--no-renames", "-z", fork, head, "--")
        if out is None:
            return None
        paths.update(name for name in out.split("\0") if name)
    return sorted(paths)


def _run_step(job: object, gate: str) -> dict | None:
    steps = job.get("steps") if isinstance(job, dict) else None
    found = [s for s in steps or () if isinstance(s, dict) and s.get("name") == f"Run {gate}"]
    return found[0] if len(found) == 1 else None


def _has_job(gate: dict, expected: dict, committed: dict, journeys: Callable[[], bool]) -> bool:
    """Whether the committed workflow's job does everything the local run of ``gate`` would do."""
    name = gate["name"]
    # contract-drift also runs `check_cmd`, and the job does not; a gate's `env` is not set in CI.
    if gate["kind"] != "declared" or not gate.get("cmd") or name == "contract-drift" or gate.get("env"):
        return False
    # CI starts no compose services and runs no journeys pre-check.
    if name == "e2e" and (gate.get("services") or (gate.get("journeys_precheck", True) and journeys())):
        return False
    want, have = expected.get(name), committed.get(name)
    step = _run_step(want, name)
    return (step is not None and step.get("run") == gate["cmd"] and isinstance(have, dict)
            and have.get("name") == want["name"] == name and not have.get("continue-on-error")
            and _run_step(have, name) == step)


def split(repo: Path, head: str, base: str, changes_ci: Callable[[str], bool]) -> Split:
    """The plan of ``head``, and the gates whose CI job may stand in for a local run.

    ``changes_ci`` is the merge step's enforcement-path test. A diff that changes what CI runs cannot use
    its own CI, so ``ci`` is empty then, as it is whenever something here cannot be read.
    """
    text = _git(repo, "show", f"{head}:.apipe/pipeline.yaml")
    if text is None:
        return Split(why="the commit's manifest cannot be read")
    try:
        with tempfile.TemporaryDirectory(prefix="apipe-ci-") as tmp:
            path = Path(tmp) / "pipeline.yaml"
            path.write_text(text, encoding="utf-8")
            manifest = load_validate(path)
        plan = plan_gates(manifest)
        planned = tuple(gate["name"] for gate in plan)
        expected = yaml.safe_load(citemplate.generate_workflow(manifest, None))["jobs"]
        workflow = _git(repo, "show", f"{head}:{citemplate.WORKFLOW_PATH}")
        document = yaml.safe_load(workflow) if workflow is not None else None
    except (ManifestError, yaml.YAMLError, OSError, ValueError):
        return Split(why="the commit's manifest or workflow cannot be read")
    committed = document.get("jobs") if isinstance(document, dict) else None
    if not isinstance(committed, dict):
        return Split(planned, why=f"the commit has no {citemplate.WORKFLOW_PATH} with jobs")

    def journeys() -> bool:
        listed = _git(repo, "ls-tree", "-r", "--name-only", head, "--", ".apipe/journeys/")
        return listed is None or any(name.endswith(".feature") for name in listed.splitlines())

    ci = tuple(gate["name"] for gate in plan if _has_job(gate, expected, committed, journeys))
    if not ci:
        return Split(planned)
    changed = _changed_paths(repo, base, head)
    if changed is None:
        return Split(planned, why="the changed files cannot be read")
    hits = [p for p in changed if changes_ci(p) or p.startswith(citemplate.VENDORED_GATE_DIR)]
    if hits:
        return Split(planned, why=f"the diff changes what CI runs ({', '.join(hits[:5])})")
    return Split(planned, ci)


# -- whether a CI job counts --------------------------------------------------------

def _need(condition: object, what: str) -> None:
    if not condition:
        raise mergeauth.SourceError(what)


def _full_name(value: object) -> str:
    name = value.get("full_name") if isinstance(value, dict) else None
    _need(isinstance(name, str) and name, "a repository without a full_name")
    return name.lower()


def _newest_run(repo: str, head: str, branch: str) -> dict | None:
    """The newest pipeline run for ``head`` from a pull request of ``branch``, or None."""
    runs = mergeauth.actions_runs_for_sha(repo, head)
    for run in runs:
        _need(run.get("head_sha") == head and isinstance(run.get("path"), str)
              and isinstance(run.get("event"), str), f"a malformed or stale workflow run for {head[:12]}")
    mine = [r for r in runs if r["path"] == citemplate.WORKFLOW_PATH and r["event"] == _EVENT
            and r.get("head_branch") == branch]
    if not mine:
        return None
    for run in mine:
        _need(mergeauth._positive_id(run.get("run_number")) and mergeauth._positive_id(run.get("run_attempt"))
              and isinstance(run.get("status"), str) and _TIME.fullmatch(str(run.get("created_at"))),
              f"a malformed pipeline run {run['id']}")
    newest = max(mine, key=lambda r: (r["run_number"], r["id"]))
    _need(newest["id"] == max(r["id"] for r in mine), "the runs do not show which one is the newest")
    return newest


def _job_result(rows: list[dict], name: str, run: dict, head: str) -> GateResult:
    where = f"ci run {run['id']}"
    matches = [job for job in rows if job.get("name") == name]
    if len(matches) > 1:
        return GateResult(BLOCKED, f"{where}: more than one job is named {name}")
    if not matches:
        if run["status"] != "completed":
            return GateResult(PENDING, f"{where}: no job yet, the run is {run['status']}; waits")
        return GateResult(FAIL, f"{where}: no job named {name}")
    job = matches[0]
    if job.get("head_sha") != head or job.get("run_id") != run["id"] or job.get("run_attempt") != run["run_attempt"]:
        return GateResult(BLOCKED, f"{where}: the job belongs to another head, run or attempt")
    if job.get("status") != "completed":
        return GateResult(PENDING, f"{where}: the job is {job.get('status')}; waits")
    if job.get("conclusion") != "success":
        return GateResult(FAIL, f"{where}: job conclusion {job.get('conclusion')}")
    return GateResult(PASS, where)


def _judge(repo: str, number: int, head: str, base: str, gates: tuple[str, ...]) -> dict[str, GateResult]:
    def every(status: str, detail: str) -> dict[str, GateResult]:
        return {name: GateResult(status, detail) for name in gates}

    pull = mergeauth.gh_api(f"repos/{repo}/pulls/{number}")
    ref = pull.get("head") if isinstance(pull, dict) else None
    _need(isinstance(ref, dict) and ref.get("sha") == head and isinstance(ref.get("ref"), str) and ref["ref"]
          and (pull.get("base") or {}).get("ref") == base, f"PR #{number} does not read as {head[:12]} into {base}")
    if _full_name(ref.get("repo")) != repo.lower():
        return every(FAIL, "the pull request comes from a fork")
    # A run does not say which pull request, or which base, it tested: with a second pull request of
    # this head, its green run would read like ours.
    siblings = mergeauth.pulls_of_branch(repo, ref["ref"])
    _need(any(p["number"] == number for p in siblings), f"PR #{number} is not listed for its own branch")
    others = []
    for other in siblings:
        sha = (other.get("head") or {}).get("sha")
        _need(isinstance(sha, str) and sha, f"PR #{other['number']} has no readable head")
        if other["number"] != number and sha == head:
            others.append(f"#{other['number']}")
    _need(not others, f"{', '.join(others)} has the same head, so a run cannot be told apart")

    run = _newest_run(repo, head, ref["ref"])
    if run is None:
        return every(FAIL, f"no pipeline run of this pull request at {head[:12]}")
    if _full_name(run.get("head_repository")) != repo.lower() or _full_name(run.get("repository")) != repo.lower():
        return every(FAIL, f"ci run {run['id']}: the run comes from a fork")
    for event in mergeauth.issue_events(repo, number):
        if event.get("event") in _BASE_CHANGES:
            _need(_TIME.fullmatch(str(event.get("created_at"))), "a base change without a readable time")
            if run["created_at"] <= event["created_at"]:
                return every(FAIL, f"ci run {run['id']}: the base branch of the pull request was changed "
                                   "after the run was created; push a commit to run CI again")
    rows = mergeauth.run_attempt_jobs(repo, run["id"], run["run_attempt"])
    results = {name: _job_result(rows, name, run, head) for name in gates}

    again = _newest_run(repo, head, ref["ref"])
    _need(again is not None and (again["id"], again["run_attempt"]) == (run["id"], run["run_attempt"]),
          "the pipeline run changed while its jobs were read")
    return results


def judge(repo: str, number: int, head: str, base: str, gates: tuple[str, ...]) -> dict[str, GateResult]:
    """One result per gate, read live. The job of a gate is named after it by ``citemplate``."""
    try:
        return _judge(repo, number, head, base, gates)
    except (mergeauth.SourceError, AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
        from .failure_handoff import redact  # here: it imports ci_verdict, which imports mergedecide
        text = " ".join(redact(str(exc)).split())[:300]
        return {name: GateResult(BLOCKED, f"CI unreadable or ambiguous: {text}") for name in gates}
