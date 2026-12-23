"""#684: the belt stops on a repeated no-change failure that costs no budget, and at once on a usage limit."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "conformance"))

from claude_fake import FakeClaudeTransport  # noqa: E402
from belt_fakes import EV_FAILED_ATTEMPT, HEAD_2 # noqa: E402
from test_belt_claude import Rig, ScriptedClaude  # noqa: E402

OTHER = "b" * 40

# The final stream line of live run 3 (trimmed to the relevant keys).
RUN3_RESULT = {
    "type": "result", "subtype": "success", "is_error": True, "num_turns": 1, "total_cost_usd": 0,
    "terminal_reason": "api_error", "api_error_status": 429, "api_error_type": "rate_limit_error",
    "api_error_origin": "first_party", "api_error": "usage_limit_reached",
    "result": "You've hit your 5-hour limit · resets 8:30pm (Europe/Stockholm)",
    "session_id": "cd6d79c3-91eb-4f06-a24b-a8a9807cea75",  # g0:allow:secrets #684 recorded session uuid, not a credential
}


class HeadsRig(Rig):
    """Every worker completes but no PR exists (an infrastructure failure); HEAD follows ``heads``."""

    def __init__(self, tmp_path, heads, **kw) -> None:
        super().__init__(tmp_path, prs=[[]], **kw)
        self.heads = list(heads)

    def run_cmd(self, argv, cwd):
        if argv[:2] == ["git", "rev-parse"] and "--abbrev-ref" not in argv:
            head = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
            return 0, head + "\n"
        return super().run_cmd(argv, cwd)


def _ended_pid() -> int:
    """The id of a process that has really ended (a child, started and reaped): a fixed number may be in use."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=30)
    return child.pid


class LimitClaude(ScriptedClaude):
    def __call__(self) -> FakeClaudeTransport:
        class T(FakeClaudeTransport):
            pid = _ended_pid()  # its worker is gone by the time the next `apipe run` starts

            def launch(self, argv, cwd, env=None):
                super().launch(argv, cwd, env)
                self.init()
                self.queue.append({**RUN3_RESULT, "session_id": self.session_id})
                self.code = 1

        transport = T()
        self.transports.append(transport)
        return transport


def test_two_identical_no_change_failures_stop_after_the_second_attempt(tmp_path):
    rig = HeadsRig(tmp_path, [HEAD_2])
    res = rig.belt().run("feat")
    assert res.outcome == "decision" and res.exit_code == 1, res.render()
    assert res.decision.reason == "budget_exhausted"
    summary = res.decision.evidence["summary"]
    assert f"worker made no change since attempt 1 (same head {HEAD_2[:8]}, same failing checks)" in summary, summary
    assert "no open PR" in summary  # the worker output excerpt
    assert "read the worker output" in res.decision.needed and "will not help" in res.decision.needed
    assert rig.claude.launches == 2
    assert rig.events(EV_FAILED_ATTEMPT) == 2  # both attempts recorded as before


def test_a_different_head_between_no_change_failures_still_retries(tmp_path):
    rig = HeadsRig(tmp_path, [HEAD_2, OTHER, OTHER])
    res = rig.belt().run("feat")
    assert res.outcome == "decision", res.render()
    assert "no change since attempt 2" in res.decision.evidence["summary"], res.decision.evidence["summary"]
    assert rig.claude.launches == 3  # the changed head earned a retry; the repeat of it stopped


class NoResultThenDoneClaude(ScriptedClaude):
    """The first ``bad`` launches exit 0 without any result event; later ones complete."""

    def __init__(self, bad: int) -> None:
        super().__init__()
        self.bad = bad

    def __call__(self) -> FakeClaudeTransport:
        outer = self

        class T(FakeClaudeTransport):
            def launch(self, argv, cwd, env=None):
                super().launch(argv, cwd, env)
                if "qa-judge" not in " ".join(argv) and outer.bad > 0:
                    outer.bad -= 1
                    self.code = 0  # exited cleanly, nothing read
                else:
                    self.complete("implemented" if "qa-judge" not in " ".join(argv) else outer.qa[0])

        transport = T()
        self.transports.append(transport)
        return transport


def test_runs_without_a_final_result_never_count_toward_no_progress(tmp_path):
    rig = Rig(tmp_path)
    rig.claude = NoResultThenDoneClaude(bad=2)
    res = rig.belt().run("feat")
    assert res.outcome == "merge_decision", res.render()
    assert rig.events(EV_FAILED_ATTEMPT) == 2  # both recorded, neither stopped the belt


class LateResultTransport(FakeClaudeTransport):
    """The process has exited but its reader has not yet delivered the result line (the race)."""

    def __init__(self) -> None:
        super().__init__()
        self.late: list[dict] = []

    def wait_eof(self, timeout: float) -> bool:
        self.queue.extend(self.late)
        self.late = []
        return True


def test_a_result_line_arriving_after_the_exit_is_not_reported_unknown(tmp_path):
    from agentic_pipeline import claude_adapter as ca
    made = []

    def factory():
        t = LateResultTransport()
        made.append(t)
        return t

    adapter = ca.ClaudeAdapter(project_dir=tmp_path, transport_factory=factory, executable="claude")
    adapter.start({"feature_id": "f", "milestone_id": "M1"}, "backend-worker", "do it",
                  {"run_id": "r1", "lease_id": "l1", "head_sha": "a" * 40, "generation": 1})
    t = made[0]
    t.late = [{"type": "result", "subtype": "success", "is_error": False, "session_id": t.session_id,
               "result": "done", "permission_denials": []}]
    t.code = 0
    obs = adapter.observe("r1")
    assert obs["state"] == "completed", obs


def test_a_real_subprocess_transport_delivers_the_result_written_before_exit(tmp_path):
    import sys as _sys
    from agentic_pipeline import claude_adapter as ca
    line = ('{"type":"result","subtype":"success","is_error":false,"result":"ok","permission_denials":[]}')
    for _ in range(20):
        t = ca.SubprocessTransport()
        t.launch([_sys.executable, "-c", f"print({line!r})"], tmp_path)
        t._process.wait()  # exited; the reader thread may still be behind
        assert t.wait_eof(5.0)
        assert [e.get("type") for e in t.drain(10)] == ["result"]


def test_a_later_run_after_the_limit_reset_resumes_the_same_feature(tmp_path):
    rig = Rig(tmp_path)
    rig.claude = LimitClaude()
    first = rig.belt().run("feat")
    assert first.outcome == "decision" and rig.claude.launches == 1
    rig.claude = ScriptedClaude()  # the limit has reset: the next worker completes
    second = rig.belt().run("feat")
    assert second.outcome == "merge_decision", second.render()
    assert rig.claude.launches >= 2


def test_the_run3_usage_limit_stops_at_once_naming_the_limit(tmp_path):
    rig = Rig(tmp_path)
    rig.claude = LimitClaude()
    res = rig.belt().run("feat")
    assert res.outcome == "decision" and res.exit_code == 1, res.render()
    assert res.decision.reason == "budget_exhausted"
    summary = res.decision.evidence["summary"]
    assert "usage limit" in summary and "resets 8:30pm (Europe/Stockholm)" in summary, summary
    assert rig.claude.launches == 1
    assert rig.events(EV_FAILED_ATTEMPT) == 0
