"""Lease ordering must come from an explicit sequence, never sqlite rowid (#194)."""
import sqlite3

from agentic_pipeline.controller import Controller

_COLS = "feature_id, milestone_id, canonical_worktree, worker_id, run_id, status, acquired_at, expires_at"


def _insert(conn, lease_id, wt, seq=None):
    conn.execute(f"INSERT INTO leases (lease_id, {_COLS}) VALUES (?, 'f', 'M1', ?, 'w', 'r', 'EXPIRED', 1, 2)",
                 (lease_id, wt))
    if seq is not None:
        conn.execute("UPDATE leases SET lease_seq = ? WHERE lease_id = ?", (seq, lease_id))


def _newer(ctrl, lease_id):
    with ctrl._connect() as conn:
        row = conn.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
        return ctrl._has_newer_worktree_lease(conn, row)


def test_fence_survives_lease_row_reinsert(tmp_path):
    ctrl = Controller(tmp_path / "c.db")
    wt = str(tmp_path / "wt")
    with ctrl._connect() as conn:
        _insert(conn, "old", wt, seq=1)
        _insert(conn, "new", wt, seq=2)
        # Reinsert the older lease: it gets a rowid greater than the newer one's.
        conn.execute("DELETE FROM leases WHERE lease_id = 'old'")
        _insert(conn, "old", wt, seq=1)
        assert conn.execute("SELECT rowid FROM leases WHERE lease_id = 'old'").fetchone()[0] > \
            conn.execute("SELECT rowid FROM leases WHERE lease_id = 'new'").fetchone()[0]
    assert _newer(ctrl, "old") is True
    assert _newer(ctrl, "new") is False


def test_order_survives_vacuum(tmp_path):
    ctrl = Controller(tmp_path / "c.db")
    wt = str(tmp_path / "wt")
    with ctrl._connect() as conn:
        for i in (3, 1, 2):
            _insert(conn, f"l{i}", wt, seq=i)
        _insert(conn, "gap", wt, seq=9)
        conn.execute("DELETE FROM leases WHERE lease_id = 'gap'")
    with ctrl._connect() as conn:
        conn.execute("VACUUM")
    assert _newer(ctrl, "l1") and _newer(ctrl, "l2") and not _newer(ctrl, "l3")


def test_new_leases_get_increasing_sequence(tmp_path):
    ctrl = Controller(tmp_path / "c.db")
    with ctrl._connect() as conn:
        for i in range(3):
            conn.execute(f"INSERT INTO leases (lease_id, {_COLS}, lease_seq) VALUES (?, 'f', 'M1', ?, 'w', 'r', "
                         "'EXPIRED', 1, 2, (SELECT COALESCE(MAX(lease_seq), 0) + 1 FROM leases))",
                         (f"l{i}", f"/x{i}"))
        seqs = [r[0] for r in conn.execute("SELECT lease_seq FROM leases ORDER BY rowid")]
    assert seqs == [1, 2, 3]


def test_migration_of_pre_sequence_db_keeps_rowid_order(tmp_path):
    db = tmp_path / "old.db"
    wt = str(tmp_path / "wt")
    fresh = Controller(tmp_path / "fresh.db")
    with fresh._connect() as conn:
        ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'leases'").fetchone()[0]
    old_ddl = ddl.replace(",\n    lease_seq INTEGER NOT NULL DEFAULT 0", "")
    assert "lease_seq" not in old_ddl
    raw = sqlite3.connect(db)
    raw.execute(old_ddl)
    for lid in ("a", "b", "c"):
        raw.execute(f"INSERT INTO leases (lease_id, {_COLS}) VALUES (?, 'f', 'M1', ?, 'w', 'r', 'EXPIRED', 1, 2)",
                    (lid, wt))
    raw.commit()
    raw.close()
    ctrl = Controller(db)
    with ctrl._connect() as conn:
        got = [r[0] for r in conn.execute("SELECT lease_id FROM leases ORDER BY lease_seq")]
    assert got == ["a", "b", "c"]
    assert _newer(ctrl, "a") and _newer(ctrl, "b") and not _newer(ctrl, "c")
    Controller(db)  # idempotent re-open
