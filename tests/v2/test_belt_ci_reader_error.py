"""A CI reader that cannot work stops the belt instead of looking like pending CI (#744).

The real Belt, Controller and ``ci_verdict.verdict``; only GitHub reads and the model-backed ports are fakes.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agentic_pipeline import belt, ci_events, ci_verdict
from agentic_pipeline.mergeauth import SourceError
from belt_fakes import FakeTime
from test_belt_ci_events import FakeListen
from test_belt_real_e2e import FID, _rig

pytestmark = pytest.mark.real_spec_verification
TOKEN = "ghp_" + "A1b2C3d4" * 4
UNKNOWN_FLAG = f"gh api repos/o/r --paginate --slurp: unknown flag: --slurp ({TOKEN})"


def _raising(message):
    def read(*_args):
        raise SourceError(message)
    return read


class _Scripted:
    """The CI port: the real ``ci_verdict.verdict`` over a failing GitHub read, or a given state."""

    def __init__(self, monkeypatch, passing, script):
        self.monkeypatch, self.passing, self.script, self.observed = monkeypatch, passing, list(script), 0

    def observe(self, repo, pr_number):
        self.observed += 1
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if step == "passed":
            return self.passing.observe(repo, pr_number)
        if step == "pending":
            return {"state": "pending", "diagnostic": "unit: still running", "unrecognised_error": False}
        self.monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", _raising(step))
        return ci_verdict.verdict(repo, pr_number)


def _run(tmp_path, monkeypatch, script, reads=60):
    """A CI wait long enough for ``reads`` reads at ``POLL_SECONDS``."""
    time = FakeTime()
    _, ctrl, run = _rig(tmp_path, sleep=time.sleep, clock=time.clock,
                        ci_wait_seconds=(reads - 1) * belt.POLL_SECONDS)
    run.ci = _Scripted(monkeypatch, run.ci, script)
    reviews = []
    review = run.qa.review
    run.qa.review = lambda *a, **k: reviews.append(1) or review(*a, **k)
    return ctrl, run, run.run(FID), reviews


def test_the_real_verdict_flags_only_unrecognised_errors(monkeypatch):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", _raising(UNKNOWN_FLAG))
    broken = ci_verdict.verdict("o/r", 7)
    assert broken["state"] == "pending" and broken["unrecognised_error"] is True
    assert "unknown flag: --slurp" in broken["diagnostic"] and TOKEN not in broken["diagnostic"]
    for message, state in (("HTTP 503", "transient_error"), ("HTTP 401", "auth_error")):
        monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", _raising(message))
        receipt = ci_verdict.verdict("o/r", 7)
        assert receipt["state"] == state and receipt["unrecognised_error"] is False


@pytest.mark.parametrize("error", [UNKNOWN_FLAG, f"HTTP 401 bad credentials {TOKEN}"])
def test_three_unreadable_observations_stop_the_belt_with_the_diagnostic(tmp_path, monkeypatch, error):
    ctrl, run, result, reviews = _run(tmp_path, monkeypatch, [error], reads=400)
    assert result.outcome == "decision" and result.decision.reason == "owner_decision", result.render()
    assert run.ci.observed == belt.CI_READ_ERROR_LIMIT == 3
    evidence = result.decision.evidence
    expected = "unknown flag: --slurp" if error == UNKNOWN_FLAG else "HTTP 401"
    assert expected in evidence["diagnostic"] and expected in "\n".join(result.render())
    assert TOKEN not in "\n".join(result.render()) and TOKEN not in str(result.to_dict())
    assert reviews == [] and ctrl.get_feature(FID)["ci_state"] != "SUCCESS"


@pytest.mark.parametrize("reads", [9, 400], ids=["wait_240s", "wait_hours"])
@pytest.mark.parametrize("error", [UNKNOWN_FLAG, f"HTTP 401 bad credentials {TOKEN}"], ids=["unrecognised", "auth"])
def test_an_attached_listener_does_not_slow_the_reads_of_a_broken_reader(tmp_path, monkeypatch, error, reads):
    time = FakeTime()
    listen = FakeListen(SimpleNamespace(time=time))  # attached, no events
    _, _, run = _rig(tmp_path, sleep=time.sleep, clock=time.clock, listen=listen,
                     ci_wait_seconds=(reads - 1) * belt.POLL_SECONDS)
    run.ci = _Scripted(monkeypatch, run.ci, [error])
    result = run.run(FID)
    assert result.decision is not None and result.decision.evidence["stop"] == "ci_unreadable", result.render()
    assert run.ci.observed == belt.CI_READ_ERROR_LIMIT and len(listen.starts) == 1 and listen.open == 0
    assert time.now == ci_events.TICK_SECONDS + 2 * belt.POLL_SECONDS  # attach, then two pauses


def test_two_errors_then_passed_ci_go_on_to_qa(tmp_path, monkeypatch):
    _, run, result, reviews = _run(tmp_path, monkeypatch, [UNKNOWN_FLAG, UNKNOWN_FLAG, "passed"], reads=10)
    assert result.outcome == "merge_decision" and reviews == [1], result.render()
    assert run.ci.observed >= 3  # both errors, then the passed reads the admission and QA request need


@pytest.mark.parametrize("between", ["pending", "HTTP 503 unavailable"])
def test_another_observation_resets_the_count_and_waits(tmp_path, monkeypatch, between):
    script = [UNKNOWN_FLAG, UNKNOWN_FLAG, between, UNKNOWN_FLAG, UNKNOWN_FLAG, between]
    _, run, result, reviews = _run(tmp_path, monkeypatch, script, reads=6)
    assert result.outcome == "waiting" and reviews == [] and run.ci.observed == 6, result.render()
    expected = "unit: still running" if between == "pending" else "HTTP 503"
    assert "last diagnostic: " in result.waiting_on and expected in result.waiting_on
    assert TOKEN not in result.waiting_on


@pytest.mark.parametrize("step", ["pending", "HTTP 503 unavailable"])
def test_transient_errors_and_real_pending_wait_as_before(tmp_path, monkeypatch, step):
    _, run, result, reviews = _run(tmp_path, monkeypatch, [step], reads=5)
    assert result.outcome == "waiting" and result.exit_code == 3 and run.ci.observed == 5 and reviews == []


_GET = 'gh pr view 7: Post "https://api.github.com/graphql": '
OUTAGE = [_GET + "unexpected EOF",
          "gh pr view 7: error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com",
          _GET + "dial tcp 140.82.121.6:443: connect: network is unreachable",
          _GET + "dial tcp 140.82.121.6:443: connect: no route to host",
          _GET + "EOF"]


def test_ten_network_errors_then_green_ci_go_on_to_qa(tmp_path, monkeypatch):
    script = OUTAGE * 2 + ["passed"]
    ctrl, run, result, reviews = _run(tmp_path, monkeypatch, script, reads=20)
    assert result.outcome == "merge_decision" and reviews == [1], result.render()
    assert run.ci.observed > 10


def test_an_outage_that_never_ends_stops_at_the_wait_limit_with_the_last_error(tmp_path, monkeypatch):
    script = [OUTAGE[0]] * 11 + [OUTAGE[3]]
    ctrl, run, result, reviews = _run(tmp_path, monkeypatch, script, reads=12)
    assert result.outcome == "waiting" and result.exit_code == 3, result.render()
    assert run.ci.observed == 12 and reviews == []
    assert "last diagnostic: " in result.waiting_on and "no route to host" in result.waiting_on
    assert "unexpected EOF" not in result.waiting_on
    assert ctrl.get_feature(FID)["ci_state"] not in ("SUCCESS", "FAILED")  # unreadable is neither
