"""The ``claude`` harness for ``apipe run``: assembles the belt's ports (issue #644).

Registers ``ADAPTERS["claude"]``. ``belt.py`` stays harness-neutral and only imports this
module at its end. Every external call is injectable so tests run offline:

* ``transport_factory``: the headless ``claude`` process (``claude_adapter.ClaudeTransport``);
* ``run``: ``(argv, cwd) -> (exit_code, stdout)`` for ``git`` and ``gh``;
* ``ci_observe`` / ``merge_decide``: ``ci_verdict.verdict`` and ``mergedecide.decide``;
* ``sleep`` / ``clock``: waits.

Ports
-----
implementer  ``ClaudeAdapter`` write role. A run that completed is reported ``completed`` only
             when the process exited and the worktree HEAD and an open PR on its branch (with
             that head) were read back; otherwise ``failed`` with ``infrastructure_error``.
qa           ``qa-judge`` (read-only) on the exact head. Only ``VERDICT: APPROVE`` with a
             ``HEAD:`` line equal to the requested head is an approval; everything else is
             ``DEFECTS_FOUND`` with a defect that says why.
ci           ``ci_verdict.verdict``.
merge        ``mergedecide.decide``, read-only; the belt never merges.
verifier     ``plan`` returns the arguments of ``run_independent_milestone_verification`` from
             the strategy's first check. Platform support is the controller's call.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import ci_verdict, mergedecide
from .belt import ADAPTERS, Ports
from .claude_adapter import REVIEWER_ROLE, ClaudeAdapter, ClaudeAdapterError, SubprocessTransport

Runner = Callable[[Sequence[str], Path], "tuple[int, str]"]

EXIT_WAIT_SECONDS = 30.0
EXIT_POLL_SECONDS = 0.5
QA_MAX_POLLS = 120
QA_POLL_SECONDS = 5.0
GIT_TIMEOUT_SECONDS = 60

_VERDICT_RE = re.compile(r"^VERDICT:[ \t]*(APPROVE|REQUEST_CHANGES|CANNOT_JUDGE)[ \t]*$", re.M)
_HEAD_RE = re.compile(r"^HEAD:[ \t]*([0-9a-f]{40})[ \t]*$", re.M | re.I)
# a line that starts (after whitespace, quote/list/emphasis markers) with `VERDICT:` or `HEAD:`
_LOOSE_VERDICT_RE = re.compile(r"^[ \t>*_#+-]*VERDICT[ \t]*:.*$", re.M | re.I)
_LOOSE_HEAD_RE = re.compile(r"^[ \t>*_#+-]*HEAD[ \t]*:.*$", re.M | re.I)
_FENCE_RE = re.compile(r"^[ \t]{0,3}(```|~~~)")


def _outside_fences(text: str) -> str:
    """The report without fenced code blocks; an unclosed fence hides the rest."""
    kept: list[str] = []
    fenced = False
    for line in text.splitlines():
        if _FENCE_RE.match(line):
            fenced = not fenced
        elif not fenced:
            kept.append(line.rstrip("\r"))
    return "\n".join(kept)
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def default_run(argv: Sequence[str], cwd: Path) -> tuple[int, str]:
    """Run an argv (never a shell) and return ``(exit code, stdout)``; a failure to run is code 127."""
    try:
        done = subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""
    return done.returncode, done.stdout or ""


def _failed(output: str, *, infrastructure: bool, head_sha: str | None = None) -> dict[str, Any]:
    return {"state": "failed", "output": output, "infrastructure_error": infrastructure, "failing_ids": [],
            "head_sha": head_sha}


class ClaudeImplementer:
    """Belt ``WorkerPort`` over ``ClaudeAdapter``."""

    def __init__(self, adapter: ClaudeAdapter, project: Path, run: Runner, *, sleep: Callable[[float], None],
                 clock: Callable[[], float], exit_wait: float = EXIT_WAIT_SECONDS) -> None:
        self.adapter, self.project, self.run = adapter, Path(project), run
        self.sleep, self.clock, self.exit_wait = sleep, clock, exit_wait
        self._started: dict[str, dict[str, Any]] = {}

    def start(self, task: dict, role: str, context: str, ownership: dict) -> dict:
        run_id = task["run_id"]
        if run_id in self._started:  # a belt resumed in this process must not launch twice
            return dict(self._started[run_id])
        owner = {"run_id": run_id, "lease_id": task.get("lease_id") or run_id}
        try:
            record = self.adapter.start(task, role, context, owner)
        except ClaudeAdapterError as exc:
            record = {"run_id": run_id, "start_error": str(exc), "retryable": exc.retryable}
        self._started[run_id] = record
        return dict(record)

    def observe(self, run: Mapping[str, Any]) -> dict[str, Any]:
        if run.get("start_error"):
            return _failed(f"claude run did not start: {run['start_error']}", infrastructure=True)
        try:
            obs = self.adapter.observe(run)
        except ClaudeAdapterError as exc:
            return _failed(f"claude adapter refused the run: {exc}", infrastructure=True)
        state = obs.get("state")
        if state == "running":
            return {"state": "running"}
        if state != "completed":
            reason = obs.get("failure_reason") or obs.get("native_status") or state
            return _failed(f"claude run ended {state} ({reason}); exit status {obs.get('exit_status')}",
                           infrastructure=state != "failed" or bool(obs.get("failure_reason")))
        return self._completed(run, obs)

    def _completed(self, run: Mapping[str, Any], obs: dict[str, Any]) -> dict[str, Any]:
        """The adapter may report terminal before the process exits (#136/#643): wait, bounded, then read git."""
        deadline = self.clock() + self.exit_wait
        while obs.get("exit_status") is None and self.clock() < deadline:
            self.sleep(EXIT_POLL_SECONDS)
            obs = self.adapter.observe(run)
            if obs.get("state") != "completed":
                return _failed(f"claude run changed to {obs.get('state')} while waiting for exit", infrastructure=True)
        if obs.get("exit_status") is None:
            return _failed(f"claude reported completion but the process did not exit within {self.exit_wait:g}s; "
                           f"git state was not read", infrastructure=True)
        output = self.adapter.build_receipt(run, outcome="completed", observed=obs).get("output_excerpt") or ""
        code, head = self.run(["git", "rev-parse", "HEAD"], self.project)
        head = head.strip().lower()
        if code != 0 or not _SHA_RE.fullmatch(head):
            return _failed(f"{output}\nworker completed but the worktree HEAD could not be read", infrastructure=True)
        code, branch = self.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], self.project)
        branch = branch.strip()
        if code != 0 or not branch or branch == "HEAD":
            return _failed(f"{output}\nworker completed on a detached HEAD; no branch to find a PR for",
                           infrastructure=True, head_sha=head)
        pr = self._pr_for(branch)
        if pr is None:
            return _failed(f"{output}\nworker completed but no open PR was found for branch {branch!r}",
                           infrastructure=True, head_sha=head)
        number, pr_head = pr
        if pr_head and pr_head.lower() != head:
            return _failed(f"{output}\nPR #{number} head {pr_head} differs from the worktree HEAD {head}; "
                           f"the work is not pushed", infrastructure=True, head_sha=head)
        return {"state": "completed", "head_sha": head, "pr_number": number, "output": output,
                "changed_paths": [], "tests_run": [], "failing_ids": [], "infrastructure_error": False}

    def _pr_for(self, branch: str) -> tuple[int, str] | None:
        code, out = self.run(["gh", "pr", "list", "--head", branch, "--state", "open", "--json",
                              "number,headRefOid", "--limit", "5"], self.project)
        if code != 0:
            return None
        try:
            rows = json.loads(out)
        except ValueError:
            return None
        for row in rows if isinstance(rows, list) else ():
            if isinstance(row, dict) and type(row.get("number")) is int and row["number"] > 0:
                return row["number"], str(row.get("headRefOid") or "")
        return None


