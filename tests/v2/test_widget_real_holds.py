"""The widget on the worktree hold a real run leaves (#748).

Real Belt and Controller, with the rigs of ``test_belt_reverify`` and ``test_belt_real_e2e``. The database is then
read as the board reads it: by a controller without the run's process supervisor, which records a hold on the
worktree from the moment a worker lease is released.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agentic_pipeline import _controller_dispatch
from agentic_pipeline.belt import Belt
from agentic_pipeline.local_board import STALL_AFTER_SECONDS, widget_payload
from test_belt_real_e2e import _rig as _single_rig
from test_belt_reverify import FID, _rig, _Stop
from test_controller import _controller

pytestmark = pytest.mark.real_spec_verification
HELD = "The controller still records the worktree as held by an earlier worker."


def _read(db, after_seconds=0):
    board = _controller().Controller(db)
    feature = board.get_feature(FID)
    with board._connect() as conn:
        leases = [row[0] for row in conn.execute("SELECT status FROM leases ORDER BY lease_seq")]
    now = datetime.now(timezone.utc) + timedelta(seconds=after_seconds)
    return leases, feature["worktree_hold"], widget_payload(board, now)["main"]


def test_a_released_lease_alone_is_not_waiting_for_the_owner(tmp_path):
    _, run, _ = _rig(tmp_path, stop_verify_at=1)
    with pytest.raises(_Stop):
        run.run(FID)
    leases, hold, main = _read(tmp_path / "c.db")
    assert leases == ["RELEASED"] and hold
    assert (main["verdict"], main["step"]) == ("moving", "verification"), main
    later = _read(tmp_path / "c.db", STALL_AFTER_SECONDS + 60)[2]
    assert later["verdict"] == "stalled" and later["reason"].endswith(HELD), later


def test_a_released_and_an_active_lease_show_the_worker_step(tmp_path):
    _, run, _ = _rig(tmp_path, stop_worker_at=2)  # M2's lease is taken, its worker is starting
    with pytest.raises(_Stop):
        run.run(FID)
    leases, hold, main = _read(tmp_path / "c.db")
    assert leases == ["RELEASED", "ACTIVE"] and hold
    assert (main["verdict"], main["step"], main["worker_active"]) == ("moving", "worker", True), main
    quiet = _read(tmp_path / "c.db", STALL_AFTER_SECONDS + 60)[2]
    assert (quiet["verdict"], quiet["headline"]) == ("waiting", "Quiet worker step"), quiet
    expired = _read(tmp_path / "c.db", 24 * 3600)[2]
    assert expired["verdict"] == "stalled" and "lifetime has passed" in expired["reason"], expired


def test_defects_then_only_empty_schedules_is_stalled_at_the_review(tmp_path, monkeypatch):
    """Live run 4's shape: a released lease, QA defects, then only schedule requests that select nothing, until
    the belt gives up. The belt before #746 did that; today's repairs instead, so its step is replaced here."""
    def schedule_only(self, f):
        self.ctl.schedule_next_milestone(FID, expected_revision=f["revision"], idempotency_key=f"old-{f['revision']}")

    monkeypatch.setattr(Belt, "_repair", schedule_only)
    # the controller before #763 accepted these requests; databases still hold them
    monkeypatch.setattr(_controller_dispatch, "_refuse_unanswered_defects", lambda *a: None)
    _, ctrl, run = _single_rig(tmp_path)
    run.qa.review = lambda *a, **kw: {"verdict": "DEFECTS_FOUND", "reviewer": "qa-judge",
                                      "defects": ["the failure path is not tested"], "review_content": "no"}
    schedule, empty = ctrl.schedule_next_milestone, []

    def counted(*args, **kwargs):
        result = schedule(*args, **kwargs)
        if result["scheduled_milestone_id"] is None:
            empty.append(1)
        return result

    ctrl.schedule_next_milestone = counted
    with pytest.raises(RuntimeError, match="belt made no progress"):
        run.run(FID)
    leases, hold, main = _read(tmp_path / "c.db")
    assert leases == ["RELEASED"] and hold and len(empty) > 50
    assert (main["verdict"], main["step"]) == ("stalled", "review"), main
    assert "The review found defects and no repair lease is recorded." in main["reason"], main["reason"]
    assert f"{len(empty)} schedule requests" in main["reason"] and main["reason"].endswith(HELD), main["reason"]
