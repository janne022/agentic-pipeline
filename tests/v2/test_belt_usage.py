"""The belt records the usage a harness reports, so the quota ceilings apply to `apipe run` (#670)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "conformance"))

from claude_fake import FakeClaude  # noqa: E402
from test_belt_real_e2e import FID, _Implementer, _rig  # noqa: E402
from test_verify_slug_cases import SAVED, TESTS  # noqa: E402

from agentic_pipeline import belt  # noqa: E402
from agentic_pipeline import claude_adapter as ca  # noqa: E402

pytestmark = pytest.mark.real_spec_verification

RESULT_LINE = (
    '{"type":"result","subtype":"success","is_error":false,"duration_ms":21129,"num_turns":12,'
    '"total_cost_usd":0.1534135,"usage":{"input_tokens":12,"output_tokens":3295,"cache_read_input_tokens":109155,'
    '"cache_creation_input_tokens":27381},"result":"done","session_id":"00000000-0000-4000-8000-000000000001"}')


class _Reporting(_Implementer):
    """Completes (or fails) every run and reports ``usage`` on the observation."""

    def __init__(self, *a, usage=None, fail=False) -> None:
        super().__init__(*a)
        self.usage, self.fail = usage, fail

    def observe(self, run):
        obs = super().observe(run)
        if self.fail:
            obs = {"state": "failed", "failing_ids": [SAVED], "output": "red", "head_sha": obs["head_sha"]}
        if self.usage is not None:
            obs["usage"] = dict(self.usage)
        return obs


def _with(run, **kw):
    run.implementer = _Reporting(run.implementer.worktree, TESTS, **kw)
    return run


def test_adapter_parses_duration_turns_cost_and_tokens_from_a_real_result_line(tmp_path):
    fake = FakeClaude()
    adapter = ca.ClaudeAdapter(project_dir=tmp_path, transport_factory=fake, executable="claude")
    adapter.start({"feature_id": "f", "milestone_id": "M1"}, "backend-worker", "do it",
                  {"run_id": "run-1", "lease_id": "lease-1", "head_sha": "a" * 40, "generation": 1})
    event = json.loads(RESULT_LINE)
    event["session_id"] = fake.last.session_id
    fake.last.queue.append(event)
    fake.last.code = 0
    usage = adapter.observe("run-1")["usage"]
    assert usage == {"wall_time_seconds": 21.129, "turns": 12, "cost_usd": 0.1534135, "input_tokens": 12,
                     "output_tokens": 3295, "cache_read_tokens": 109155, "cache_creation_tokens": 27381}


def test_adapter_reports_no_usage_for_a_result_without_usage_fields(tmp_path):
    fake = FakeClaude()
    adapter = ca.ClaudeAdapter(project_dir=tmp_path, transport_factory=fake, executable="claude")
    adapter.start({"feature_id": "f", "milestone_id": "M1"}, "backend-worker", "do it",
                  {"run_id": "run-1", "lease_id": "lease-1", "head_sha": "a" * 40, "generation": 1})
    fake.last.queue.append({"type": "result", "subtype": "success", "is_error": False, "result": "done",
                            "session_id": fake.last.session_id, "duration_ms": "n/a", "usage": None})
    fake.last.code = 0
    assert "usage" not in adapter.observe("run-1")


def test_a_worker_over_the_wall_time_ceiling_stops_the_next_dispatch_naming_ceiling_and_value(tmp_path):
    _, ctrl, run = _rig(tmp_path)
    run.quota = {"max_calls": 400, "max_wall_time_seconds": 1800.0, "max_tokens": 2_000_000}
    _with(run, usage={"wall_time_seconds": 2000.0, "turns": 3, "input_tokens": 10, "output_tokens": 20}, fail=True)
    res = run.run(FID)
    assert res.outcome == "decision" and res.decision.reason == "budget_exhausted", res.render()
    text = "\n".join(res.render())
    assert "wall_time_seconds" in text and "2000.0" in text and "1800.0" in text, text
    assert res.decision.evidence["metric"] == "wall_time_seconds" and res.decision.evidence["observed"] == 2000.0
    totals = ctrl.get_telemetry(FID)["totals"]
    assert totals["wall_time_seconds"] == 2000.0 and totals["calls"] == 3 and totals["total_tokens"] == 30
    assert totals["cost"] == "NOT_MEASURED"


def test_a_realistic_worker_run_then_a_failure_does_not_stop_the_retry(tmp_path):
    _, ctrl, run = _rig(tmp_path)
    _with(run, usage={"wall_time_seconds": 2100.0, "turns": 45, "input_tokens": 10_000, "output_tokens": 20_000},
          fail=True)
    res = run.run(FID)
    # the run ends on the retry budget (3 attempts), not on a quota ceiling: every retry was dispatched
    assert "Quota ceiling" not in "\n".join(res.render()), res.render()
    assert ctrl.get_telemetry(FID)["totals"]["calls"] == 45 * 3


def test_a_long_final_qa_review_does_not_block_a_later_milestone_dispatch(tmp_path):
    _, ctrl, run = _rig(tmp_path)
    run.fid = FID
    run.quota = {"max_calls": 400, "max_wall_time_seconds": 1800.0, "max_tokens": 2_000_000}
    run._record_usage({"wall_time_seconds": 99999.0, "turns": 9999}, "review:qa-long", belt.FINAL_QA_KEY)
    assert ctrl.get_telemetry(FID)["events_count"] == 1
    assert ctrl.check_quota_ceilings(FID, "M1", ceilings=run.quota)["exceeded"] is False


def test_the_quota_defaults_and_the_environment_overrides():
    assert belt.quota_from_env({}) == {"max_calls": 400, "max_wall_time_seconds": 14400.0, "max_tokens": 2_000_000}
    def env(**kw):
        return {"APIPE_BELT_" + k.upper(): v for k, v in kw.items()}

    q = belt.quota_from_env(env(max_calls="5", max_wall_time_seconds="60.5", max_tokens="9"))
    assert q == {"max_calls": 5, "max_wall_time_seconds": 60.5, "max_tokens": 9}
    with pytest.raises(belt.BeltConfigError):
        belt.quota_from_env(env(max_calls="0"))
    with pytest.raises(belt.BeltConfigError):
        belt.quota_from_env(env(max_tokens="lots"))


def test_a_run_without_usage_records_nothing_and_trips_no_ceiling(tmp_path):
    _, ctrl, run = _rig(tmp_path)
    res = run.run(FID)
    assert res.outcome == "merge_decision", res.render()
    assert ctrl.get_telemetry(FID)["events_count"] == 0
    assert ctrl.check_quota_ceilings(FID, "M1")["exceeded"] is False


def test_a_partial_report_marks_the_cost_not_measured_and_records_the_cost_when_reported(tmp_path):
    _, ctrl, run = _rig(tmp_path)
    _with(run, usage={"turns": 2})
    run.run(FID)
    events = ctrl.get_telemetry(FID)
    assert events["events_count"] == 1 and events["totals"]["cost"] == "NOT_MEASURED"
    (tmp_path / "b").mkdir()
    _, ctrl2, run2 = _rig(tmp_path / "b")
    _with(run2, usage={"cost_usd": 0.25})
    run2.run(FID)
    assert ctrl2.get_telemetry(FID)["totals"]["cost"] == "0.2500"


def test_the_same_run_is_recorded_once(tmp_path):
    _, ctrl, run = _rig(tmp_path)
    usage = {"wall_time_seconds": 5.0, "turns": 1}
    run.fid = FID
    run._record_usage(usage, "worker:belt-x", "M1")
    run._record_usage(usage, "worker:belt-x", "M1")
    totals = ctrl.get_telemetry(FID)
    assert totals["events_count"] == 1 and totals["totals"]["calls"] == 1


def test_the_reviewer_usage_is_recorded_once_per_review_run(tmp_path):
    _, ctrl, run = _rig(tmp_path)
    run.qa = type("QA", (), {"review": lambda self, fid, *, head_sha, pr_number, prompt=None: {
        "verdict": "APPROVED", "reviewer": "qa-judge", "defects": [], "review_content": "ok",
        "run_id": "qa-1", "usage": {"wall_time_seconds": 4.0, "turns": 2}}})()
    assert run.run(FID).outcome == "merge_decision"
    assert ctrl.get_telemetry(FID)["totals"]["wall_time_seconds"] == 4.0
    run._record_usage({"wall_time_seconds": 4.0, "turns": 2}, "review:qa-1", belt.FINAL_QA_KEY)  # a restart re-observing it
    assert ctrl.get_telemetry(FID)["events_count"] == 1
