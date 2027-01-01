"""mergedecide — the five-condition merge rule and its CLI (t_690fe63b).

Card D-M1 decides; D-M1 is a rule about LIVE EVIDENCE, not a checklist the
caller fills in. The five conditions, all read at call time:

a. required contexts green **on the exact head SHA**
b. a delegated review POSTED as a PR comment by a non-author, naming the
   head SHA it reviewed
c. `mergeable`/`mergeStateStatus` clean at that same SHA
d. every planned gate green for the PR head. The diff gates run here against the
   **real** PR diff (base...head) and so does every gate without a CI job; a
   command gate with its own job in the generated workflow is answered by that
   job on the exact head (`cievidence`), and is not run a second time. A diff
   that changes what CI runs cannot use its own CI: every gate runs here.
e. the PR body carries `## Requirements` + `## Acceptance`, no item open

What (d) gave up (#838, the owner's decision): there is no second, independent
run of the test suite before a merge. CI's word about the exact head is taken.

Anything short of all five is `not yet`, and the output names every
unmet condition with its evidence. Evidence problems (an endpoint that
cannot be read, a rate limit, a mergeable that never resolves) are
named **blocked** outcomes, never a not-yet-you-can-guess-from.

The verdict is never cached, never accepted from the card, and each
condition's evidence is recomputed per call.
"""

from __future__ import annotations

import base64
import json
import posixpath
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence
from urllib.parse import quote

import yaml

from . import cievidence, gh_run, mergeauth, mergereview, mergerepo, mergeprovenance
from .manifest import DEFAULT_OWNER_PATHS
from .mergeauth import SourceError
from .mergereview import ReviewGhError
from .mergerepo import PullNumberError
from .prchecklist import check_pr_body

# The ladder seam: tests stub this; production calls through mergerepo.
_run_ladder_in_worktree = mergerepo._run_ladder_in_worktree

# Test seams for the PR fetch (production: mergerepo.pull_fetch_head) and
# the repo slug (production: _repo_slug, a git remote read).
_PULL_FETCH_HEAD: Callable | None = None
_OVERRIDE_REPO: str | None = None

MERGEABLE = "mergeable"
NOT_YET = "not yet"
BLOCKED = "blocked"

# What GitHub says when it turned a merge down, so nothing was merged (#789). An ending that is not
# listed is only reported after the full re-read; do not add a message that can follow a merge.
_REFUSAL_MESSAGES = (
    "is not mergeable",
    "head branch was modified",
    "base branch was modified",
    "repository rule violations found",
    "approving review is required",
)


@dataclass
class Condition:
    """One named condition, met or not, with the evidence that settled it."""

    name: str
    met: bool
    evidence: str = ""
    blocked: bool = False
    #: #756: the required checks that ran to a result other than success, as ``{name, conclusion, url}``.
    failures: tuple = ()


@dataclass
class Verdict:
    """The decision, plus every condition's evidence."""

    pr: int
    repo: str
    head_sha: str = ""
    decision: str = NOT_YET
    conditions: list[Condition] = field(default_factory=list)

    @property
    def mergeable(self) -> bool:
        return self.decision == MERGEABLE

    def unmet(self) -> list[Condition]:
        return [c for c in self.conditions if not c.met]

    def lines(self) -> list[str]:
        out = [f"PR #{self.pr} ({self.repo}): {self.decision}"]
        if self.head_sha:
            out.append(f"head: {self.head_sha}")
        for c in self.conditions:
            mark = "MET" if c.met else ("BLOCKED" if c.blocked else "NOT MET")
            out.append(f"[{mark}] {c.name}: {c.evidence}")
        return out

    def to_dict(self) -> dict:
        return {
            "pr": self.pr,
            "repo": self.repo,
            "head_sha": self.head_sha,
            "decision": self.decision,
            "conditions": [
                {
                    "name": c.name,
                    "met": c.met,
                    "blocked": c.blocked,
                    "evidence": c.evidence,
                }
                for c in self.conditions
            ],
        }


def _fallback_sleep(seconds: float) -> None:
    import time
    time.sleep(seconds)


