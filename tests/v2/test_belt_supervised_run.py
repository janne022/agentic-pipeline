"""`apipe run` on Linux with the real process supervisor, controller and claude adapter (#666).

``belt.run_cli`` runs in a subprocess (``tests/belt_supervised_driver.py``): the supervisor makes its process
a child subreaper. The fakes are the ``claude`` executable (``tests/belt_stub_claude.py``: stream-json and a
commit) and the GitHub answers (``gh pr list``, CI, merge decision), which the driver supplies. Everything
else is real, including ``uv run pytest`` as the verification command.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from agentic_pipeline import belt
from agentic_pipeline import process_supervisor as ps
from agentic_pipeline.cli import main as apipe_main
from agentic_pipeline.controller import ControllerError
from test_controller import TEST_REPO, _controller, _init_git_repo
from test_verify_slug_cases import REFUSED, SAVED, TESTS, _contract

pytestmark = [pytest.mark.real_spec_verification,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the process supervisor is Linux only")]
TESTS_DIR = Path(__file__).resolve().parents[1]
ROOT = TESTS_DIR.parent
FID = "feat-a"
THEME, THEME_FAIL = "theme-saved", "theme-save-is-refused"
PYPROJECT = '[project]\nname = "target"\nversion = "0"\ndependencies = ["pytest"]\n'
IGNORE = "__pycache__/\n.pytest_cache/\n.venv/\nuv.lock\n"
TESTS_2 = TESTS.replace(SAVED, THEME).replace(REFUSED, THEME_FAIL)
FIRST = {"mode": "commit", "files": {"test_pages.py": TESTS, ".gitignore": IGNORE, "pyproject.toml": PYPROJECT}}
SECOND = {"mode": "commit", "files": {"test_themes.py": TESTS_2}}


def _one_milestone() -> dict:
    contract = _contract()
    contract["milestones"] = [dict(contract["milestones"][0], surfaces=["api"], visible_behavior=False,
                                   case_ids=[SAVED, REFUSED])]
    contract["requirements"] = contract["requirements"][:1]
    contract["coverage"] = [c for c in contract["coverage"] if c["requirement_id"] == "REQ-PUB-1"]
    contract["invariants"] = [dict(contract["invariants"][0], milestone_ids=["M1"], case_ids=[SAVED])]
    contract.pop("asvs", None)
    return contract


def _two_milestones() -> dict:
    contract = _one_milestone()
    m1 = contract["milestones"][0]
    contract["milestones"].append(dict(m1, id="M2", depends_on=["M1"], requirements=["REQ-THEME-1"],
                                       case_ids=[THEME, THEME_FAIL], failure_case_ids=[THEME_FAIL]))
    contract["requirements"].append({"id": "REQ-THEME-1", "description": "Saved themes",
                                     "assurance": [{"kind": "scenario", "reference": THEME}]})
    contract["coverage"] += [{"requirement_id": "REQ-THEME-1", "case_ids": [THEME], "layer": "unit"},
                             {"requirement_id": "REQ-THEME-1", "case_ids": [THEME_FAIL], "layer": "integration"}]
    return contract


class Rig:
    def __init__(self, tmp_path: Path, contract: dict, calls: list[dict], *, skills: bool = True,
                 reviews: list[str] | None = None) -> None:
        self.tmp, self.repo, self.db = tmp_path, tmp_path / "repo", tmp_path / "c.db"
        _init_git_repo(self.repo)
        if skills:  # the target carries its own skills/; without them the pipeline's own are used
            shutil.copytree(ROOT / "skills", self.repo / "skills")
        assert apipe_main(["agent", "init", "--harness", "claude", "--repo", str(self.repo)]) == 0
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "roles"], cwd=self.repo, check=True)
        self.base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.repo, text=True).strip()
        ctrl = _controller().Controller(self.db)  # no supervisor: it only prepares the approved feature
        state = ctrl.create_feature(FID, repository=TEST_REPO, worktree_path=str(self.repo), branch="main",
                                    base_sha=self.base, idempotency_key="create")
        ctrl.approve_contract(FID, contract=contract, approver="planner", expected_revision=state["revision"],
                              idempotency_key="approve")
        ctrl.record_spec_verification(FID, verifier="spec-verifier", planner="planner",
                                      contract_hash=ctrl.get_feature(FID)["contract_sha256"], verdict="ACCEPTED",
                                      findings=["ok"])
        self.scratch = tmp_path / "stub"
        self.scratch.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        exe = self.bin / "claude"
        exe.write_text(f"#!{sys.executable}\n" + (TESTS_DIR / "belt_stub_claude.py").read_text())
        exe.chmod(0o755)
        (self.scratch / "config.json").write_text(json.dumps({"dir": str(self.scratch), "calls": calls, "reviews": reviews}))
        self.cleanup: list[int] = []

    @property
    def worker_calls(self) -> int:
        marker = self.scratch / "worker-calls"
        return int(marker.read_text()) if marker.exists() else 0

    def command(self, **driver) -> tuple[list[str], dict]:
        cfg = {"worktree": str(self.repo), "db": str(self.db), "feature": FID, "base_sha": self.base, **driver}
        (self.tmp / "driver.json").write_text(json.dumps(cfg))
        env = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
               "STUB_CONFIG": str(self.scratch / "config.json")}
        return [sys.executable, str(TESTS_DIR / "belt_supervised_driver.py"), str(self.tmp / "driver.json")], env

    def run(self, **driver) -> subprocess.CompletedProcess:
        argv, env = self.command(**driver)
        done = subprocess.run(argv, cwd=self.tmp, env=env, capture_output=True, text=True, timeout=900)
        state = self.tmp / "belt" / f"{FID}.json"  # the belt's write-ahead file holds the recorded failure
        if done.returncode != 0 and state.exists():
            done.stderr += "\n-- belt state --\n" + state.read_text()
        return done

    def feature(self) -> dict:
        return _controller().Controller(self.db).get_feature(FID)

    def kill_leftovers(self) -> None:
        for name in ("worker.pid", "descendant.pid", "verifier.pid"):
            marker = self.scratch / name
            if marker.exists():
                try:
                    os.kill(int(marker.read_text().strip()), signal.SIGKILL)
                except (ProcessLookupError, ValueError):
                    pass


@pytest.fixture
def rig(tmp_path, request):
    made: list[Rig] = []

    def make(contract, calls, **kw):
        made.append(Rig(tmp_path, contract, calls, **kw))
        return made[-1]

    yield make
    for r in made:
        r.kill_leftovers()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_one_milestone_feature_reaches_a_merge_decision(rig):
    r = rig(_one_milestone(), [FIRST])
    done = r.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert "merge decision: mergeable" in done.stdout
    assert r.feature()["milestones"]["M1"]["state"] == "VERIFIED"
    assert r.worker_calls == 1


def test_a_target_without_skills_uses_the_pipelines_own(rig):
    r = rig(_one_milestone(), [FIRST], skills=False)
    assert not (r.repo / "skills").exists()
    done = r.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert r.feature()["milestones"]["M1"]["state"] == "VERIFIED"


def test_the_reviewer_runs_in_the_belts_session_and_leaves_no_worktree_hold(rig):
    r = rig(_one_milestone(), [FIRST])
    done = r.run()
    assert done.returncode == 0, done.stdout + done.stderr
    qa = json.loads((r.scratch / "qa-session.json").read_text())
    assert qa["sid"] == qa["parent_sid"]  # no session of its own, so the supervisor sees no stray root
    assert qa["pgid"] == qa["pid"]  # but its own process group, so a timeout can still stop it
    # (a controller without the run's supervisor shows the worker's hold; the run itself went on to the decision)
    with _controller().Controller(r.db)._connect() as conn:
        leases = [row[0] for row in conn.execute("SELECT lease_id FROM leases")]
        owners = {row[0] for row in conn.execute("SELECT DISTINCT lease_id FROM owned_resources")}
    assert len(leases) == 1 and owners <= set(leases)  # the worker's lease only; the reviewer holds none


def test_two_dependent_milestones_reach_a_merge_decision(rig):
    # M2's worker adds no commit here; a second commit is covered by test_belt_reverify.py (#669).
    r = rig(_two_milestones(), [{**FIRST, "files": {**FIRST["files"], **SECOND["files"]}}, {"mode": "nocommit"}])
    done = r.run()
    assert done.returncode == 0, done.stdout + done.stderr
    milestones = r.feature()["milestones"]
    assert [milestones[m]["state"] for m in ("M1", "M2")] == ["VERIFIED", "VERIFIED"]
    assert r.worker_calls == 2


def test_a_failed_attempt_is_retried_and_reaches_a_merge_decision(rig):
    r = rig(_one_milestone(), [{"mode": "nocommit"}, FIRST])
    done = r.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert r.worker_calls == 2
    assert r.feature()["milestones"]["M1"]["state"] == "VERIFIED"


def test_with_the_supervisor_unavailable_the_run_stops_before_any_worker_starts(rig):
    r = rig(_one_milestone(), [FIRST])
    done = r.run(supervisor_unavailable=True)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "process_supervision_unavailable" in done.stderr and "prctl refused by the test" in done.stderr
    assert r.worker_calls == 0
    assert r.feature()["milestones"]["M1"]["state"] != "LEASED"


def test_a_worker_that_leaves_an_unattributable_process_is_not_attested_as_ended(rig):
    r = rig(_one_milestone(), [{**FIRST, "mode": "descendant"}])
    done = r.run()
    pid = int((r.scratch / "descendant.pid").read_text())
    assert _alive(pid), "the descendant must still be running for this test to mean anything"
    assert done.returncode == 3, done.stdout + done.stderr
    assert "worker_termination_unverified" in done.stderr
    assert r.feature()["milestones"]["M1"]["state"] == "RUNNING"  # the lease, and so the worktree hold, stay
    assert "merge decision" not in done.stdout


def test_restarting_the_belt_reports_the_hold_and_starts_no_second_worker(rig):
    r = rig(_one_milestone(), [{"mode": "hang"}])
    first = r.run(args={"worker_wait_hours": 0.00002})
    assert first.returncode == 3, first.stdout + first.stderr
    assert "WAITING" in first.stdout and "#168" in first.stdout  # leaving now leaves the hold: say so
    # the run may leave before the worker process has got as far as counting itself (worker.pid comes after that)
    _wait_for((r.scratch / "worker.pid").exists, "the hanging worker never wrote worker.pid")
    assert r.worker_calls == 1
    second = r.run(args={"worker_wait_hours": 0.00002})
    assert second.returncode == 3, second.stdout + second.stderr
    assert "cannot be released by a new belt process" in second.stdout and "#168" in second.stdout
    assert r.worker_calls == 1
    assert r.feature()["milestones"]["M1"]["state"] == "RUNNING"


REPAIR = {"mode": "commit", "files": {"repair.txt": "repaired\n"}}


def _defects_run(rig) -> Rig:
    """A first ``apipe run`` that ends after its review found defects, its worker having ended normally."""
    r = rig(_one_milestone(), [FIRST, REPAIR], reviews=["REQUEST_CHANGES", "APPROVE"])
    first = r.run(stop_at_defects=True)
    assert first.returncode != 0 and "stopped at the defects" in first.stdout, first.stdout + first.stderr
    assert r.feature()["feature_state"] == "QA_DEFECTS" and r.worker_calls == 1
    return r


def test_after_a_restart_a_new_controller_releases_the_ended_workers_hold_and_leases_the_repair(rig):
    r = _defects_run(rig)
    supervisor = belt.make_supervisor()
    try:
        ctrl = _controller().Controller(r.db, process_supervisor=supervisor)
        with ctrl._connect() as conn:
            (lease,) = [dict(x) for x in conn.execute("SELECT * FROM leases")]
            (row,) = [dict(x) for x in conn.execute("SELECT * FROM owned_resources")]
        # the record of live run 4
        assert (lease["status"], lease["fenced_reason"]) == ("RELEASED", "verification_requested")
        meta = json.loads(row["metadata_json"])
        assert row["status"] == "CLEANED" and meta["termination"]["outcome"] == "terminated_verified"
        assert meta["termination"]["root_status"] == "exited_before_recovery"

        def repair(key):
            return ctrl.acquire_lease(FID, "M1", worker_id="w", run_id=key, repair=True, idempotency_key=key,
                                      expected_revision=ctrl.get_feature(FID)["revision"])

        with pytest.raises(ControllerError) as held:
            repair("held")
        assert held.value.code == "worktree_writer_unverified"
        (released,) = ctrl.release_stranded_worker_holds(FID, actor="belt")
        assert released["lease_id"] == lease["lease_id"]
        assert repair("repair")["lease"]["lease_id"]
    finally:
        supervisor.close()


def test_a_second_apipe_run_continues_with_the_repair_to_the_merge_decision(rig):
    r = _defects_run(rig)
    second = r.run()
    assert second.returncode == 0, second.stdout + second.stderr
    assert "released the worktree hold of lease" in second.stderr
    assert "merge decision: mergeable" in second.stdout
    f = r.feature()
    assert f["feature_state"] == "QA_APPROVED" and f["counters"]["source_repair_rounds"] == 1
    assert f["milestones"]["M1"]["state"] == "VERIFIED" and r.worker_calls == 2


def test_a_pr_lookup_that_fails_once_does_not_stop_the_run(rig):
    r = rig(_one_milestone(), [FIRST])
    done = r.run(pr_list_down={"after": "base", "times": 1})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "merge decision: mergeable" in done.stdout and r.worker_calls == 1
    assert not _controller().Controller(r.db).failure_attempts(FID)


@pytest.mark.parametrize("stage", ["milestone", "ci_fix"])
def test_a_second_apipe_run_continues_from_the_pushed_commit_after_the_pr_lookup_kept_failing(rig, stage):
    """#792: nothing is filed or verified while the PR cannot be read; no second worker does the work again."""
    fix = stage == "ci_fix"
    r = rig(_one_milestone(), [{**FIRST, "push": True}, {**REPAIR, "push": True}])
    driver = {"ci_fails_once": True} if fix else {}
    first = r.run(pr_list_down={"after": "fix" if fix else "base", "times": -1}, **driver)
    pushed = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=r.repo, text=True).strip()
    assert first.returncode == 3, first.stdout + first.stderr
    assert "WAITING" in first.stdout and pushed[:12] in first.stdout and "off head" not in first.stdout
    ctrl = _controller().Controller(r.db)
    assert len(ctrl.failure_attempts(FID)) == (1 if fix else 0)  # only the failed CI itself
    assert r.feature()["milestones"]["M1"]["state"] == "VERIFIED" and r.feature()["head_sha"] == pushed
    assert r.feature()["ci_state"] != "SUCCESS" and r.worker_calls == (2 if fix else 1)

    second = r.run(**driver)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "merge decision: mergeable" in second.stdout
    assert r.worker_calls == (2 if fix else 1) and r.feature()["head_sha"] == pushed
    assert len(ctrl.failure_attempts(FID)) == (1 if fix else 0)


