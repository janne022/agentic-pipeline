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


_TOKEN_SHAPE = r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"


def _label_at(label: str) -> str:
    """A check name only counts where mergedecide writes one: before its status detail or a list comma."""
    return (r"(?<![\w-])" + re.escape(label) +
            r"(?=: (?:\[|never run|commit status|completed/success)|, )")


def _protect_labels(text: str, labels) -> tuple[str, list[str]]:
    """Swap known check-name labels for opaque markers so redaction cannot eat them."""
    kept = []
    for label in sorted({str(item[0] if isinstance(item, tuple) else item) for item in labels}, key=len, reverse=True):
        if (label and len(label) <= 100 and re.fullmatch(r"[\w .()/-]+", label)
                and not re.search(_TOKEN_SHAPE, label) and "bearer" not in label.lower()
                and re.search(_label_at(label), text)):
            marker = f"\ue000{len(kept)}\ue001"
            kept.append(label)
            text = re.sub(_label_at(label), lambda _m, mk=marker: mk, text)
    return text, kept


def _safe_error(error: BaseException, *, labels=()) -> str:
    """Redact credentials from provider text.

    ``labels`` are check names the code itself put into the text (for example a
    check literally named "secrets"). Those names are kept verbatim; everything
    else, including the detail after a label, gets the full redaction. Without
    labels the whole text is redacted (fail closed).
    """
    text, kept = _protect_labels(str(error), labels)
    # Authorization schemes can carry multiple space- or comma-separated values.
    text = re.sub(
        r"(?im)(\b(?:proxy-)?authorization\b[\"']?(?:[ \t]*[=:][ \t]*|[ \t]+))"
        r"(?:\"(?:\\.|[^\"\\\r\n])*(?:\"|(?=\r?$))|"
        r"'(?:\\.|[^'\\\r\n])*(?:'|(?=\r?$))|[^\r\n;]+)",
        r"\1[redacted]", text,
    )
    text = re.sub(
        r"(?im)(\b[\w-]*(?:token|authorization|password|secret)[\w-]*\b[\"']?[ \t]*"
        r"(?:[=:][ \t]*|[ \t]+))(?:\"(?:\\.|[^\"\\\r\n])*(?:\"|(?=\r?$))|"
        r"'(?:\\.|[^'\\\r\n])*(?:'|(?=\r?$))|"
        r"bearer[ \t]+[^\s,;]+|[^\s,;]+)",
        r"\1[redacted]", text,
    )
    text = re.sub(_TOKEN_SHAPE, "[redacted]", text)
    text = re.sub(r"(?i)\bbearer[ \t]+[^\s,;]+", "Bearer [redacted]", text)
    for index, label in enumerate(kept):
        text = text.replace(f"\ue000{index}\ue001", label)
    return text[:1200]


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
            diagnostic = _safe_error(Exception(condition.evidence), labels=required)
            if state == "auth_error":
                diagnostic = _profile_error(diagnostic)
            receipt = CIVerdict(state, head, base, references, run_refs, failed_jobs,
                                diagnostic, 60 if state == "transient_error" else None)
        elif condition.met and not required:
            receipt = CIVerdict("pending", head, base, diagnostic="Required-check policy is empty; review cannot be authorized")
        elif condition.met:
            receipt = CIVerdict("passed", head, base, references, run_refs, failed_jobs,
                                _safe_error(Exception(condition.evidence), labels=required))
        else:
            terminal_failure = any(f"'{outcome}'" in condition.evidence for outcome in (
                "failure", "error", "cancelled", "timed_out", "action_required", "startup_failure",
                "stale", "neutral", "skipped",
            ))
            state = "failed" if terminal_failure else "pending"
            receipt = CIVerdict(state, head, base, references, run_refs, failed_jobs,
                                _safe_error(Exception(condition.evidence), labels=required),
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