def parse_review(text: str, head_sha: str) -> dict[str, Any]:
    """Map a qa-judge report to a belt verdict. Anything but a matching APPROVE is a non-approval."""
    excerpt = " ".join(text.split())[:600]
    body = _outside_fences(text)
    verdicts = {m.group(1) for m in _VERDICT_RE.finditer(body)}
    heads = {m.group(1).lower() for m in _HEAD_RE.finditer(body)}
    loose = [m.group(0).strip() for m in _LOOSE_VERDICT_RE.finditer(body) if not _VERDICT_RE.fullmatch(m.group(0))]
    loose += [m.group(0).strip() for m in _LOOSE_HEAD_RE.finditer(body) if not _HEAD_RE.fullmatch(m.group(0))]
    if loose:
        # a VERDICT:/HEAD:-looking line outside a fence that is not exactly the strict form
        return {"verdict": "DEFECTS_FOUND", "reviewer": REVIEWER_ROLE, "review_content": text[:4000],
                "defects": [f"qa-judge report has a malformed VERDICT/HEAD line ({loose[0][:80]!r}; the line must be "
                            f"exactly `VERDICT: <UPPER_CASE_VALUE>` or `HEAD: <40 hex>`); not an approval. "
                            f"Report: {excerpt}"]}

    def result(verdict: str, defect: str | None) -> dict[str, Any]:
        return {"verdict": verdict, "reviewer": REVIEWER_ROLE, "review_content": text[:4000],
                "defects": [defect] if defect else []}

    if len(verdicts) != 1 or not verdicts <= {"APPROVE", "REQUEST_CHANGES"}:
        found = ", ".join(sorted(verdicts)) or "none outside code fences"
        return result("DEFECTS_FOUND", f"qa-judge report has no usable VERDICT line (found: {found}); "
                      f"not an approval. Report: {excerpt}")
    if heads != {head_sha.lower()}:
        found = ", ".join(sorted(heads)) or "none"
        return result("DEFECTS_FOUND", f"qa-judge report HEAD ({found}) is not the requested head {head_sha}; "
                      f"not an approval. Report: {excerpt}")
    if verdicts == {"REQUEST_CHANGES"}:
        return result("DEFECTS_FOUND", f"qa-judge requested changes: {excerpt}")
    return result("APPROVED", None)