def decide(
    repo: str,
    number: int,
    *,
    repo_path: Path | None = None,
    base: str = "main",
    sleep: Callable[[float], None] = _fallback_sleep,
    review_source: mergeprovenance.ControllerReview | None = None,
) -> Verdict:
    """Evaluate D-M1's five conditions for one PR, against live evidence.

    Every condition reads fresh data; a read failure marks THAT condition
    `blocked` (the decision itself: `blocked`), it never silently lowers
    to not-yet.

    ``review_source`` names a controller feature whose final QA receipt meets (b) (#794). Without it (b) is
    the posted comment backed by kanban provenance. It is never guessed.
    """
    verdict = Verdict(pr=number, repo=repo)
    conditions: list[Condition] = []

    # Head SHA first: everything else reads at this exact SHA.
    try:
        head = mergerepo.pr_oid(repo, number)
        verdict.head_sha = head
    except PullNumberError as exc:
        verdict.conditions = [
            Condition("pr-readable", False, f"head unreadable: {exc}", blocked=True)
        ]
        verdict.decision = BLOCKED
        return verdict

    try:
        actual_base = mergeauth.pr_base_branch(repo, number)
    except SourceError as exc:
        verdict.conditions = [Condition("pr-base-readable", False,
                                        f"base branch unreadable: {exc}", blocked=True)]
        verdict.decision = BLOCKED
        return verdict

    # (a) required contexts at this exact SHA
    ver_a = _check_contexts(repo, head, base=actual_base, sleep=sleep)
    conditions.append(ver_a)
    # (b) delegated review comment naming this head, by a non-author; or the named controller receipt
    try:
        ver_b = (_check_review(repo, number, head, sleep=sleep) if review_source is None else
                 _check_controller_review(repo, number, head, review_source, sleep=sleep))
    except ReviewGhError as exc:
        ver_b = Condition(
            "b-review-comment", False, f"unreadable: {exc}", blocked=True
        )
    conditions.append(ver_b)
    # (c) mergeable / mergeStateStatus clean at this SHA
    ver_c = _check_mergeable(repo, number, sleep=sleep)
    conditions.append(ver_c)
    # (d) the ladder against the REAL PR diff
    ver_d = _check_ladder(repo_path, repo, number, head, actual_base)
    conditions.append(ver_d)
    # (e) PR body headings, and only claims the diff supports
    try:
        ver_e = _check_pr_body(repo, number, head)
    except SourceError as exc:
        ver_e = Condition(
            "e-pr-body", False, f"unreadable: {exc}", blocked=True
        )
    conditions.append(ver_e)

    # Evidence is valid only for one unchanged PR snapshot throughout collection.
    try:
        final_head = mergerepo.pr_oid(repo, number)
        final_base = mergeauth.pr_base_branch(repo, number)
    except (PullNumberError, SourceError) as exc:
        conditions.append(Condition("pr-snapshot-stable", False,
                                    f"final head/base unreadable: {exc}", blocked=True))
    else:
        if final_head != head or final_base != actual_base:
            conditions.append(Condition(
                "pr-snapshot-stable", False,
                f"PR head/base changed during evidence collection "
                f"({head}/{actual_base} -> {final_head}/{final_base})", blocked=True))

    verdict.conditions = conditions
    if any(c.blocked for c in conditions):
        verdict.decision = BLOCKED
    elif all(c.met for c in conditions):
        verdict.decision = MERGEABLE
    else:
        verdict.decision = NOT_YET
    return verdict


def _check_contexts(
    repo: str, head: str, *, base: str = "main",
    sleep: Callable[[float], None], required_checks: list | None = None,
    workflow_runs: list | None = None, jobs_by_run: dict | None = None,
    check_runs: list | None = None, commit_statuses: list | None = None,
) -> Condition:
    """D-M1(a): every required context completed success at THIS sha.

    A context that ran at a different sha, or never ran, is not green.
    The name of the rule is the context name; the evidence names what was
    found at the sha.
    """
    if required_checks is None:
        try:
            required = mergeauth.required_checks_for_branch(repo, base)
        except SourceError as exc:
            return Condition("a-required-contexts", False,
                             f"base {base!r} required checks unreadable: {exc}",
                             blocked=True)
    else:
        required = required_checks
    try:
        runs = workflow_runs if workflow_runs is not None else mergeauth.actions_runs_for_sha(repo, head)
    except SourceError as exc:
        return Condition("a-required-contexts", False, f"unreadable: {exc}", blocked=True)
    if any(not mergeauth._positive_id(run.get("id")) or run.get("head_sha") != head
           for run in runs):
        return Condition("a-required-contexts", False,
                         f"malformed or stale workflow run for head {head[:12]}", blocked=True)
    if not required:
        if not runs:
            return Condition("a-required-contexts", False,
                             f"no workflow runs at head {head[:12]}")
        if all(r.get("status") == "completed" and
               r.get("conclusion") == "success" for r in runs):
            return Condition("a-required-contexts", True,
                             f"base {base!r} has no required contexts; all {len(runs)} runs green at {head[:12]}")
        return Condition("a-required-contexts", False,
                         f"base {base!r} has no required contexts; not all workflow runs green at {head[:12]}")
    try:
        statuses = commit_statuses if commit_statuses is not None else mergeauth.commit_statuses_for_sha(repo, head)
    except SourceError as exc:
        return Condition("a-required-contexts", False, f"unreadable: {exc}", blocked=True)
    latest_status = {}
    for status in statuses:
        latest_status.setdefault(status["context"], status["state"])
    outcomes = {}
    try:
        for run in runs:
            run_id = run["id"]
            for job in (jobs_by_run[run_id] if jobs_by_run is not None else mergeauth.run_job_outcomes(repo, run_id)):
                if (not mergeauth._positive_id(job.get("id")) or
                    not mergeauth._positive_id(job.get("run_id")) or
                    job.get("run_id") != run_id or job.get("head_sha") != head or
                    not isinstance(job.get("name"), str) or not job["name"]):
                    return Condition("a-required-contexts", False,
                                     f"malformed job in workflow run {run_id}", blocked=True)
                outcomes.setdefault(job.get("name"), []).append(job)
    except SourceError as exc:
        return Condition("a-required-contexts", False, f"unreadable: {exc}", blocked=True)
    try:
        checks = check_runs if check_runs is not None else mergeauth.check_runs_for_sha(repo, head)
    except SourceError as exc:
        return Condition("a-required-contexts", False, f"unreadable: {exc}", blocked=True)
    if any(not mergeauth._positive_id(check.get("id")) or check.get("head_sha") != head
           or not isinstance(check.get("name"), str) or not check["name"]
           or not isinstance(check.get("app"), dict)
           or not mergeauth._positive_id(check["app"].get("id")) for check in checks):
        return Condition("a-required-contexts", False,
                         f"malformed or stale check-run for head {head[:12]}", blocked=True)
    failures = []
    ended: dict[tuple[str, str], str] = {}  # (context, conclusion) -> url, for #756
    for item in required:
        context, app_id = item if isinstance(item, tuple) else (item, None)
        matches = [check for check in checks if check["name"] == context
                   and (app_id is None or check["app"]["id"] == app_id)]
        if app_id is None:
            matches += outcomes.get(context, [])
        status_state = latest_status.get(context)
        for match in matches:
            conclusion = match.get("conclusion")
            if match.get("status") == "completed" and conclusion and conclusion != "success":
                ended.setdefault((context, str(conclusion)), str(match.get("html_url") or ""))
        if status_state in ("failure", "error"):
            url = next((s.get("target_url") for s in statuses if s["context"] == context), "")
            ended.setdefault((context, status_state), str(url or ""))
        if not matches and (status_state is None or app_id is not None):
            failures.append(f"{context}: never run or missing required app")
        elif any(j.get("status") != "completed" or j.get("conclusion") != "success"
                 for j in matches):
            failures.append(f"{context}: {[(j.get('status'), j.get('conclusion')) for j in matches]}")
        if status_state is not None and status_state != "success":
            failures.append(f"{context}: commit status '{status_state}'")
    if not failures:
        return Condition("a-required-contexts", True,
                         f"{', '.join(item[0] if isinstance(item, tuple) else item for item in required)}: completed/success at head {head[:12]}")
    return Condition(
        "a-required-contexts",
        False,
        f"base {base!r} required checks at head {head[:12]}: {'; '.join(failures)}",
        failures=tuple({"name": n, "conclusion": c, "url": u} for (n, c), u in ended.items()),
    )


