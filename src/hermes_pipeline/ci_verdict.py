"""Fail-closed, current-head CI receipt shared by the CI wait entry points."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re

from . import mergeauth, mergedecide, mergerepo
from .mergeauth import SourceError


@dataclass(frozen=True)
class CIVerdict:
    state: str
    head: str
    base: str
    checks: tuple[dict, ...] = ()
    runs: tuple[dict, ...] = ()
    failed_jobs: tuple[dict, ...] = ()
    diagnostic: str = ""
    retry_after: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _safe_error(error: BaseException, *, evidence: bool = False) -> str:
    """Redact credentials from provider text.

    With ``evidence=True`` the text is built from check names and outcomes, so a
    check literally named "secrets" keeps its failure detail: only explicit
    ``name=value`` or quoted ``"name": "value"`` assignments, authorization
    headers, bearer values and well-known token shapes are redacted.
    """
    # Authorization schemes can carry multiple space- or comma-separated values.
    text = re.sub(
        r"(?im)(\b(?:proxy-)?authorization\b[\"']?(?:[ \t]*[=:][ \t]*|[ \t]+))"
        r"(?:\"(?:\\.|[^\"\\\r\n])*(?:\"|(?=\r?$))|"
        r"'(?:\\.|[^'\\\r\n])*(?:'|(?=\r?$))|[^\r\n;]+)",
        r"\1[redacted]", str(error),
    )
    separator = (r"(?:[\"'][ \t]*:[ \t]*|[ \t]*=[ \t]*)" if evidence
                 else r"[\"']?[ \t]*(?:[=:][ \t]*|[ \t]+)")
    text = re.sub(
        r"(?im)(\b[\w-]*(?:token|authorization|password|secret)[\w-]*\b" + separator + ")"
        r"(?:\"(?:\\.|[^\"\\\r\n])*(?:\"|(?=\r?$))|"
        r"'(?:\\.|[^'\\\r\n])*(?:'|(?=\r?$))|"
        r"bearer[ \t]+[^\s,;]+|[^\s,;]+)",
        r"\1[redacted]", text,
    )
    text = re.sub(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})", "[redacted]", text)
    return re.sub(r"(?i)\bbearer[ \t]+[^\s,;]+", "Bearer [redacted]", text)[:1200]


def _profile_error(message: str) -> str:
    profile = Path(os.environ.get("HERMES_HOME", "default")).name or "current"
    return f"profile {profile}: {message}"


def _classify(message: str) -> str:
    text = message.lower()
    if mergeauth._retryable(text):
        return "transient_error"
    if any(code in text for code in ("http 401", "http 403", "resource not accessible", "bad credentials")):
        return "auth_error"
    if any(code in text for code in ("timed out", "timeout", "connection", "http 5")):
        return "transient_error"
    return "pending"


def _pr_state(repo: str, number: int) -> str:
    return mergeauth.gh_api(f"repos/{repo}/pulls/{number}", attempts=1)["state"]


def verdict(repo: str, number: int) -> dict:
    """Read policy + CI for a PR's exact stable head/base; never infer green."""
    head = ""
    base = ""
    try:
        head = mergerepo.pr_oid(repo, number)
        base = mergeauth.pr_base_branch(repo, number)
        if not re.fullmatch(r"[0-9a-fA-F]{40}", head):
            raise SourceError("malformed current PR head SHA")
        required = mergeauth.required_checks_for_branch(repo, base)
        condition = mergedecide._check_contexts(repo, head, base=base, sleep=lambda _: None,
                                                required_checks=required)
        runs = mergeauth.actions_runs_for_sha(repo, head)
        checks = mergeauth.check_runs_for_sha(repo, head)
        statuses = mergeauth.commit_statuses_for_sha(repo, head)
        references = tuple({k: row.get(k) for k in ("id", "name", "status", "conclusion", "html_url") if row.get(k) is not None}
                           for row in checks)
        run_refs = tuple({k: row.get(k) for k in ("id", "name", "status", "conclusion", "html_url") if row.get(k) is not None}
                         for row in runs)
        failed_jobs = []
        jobs_by_run = {}
        for run in runs:
            jobs_by_run[run["id"]] = mergeauth.run_job_outcomes(repo, int(run["id"]))
            for job in jobs_by_run[run["id"]]:
                if job.get("conclusion") not in (None, "success"):
                    failed_jobs.append({k: job.get(k) for k in ("id", "run_id", "name", "status", "conclusion", "html_url") if job.get(k) is not None})
        failed_jobs = tuple(failed_jobs[:50])
        latest = mergedecide._check_contexts(repo, head, base=base, sleep=lambda _: None,
                                             required_checks=required, workflow_runs=runs,
                                             jobs_by_run=jobs_by_run, check_runs=checks,
                                             commit_statuses=statuses)
        if condition.met and not condition.blocked:
            condition = latest
            # A new workflow can be pending before its required job exists.
            if condition.met and any(run.get("status") != "completed" for run in runs):
                condition = mergedecide.Condition("a-required-contexts", False,
                                                 "workflow run still pending at current head")
        if condition.blocked:
            state = _classify(condition.evidence)
            diagnostic = _safe_error(Exception(condition.evidence), evidence=True)
            if state == "auth_error":
                diagnostic = _profile_error(diagnostic)
            receipt = CIVerdict(state, head, base, references, run_refs, failed_jobs,
                                diagnostic, 60 if state == "transient_error" else None)
        elif condition.met and not required:
            receipt = CIVerdict("pending", head, base, diagnostic="Required-check policy is empty; review cannot be authorized")
        elif condition.met:
            receipt = CIVerdict("passed", head, base, references, run_refs, failed_jobs,
                                _safe_error(Exception(condition.evidence), evidence=True))
        else:
            terminal_failure = any(f"'{outcome}'" in condition.evidence for outcome in (
                "failure", "error", "cancelled", "timed_out", "action_required", "startup_failure",
                "stale", "neutral", "skipped",
            ))
            state = "failed" if terminal_failure else "pending"
            receipt = CIVerdict(state, head, base, references, run_refs, failed_jobs,
                                _safe_error(Exception(condition.evidence), evidence=True),
                                60 if state == "pending" else None)
        if (mergerepo.pr_oid(repo, number) != head or
                mergeauth.pr_base_branch(repo, number) != base):
            return CIVerdict("pending", head, base, diagnostic="PR head/base changed during CI read", retry_after=30).to_dict()
        if _pr_state(repo, number) != "open":
            return CIVerdict("pending", head, base, diagnostic="PR is not open; review cannot be authorized").to_dict()
        if mergeauth.required_checks_for_branch(repo, base) != required:
            return CIVerdict("pending", head, base, diagnostic="Required-check policy changed during CI read", retry_after=30).to_dict()
        return receipt.to_dict()
    except Exception as exc:
        message = _safe_error(exc)
        state = _classify(message)
        if state == "auth_error":
            message = _profile_error(message)
        return CIVerdict(state, head, base, diagnostic=message,
                         retry_after=60 if state == "transient_error" else None).to_dict()