# The verify command's first run blocks until the test releases it; later runs do not block.
BLOCKING_CONFTEST = """import os
import time
from pathlib import Path

PID = Path({pid!r})
if not PID.exists():
    PID.write_text(str(os.getpid()))
    while not Path({release!r}).exists():
        time.sleep(0.05)
"""


def _wait_for(done, what: str) -> None:
    deadline = time.monotonic() + 600
    while not done():
        assert time.monotonic() < deadline, what
        time.sleep(0.05)


def _verifier_pid_recorded(db: Path, worktree: Path) -> bool:
    """Whether the run has stored the verifier's pid; it does so after the spawn, so the verifier may run first."""
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
        rows = conn.execute("SELECT metadata_json FROM verification_runs WHERE canonical_worktree = ?",
                            (str(worktree.resolve()),)).fetchall()
    return any("pid" in json.loads(row[0]) for row in rows)


def test_a_run_killed_during_verification_starts_no_worker_while_the_verifier_lives(rig):
    """#818 F2: the reservation lapses, the orphaned verifier does not."""
    r = rig(_one_milestone(), [FIRST, REPAIR], reviews=["REQUEST_CHANGES", "APPROVE"])
    pid_file, release = r.scratch / "verifier.pid", r.scratch / "verifier.release"
    conftest = BLOCKING_CONFTEST.format(pid=str(pid_file), release=str(release))
    (r.scratch / "config.json").write_text(json.dumps({
        "dir": str(r.scratch), "reviews": ["REQUEST_CHANGES", "APPROVE"],
        "calls": [{**FIRST, "files": {**FIRST["files"], "conftest.py": conftest}}, REPAIR]}))
    argv, env = r.command()
    with open(r.tmp / "killed.log", "wb") as log:
        first = subprocess.Popen(argv, cwd=r.tmp, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            _wait_for(lambda: (pid_file.exists() and pid_file.read_text()) or first.poll() is not None,
                      "the verification never started")
            _wait_for(lambda: _verifier_pid_recorded(r.db, r.repo) or first.poll() is not None,
                      "verification_runs.metadata_json never held the verifier's pid for this worktree")
        finally:
            first.kill()
            first.wait(timeout=60)
    assert pid_file.exists(), (r.tmp / "killed.log").read_text()
    pid = int(pid_file.read_text())
    assert _alive(pid), "the verifier must outlive the killed run for this test to mean anything"
    with sqlite3.connect(r.db) as conn:  # the reservation lapses
        conn.execute("DELETE FROM boot_deadlines WHERE holder_id LIKE 'vres-%'")
        assert conn.execute("UPDATE verification_reservations SET reserved_at = 1, expires_at = 2").rowcount == 1

    second = r.run()
    assert second.returncode == 3, second.stdout + second.stderr
    assert "hold is kept" in second.stderr and "never recorded as finished" in second.stderr, second.stderr
    assert "released the worktree hold" not in second.stderr
    assert r.worker_calls == 1 and _alive(pid)

    session = os.getsid(pid)  # the recorded verifier leads it; the blocked pytest is a descendant
    release.write_text("")
    _wait_for(lambda: all(i.sid != session for i in ps._snapshot().values()), "the verifier did not end")
    third = r.run()
    assert third.returncode == 0, third.stdout + third.stderr
    assert "released the worktree hold of lease" in third.stderr
    assert r.worker_calls == 2


@pytest.mark.parametrize("kills", [1, 2], ids=["before-the-take-over", "while-holding-the-taken-over-lease"])
def test_a_second_apipe_run_hands_over_a_finished_ci_fix_and_no_hold_is_left(rig, kills):
    """#824: the CI fix worker finished, the run was killed before the hand-over; a lease is taken over without a
    worker. With ``kills=2`` the run that took it over is killed too, while it still holds that lease."""
    r = rig(_one_milestone(), [{**FIRST, "push": True}, {**REPAIR, "push": True}])
    for _ in range(kills):
        killed = r.run(ci_fails_once=True, kill_before_hand_over=True)
        assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
        assert r.worker_calls == 2
    done = r.run(ci_fails_once=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "merge decision: mergeable" in done.stdout and r.worker_calls == 2
    ctrl = _controller().Controller(r.db)
    with ctrl._connect() as conn:
        assert ctrl._worktree_conflict(conn, str(r.repo)) is None
        statuses = [row[0] for row in conn.execute("SELECT status FROM leases ORDER BY lease_seq")]
    assert len(statuses) == 2 + kills and "ACTIVE" not in statuses
