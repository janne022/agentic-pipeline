"""#826 part 2: which stream file holds a run's complete result, and when a run is taken over at all."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import belt, belt_claude
from agentic_pipeline import claude_adapter as ca

SID = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
INIT = {"type": "system", "subtype": "init", "session_id": SID}
RESULT = {"type": "result", "subtype": "success", "is_error": False, "session_id": SID, "result": "done"}


def _stream(tmp_path: Path, *events, tail: str = "") -> Path:
    path = tmp_path / "run.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in events) + tail, encoding="utf-8")
    return path


def test_a_complete_stream_of_the_session_is_read(tmp_path):
    assert ca.read_recorded_stream(_stream(tmp_path, INIT, RESULT), SID) == [INIT, RESULT]


@pytest.mark.parametrize("events, tail", [
    ((INIT,), json.dumps(RESULT)),  # cut before the newline
    ((INIT,), json.dumps(RESULT)[:30]),  # cut in the middle of the line
    ((INIT, RESULT), '{"type": "assist'),  # cut after the result
    ((INIT,), ""),  # no result
    ((INIT, {**RESULT, "session_id": OTHER}), ""),  # the result of another session
    (({**INIT, "session_id": OTHER}, {**RESULT, "session_id": OTHER}), ""),  # the whole stream of another run
    ((INIT, {k: v for k, v in RESULT.items() if k != "session_id"}), ""),
    ((RESULT,), ""),  # no init event
    ((INIT, RESULT, {"type": "assistant", "message": {"content": []}}), ""),
    ((INIT, [1], RESULT), ""),
], ids=["no-newline", "half-line", "cut-after", "no-result", "other-result", "other-run", "unnamed-result",
        "no-init", "not-last", "malformed"])
def test_a_stream_that_does_not_show_the_complete_run_is_not_read(tmp_path, events, tail):
    assert ca.read_recorded_stream(_stream(tmp_path, *events, tail=tail), SID) is None


def test_a_missing_stream_is_not_read(tmp_path):
    assert ca.read_recorded_stream(tmp_path / "gone.jsonl", SID) is None


def _implementer(tmp_path: Path, *, ended: bool, **record) -> belt_claude.ClaudeImplementer:
    store = belt_claude.RunStore(tmp_path / "state")
    store.put("r1", {"run_id": "r1", "session_id": SID, "lease_id": "lease-1", "role": "backend-worker",
                     "feature_id": "f", "milestone_id": "M1", "project_dir": str(tmp_path.resolve()),
                     "stream": str(_stream(tmp_path, INIT, RESULT)), **record})
    adapter = ca.ClaudeAdapter(project_dir=tmp_path, transport_factory=lambda: None)
    return belt_claude.ClaudeImplementer(adapter, tmp_path, belt_claude.default_run, sleep=lambda s: None,
                                         clock=lambda: 0.0, store=store, supervised=True,
                                         ended=lambda lease: ended and lease == "lease-1")


def test_an_ended_worker_with_a_complete_stream_is_finished(tmp_path):
    assert _implementer(tmp_path, ended=True).leftover("r1", "lease-1", "0" * 40, []) == "finished"


@pytest.mark.parametrize("ended, record, lease", [
    (False, {}, "lease-1"),  # not proven to have ended
    (True, {"stream": ""}, "lease-1"),  # a record from before #826
    (True, {}, "lease-2"),  # the stream belongs to another lease
], ids=["alive", "old-record", "other-lease"])
def test_without_the_proof_and_the_record_nothing_is_taken_over(tmp_path, ended, record, lease):
    assert _implementer(tmp_path, ended=ended, **record).leftover("r1", lease, "0" * 40, []) is None


def test_a_usage_limit_is_not_a_result_to_take_over(tmp_path):
    limited = {**RESULT, "is_error": True, "api_error_status": 429}
    implementer = _implementer(tmp_path, ended=True)
    _stream(tmp_path, INIT, limited)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    assert implementer.leftover("r1", "lease-1", "0" * 40, []) == "unfinished"


def test_the_worker_is_not_started_when_its_stream_cannot_be_recorded(tmp_path):
    started = []
    transport = ca.SupervisedTransport(lambda **kw: started.append(kw), tmp_path)

    def broken(path):
        raise OSError("disk full")

    transport.bind(run_id="r", feature_id="f", milestone_id="M1", lease_id="lease-1", on_stream=broken)
    with pytest.raises(ca.ClaudeAdapterError):
        transport.launch(["claude"], tmp_path)
    assert not started


@pytest.mark.parametrize("run_id, kind", [
    ("belt-feat-a-M1-r3", "work"), ("belt-feat-a-repair-r9", "repair"),
    ("belt-feat-a-cifix-0123456789ab-r9", "cifix"), ("recovered-lease-1", "work")])
def test_the_kind_of_a_run_is_read_from_the_belts_own_run_id(run_id, kind):
    assert belt._run_kind("feat-a", run_id) == kind


@pytest.mark.parametrize("run_id, starts", [("r1", False), ("r2", True)], ids=["recorded", "unknown"])
def test_only_a_run_without_a_record_would_start_a_worker(tmp_path, run_id, starts):
    assert _implementer(tmp_path, ended=True).would_launch(run_id) is starts


def test_an_unreadable_run_store_starts_no_worker(tmp_path):
    implementer = _implementer(tmp_path, ended=True)
    implementer.store.path.write_text("not json", encoding="utf-8")
    assert implementer.would_launch("r2") is False


@pytest.mark.parametrize("started_at, expected", [
    ("base", "finished"),
    ("head", "unfinished"),  # the commit was there before this worker started: an earlier attempt's
    (None, "unfinished"),  # a record without the start commit proves no push
], ids=["moved", "not-moved", "old-record"])
def test_a_push_counts_only_when_it_moved_since_the_worker_started(tmp_path, started_at, expected):
    base, head = "a" * 40, "b" * 40
    at = {"base": base, "head": head, None: None}[started_at]
    implementer = _implementer(tmp_path, ended=True, **({} if at is None else {"start_head": at}))
    _stream(tmp_path, INIT)  # no result: only the push can say the worker finished
    answers = {"status": "", "rev-parse HEAD": head, "merge-base": "", "--abbrev-ref": "main"}
    implementer.run = lambda argv, cwd: (0, next(v for k, v in answers.items() if k in " ".join(argv)))
    implementer._pushed = lambda branch, new: True
    implementer._pr_for = lambda branch, new: (7, head)
    assert implementer.leftover("r1", "lease-1", base, []) == expected