class ClaudeQA:
    """Belt ``qa`` port: one read-only ``qa-judge`` run per review."""

    def __init__(self, adapter: ClaudeAdapter, *, sleep: Callable[[float], None], max_polls: int = QA_MAX_POLLS,
                 poll_seconds: float = QA_POLL_SECONDS) -> None:
        self.adapter, self.sleep, self.max_polls, self.poll_seconds = adapter, sleep, max_polls, poll_seconds
        self._n = 0

    def review(self, feature_id: str, *, head_sha: str, pr_number: int) -> dict[str, Any]:
        self._n += 1
        run_id = f"qa-{feature_id}-{head_sha[:12]}-{self._n}"
        task = {"feature_id": feature_id, "milestone_id": "final-qa", "run_id": run_id}
        prompt = (f"Review pull request #{pr_number} of feature {feature_id} at the exact head {head_sha}. "
                  f"Do not change anything. The final two lines of your final message must be exactly "
                  f"`VERDICT: APPROVE` or `VERDICT: REQUEST_CHANGES`, followed by `HEAD: {head_sha}` "
                  f"(the head you reviewed). They must be plain text, outside any code fence, with no bold, "
                  f"quote or list markup; this overrides the fenced report template in your role definition. "
                  f"You may still include your fenced report block and the fenced `json findings` block "
                  f"above those two lines.")
        try:
            run = self.adapter.start(task, REVIEWER_ROLE, prompt, {"run_id": run_id, "lease_id": run_id})
            for i in range(self.max_polls):
                obs = self.adapter.observe(run)
                if obs.get("state") != "running":
                    break
                if i + 1 < self.max_polls:
                    self.sleep(self.poll_seconds)
            else:
                self.adapter.cancel(run)
                return parse_review("", head_sha) | {"defects": [f"qa-judge run {run_id} timed out; not an approval"]}
            if obs.get("state") != "completed":
                return parse_review("", head_sha) | {
                    "defects": [f"qa-judge run ended {obs.get('state')}; not an approval"]}
            text = self.adapter.build_receipt(run, outcome="completed", observed=obs).get("output_excerpt") or ""
        except ClaudeAdapterError as exc:
            return parse_review("", head_sha) | {"defects": [f"qa-judge run failed: {exc}; not an approval"]}
        return parse_review(text, head_sha)