def _citing_label(row: dict) -> str:
    """`janne022 (Hermes verdict, APPROVE)` — which verdict cleared the head.

    t_4c58d303: naming only the author made the live proof on PR #41 read
    `review comment by janne022 (Hermes verdict), janne022 (Hermes verdict)
    names head 6fa61d666420`. That is the round-2 APPROVE and the round-1
    follow-up that only replied to the findings, printed identically — so the
    line that opens the gate does not name the verdict that opened it. Print
    the sign word (`sign_match`: `APPROVE` / `LGTM` / `0 blocking`) that the
    sign read used. An unsigned row keeps the bare marker tag.
    """
    tags = ["Hermes verdict"] if row.get("verdict") else []
    if row.get("sign_match"):
        tags.append(row["sign_match"])
    return row["author"] + (f" ({', '.join(tags)})" if tags else "")


def _check_review(
    repo: str, number: int, head: str, *, sleep: Callable[[float], None]
) -> Condition:
    """D-M1(b): a non-author review comment naming the head SHA.

    A comment that cites the head is not automatically an approval: a NEGATIVE
    verdict (`REQUEST CHANGES`, or any non-zero blocking finding) that names
    the head makes the condition FALSE. Negative wins over a positive verdict
    on the same head, and the read is order-independent — fail closed.

    `names_head` compares by prefix, so the conventional short citation
    ("Head 7348959acd") names the head the same way the full hash does.
    """
    author = mergereview.pr_author(repo, number)
    rows = mergereview.review_comments(repo, number, sleep=sleep)
    citing = [
        r for r in rows
        if any(len(sha) == 40 and sha == head for sha in r["shas"])
    ]
    blocking = [r for r in citing if r.get("sign") == "negative"]
    if blocking:
        who = ", ".join(r["author"] for r in blocking)
        why = ", ".join(sorted({r.get("sign_match") or "negative verdict"
                                for r in blocking}))
        return Condition(
            "b-review-comment",
            False,
            f"blocking verdict by {who} names head {head[:12]}: "
            f"{why!r} is a negative review, which does not open the gate",
        )
    positive = [r for r in citing if r.get("sign") == "positive"]
    if positive:
        trusted = []
        for row in positive:
            try:
                if mergeprovenance.trusted_review(repo, number, head, row):
                    trusted.append(row)
            except mergeprovenance.ProvenanceError as exc:
                return Condition("b-review-comment", False,
                                 f"review provenance blocked: {exc}", blocked=True)
        positive = trusted
    if positive:
        who = ", ".join(_citing_label(r) for r in positive)
        return Condition(
            "b-review-comment",
            True,
            f"positive review comment by {who} names head {head[:12]}",
        )
    if citing:
        who = ", ".join(r["author"] for r in citing)
        return Condition(
            "b-review-comment",
            False,
            f"review comment by {who} names head {head[:12]} but has no explicit positive verdict",
        )
    shas = sorted({s for r in rows for s in r["shas"]})
    if shas:
        return Condition(
            "b-review-comment",
            False,
            "stale review: non-author comments cite "
            f"{', '.join(s[:12] for s in shas)}, not head {head[:12]}",
        )
    return Condition(
        "b-review-comment",
        False,
        f"no review comment naming head {head[:12]} on the PR "
        f"(author {author}'s plain comments do not count; a Hermes verdict "
        f"carrying a review heading — see mergereview.VERDICT_RE — does)",
    )


#: A verdict line counts even inside a code fence or span, where ``mergereview`` reads no sign.
_REQUEST_CHANGES_LINE = re.compile(r"(?im)^[\s>*_`#-]*VERDICT[\s*_`]*:[\s*_`]*REQUEST[ _-]?CHANGES")
#: ``mergereview.CITATION_RE`` reads no SHA wrapped in underscores (``\b``); a negative comment must not hide so.
_CITED_SHA = re.compile(r"(?<![0-9a-z])[0-9a-f]{7,40}(?![0-9a-z])")


