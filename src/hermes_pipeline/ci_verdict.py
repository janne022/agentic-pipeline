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


def _safe_error(error: BaseException) -> str:
    # Authorization schemes can carry multiple space- or comma-separated values.
    text = re.sub(
        r"(?im)(\b(?:proxy-)?authorization\b[\"']?(?:[ \t]*[=:][ \t]*|[ \t]+))"
        r"(?:\"(?:\\.|[^\"\\\r\n])*(?:\"|(?=\r?$))|"
        r"'(?:\\.|[^'\\\r\n])*(?:'|(?=\r?$))|[^\r\n;]+)",
        r"\1[redacted]", str(error),
    )
    text = re.sub(
        r"(?im)(\b[\w-]*(?:token|authorization|password|secret)[\w-]*\b[\"']?[ \t]*"
        r"(?:[=:][ \t]*|[ \t]+))(?:\"(?:\\.|[^\"\\\r\n])*(?:\"|(?=\r?$))|"
        r"'(?:\\.|[^'\\\r\n])*(?:'|(?=\r?$))|"
        r"bearer[ \t]+[^\s,;]+|[^\s,;]+)",
        r"\1[redacted]", text,
    )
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
        condition = mergedecide._check_contexts(repo, head, base=base, sleep=lambda _: None)
        runs = mergeauth.actions_runs_for_sha(repo, head)
        required = mergeauth.required_checks_for_branch(repo, base)
        needs_check_api = any(isinstance(item, tuple) and item[1] is not None for item in required)
        checks = mergeauth.check_runs_for_sha(repo, head) if needs_check_api else []
        references = tuple({k: row.get(k) for k in ("id", "name", "status", "conclusion", "html_url") if row.get(k) is not None}
                           for row in checks)
        run_refs = tuple({k: row.get(k) for k in ("id", "name", "status", "conclusion", "html_url") if row.get(k) is not None}
                         for row in runs)
        failed_jobs = []
        for run in runs:
            for job in mergeauth.run_job_outcomes(repo, int(run["id"])):
                if job.get("conclusion") not in (None, "success"):
                    failed_jobs.append({k: job.get(k) for k in ("id", "run_id", "name", "status", "conclusion", "html_url") if job.get(k) is not None})
        failed_jobs = tuple(failed_jobs[:50])
        if condition.blocked:
            state = _classify(condition.evidence)
            diagnostic = _safe_error(Exception(condition.evidence))
            if state == "auth_error":
                diagnostic = _profile_error(diagnostic)
            receipt = CIVerdict(state, head, base, references, run_refs, failed_jobs,
                                diagnostic, 60 if state == "transient_error" else None)
        elif condition.met and not required:
            receipt = CIVerdict("pending", head, base, diagnostic="Required-check policy is empty; review cannot be authorized")
        elif condition.met:
            receipt = CIVerdict("passed", head, base, references, run_refs, failed_jobs, _safe_error(Exception(condition.evidence)))
        else:
            terminal_failure = any(f"'{outcome}'" in condition.evidence for outcome in (
                "failure", "cancelled", "timed_out", "action_required", "startup_failure",
                "stale", "neutral", "skipped",
            ))
            state = "failed" if terminal_failure else "pending"
            receipt = CIVerdict(state, head, base, references, run_refs, failed_jobs, _safe_error(Exception(condition.evidence)),
                                60 if state == "pending" else None)
        if (mergerepo.pr_oid(repo, number) != head or
                mergeauth.pr_base_branch(repo, number) != base):
            return CIVerdict("pending", head, base, diagnostic="PR head/base changed during CI read", retry_after=30).to_dict()
        if _pr_state(repo, number) != "open":
            return CIVerdict("pending", head, base, diagnostic="PR is not open; review cannot be authorized").to_dict()
        return receipt.to_dict()
    except Exception as exc:
        message = _safe_error(exc)
        state = _classify(message)
        if state == "auth_error":
            message = _profile_error(message)
        return CIVerdict(state, head, base, diagnostic=message,
                         retry_after=60 if state == "transient_error" else None).to_dict()
