"""#684: the belt stops on a repeated no-change failure that costs no budget, and at once on a usage limit."""
from __future__ import annotations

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


class LimitClaude(ScriptedClaude):
    def __call__(self) -> FakeClaudeTransport:
        class T(FakeClaudeTransport):
            def launch(self, argv, cwd):
                super().launch(argv, cwd)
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
