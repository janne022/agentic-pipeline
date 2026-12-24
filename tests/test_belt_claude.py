"""`apipe run --harness claude` (issue #644): the belt driven through ``ADAPTERS["claude"]``.

Offline: the conformance fake ``claude`` transport, fake git/gh/CI/merge runners and the
``FakeController`` of ``belt_fakes`` (which binds every call to the real Controller API).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "conformance"))

from claude_fake import FakeClaude, FakeClaudeTransport  # noqa: E402
from belt_fakes import EV_FAILED_ATTEMPT, HEAD_2, FakeController, FakeTime  # noqa: E402

from agentic_pipeline import belt, belt_claude, testing_contracts  # noqa: E402

BRANCH = "claude/feature"
APPROVE = f"Looks right.\nVERDICT: APPROVE\nHEAD: {HEAD_2}"


class ScriptedClaude(FakeClaude):
    """Fake ``claude``: every launch finishes at once, with the next scripted text of its role."""

    def __init__(self, worker: list[str] | None = None, qa: list[str] | None = None) -> None:
        super().__init__()
        self.worker, self.qa = list(worker or ["implemented"]), list(qa or [APPROVE])
        self.roles: list[str] = []
        self.qa_fails = False

    def __call__(self) -> FakeClaudeTransport:
        outer = self

        class T(FakeClaudeTransport):
            def launch(self, argv, cwd, env=None):
                super().launch(argv, cwd, env)
                is_qa = "qa-judge" in " ".join(argv)
                outer.roles.append("qa" if is_qa else "worker")
                queue = outer.qa if is_qa else outer.worker
                if is_qa and outer.qa_fails:
                    self.fail()
                else:
                    self.complete(queue.pop(0) if len(queue) > 1 else queue[0])

        transport = T()
        self.transports.append(transport)
        return transport


def map_cases(ctrl, project: Path) -> None:
    """Give every milestone a case id that maps to a real test file in the project (#656)."""
    (project / "belt_cases").mkdir(exist_ok=True)
    (project / "belt_cases" / "test_cases.py").write_text("def test_case():\n    pass\n")
    for m in ctrl.feature["milestones"]:
        m["case_ids"] = ["belt_cases.test_cases::test_case"]


class Rig:
    def __init__(self, tmp_path: Path, *, worker=None, qa=None, prs=None, ci=None, **ctrl_kw) -> None:
        self.tmp_path = tmp_path
        self.ctrl = FakeController(**ctrl_kw)
        map_cases(self.ctrl, tmp_path)
        self.claude = ScriptedClaude(worker, qa)
        self.prs = list(prs if prs is not None else [[{"number": 7, "headRefOid": HEAD_2}]])
        self.ci_states = list(ci or ["passed"])
        self.git_calls: list[list[str]] = []
        self.merge_calls: list[tuple] = []
        self.time = FakeTime()
        self.sleeps = self.time.sleeps
        self.head = lambda: HEAD_2  # the worktree and PR head
        self.pushed = True  # the remote-tracking ref of the branch is at the head
        self.gh_down = 0  # this many `gh pr list` calls fail; -1: all of them

    def run_cmd(self, argv, cwd):
        self.git_calls.append(list(argv))
        if argv[:2] == ["git", "rev-parse"] and argv[-1].startswith("refs/remotes/"):
            assert argv[-1] == f"refs/remotes/origin/{BRANCH}"
            return (0, self.head() + "\n") if self.pushed else (1, "")
        if argv[:2] == ["git", "rev-parse"]:
            return 0, (BRANCH if "--abbrev-ref" in argv else self.head()) + "\n"
        if argv[:3] == ["gh", "pr", "list"]:
            if self.gh_down:
                self.gh_down -= self.gh_down > 0
                return 1, ""
            rows = self.prs.pop(0) if len(self.prs) > 1 else self.prs[0]
            return 0, json.dumps([{**row, "headRefOid": self.head()} if row["headRefOid"] == HEAD_2 else row
                                  for row in rows])
        raise AssertionError(f"unexpected command {argv}")

    def ci_observe(self, repo, number):
        state = self.ci_states.pop(0) if len(self.ci_states) > 1 else self.ci_states[0]
        failed = [{"name": "unit", "conclusion": "failure", "url": "https://ci/unit/1"}] if state == "failed" else []
        return {"state": state, "head": self.head(), "required_failures": failed}

    def merge_decide(self, repo, number, **kw):
        self.merge_calls.append((repo, number, kw))
        return {"pr": number, "repo": repo, "head_sha": HEAD_2, "decision": "mergeable", "conditions": []}

    def ports(self) -> belt.Ports:
        return belt_claude.claude_ports(
            self.tmp_path, transport_factory=self.claude, run=self.run_cmd, ci_observe=self.ci_observe,
            merge_decide=self.merge_decide, repo="owner/repo", sleep=self.sleeps.append, exit_wait=2.0)

    def belt(self, ports: belt.Ports | None = None) -> belt.Belt:
        p = ports or self.ports()
        return belt.Belt(
            self.ctrl, p.implementer, p.verifier, p.ci, p.qa, p.merge, harness="claude", project=self.tmp_path,
            state_dir=self.tmp_path / "state", sleep=self.time.sleep, clock=self.time.clock,
            preflight=lambda *_: {"missing": [], "misconfigured": [], "unknown": []},
            strategy=lambda root, milestone, *a, **k: ({"milestone": milestone, "checks": [
                {"layer": "unit", "command_argv": ["pytest", "-q"], "environment": "local",
                 "case_ids": [f"{milestone};case"]}]}, {}),
            worker_wait_seconds=60, ci_wait_seconds=60, descends=lambda *_: True, at_head=lambda *_: True)

    def events(self, name: str) -> int:
        return sum(1 for e in self.ctrl.journal if e["event_type"] == name)


# -- registration and CLI -------------------------------------------------------

def test_claude_is_registered_and_harness_neutral_belt_only_imports_it():
    assert belt.ADAPTERS["claude"] is belt_claude.claude_ports


def test_cli_run_with_claude_no_longer_reports_adapter_unavailable(tmp_path, capsys, monkeypatch):
    from agentic_pipeline import cli
    ctrl = FakeController()
    ctrl.feature["canonical_worktree"] = str(tmp_path)
    monkeypatch.setattr(belt, "Controller", lambda db, **kw: ctrl)
    monkeypatch.setattr(belt, "check_gh", lambda: None)  # no real gh
    monkeypatch.setattr(belt, "check_claude", lambda: None)  # no real claude
    monkeypatch.setattr(belt, "make_supervisor", lambda: type("S", (), {
        "available": True, "close": lambda self: None, "capabilities": lambda self: {}})())
    code = cli.main(["run", "--feature", "feat", "--harness", "claude", "--db", str(tmp_path / "c.db"),
                     "--project", str(tmp_path)])
    err = capsys.readouterr().err
    assert "harness_adapter_unavailable" not in err
    assert code == 2 and "agent_role_preflight_failed" in err  # an empty project has no roles: the preflight is next


# -- end to end ----------------------------------------------------------------

def test_end_to_end_ready_feature_to_merge_decision(tmp_path):
    rig = Rig(tmp_path)
    res = rig.belt().run("feat")
    assert res.outcome == "merge_decision" and res.exit_code == 0
    assert res.merge_verdict["decision"] == "mergeable"
    assert rig.merge_calls[0][:2] == ("owner/repo", 7)
    assert rig.claude.roles == ["worker", "worker", "qa"]
    qa_argv = rig.claude.transports[-1].argv
    assert qa_argv[qa_argv.index("--disallowedTools") + 1].split(",")[:2] == ["Bash", "Edit"]  # read-only
    assert rig.ctrl.feature["feature_state"] == "QA_APPROVED"
    verify = [kw for n, kw in rig.ctrl.calls if n == "run_independent_milestone_verification"]
    assert verify[0]["command_argv"][-2:] == ["-q", "belt_cases/test_cases.py::test_case"] and verify[0]["command_argv"][:3] == ["env", f"PYTHONPATH={testing_contracts.CASE_PLUGIN_DIR}", "uv"] and verify[0]["command_argv"][4:6] == ["--project", str(tmp_path)] and verify[0]["layer"] == "unit"


def test_completed_worker_without_pr_is_a_failed_attempt_not_verification(tmp_path):
    rig = Rig(tmp_path, prs=[[], [], [], [{"number": 7, "headRefOid": HEAD_2}]])  # every read of one lookup
    res = rig.belt().run("feat")
    assert res.outcome == "merge_decision"
    assert rig.events(EV_FAILED_ATTEMPT) == 1
    failed = [kw for n, kw in rig.ctrl.calls if n == "record_failed_attempt"][0]
    assert failed["infrastructure_error"] is True and "no open PR" in failed["output"]
    names = [n for n, _ in rig.ctrl.calls]
    assert names.index("record_failed_attempt") < names.index("request_milestone_verification")


def test_qa_report_without_verdict_is_not_an_approval(tmp_path):
    rig = Rig(tmp_path, qa=["I looked at it.", APPROVE])
    res = rig.belt().run("feat")
    reviews = [kw for n, kw in rig.ctrl.calls if n == "record_review_verdict"]
    assert reviews[0]["verdict"] == "DEFECTS_FOUND"
    assert "no usable VERDICT" in reviews[0]["defects"][0]
    # recorded: no second reviewer is asked for the same head, and the repair worker that pushes nothing stops the run
    assert res.outcome == "decision" and len(reviews) == 1 and rig.merge_calls == []


def test_qa_head_mismatch_is_not_an_approval(tmp_path):
    rig = Rig(tmp_path, qa=["VERDICT: APPROVE\nHEAD: " + "3" * 40, APPROVE])
    rig.belt().run("feat")
    reviews = [kw for n, kw in rig.ctrl.calls if n == "record_review_verdict"]
    assert reviews[0]["verdict"] == "DEFECTS_FOUND" and "not the requested head" in reviews[0]["defects"][0]


def _role_template_block(head: str) -> str:
    """The fenced report block of the real qa-judge role file, with APPROVE and the head filled in."""
    role = Path(belt_claude.__file__).parent / "agent_roles_data" / "qa-judge.md"
    text = role.read_text(encoding="utf-8")
    block = text.split("```")[1].removeprefix("\n")
    assert block.startswith("VERDICT:")
    return block.replace("APPROVE | REQUEST_CHANGES | CANNOT_JUDGE", "APPROVE").replace("<sha you judged>", head)


def test_report_following_only_the_fenced_role_template_is_not_an_approval():
    fenced = "```\n" + _role_template_block(HEAD_2) + "```"
    r = belt_claude.parse_review(fenced, HEAD_2)
    assert r["verdict"] == "DEFECTS_FOUND"
    assert "no usable VERDICT" in r["defects"][0]


def test_qa_prompt_demands_unfenced_verdict_lines(tmp_path):
    rig = Rig(tmp_path)
    rig.belt().run("feat")
    qa_argv = [" ".join(t.argv) for t in rig.claude.transports if "qa-judge" in " ".join(t.argv)]
    assert qa_argv
    for phrase in ("final two lines of your final message", "VERDICT: APPROVE", "VERDICT: REQUEST_CHANGES",
                   f"HEAD: {HEAD_2}", "outside any code fence", "overrides the fenced report template"):
        assert phrase in qa_argv[0]


def test_report_following_the_prompt_is_approved():
    report = ("```\n" + _role_template_block(HEAD_2) + "```\n\n"
              "```json findings\n[]\n```\n\n"
              f"VERDICT: APPROVE\nHEAD: {HEAD_2}")
    assert belt_claude.parse_review(report, HEAD_2)["verdict"] == "APPROVED"


_PLAIN_APPROVE = f"VERDICT: APPROVE\nHEAD: {HEAD_2}"
_DISAGREES = "fenced VERDICT/HEAD disagrees with the plain"


def _assert_fence_disagrees(report: str) -> None:
    r = belt_claude.parse_review(report, HEAD_2)
    assert r["verdict"] == "DEFECTS_FOUND"
    assert _DISAGREES in r["defects"][0]


def _assert_approved(report: str, head: str = HEAD_2) -> None:
    r = belt_claude.parse_review(report, head)
    assert r["verdict"] == "APPROVED" and not r["defects"]


def test_fenced_request_changes_with_plain_approve_is_not_approved():
    _assert_fence_disagrees(f"```\nVERDICT: REQUEST_CHANGES\nHEAD: {HEAD_2}\n```\n\n{_PLAIN_APPROVE}")


def test_fenced_head_different_from_plain_head_is_not_approved():
    _assert_fence_disagrees(f"```\nVERDICT: APPROVE\nHEAD: {'3' * 40}\n```\n\n{_PLAIN_APPROVE}")


def test_unfilled_fenced_template_with_plain_approve_is_approved():
    role = Path(belt_claude.__file__).parent / "agent_roles_data" / "qa-judge.md"
    block = role.read_text(encoding="utf-8").split("```")[1]
    assert "APPROVE | REQUEST_CHANGES | CANNOT_JUDGE" in block and "<sha you judged>" in block
    _assert_approved(f"```{block}```\n```\nHEAD: <40-hex sha>\n```\n\n{_PLAIN_APPROVE}")


def test_fenced_placeholder_does_not_mask_a_filled_disagreement():
    placeholders = "VERDICT: APPROVE | REQUEST_CHANGES | CANNOT_JUDGE\nHEAD: <sha you judged>\n"
    for filled in ("VERDICT: REQUEST_CHANGES", f"HEAD: {'3' * 40}"):
        _assert_fence_disagrees(f"```\n{placeholders}{filled}\n```\n\n{_PLAIN_APPROVE}")


def test_tilde_fenced_disagreement_is_not_approved():
    _assert_fence_disagrees(f"~~~\nVERDICT: REQUEST_CHANGES\n~~~\n\n{_PLAIN_APPROVE}")


def test_unclosed_fence_disagreement_is_not_approved():
    _assert_fence_disagrees(f"{_PLAIN_APPROVE}\n\n```\nVERDICT: REQUEST_CHANGES")


def test_fenced_non_strict_value_is_not_approved():
    for line in ("verdict: approve", "VERDICT: APPROVE with caveats", "- VERDICT: APPROVE",
                 f"HEAD: {HEAD_2[:12]}", "- HEAD: confirmed with gh run view"):
        _assert_fence_disagrees(f"```\n{line}\n```\n\n{_PLAIN_APPROVE}")


def test_fenced_cannot_judge_with_plain_approve_is_not_approved():
    _assert_fence_disagrees(f"```\nVERDICT: CANNOT_JUDGE\n```\n\n{_PLAIN_APPROVE}")


def test_fenced_bracketed_sha_is_not_a_placeholder():
    for line in (f"HEAD: <{HEAD_2}>", "HEAD: <sha>", "VERDICT: <APPROVE>"):
        _assert_fence_disagrees(f"```\n{line}\n```\n\n{_PLAIN_APPROVE}")


def test_crlf_report_following_the_prompt_is_approved():
    report = "```\n" + _role_template_block(HEAD_2) + "```\n\n```json findings\n[]\n```\n\n" + _PLAIN_APPROVE
    _assert_approved(report.replace("\n", "\r\n"))


def test_plain_request_changes_with_fenced_disagreement_keeps_requested_changes_text():
    report = f"```\nVERDICT: APPROVE\n```\n\nVERDICT: REQUEST_CHANGES\nHEAD: {HEAD_2}"
    r = belt_claude.parse_review(report, HEAD_2)
    assert r["verdict"] == "DEFECTS_FOUND"
    assert r["defects"][0].startswith("qa-judge requested changes:") and _DISAGREES not in r["defects"][0]


def test_indented_fenced_approve_with_plain_approve_is_approved():
    head = "abcdef0123" * 4
    _assert_approved(f"```\n    VERDICT: APPROVE\n    HEAD: {head.upper()}\n```\n\n"
                     f"VERDICT: APPROVE\nHEAD: {head}", head)


@pytest.mark.parametrize("opener,inner,closer", [
    ("~~~", "```", "~~~"),
    ("```", "~~~", "```"),
    ("````", "```", "````"),
    ("```", "```python", "```"),
    ("``` inline ```\n```", "", "```"),
])
def test_report_that_is_only_a_markdown_fenced_block_is_not_approved(opener, inner, closer):
    report = f"{opener}\n{inner}\n{_PLAIN_APPROVE}\n{inner.removesuffix('python')}\n{closer}"
    r = belt_claude.parse_review(report, HEAD_2)
    assert r["verdict"] == "DEFECTS_FOUND"
    assert "no usable VERDICT" in r["defects"][0]


@pytest.mark.parametrize("report", [
    f"```\n\t```\n{_PLAIN_APPROVE}\n```",  # a tab is four columns: neither closes
    f"\t```\n```\n{_PLAIN_APPROVE}\n```",  # nor opens
    f"```\n \t```\n{_PLAIN_APPROVE}\n```",
    f"```\nx\f```\n{_PLAIN_APPROVE}\n```",  # form feed and U+2028 do not end a Markdown line
    f"```\nx\u2028```\n{_PLAIN_APPROVE}\n```",
])
def test_report_fenced_around_a_false_delimiter_is_not_approved(report):
    r = belt_claude.parse_review(report, HEAD_2)
    assert r["verdict"] == "DEFECTS_FOUND"
    assert "no usable VERDICT" in r["defects"][0]


def test_plain_approve_after_a_nested_fence_block_is_approved():
    _assert_approved(f"~~~\n```\nls\n```\n~~~\n````\n```\n````\n``` inline ```\n```\n```\n\n{_PLAIN_APPROVE}")


def test_ci_failure_returns_the_work_to_the_implementer(tmp_path):
    rig = Rig(tmp_path, ci=["failed", "passed"], qa=[APPROVE.replace(HEAD_2, "3" * 40)])
    rig.head = lambda: "3" * 40 if rig.claude.roles.count("worker") >= 3 else HEAD_2  # the fix worker pushes
    res = rig.belt().run("feat")
    assert res.outcome == "merge_decision"
    assert rig.claude.roles.count("worker") == 3


# -- implementer ---------------------------------------------------------------

def _start(rig: Rig, ports: belt.Ports) -> dict:
    task = {"run_id": "r1", "milestone_id": "M1", "feature_id": "feat", "lease_id": "lease-1"}
    return ports.implementer.start(task, "backend-worker", "do it", {"surfaces": ["api"]})


def test_implementer_waits_for_process_exit_before_reading_git(tmp_path):
    rig = Rig(tmp_path)
    ports = rig.ports()
    run = _start(rig, ports)
    transport = rig.claude.last
    transport.code = None  # result seen, process still alive (#643)
    rig.sleeps.clear()
    ports.implementer.sleep = lambda s: (rig.sleeps.append(s), setattr(transport, "code", 0))[0]
    assert rig.git_calls == []
    obs = ports.implementer.observe(run)
    assert obs["state"] == "completed" and obs["head_sha"] == HEAD_2 and obs["pr_number"] == 7
    assert rig.sleeps  # it waited


def test_implementer_that_never_exits_fails_closed_without_reading_git(tmp_path):
    rig = Rig(tmp_path)
    ports = rig.ports()
    run = _start(rig, ports)
    rig.claude.last.code = None
    t = [0.0]
    ports.implementer.clock = lambda: t[0]
    ports.implementer.sleep = lambda s: t.__setitem__(0, t[0] + 1.0)
    obs = ports.implementer.observe(run)
    assert obs["state"] == "failed" and obs["infrastructure_error"] is True
    assert "did not exit" in obs["output"] and rig.git_calls == []


def test_implementer_pr_head_differing_from_worktree_head_fails(tmp_path):
    rig = Rig(tmp_path, prs=[[{"number": 7, "headRefOid": "4" * 40}]])
    rig.pushed = False
    ports = rig.ports()
    obs = ports.implementer.observe(_start(rig, ports))
    assert obs["state"] == "failed" and "not pushed" in obs["output"]


# -- the PR lookup after the worker ended (#792) --------------------------------

PR = [{"number": 7, "headRefOid": HEAD_2}]


def _lookups(rig: Rig) -> int:
    return sum(1 for c in rig.git_calls if c[:3] == ["gh", "pr", "list"])


@pytest.mark.parametrize("first", ["gh_fails", "nothing_found", "head_behind"])
def test_the_pr_lookup_is_repeated_before_it_is_believed(tmp_path, first):
    stale = {"nothing_found": [], "head_behind": [{"number": 7, "headRefOid": "4" * 40}]}
    rig = Rig(tmp_path, prs=[stale[first], PR] if first in stale else [PR])
    rig.gh_down = 2 if first == "gh_fails" else 0
    ports = rig.ports()
    obs = ports.implementer.observe(_start(rig, ports))
    assert obs["state"] == "completed" and obs["pr_number"] == 7 and obs["head_sha"] == HEAD_2
    assert _lookups(rig) == (3 if first == "gh_fails" else 2)


@pytest.mark.parametrize("why, said, missing", [
    ("gh_fails", "failed 3 times", False), ("nothing_found", "no open PR", True),
    ("head_behind", "does not show the pushed commit", False)])
def test_a_lookup_that_keeps_failing_reports_the_pushed_commit(tmp_path, why, said, missing):
    rig = Rig(tmp_path, prs=[[] if why == "nothing_found" else
                             [{"number": 7, "headRefOid": "4" * 40}] if why == "head_behind" else PR])
    rig.gh_down = -1 if why == "gh_fails" else 0
    ports = rig.ports()
    obs = ports.implementer.observe(_start(rig, ports))
    assert obs["state"] == "failed" and said in obs["output"], obs
    assert (obs["pushed_head"], obs["pr_branch"], obs["pr_missing"]) == (HEAD_2, BRANCH, missing)
    assert _lookups(rig) == belt_claude.GH_READS


@pytest.mark.parametrize("rows", [[], [{"number": 7, "headRefOid": "4" * 40}], [{"number": 7, "headRefOid": ""}]],
                         ids=["none", "other_head", "no_head"])
def test_a_commit_that_was_not_pushed_is_never_offered(tmp_path, rows):
    rig = Rig(tmp_path, prs=[rows])
    rig.pushed = False
    ports = rig.ports()
    obs = ports.implementer.observe(_start(rig, ports))
    assert obs["state"] == "failed" and "pushed_head" not in obs
    assert ports.implementer.find_pr(BRANCH, HEAD_2)[0] is None


def _no_verdict_on_github(rig: Rig) -> list[str]:
    return [n for n, _ in rig.ctrl.calls if n in ("request_final_qa", "record_review_verdict")]


@pytest.mark.parametrize("why", ["gh_fails", "head_behind"])
def test_the_belt_goes_on_from_the_pushed_commit_and_confirms_the_pr_before_ci(tmp_path, why):
    new = "3" * 40
    rig = Rig(tmp_path, prs=[PR if why == "gh_fails" else [{"number": 7, "headRefOid": "4" * 40}]],
              qa=[APPROVE.replace(HEAD_2, new)])
    rig.head = lambda: str(1 + max(1, rig.claude.roles.count("worker"))) * 40  # each worker pushes a commit
    rig.gh_down = -1 if why == "gh_fails" else 0
    ci_reads: list[int] = []
    observe = rig.ci_observe
    rig.ci_observe = lambda repo, number: (ci_reads.append(number), observe(repo, number))[1]
    res = rig.belt().run("feat")
    assert new[:12] in str(res.to_dict()) and "not confirmed" in str(res.to_dict()), res.render()
    assert res.exit_code == (3 if why == "gh_fails" else 1)
    assert rig.claude.roles == ["worker", "worker"] and not rig.events(EV_FAILED_ATTEMPT)
    assert not ci_reads and not _no_verdict_on_github(rig) and not rig.merge_calls

    rig.gh_down, rig.prs = 0, [PR]
    assert rig.belt().run("feat").outcome == "merge_decision"
    assert rig.claude.roles.count("worker") == 2 and ci_reads == [7]


def test_the_pr_confirmed_later_must_be_the_features_pr(tmp_path):
    rig = Rig(tmp_path, ci=["failed", "passed"])
    rig.head = lambda: "3" * 40 if rig.claude.roles.count("worker") >= 3 else HEAD_2

    def lose(repo, number):  # after the first CI read, gh stops answering
        rig.gh_down = -1
        return Rig.ci_observe(rig, repo, number)

    rig.ci_observe = lose
    res = rig.belt().run("feat")
    assert res.outcome == "waiting" and ("3" * 12) in res.waiting_on, res.render()
    rig.gh_down, rig.prs = 0, [[{"number": 9, "headRefOid": "3" * 40}]]
    res = rig.belt().run("feat")
    assert res.outcome == "decision" and "the feature's PR is #7" in res.decision.evidence["summary"], res.render()


def test_implementer_failed_run_maps_to_failed(tmp_path):
    rig = Rig(tmp_path)
    ports = rig.ports()
    run = _start(rig, ports)
    rig.claude.last.queue = []
    rig.claude.last.code = None
    rig.claude.last.fail()
    obs = ports.implementer.observe(run)
    assert obs["state"] == "failed" and rig.git_calls == []


def test_implementer_start_refusal_is_a_failed_run(tmp_path):
    rig = Rig(tmp_path)
    ports = rig.ports()
    run = ports.implementer.start({"run_id": "r1", "milestone_id": "M1", "feature_id": "feat"}, "no-such-role",
                                  "do it", {})
    obs = ports.implementer.observe(run)
    assert obs["state"] == "failed" and obs["infrastructure_error"] is True and "did not start" in obs["output"]


def test_implementer_ownership_carries_the_worktree(tmp_path):
    rig = Rig(tmp_path)
    ports = rig.ports()
    seen: list[dict] = []
    real = ports.implementer.adapter.start
    ports.implementer.adapter.start = lambda task, role, ctx, owner: (seen.append(dict(owner)), real(task, role, ctx, owner))[1]
    _start(rig, ports)
    assert seen and seen[0]["worktree"] == str(tmp_path)


def test_implementer_start_is_idempotent_per_run_id(tmp_path):
    rig = Rig(tmp_path)
    ports = rig.ports()
    _start(rig, ports)
    _start(rig, ports)
    assert rig.claude.launches == 1


# -- qa, merge, verifier -------------------------------------------------------

@pytest.mark.parametrize("text,verdict", [
    (APPROVE, "APPROVED"),
    (f"VERDICT: REQUEST_CHANGES\nHEAD: {HEAD_2}", "DEFECTS_FOUND"),
    ("", "DEFECTS_FOUND"),
    (f"VERDICT: APPROVE\nVERDICT: REQUEST_CHANGES\nHEAD: {HEAD_2}", "DEFECTS_FOUND"),
    ("VERDICT: MAYBE\nHEAD: " + HEAD_2, "DEFECTS_FOUND"),
    ("VERDICT: APPROVE", "DEFECTS_FOUND"),
])
def test_parse_review(text, verdict):
    r = belt_claude.parse_review(text, HEAD_2)
    assert r["verdict"] == verdict
    assert bool(r["defects"]) == (verdict != "APPROVED")


@pytest.mark.parametrize("text,reason", [
    (f"```\nVERDICT: APPROVE\nHEAD: {HEAD_2}\n```", "no usable VERDICT line"),
    (f"~~~\nVERDICT: APPROVE\n~~~\nHEAD: {HEAD_2}", "no usable VERDICT line"),
    (f"verdict: approve\nHEAD: {HEAD_2}", "malformed VERDICT/HEAD line"),
    (f"VERDICT: APPROVE with caveats\nHEAD: {HEAD_2}", "malformed VERDICT/HEAD line"),
    (f"VERDICT: APPROVE-ish\nHEAD: {HEAD_2}", "malformed VERDICT/HEAD line"),
    (f"VERDICT: APPROVE\n```\nHEAD: {HEAD_2}\n```", "is not the requested head"),
    (f"VERDICT: APPROVE\nHEAD: {HEAD_2} extra", "malformed VERDICT/HEAD line"),
    (f"VERDICT: APPROVE\nHEAD: {HEAD_2[:12]}", "malformed VERDICT/HEAD line"),
    (f"VERDICT: APPROVE\nHEAD: {HEAD_2}\nVERDICT: request_changes", "malformed VERDICT/HEAD line"),
    (f"VERDICT: APPROVE\nHEAD: {HEAD_2}\nVERDICT: REQUEST_CHANGES because x", "malformed VERDICT/HEAD line"),
    (f"VERDICT: APPROVE\nHEAD: {HEAD_2}\nHEAD: abc", "malformed VERDICT/HEAD line"),
])
def test_parse_review_strict_rejections_name_the_reason(text, reason):
    r = belt_claude.parse_review(text, HEAD_2)
    assert r["verdict"] == "DEFECTS_FOUND"
    assert reason in r["defects"][0]


def test_parse_review_prose_mentioning_verdict_still_approves():
    r = belt_claude.parse_review(f"The verdict is below.\nHead of line fine.\nVERDICT: APPROVE\nHEAD: {HEAD_2}", HEAD_2)
    assert r["verdict"] == "APPROVED" and not r["defects"]


def test_qa_run_that_fails_is_a_non_approval(tmp_path):
    rig = Rig(tmp_path)
    ports = rig.ports()
    rig.claude.qa_fails = True
    r = ports.qa.review("feat", head_sha=HEAD_2, pr_number=7)
    assert r["verdict"] == "DEFECTS_FOUND" and "not an approval" in r["defects"][0]


def test_merge_is_read_only_and_flags_a_moved_head(tmp_path):
    rig = Rig(tmp_path)
    ports = rig.ports()
    assert ports.merge.decide(7, HEAD_2)["decision"] == "mergeable"
    moved = ports.merge.decide(7, "5" * 40)
    assert moved["decision"] != "mergeable" and moved["conditions"][-1]["met"] is False


def test_verifier_plan_covers_every_check_and_empty_strategy_gives_empty_argv(tmp_path):
    v = belt_claude.ClaudeVerifier()
    m = {"id": "M1", "case_ids": ["M1;e", "M1;d"]}  # the milestone's own cases run in the check of their layer (#676)
    feature = {"canonical_worktree": str(tmp_path), "contract": {"coverage": [
        {"requirement_id": "R", "case_ids": ["M1;e"], "layer": "unit"},
        {"requirement_id": "R", "case_ids": ["M1;d"], "layer": "integration"}]}}
    one = {"layer": "integration", "command_argv": ["pytest", "x"], "environment": "served", "case_ids": ["M1;x"]}
    single = v.plan(feature, {**m, "case_ids": ["M1;d"]}, {"checks": [one]})
    assert single["case_ids"] == ["M1;d"] and single["layer"] == "integration" and single["environment"] == "served"
    assert single["command_argv"][-2:] == ["--case", "M1;d"] and "x" not in single["command_argv"]
    two = {"layer": "unit", "command_argv": ["pytest", "y"], "environment": "local", "case_ids": ["M1;z"]}
    plan = v.plan(feature, m, {"checks": [two, one]})
    assert plan["command_argv"][1:3] == ["-m", "agentic_pipeline.verify_sequence"]
    argvs = json.loads(plan["command_argv"][3])
    assert [a[-2:] for a in argvs] == [["--case", "M1;e"], ["--case", "M1;d"]]
    assert plan["case_ids"] == ["M1;e", "M1;d"] and plan["layer"] == "unit"
    assert v.diagnose({"checks": [two, one]}, 101) == {"layer": "integration", "failing_ids": ["M1;d"]}
    assert v.diagnose({"checks": [two, one]}, 1) is None and v.diagnose({"checks": [one]}, 100) is None
    assert v.plan({}, m, {})["command_argv"] == []
    with pytest.raises(testing_contracts.ContractError) as bare:  # a check no case reaches never runs a default
        belt_claude.ClaudeVerifier().plan({}, {"id": "M1"}, {"checks": [
            {**one, "command_argv": testing_contracts.default_layer_argv("integration")}]})
    assert bare.value.code == "layer_without_cases"


def test_belt_files_the_failing_layer_with_its_ids(tmp_path):
    from belt_fakes import FakeController
    from test_belt_run import Rig
    from agentic_pipeline import belt

    class Failing(FakeController):
        failed = False

        def run_independent_milestone_verification(self, feature_id, milestone_id, **kw):
            if not self.failed:
                self.failed = True
                err = belt.ControllerError("verification_command_failed", "$.exit_code", "exit_code == 0", 101)
                err.exit_code = 101
                raise err
            return super().run_independent_milestone_verification(feature_id, milestone_id, **kw)

    rig = Rig(tmp_path)
    rig.ctrl = Failing()
    map_cases(rig.ctrl, tmp_path)
    for m in rig.ctrl.feature["milestones"]:
        m["case_ids"] = [*m["case_ids"], "M1;i"]  # the integration layer needs a case of its own (#676)
    rig.ctrl.feature["contract"] = {"coverage": [{"requirement_id": "R", "case_ids": ["M1;i"], "layer": "integration"}]}
    rig.verifier = belt_claude.ClaudeVerifier(tmp_path)
    checks = [{"layer": "unit", "command_argv": ["a"], "environment": "e", "case_ids": ["M1;u"]},
              {"layer": "integration", "command_argv": ["b"], "environment": "e", "case_ids": ["M1;i"]}]
    rig.strategy = lambda *a, **k: ({"checks": checks}, {})
    rig.run()
    filed = [kw for n, kw in rig.ctrl.calls if n == "record_failed_attempt"][0]
    assert filed["failing_ids"] == ["M1;i"] and "integration" in filed["output"]


def test_unmappable_milestone_case_refuses_before_any_verification_runs(tmp_path):
    rig = Rig(tmp_path)
    rig.ctrl.feature["milestones"][0]["case_ids"] = ["no-such-test;case"]
    rig.belt().run("feat")
    names = [n for n, _ in rig.ctrl.calls]
    assert "run_independent_milestone_verification" not in names
    filed = [kw for n, kw in rig.ctrl.calls if n == "record_failed_attempt"]
    assert filed and "UNMAPPABLE_CASE" in filed[0]["output"] and "no-such-test;case" in filed[0]["output"]