def _check_controller_review(
    repo: str, number: int, head: str, source: mergeprovenance.ControllerReview, *,
    sleep: Callable[[float], None],
) -> Condition:
    """D-M1(b) for a controller feature (#794): no negative comment names the head, and the receipt approves it.

    Stricter than ``_check_review`` about what blocks: every comment counts, the author's too (the pipeline
    posts as the owner), and a short citation names the head.
    """
    blocking = []
    for comment in mergereview.issue_comments(repo, number, sleep=sleep):
        body = comment.get("body")
        if not isinstance(body, str):
            raise ReviewGhError(f"comment {comment.get('id')} has no readable body")
        if (mergereview.names_head(_CITED_SHA.findall(body.lower()), head)
                and (mergereview.verdict_sign(body) == "negative" or _REQUEST_CHANGES_LINE.search(body))):
            blocking.append((comment.get("user") or {}).get("login") or "unknown")
    if blocking:
        return Condition("b-review-comment", False,
                         f"negative review comment by {', '.join(blocking)} names head {head[:12]}")
    try:
        met, evidence = mergeprovenance.controller_receipt(source, repo, number, head)
    except mergeprovenance.ProvenanceError as exc:
        return Condition("b-review-comment", False, str(exc), blocked=True)
    return Condition("b-review-comment", met, evidence)


def _check_mergeable(
    repo: str, number: int, *, sleep: Callable[[float], None]
) -> Condition:
    """D-M1(c): mergeable/mergeStateStatus clean, live."""
    try:
        out = mergeauth.pr_mergeability(repo, number, sleep=sleep)
    except SourceError as exc:
        return Condition(
            "c-mergeable", False, f"unreadable: {exc}", blocked=True
        )
    mergeable = out.get("mergeable")
    state = out.get("mergeStateStatus")
    if mergeable == "MERGEABLE" and state == "CLEAN":
        return Condition(
            "c-mergeable",
            True,
            f"mergeable=MERGEABLE mergeStateStatus=CLEAN"
            f" (polled {out.get('polls', 0)}x)",
        )
    return Condition(
        "c-mergeable",
        False,
        f"mergeable={mergeable} mergeStateStatus={state}",
    )


def _check_ladder(
    repo_path: Path | None,
    repo: str,
    number: int,
    head: str,
    base: str,
) -> Condition:
    """D-M1(d): every planned gate green, run here against the REAL PR diff or by its CI job (#838)."""
    if repo_path is None:
        return Condition(
            "d-ladder", False,
            "no repo provided; the ladder must run against the real diff",
            blocked=True,
        )
    from . import mergerepo as _mr
    repo_slug = _OVERRIDE_REPO or _repo_slug(repo_path)
    try:
        if _PULL_FETCH_HEAD is not None:
            fetched = _PULL_FETCH_HEAD(repo_path, repo=repo_slug, number=number)
        else:
            fetched = _mr.pull_fetch_head(repo_path, repo=repo_slug, number=number)
    except PullNumberError as exc:
        return Condition(
            "d-ladder", False, f"unreadable: {exc}", blocked=True
        )
    if fetched != head:
        return Condition(
            "d-ladder", False,
            f"fetched PR head {fetched} differs from reviewed head {head}",
            blocked=True,
        )
    split = cievidence.split(repo_path, fetched, base, _is_enforcement_path)
    named = [split.local] if split.ci else []  # no names: the whole plan, as `apipe check` reads it
    exit_code, checks = _run_ladder_in_worktree(repo_path, fetched, base, *named)
    jobs = cievidence.judge(repo, number, head, base, split.ci) if split.ci else {}
    rows = [f"{n}: {c} (local)" for n, c in checks]
    rows += [f"{n}: {r.status} ({r.detail})" for n, r in jobs.items()]
    # A gate that was asked for and has no row did not run, and did not pass.
    silent = [n for n in (split.local if split.ci else []) if n not in {row for row, _ in checks}]
    rows += [f"{n}: did not run (local)" for n in silent]
    if split.why:
        rows.append(f"every gate runs locally: {split.why}")
    detail = "; ".join(rows) or "no gates ran"
    summary = f"ladder exit {exit_code} against the real diff (head {fetched[:12]})"
    # The verdict reads the ROWS, not just the exit code. That artifact is a
    # file this decision did not produce: a FAIL row inside it, or no
    # readable artifact at all, must not read as green behind an exit 0.
    # The same rule `enforcement_diff_paths` and `_pr_changed_paths` already
    # follow — an unreadable source is not a satisfied one.
    if _rows_unreadable(checks):
        return Condition(
            "d-ladder", False,
            f"{summary}: {detail} (the ladder's own record is unreadable, so "
            f"exit {exit_code} is not evidence of a green ladder)",
        )
    blocked = any(r.status == cievidence.BLOCKED for r in jobs.values())
    met = (not blocked and exit_code == 0 and bool(checks) and not _failing_rows(checks) and not silent
           and all(r.status == cievidence.PASS for r in jobs.values()))
    return Condition("d-ladder", met, f"{summary}: {detail}", blocked=blocked)


def _failing_rows(checks: list[tuple[str, str]]) -> list[str]:
    """Gate rows the ladder recorded as FAIL. The status is the text before
    the first colon: `"FAIL: GATE:…"`, `"PASS"`, `"WARN: …"`."""
    return [f"{n}: {c}" for n, c in checks
            if c.split(":", 1)[0].strip() == "FAIL"]


def _rows_unreadable(checks: list[tuple[str, str]]) -> bool:
    """A ladder whose own artifact was missing or unparseable, recorded by
    `_run_ladder_in_worktree` as a synthetic `artifact` row. `runner.py`
    cannot produce that row, so its presence always means the evidence is
    missing — never that a gate failed, and never a green ladder."""
    return any(
        n == "artifact" and c.startswith(("unreadable", "missing"))
        for n, c in checks
    )


