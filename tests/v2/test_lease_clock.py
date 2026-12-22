"""Lease and reservation lifetimes are measured with the boot clock (#753).

The clocks are injected: ``time.time`` and ``lease_clock.boot_now`` are replaced, the system clock is never changed.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from agentic_pipeline import lease_clock
from agentic_pipeline.local_board import STALL_AFTER_SECONDS, widget_payload

from test_controller import ATTESTING, TEST_REPO, _controller, _init_git_repo, _sample_contract

WALL, BOOT, TTL, HOUR = 1_800_000_000.0, 5_000.0, 3600, 3600.0


class Clocks:
    def __init__(self):
        self.wall, self.boot, self.boot_id, self.has_boot_clock = WALL, BOOT, "boot-a", True

    def passes(self, seconds):
        """Real time: both clocks move."""
        self.wall += seconds
        self.boot += seconds


@pytest.fixture
def clocks(monkeypatch):
    fake = Clocks()
    monkeypatch.setattr(time, "time", lambda: fake.wall)
    monkeypatch.setattr(lease_clock, "boot_now",
                        lambda: (fake.boot_id, fake.boot) if fake.has_boot_clock else None)
    return fake


def _setup(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    state = ctrl.create_feature("feat-a", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("feat-a", contract=_sample_contract(), approver="planner",
                                  expected_revision=state["revision"], idempotency_key="approve")
    return ctrl_mod, ctrl, repo, state


def _lease(ctrl, state, ttl=TTL):
    return ctrl.acquire_lease("feat-a", "M1", worker_id="w", run_id="r", expected_revision=state["revision"],
                              ttl_seconds=ttl, idempotency_key="lease")["lease"]["lease_id"]


def _active(ctrl, lease_id):
    """Whether ``_require_active_lease`` accepts the lease."""
    from agentic_pipeline.controller import ControllerError

    with ctrl._connect() as conn:
        try:
            ctrl._require_active_lease(conn, "feat-a", "M1", lease_id)
        except ControllerError as exc:
            assert exc.code == "stale_or_fenced_lease"
            return False
    return True


def _sql(ctrl, statement, *args):
    with ctrl._connect() as conn:
        return conn.execute(statement, args).fetchall()


# -- leases -----------------------------------------------------------------

def test_a_lease_survives_the_wall_clock_jumping_two_hours_forward_and_back(tmp_path, clocks):
    _, ctrl, _, state = _setup(tmp_path)
    lid = _lease(ctrl, state)
    for jump in (2 * HOUR, -2 * HOUR, -2 * HOUR, 2 * HOUR):
        clocks.wall += jump
        clocks.boot += 1
        assert ctrl.expire_leases() == []
        assert _active(ctrl, lid)


@pytest.mark.parametrize("wall_set_back", [0.0, -2 * HOUR])
def test_a_lease_expires_when_its_real_lifetime_has_passed(tmp_path, clocks, wall_set_back):
    _, ctrl, _, state = _setup(tmp_path)
    lid = _lease(ctrl, state)
    clocks.passes(TTL - 1)
    clocks.wall += wall_set_back
    assert _active(ctrl, lid) and ctrl.expire_leases() == []
    clocks.passes(1)
    assert not _active(ctrl, lid)
    assert ctrl.expire_leases() == [lid]


def _other_boot(ctrl, clocks, holder):
    clocks.boot_id = "boot-b"


def _no_boot_clock(ctrl, clocks, holder):
    clocks.has_boot_clock = False


def _missing_value(ctrl, clocks, holder):
    _sql(ctrl, "DELETE FROM boot_deadlines WHERE holder_id = ?", holder)


def _stored(column, value):
    def change(ctrl, clocks, holder):
        _sql(ctrl, f"UPDATE boot_deadlines SET {column} = ? WHERE holder_id = ?", value, holder)
    return change


FALLBACKS = {
    "another boot id": _other_boot,
    "no boot clock": _no_boot_clock,
    "no stored row": _missing_value,
    "null boot id": _stored("boot_id", None),
    "null deadline": _stored("boot_deadline", None),
    "text deadline": _stored("boot_deadline", "soon"),
    "infinite deadline": _stored("boot_deadline", float("inf")),
    "deadline beyond the lifetime": _stored("boot_deadline", BOOT + 100 * TTL),
}


@pytest.mark.parametrize("change", FALLBACKS.values(), ids=FALLBACKS)
def test_without_a_usable_boot_value_the_wall_clock_ends_the_lease(tmp_path, clocks, change):
    _, ctrl, _, state = _setup(tmp_path)
    lid = _lease(ctrl, state)
    change(ctrl, clocks, lid)
    clocks.wall = WALL + TTL - 1
    clocks.boot += 10 * TTL  # the boot clock alone would have ended it
    assert _active(ctrl, lid) and ctrl.expire_leases() == []
    clocks.wall = WALL + TTL
    assert not _active(ctrl, lid)
    assert ctrl.expire_leases() == [lid]


def test_a_lease_taken_without_a_boot_clock_stores_nothing(tmp_path, clocks):
    _, ctrl, _, state = _setup(tmp_path)
    clocks.has_boot_clock = False
    lid = _lease(ctrl, state)
    assert _sql(ctrl, "SELECT * FROM boot_deadlines") == []
    clocks.has_boot_clock = True
    clocks.wall += TTL
    assert not _active(ctrl, lid)


def test_an_injected_now_decides_alone(tmp_path, clocks):
    _, ctrl, _, state = _setup(tmp_path)
    lid = _lease(ctrl, state)
    clocks.boot += 10 * TTL
    assert ctrl.expire_leases(now_epoch=WALL + TTL - 1) == []
    clocks.boot = BOOT
    assert ctrl.expire_leases(now_epoch=WALL + TTL) == [lid]


def test_the_supervised_stop_and_the_expiry_use_one_clock_reading(tmp_path, clocks, monkeypatch):
    """A lease that was not stopped before the transaction is not expired inside it."""
    _, ctrl, _, state = _setup(tmp_path)
    lid = _lease(ctrl, state)
    stopped = []
    ctrl.process_supervisor = object()
    monkeypatch.setattr(ctrl, "_terminate_supervised_before_txn",  # g0:allow:secrets #753 method name, not a credential
                        lambda f, m, lease, **kw: stopped.append(lease))
    monkeypatch.setattr(ctrl, "_stop_supervised_writers_for_release", lambda conn, lease: None)  # g0:allow:secrets #753 method name
    assert ctrl.expire_leases() == [] and stopped == []
    clocks.passes(TTL)
    assert ctrl.expire_leases() == [lid] and stopped == [lid]


# -- verification reservations ------------------------------------------------

def _reserve(ctrl, repo):
    return ctrl._reserve_verification("feat-a", "M1", str(repo))


def _held(ctrl, repo):
    """Whether the reservation still refuses a second one; a stale one is dropped by the check."""
    from agentic_pipeline.controller import ControllerError

    with ctrl._connect() as conn:
        try:
            ctrl._require_no_verification_reservation(conn, str(repo))
        except ControllerError as exc:
            assert exc.code == "worktree_verification_in_progress"
            return True
    return False


def _reservation_ttl(ctrl):
    (row,) = _sql(ctrl, "SELECT reserved_at, expires_at FROM verification_reservations")
    return row["expires_at"] - row["reserved_at"]


def test_a_reservation_survives_wall_clock_jumps(tmp_path, clocks):
    _, ctrl, repo, _ = _setup(tmp_path)
    _reserve(ctrl, repo)
    for jump in (2 * HOUR, -4 * HOUR):
        clocks.wall += jump
        assert _held(ctrl, repo)


def test_a_reservation_ends_after_its_real_lifetime_with_the_wall_clock_set_back(tmp_path, clocks):
    _, ctrl, repo, _ = _setup(tmp_path)
    _reserve(ctrl, repo)
    ttl = _reservation_ttl(ctrl)
    clocks.passes(ttl - 1)
    clocks.wall -= 2 * HOUR
    assert _held(ctrl, repo)
    clocks.passes(1)
    assert not _held(ctrl, repo)
    assert _sql(ctrl, "SELECT * FROM boot_deadlines") == []


@pytest.mark.parametrize("change", FALLBACKS.values(), ids=FALLBACKS)
def test_without_a_usable_boot_value_the_wall_clock_ends_the_reservation(tmp_path, clocks, change):
    _, ctrl, repo, _ = _setup(tmp_path)
    holder = _reserve(ctrl, repo)
    ttl = _reservation_ttl(ctrl)
    change(ctrl, clocks, holder)
    clocks.wall = WALL + ttl - 1
    clocks.boot += 10 * ttl
    assert _held(ctrl, repo)
    clocks.wall = WALL + ttl
    assert not _held(ctrl, repo)


def test_releasing_a_reservation_drops_its_boot_value(tmp_path, clocks):
    _, ctrl, repo, _ = _setup(tmp_path)
    holder = _reserve(ctrl, repo)
    ctrl._release_verification(holder)
    assert _sql(ctrl, "SELECT * FROM boot_deadlines") == []


# -- widget -------------------------------------------------------------------

def _verdict(ctrl, clocks, after):
    now = datetime.fromtimestamp(clocks.wall, timezone.utc)
    later = max(now, datetime.now(timezone.utc) + timedelta(seconds=after))
    return widget_payload(ctrl, later)["main"]["verdict"]


def test_the_widget_follows_the_boot_clock(tmp_path, monkeypatch):
    fake = Clocks()
    fake.wall = time.time()  # journal events are stamped by the real clock
    monkeypatch.setattr(time, "time", lambda: fake.wall)
    monkeypatch.setattr(lease_clock, "boot_now", lambda: (fake.boot_id, fake.boot))
    _, ctrl, _, state = _setup(tmp_path)
    ttl = 4 * STALL_AFTER_SECONDS
    _lease(ctrl, state, ttl=ttl)

    fake.wall += 2 * ttl  # a wall jump past the stored expires_at, a moment of real time
    fake.boot += 1
    assert ctrl.latest_lease_end("feat-a") == pytest.approx(fake.wall + ttl - 1)
    now = datetime.fromtimestamp(fake.wall, timezone.utc)
    assert widget_payload(ctrl, now)["main"]["verdict"] == "waiting"

    fake.boot += ttl  # the real lifetime has passed
    assert widget_payload(ctrl, now)["main"]["verdict"] == "stalled"
    assert ctrl.latest_lease_end("feat-unknown") is None


# -- the helper and older databases ------------------------------------------

def test_boot_now_is_nothing_without_the_clock_or_the_boot_id(monkeypatch):
    monkeypatch.setattr(lease_clock, "read_boot_id", lambda: "boot-a")
    monkeypatch.setattr(time, "CLOCK_BOOTTIME", 7, raising=False)
    monkeypatch.setattr(time, "clock_gettime", lambda clock: 12.5 if clock == 7 else 0.0, raising=False)
    assert lease_clock.boot_now() == ("boot-a", 12.5)

    monkeypatch.setattr(lease_clock, "read_boot_id", lambda: None)
    assert lease_clock.boot_now() is None

    monkeypatch.setattr(lease_clock, "read_boot_id", lambda: "boot-a")
    monkeypatch.delattr(time, "CLOCK_BOOTTIME")
    assert lease_clock.boot_now() is None


def test_a_database_without_the_boot_table_opens_and_keeps_its_active_lease(tmp_path, clocks, monkeypatch):
    """The older schema is today's without ``lease_clock.SCHEMA``; its code wrote no boot value."""
    ctrl_mod = _controller()
    assert lease_clock.SCHEMA in ctrl_mod.SCHEMA_SQL
    with monkeypatch.context() as older:
        older.setattr(ctrl_mod, "SCHEMA_SQL", ctrl_mod.SCHEMA_SQL.replace(lease_clock.SCHEMA, ""))
        older.setattr(lease_clock, "record", lambda *args: None)
        _, ctrl, repo, state = _setup(tmp_path)
        older.setattr(lease_clock, "ends_at", lambda conn, holder, start, expires, reading: expires)
        lid = _lease(ctrl, state)
        assert not _sql(ctrl, "SELECT name FROM sqlite_master WHERE name = 'boot_deadlines'")

    reopened = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    assert _active(reopened, lid) and reopened.expire_leases() == []
    revision = reopened.get_feature("feat-a")["revision"]
    reopened.record_checkpoint("feat-a", "M1", lease_id=lid, head_sha=state["head_sha"], changed_paths=[],
                               tests_run=[], open_criteria=[], owned_resources=[], next_command=["true"],
                               expected_revision=revision, idempotency_key="checkpoint")
    state = reopened.get_feature("feat-a")
    second = reopened.acquire_lease("feat-a", "M1", worker_id="w", run_id="r2", expected_revision=state["revision"],
                                    idempotency_key="lease-2")["lease"]["lease_id"]
    assert [r["holder_id"] for r in _sql(reopened, "SELECT holder_id FROM boot_deadlines")] == [second]