class ClaudeCI:
    def __init__(self, observe: Callable[[str, int], dict]) -> None:
        self._observe = observe

    def observe(self, repo: str, pr_number: int) -> dict:
        return self._observe(repo, pr_number)


class ClaudeMerge:
    """Read-only merge decision for the PR; never merges."""

    def __init__(self, project: Path, run: Runner, decide: Callable[..., Any], *, repo: str | None = None,
                 base: str = "main") -> None:
        self.project, self.run, self._decide, self._repo, self.base = Path(project), run, decide, repo, base

    def _repo_name(self) -> str:
        if self._repo is None:
            code, out = self.run(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"], self.project)
            if code != 0 or not out.strip():
                raise RuntimeError("could not resolve the GitHub repository (gh repo view failed)")
            self._repo = out.strip()
        return self._repo

    def decide(self, pr_number: int, head_sha: str) -> dict[str, Any]:
        verdict = self._decide(self._repo_name(), pr_number, repo_path=self.project, base=self.base)
        out = dict(verdict.to_dict() if hasattr(verdict, "to_dict") else verdict)
        live = str(out.get("head_sha") or "")
        if live and live != head_sha and out.get("decision") == mergedecide.MERGEABLE:
            out["decision"] = mergedecide.NOT_YET
            out["conditions"] = list(out.get("conditions") or []) + [{
                "name": "approved_head_is_current", "met": False, "blocked": False,
                "evidence": f"PR head {live} is not the approved head {head_sha}"}]
        return out


class ClaudeVerifier:
    def plan(self, feature: dict, milestone: dict, strategy: dict) -> dict[str, Any]:
        """Arguments of ``run_independent_milestone_verification`` from the strategy's first check.

        A strategy with no check yields an empty argv, which the controller refuses
        (``invalid_command_argv``); the belt records that as a failed attempt.
        """
        checks = strategy.get("checks") or []
        check = checks[0] if checks else {}
        return {"command_argv": list(check.get("command_argv") or []),
                "case_ids": list(check.get("case_ids") or milestone.get("case_ids") or []),
                "layer": check.get("layer", ""), "environment": check.get("environment", "")}


def claude_ports(project: Path, *, transport_factory: Callable[[], Any] = SubprocessTransport,
                 run: Runner = default_run, ci_observe: Callable[[str, int], dict] = ci_verdict.verdict,
                 merge_decide: Callable[..., Any] = mergedecide.decide, repo: str | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 exit_wait: float = EXIT_WAIT_SECONDS, adapter: ClaudeAdapter | None = None) -> Ports:
    project = Path(project)
    adapter = adapter or ClaudeAdapter(project_dir=project, transport_factory=transport_factory)
    return Ports(implementer=ClaudeImplementer(adapter, project, run, sleep=sleep, clock=clock, exit_wait=exit_wait),
                 verifier=ClaudeVerifier(), ci=ClaudeCI(ci_observe), qa=ClaudeQA(adapter, sleep=sleep),
                 merge=ClaudeMerge(project, run, merge_decide, repo=repo))


ADAPTERS["claude"] = claude_ports