def _repo_slug(repo_path: Path) -> str:
    proc = subprocess.run(
        ["git", "remote", "get-url", "origin"], cwd=repo_path,
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    raw = proc.stdout.strip()
    m = re.match(r"^(?:https://github\.com/|git@github\.com:)"
                 r"([\w.-]+)/([\w.-]+?)(?:\.git)?$", raw)
    if not m:
        raise ValueError(f"unparsable origin URL: {raw!r}")
    return f"{m.group(1)}/{m.group(2)}"


def _check_pr_body(repo: str, number: int, head: str) -> Condition:
    """D-M1(e): the body passes `pr-checklist` as a ready PR: headings, no open item."""
    argv = ["gh", "pr", "view", str(number), "--repo", repo, "--json", "body"]
    try:
        proc = gh_run.run(argv)
    except subprocess.TimeoutExpired as exc:
        raise SourceError(f"gh {' '.join(argv)}: {gh_run.timeout_message(exc)}") from exc
    if proc.returncode != 0:
        raise SourceError(
            f"gh {' '.join(argv)}: {(proc.stderr or '').strip()}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise SourceError(f"invalid JSON from gh: {exc}") from exc
    violations = check_pr_body(data.get("body") or "").violations
    if violations:
        return Condition("e-pr-body", False, "; ".join(v.evidence for v in violations))
    return Condition(
        "e-pr-body", True,
        "body carries ## Requirements and ## Acceptance, with no open acceptance item",
    )


def merge_exec(
    repo: str,
    number: int,
    *,
    repo_path: Path | None = None,
    base: str = "origin/main",
    confirm: bool = False,
    workflows_change_approved: bool = False,
    expected_head_sha: str | None = None,
    sleep: Callable[[float], None] = _fallback_sleep,
    review_source: mergeprovenance.ControllerReview | None = None,
    expected_base: str | None = None,
    owner_paths: Sequence[str] | None = None,
    full_suite: str = "",
) -> dict:
    """The D-M3 executor: decide, then rebase-merge, then assert the landing.

    D-M4: refuses on any `not yet`/`blocked` verdict. Immediately before
    acting it re-reads the head SHA and runs decide() a second time — a
    green verdict from minutes ago is not the verdict at action time. On a
    merge it asserts the PR's post-merge state and that the PR's changed
    paths are on the default branch at the landed SHA.

    D-M2: a diff touching the line itself (``ENFORCEMENT_PREFIXES``, ``ENFORCEMENT_FILES``,
    ``EXTENSION_PREFIXES``: workflows, the manifest with its `gates:` and `release:` blocks, the vendored gates,
    the guard's configuration, user extensions) needs @user's out-of-band approval
    (`workflows_change_approved=True`); without it the executor refuses.

    D-M5: the branch's merge is asserted from a throwaway worktree
    immediately before acting — `mergeable` is a moment in time, and a
    conflict discovered after the merge is discovered too late.

    `expected_head_sha` pins the head the caller reviewed (#277): a PR whose
    live head differs is refused with `head_moved` before anything is merged.
    `expected_base` likewise pins the branch merged into (#829). With it (the
    merge nobody watches) a diff on a path that the base also changed since the
    branch left it is refused too: the rebased file would differ from the
    reviewed one, and the landing could not be verified. It also leaves
    ``owner_paths`` (``release.owner_paths``; None is the default list) to the owner,
    and whatever the list says, a file that a gate command of the base's manifest
    names (``_gate_words``, which states the limit of that rule).

    ``full_suite`` (``release.full_suite``, #829) names a workflow: right before the merge the newest run of it
    that was dispatched on the head has to have succeeded.

    ``needs_owner`` marks a refusal that another run cannot get past.

    Without `confirm` the command is a verdict-only dry run (safe default).
    ``review_source`` is passed to both ``decide`` calls (#794).
    """
    out = {"repo": repo, "pr": number, "ok": False, "decision": ""}
    def _moved(live: str) -> dict:
        out["refused"] = (f"PR head {live[:12]} is not the pinned head "
                          f"{expected_head_sha[:12]}; nothing was merged")
        out["head_moved"] = True
        return out

    try:
        actual_base = mergeauth.pr_base_branch(repo, number)
    except SourceError as exc:
        out["refused"] = f"base unreadable: {exc}"
        return out
    if expected_base is not None and actual_base != expected_base:
        out["refused"] = f"PR base is {actual_base!r}, not {expected_base!r}; nothing was merged"
        return out
    source = {} if review_source is None else {"review_source": review_source}
    verdict = decide(repo, number, repo_path=repo_path, base=base, sleep=sleep, **source)
    out["decision"] = verdict.decision
    out["head_sha"] = verdict.head_sha
    out["conditions"] = [
        {"name": c.name, "met": c.met, "blocked": c.blocked,
         "evidence": c.evidence}
        for c in verdict.conditions
    ]
    if expected_head_sha and verdict.head_sha and verdict.head_sha != expected_head_sha:
        return _moved(verdict.head_sha)
    if not verdict.mergeable:
        out["refused"] = verdict.decision
        out["note"] = (
            "D-M3/D-M4: nothing acts on a " + verdict.decision + " verdict"
        )
        return out
    if not confirm:
        out["note"] = "mergeable; --confirm executes the rebase-merge"
        return out

    # Re-check immediately before acting (card acceptance: "re-checks the
    # verdict immediately before acting").
    recheck = decide(repo, number, repo_path=repo_path, base=base, sleep=sleep, **source)
    if not recheck.mergeable:
        out["refused"] = f"verdict changed during re-check: {recheck.decision}"
        out["decision"] = recheck.decision
        return out
    before = recheck.head_sha
    if expected_head_sha and before != expected_head_sha:
        return _moved(before)

    # D-M2: the enforcement layer is @user's to approve, not the gate's to
    # rubber-stamp. Read from the live file list, never from a claim.
    enforcement = enforcement_diff_paths(repo, number)
    if not enforcement["readable"]:
        out["refused"] = (
            "D-M2: the PR's changed-file list could not be read, so "
            "workflows/gates approval cannot be established"
        )
        return out
    out["enforcement_paths"] = enforcement["enforcement_paths"]
    if enforcement["workflow_or_gates"] and not workflows_change_approved:
        out["needs_owner"] = True
        out["refused"] = (
            "D-M2: this diff touches the enforcement layer "
            f"({', '.join(enforcement['enforcement_paths'][:5])}); "
            "@user's out-of-band approval is required — re-run with "
            "workflows_change_approved=true only after he gives it"
        )
        return out

    # D-M5: assert the merge, do not assume it. `mergeable` is GitHub's
    # computed answer from whenever; this is a real merge on local refs.
    if repo_path is not None:
        conflict = check_conflicts(
            repo_path, repo, number, base=actual_base
        )
        if not conflict.get("ok"):
            out["refused"] = (
                f"D-M5: the branch does not merge onto the base right now: "
                f"{conflict.get('reason', 'unnamed reason')}"
            )
            return out
        out["conflict_assertion"] = "clean"

    if expected_base is not None:
        theirs = _left_to_owner(enforcement["paths"], DEFAULT_OWNER_PATHS if owner_paths is None else owner_paths)
        if theirs:
            out["needs_owner"] = True
            out["refused"] = (
                f"release.owner_paths in .apipe/pipeline.yaml (or another spelling of a D-M2 path) leaves this "
                f"merge to the owner: the diff touches "
                f"{', '.join(theirs[:5])}{f' and {len(theirs) - 5} more' if len(theirs) > 5 else ''}; "
                f"nothing was merged"
            )
            return out

    if expected_base is not None:
        try:
            words = {word.casefold() for word in _gate_commands(repo, actual_base)}
        except SourceError as exc:
            out["refused"] = (f"the gate commands on {actual_base} are unreadable, so a change to a gate's script "
                              f"cannot be ruled out: {exc}; nothing was merged")
            return out
        scripts = [p for p in enforcement["paths"]  # a named file, or a link in place of a folder above one
                   if p.casefold() in words or any(w.startswith(p.casefold() + "/") for w in words)]
        if scripts:
            out["needs_owner"] = True
            out["refused"] = (
                f"a gate command of .apipe/pipeline.yaml on {actual_base} names "
                f"{', '.join(scripts[:5])}{f' and {len(scripts) - 5} more' if len(scripts) > 5 else ''}: "
                f"the owner merges a change to a gate; nothing was merged"
            )
            return out

    if expected_base is not None:
        try:
            both = _changed_on_both(repo, number, before, actual_base)
        except SourceError as exc:
            out["refused"] = f"what {actual_base} changed since the branch left it is unreadable: {exc}"
            return out
        if both:
            out["needs_owner"] = True
            out["refused"] = (
                f"{actual_base} changed {', '.join(both[:5])} since the branch left it, so the landed files would "
                f"differ from the reviewed head and the landing could not be verified; nothing was merged"
            )
            return out

    if full_suite:
        suite = mergeauth.full_suite_evidence(repo, full_suite, before)
        if suite.state != mergeauth.SUITE_SUCCESS:
            out["refused"] = (f"release.full_suite {full_suite} has no success on {before[:12]} "
                              f"({suite.state}: {suite.detail}); nothing was merged")
            return out

    try:
        if (mergerepo.pr_oid(repo, number) != before or
            mergeauth.pr_base_branch(repo, number) != actual_base):
            out["refused"] = "PR head/base changed after preflight"
            return out
    except (PullNumberError, SourceError) as exc:
        out["refused"] = f"final head/base unreadable: {exc}"
        return out

    # From here the merge command has been started (#771). It is never repeated, and "refused"
    # needs GitHub's own refusal and a successful read that shows the PR is not merged; anything less
    # is unknown, because GitHub may still perform the merge: queued or auto-merge armed (#829).
    failed = ""  # why the command did not report success
    unfinished = False  # it did not end by itself, so GitHub may still perform it
    enough = None  # reads that show "not merged" after which a plain refusal is reported (#789)
    try:
        gh = gh_run.run(
            ["gh", "pr", "merge", str(number), "--repo", repo, "--rebase",
             "--match-head-commit", before])
    except subprocess.TimeoutExpired as exc:
        failed, unfinished = f"gh pr merge {number}: {gh_run.timeout_message(exc)}", True
    except (OSError, ValueError) as exc:  # e.g. output that is not UTF-8: what it did is not known
        failed, unfinished = f"gh pr merge {number} did not report: {type(exc).__name__}: {exc}", True
    else:
        if gh.returncode != 0:
            message = (gh.stderr or "").strip()
            failed = f"gh pr merge {number} --rebase exited {gh.returncode}: {message}"
            unfinished = gh.returncode < 0  # a signal ended it (#789)
            if not unfinished and any(text in message.lower() for text in _REFUSAL_MESSAGES):
                enough = 2

    def _unknown(why: str) -> dict:
        out["refused"] = (
            f"{why}; the result is unknown. The merge was not repeated; check PR #{number} on GitHub. "
            "If it did not merge, merge-exec may be run again once you have confirmed that; a controller "
            "release stays MERGING until `apipe controller resolve-unmerged` proves it unmerged"
        )
        out["result_unknown"] = True
        return out

    try:
        landed = mergeauth.merge_sha_after_rebase(repo, number, before, sleep=sleep, enough_unmerged=enough)
    except mergeauth.MergeStateUnknown as exc:
        out["reread_error"] = str(exc)
        return _unknown(f"{failed or f'gh pr merge {number} exited 0'}; "
                        f"the PR state could not be read afterwards ({exc})")
    if landed is None:
        if enough is None:  # nothing proves a refusal
            return _unknown(f"{failed or f'gh pr merge {number} exited 0'}; a re-read did not show PR "
                            f"#{number} as merged (it may be queued or armed for auto-merge)")
        out["refused"] = failed
        return out

    out["land_sha"] = landed  # the PR is merged: every exit from here names the commit
    if failed and not unfinished:
        out["refused"] = (
            f"{failed}; yet a re-read shows PR #{number} merged at {landed[:12]}, "
            "so the merge is not recorded as this run's"
        )
        return out
    if failed:
        out["note"] = f"{failed}; a re-read shows the PR merged"

    # The landed paths are on the default branch: assert them at the merge
    # SHA itself. A rebase merge commit contains the PR's tree by
    # construction, so the contents API at the landed sha answers directly.
    # An unreadable list is NOT an empty one: a merge whose landing cannot
    # be asserted has not been proven, so it does not report ok.
    checking = "the changed-file list"
    try:
        paths = _pr_changed_paths(repo, number)
        if paths is None:
            out["refused"] = (
                f"merged in name, but the changed-file list could not be read, "
                f"so the landing of {landed[:12]} is unasserted"
            )
            return out
        missing = []
        for checking in paths:
            proc = gh_run.run(["gh", "api", f"repos/{repo}/contents/{checking}?ref={landed}"],
                              errors="replace")  # only the return code is used
            if proc.returncode != 0:
                missing.append(checking)
    # the merge happened: an error here must not lose that
    except (SourceError, OSError, ValueError, subprocess.SubprocessError) as exc:
        why = (gh_run.timeout_message(exc) if isinstance(exc, subprocess.TimeoutExpired)
               else f"{type(exc).__name__}: {exc}")
        out["refused"] = (
            f"merged in name, but {checking} could not be checked ({why}), "
            f"so the landing of {landed[:12]} is unasserted"
        )
        return out
    if missing:
        out["refused"] = (
            f"merged in name; {len(missing)} of {len(paths)} changed paths "
            f"are not on {base} at {landed[:12]}: {missing[:5]}"
        )
        return out

    out.update({
        "ok": True,
        "decision": "executed",
        "land_sha": landed,
        "pr_state": "MERGED",
        "landed_paths": paths,
        "changed_paths_checked": len(paths),
    })
    return out


#: The compare API lists at most this many files, so a list this long may be cut.
_COMPARE_FILES_LIMIT = 300


def _changed_on_both(repo: str, number: int, head: str, base: str) -> list[str]:
    """The paths of PR ``number`` that ``base`` changed too since ``head`` left it; ``SourceError`` unless complete."""
    data = mergeauth.gh_api(f"repos/{repo}/compare/{head}...{quote(base, safe='')}")
    ahead = data.get("ahead_by") if isinstance(data, dict) else None
    if type(ahead) is not int:
        raise SourceError("the comparison of the head with the base has no ahead_by")
    if ahead == 0:
        return []
    files = data.get("files")
    if not isinstance(files, list) or len(files) >= _COMPARE_FILES_LIMIT:
        raise SourceError("the base's changes are not listed completely; if it changed "
                          f"{_COMPARE_FILES_LIMIT} files or more since the branch left it, update the branch with it")
    theirs: set[str] = set()
    for row in files:
        name = row.get("filename") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name:
            raise SourceError("the comparison lists a file without a name")
        theirs.add(name)
        if isinstance(row.get("previous_filename"), str):
            theirs.add(row["previous_filename"])
    ours = _pr_changed_paths(repo, number, include_removed=True)
    if ours is None:
        raise SourceError("the PR's changed-file list could not be read")
    return sorted(theirs & set(ours))


def _pr_changed_paths(repo: str, number: int, *, include_removed: bool = False) -> list[str] | None:
    """Read all files and check REST changed_files. ``include_removed`` also lists deleted files and the
    old name of a renamed one: every path the diff takes something from."""
    endpoint = f"repos/{repo}/pulls/{number}/files?per_page=100"
    try:
        rows = mergeauth._array_rows(mergeauth._gh_api_pages(endpoint), endpoint,
            lambda row: row.get("filename") if isinstance(row.get("filename"), str)
            and row["filename"] else None)
        total = mergeauth.gh_api(f"repos/{repo}/pulls/{number}").get("changed_files")
        if type(total) is not int or total != len(rows):
            return None
        if not all(row.get("status") in {"added", "modified", "removed", "renamed", "copied", "changed", "unchanged"}
                   for row in rows):
            return None
        renamed = [row.get("previous_filename") for row in rows if row["status"] == "renamed"]
        if include_removed and not all(isinstance(name, str) and name for name in renamed):
            return None
    except (SourceError, AttributeError):
        return None
    paths = [row["filename"] for row in rows
             if include_removed or row["status"] != "removed"]
    return paths + renamed if include_removed else paths


def _branch_of(base: str) -> str:
    """`origin/main` -> `main`: the branch name `origin/<branch>` is built from."""
    return base.rsplit("/", 1)[-1] if "/" in base else base


# D-M2: the paths whose change IS the enforcement layer. `.github/workflows/`
# is the CI that judges the PR, the manifest `gates:` block is what
# `apipe check` runs and `.apipe/pipeline/` is the gate code CI runs from the PR
# head — weakening one makes the gate readable rather than satisfied, which is
# exactly what @user's out-of-band approval is for. The manifest's `release:`
# block says who may merge (#829), so the whole file is listed; the guard's
# configuration is the owner's alone.
ENFORCEMENT_PREFIXES = (".github/workflows/", ".apipe/pipeline/", ".claude/hooks/", ".claude/agents/")
ENFORCEMENT_FILES = (".apipe/pipeline.yaml", ".claude/settings.json", ".claude/settings.local.json", ".mcp.json")
# User extensions (roles, steps, extension packages) run inside the line, so a
# change to them is enforcement-layer too (phase 2a).
EXTENSION_PREFIXES = (".apipe/roles/", ".apipe/steps/", ".apipe/extensions/")


def _is_enforcement_path(path: str) -> bool:
    if path.startswith(ENFORCEMENT_PREFIXES + EXTENSION_PREFIXES):
        return True
    return path in ENFORCEMENT_FILES


def _left_to_owner(paths: list[str], owner_paths: Sequence[str]) -> list[str]:
    """Which of ``paths`` the merge nobody watches leaves to the owner (#829): those ``release.owner_paths``
    names, and those of the fixed D-M2 list in another spelling. Case is folded on both sides, because Windows
    and macOS open ``claude.md`` as ``CLAUDE.md``."""
    entries = [entry.casefold() for entry in owner_paths]

    def named(path: str, entry: str) -> bool:
        if entry.endswith("/"):  # a folder from the root, or a link in its place
            return path.startswith(entry) or path == entry[:-1]
        # a file name or an exact path; also a folder from the root written without its slash
        return (path if "/" in entry else path.rsplit("/", 1)[-1]) == entry or path.startswith(entry + "/")

    return [path for path in paths if _is_enforcement_path(path.casefold())
            or any(named(path.casefold(), entry) for entry in entries)]


def _gate_words(manifest: dict) -> set[str]:
    """The words of every gate command of ``manifest``, read as paths from the root and from the gate's
    ``workdir`` (#829). A file of a diff that is one of them belongs to a gate. A word with ``:``, ``,`` or
    ``@`` (a pytest node id, a mount, an ``@args`` file) is read whole and by its parts.

    The limit: this reads words. It does not see what such a script imports or calls, nor a file reached
    by a pattern, as a module (``python -m``), after a ``cd`` or through a variable."""
    gates = manifest.get("gates") or {}
    if not isinstance(gates, dict):
        raise SourceError("gates: is not a mapping")
    words: set[str] = set()
    for gate in gates.values():
        if not isinstance(gate, dict):
            continue
        workdir = gate.get("workdir")
        folders = ["."] + ([workdir] if isinstance(workdir, str) else [])
        for key, command in gate.items():  # cmd, gen_cmd, check_cmd
            if not str(key).endswith("cmd") or not isinstance(command, str):
                continue
            for word in filter(None, re.split(r"""[\s"'`=;&|()<>]+""", command)):
                parts = [word, *filter(None, re.split("[:,@]", word))]
                words.update(posixpath.normpath(posixpath.join(folder, part))
                             for folder in folders for part in parts)
    return words - {"."}


def _gate_commands(repo: str, base: str) -> set[str]:
    """``_gate_words`` of the manifest on branch ``base``, read live; ``SourceError`` unless it can be read."""
    data = mergeauth.gh_api(f"repos/{repo}/contents/.apipe/pipeline.yaml?ref={quote(base, safe='')}")
    if not isinstance(data, dict) or data.get("encoding") != "base64" or not isinstance(data.get("content"), str):
        raise SourceError("GitHub did not return the content of .apipe/pipeline.yaml")
    try:
        manifest = yaml.safe_load(base64.b64decode(data["content"]).decode("utf-8"))
    except (ValueError, yaml.YAMLError) as exc:
        raise SourceError(f".apipe/pipeline.yaml cannot be parsed: {type(exc).__name__}") from exc
    if not isinstance(manifest, dict):
        raise SourceError(".apipe/pipeline.yaml is not a mapping")
    return _gate_words(manifest)


def enforcement_diff_paths(
    repo: str, number: int, paths: list[str] | None = None
) -> dict:
    """D-M2: does this PR's diff touch the enforcement layer?

    `paths=None` means the caller could not read the file list, which is
    NOT the same as a list with no workflows in it. The unreadable case
    comes back as `readable: False` so the executor refuses instead of
    approving on an unestablished fact.
    """
    if paths is None:
        paths = _pr_changed_paths(repo, number, include_removed=True)
    if paths is None:
        return {
            "readable": False,
            "paths": None,
            "enforcement_paths": None,
            "workflow_or_gates": False,
        }
    hits = [p for p in paths if _is_enforcement_path(p)]
    return {
        "readable": True,
        "paths": paths,
        "enforcement_paths": hits,
        "workflow_or_gates": bool(hits),
    }


# The D-M5 conflict assertion, a module attribute so tests can stub the
# seam (production: mergerepo.check_conflicts).
check_conflicts = mergerepo.check_conflicts
