"""#823: `apipe run` in its own process, with real worker processes, makes a second repair without help.

The rig is that of test_belt_supervised_run.py: the stub ``claude`` executable and the GitHub answers are the only
fakes.
"""
from __future__ import annotations

from test_belt_supervised_run import FIRST, REPAIR, _controller, _one_milestone, pytestmark, rig  # noqa: F401

SECOND_REPAIR = {"mode": "commit", "files": {"repair.txt": "repaired again\n"}}


def test_two_repairs_reach_a_merge_decision_and_a_third_does_not_start(rig):  # noqa: F811
    r = rig(_one_milestone(), [FIRST, REPAIR, SECOND_REPAIR],
            reviews=["REQUEST_CHANGES", "REQUEST_CHANGES", "APPROVE"])
    done = r.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert "merge decision: mergeable" in done.stdout and r.worker_calls == 3
    f = r.feature()
    assert (f["feature_state"], f["counters"]["source_repair_rounds"]) == ("QA_APPROVED", 2)


def test_the_run_stops_after_the_second_repair(rig):  # noqa: F811
    r = rig(_one_milestone(), [FIRST, REPAIR, SECOND_REPAIR], reviews=["REQUEST_CHANGES"])
    for _ in range(2):
        done = r.run()
        assert done.returncode == 1, done.stdout + done.stderr
        assert "the 2 bounded repair rounds are spent" in done.stdout and r.worker_calls == 3
    events = [e["event_type"] for e in _controller().Controller(r.db).list_events("feat-a")]
    assert events.count("REPAIR_RECORDED") == 2
