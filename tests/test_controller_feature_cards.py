from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from agentic_pipeline.controller import Controller, ControllerError


@pytest.fixture
def controller(tmp_path):
    ctrl = Controller(tmp_path / "controller.db", root=tmp_path)
    ctrl.create_feature("feature-a", repository="example/repo", worktree_path=str(tmp_path),
                        branch="test", base_sha="a" * 40, idempotency_key="create-a")
    return ctrl


def test_metadata_uses_feature_revision_journal_and_idempotency(controller):
    original = controller.get_feature("feature-a")
    assert original["card"] == {"title": "feature-a", "description": ""}
    updated = controller.update_feature_card("feature-a", title=" Test ", description="Details",
                                             expected_revision=1, idempotency_key="edit-a")
    assert updated["card"] == {"title": "Test", "description": "Details"}
    assert updated["revision"] == 2
    assert controller.update_feature_card("feature-a", title=" Test ", description="Details",
                                          expected_revision=1, idempotency_key="edit-a") == updated
    with pytest.raises(ControllerError, match="idempotency_payload_conflict"):
        controller.update_feature_card("feature-a", title="Changed", description="Details",
                                       expected_revision=2, idempotency_key="edit-a")
    card = controller.list_feature_cards()[0]
    assert (card["feature_id"], card["title"], card["description"], card["revision"]) == (
        "feature-a", "Test", "Details", 2)
    assert controller.list_events("feature-a")[-1]["details"] == {"title": "Test", "description": "Details"}
    assert controller.verify_journal_replay("feature-a")


def test_stale_concurrent_edits_have_one_winner(controller):
    def edit(title):
        try:
            controller.update_feature_card("feature-a", title=title, description="",
                                           expected_revision=1, idempotency_key=title)
            return "ok"
        except ControllerError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, ["one", "two"]))
    assert sorted(results) == ["ok", "stale_revision"]
    assert controller.get_feature("feature-a")["revision"] == 2
    assert len(controller.list_events("feature-a")) == 2


def test_failed_journal_append_rolls_back_metadata_and_revision(controller, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("journal unavailable")

    monkeypatch.setattr(controller, "_append_journal", fail)
    with pytest.raises(RuntimeError, match="journal unavailable"):
        controller.update_feature_card("feature-a", title="New", description="",
                                       expected_revision=1, idempotency_key="edit-a")
    state = controller.get_feature("feature-a")
    assert state["revision"] == 1 and state["card"]["title"] == "feature-a"
    assert len(controller.list_events("feature-a")) == 1


def test_replay_detects_card_metadata_tampering(controller):
    controller.update_feature_card("feature-a", title="New", description="Details",
                                   expected_revision=1, idempotency_key="edit-a")
    with sqlite3.connect(controller.db_path) as conn:
        conn.execute("UPDATE feature_card_metadata SET title = 'unrecorded' WHERE feature_id = 'feature-a'")
    assert not controller.verify_journal_replay("feature-a")


def test_replay_reads_state_and_events_from_one_snapshot(controller, monkeypatch):
    serialize = controller._serialize_feature
    writer = Controller(controller.db_path)

    def serialize_then_edit(conn, feature_id, **kw):
        state = serialize(conn, feature_id, **kw)
        writer.update_feature_card(feature_id, title="Concurrent", description="",
                                   expected_revision=1, idempotency_key="concurrent")
        return state

    monkeypatch.setattr(controller, "_serialize_feature", serialize_then_edit)
    assert controller.verify_journal_replay("feature-a")
    assert writer.get_feature("feature-a")["revision"] == 2


def test_legacy_database_is_upgraded_without_rewriting_history(controller):
    with sqlite3.connect(controller.db_path) as conn:
        conn.execute("DROP TABLE feature_card_metadata")  # db-guard:allow:db-name-guard #132 disposable tmp_path database
    reopened = Controller(controller.db_path)
    assert reopened.list_feature_cards()[0]["title"] == "feature-a"
    assert reopened.get_feature("feature-a")["revision"] == 1
    assert len(reopened.list_events("feature-a")) == 1
    assert reopened.verify_journal_replay("feature-a")


@pytest.mark.parametrize("title,description", [(" ", "text"), ("Title", None)])
def test_invalid_metadata_is_rejected(controller, title, description):
    with pytest.raises(ControllerError):
        controller.update_feature_card("feature-a", title=title, description=description,
                                       expected_revision=1, idempotency_key="bad")
    assert controller.get_feature("feature-a")["revision"] == 1
