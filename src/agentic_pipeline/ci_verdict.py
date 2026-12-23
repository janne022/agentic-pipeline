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
    #: #744: the state is ``pending`` only because ``_classify`` did not recognise a read error.
    unrecognised_error: bool = False
    #: #756: of a ``failed`` receipt, the required checks that ran to a result, as ``{name, conclusion, url}``.
    #: #792: a ``cancelled`` one whose own job has a failed step also carries ``failed_step``.
    required_failures: tuple[dict, ...] = ()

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
    text = re.sub(r"(?i)\bbearer[ \t]+[^\s,;]+", "Bearer [redacted]", text)
    return _GH_TOKEN.sub("[redacted]", text)[:1200]


_GH_TOKEN = re.compile(r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")
_NAME_TOKEN = re.compile(_GH_TOKEN.pattern + r"|(?i:bearer)[ \t]+[^ \t,;]+")
_PREFIX = re.compile(r"base '[A-Za-z0-9_./-]+' required checks at head [0-9a-f]{12}: ")
_ENUM = r"(?:'[a-z_]+'|None)"
_DETAIL = re.compile(r"never run or missing required app|commit status '[a-z_]+'|"
                     + re.escape("[") + r"(?:[(]" + _ENUM + ", " + _ENUM + r"[)](?:, )?)*" + re.escape("]"))


def _safe_evidence(evidence: str, required) -> str:
    """Redact CI evidence built by mergedecide._check_contexts without hiding check names.

    Only text that exactly matches the shapes that function builds from policy check
    names and GitHub status enums keeps its names. Anything else is redacted like any
    provider error (fail closed), so a keyword-named check cannot shield other text.
    """
    names = {str(item[0] if isinstance(item, tuple) else item) for item in required}
    ordered = ", ".join(str(item[0] if isinstance(item, tuple) else item) for item in required)
    done = re.fullmatch(r"(.*): completed/success at head [0-9a-f]{12}", evidence, re.S)
    if done and ordered and done.group(1) == ordered:
        return _NAME_TOKEN.sub("[redacted]", evidence)[:1200]
    prefix = _PREFIX.match(evidence)
    if prefix:
        pieces = evidence[prefix.end():].split("; ")
        kept = True
        for piece in pieces:
            name, sep, detail = piece.partition(": ")
            if not sep or name not in names or not _DETAIL.fullmatch(detail):
                kept = False
                break
        if kept:
            return _NAME_TOKEN.sub("[redacted]", evidence)[:1200]
    return _safe_error(Exception(evidence))


def _profile_error(message: str) -> str:
    profile = Path(os.environ.get("HERMES_HOME", "default")).name or "current"
    return f"profile {profile}: {message}"


# #765: a lasting error wins over any network word.
_CERTIFICATE_ERRORS = ("x509:", "tls: failed to verify certificate", "tls: bad certificate")
_LASTING_ERRORS = ("unknown flag", "http 404", "could not resolve to a", "invalid json from gh",
                   "invalid paginated json")
# Rate limits that mergeauth does not retry. Like its markers, they win over the HTTP 403 they can come with.
_RATE_LIMITS = ("api rate limit already exceeded",)
_NETWORK_ERRORS = (
    # broad on purpose: an outage has many spellings, and names are removed before matching
    "timed out", "timeout", "connection", "http 5", "http 408",
    # what gh and Go's HTTP client print without one of those words
    "unexpected eof", '": eof', "broken pipe", "no route to host", "network is unreachable",
    "unreachable network", "unreachable host", "server sent goaway", "graceful shutdown goaway",
    "client conn is closed", "stream error: stream id", "context deadline exceeded",
    # DNS: gh replaces a Go DNSError with "error connecting to <host>"
    "error connecting to ", "server misbehaving", "temporary failure in name resolution",
    # proxy CONNECT status texts
    "bad gateway", "service unavailable",
)


def _error_text(message: str, repo: str) -> str:
    """The message without what we sent: command line, URLs, endpoints, repository and branch names.

    A name such as ``connection-timeout`` must not make its own error look transient. Check names are
    only in unblocked evidence, which is never classified.
    """
    text = re.sub(r"\bgh (?:api|pr) [^\n]*?: |\bCommand '\[[^\n]*?\]'", " ", message)
    text = re.sub(r"""https?://[^\s"')]+|\brepos/\S+""", "url", text)
    text = re.sub(r"""\bbase (['"])[^\n]*?\1 """, "base ", text)
    if repo:
        text = re.sub(rf"(?i)(?<![\w./-]){re.escape(repo)}(?![\w/-])", "repository", text)
    return text.lower()


def _classify(message: str, repo: str = "") -> str:
    text = _error_text(message, repo)
    if any(marker in text for marker in _CERTIFICATE_ERRORS):
        return "pending"  # waiting does not repair a certificate, even one a proxy presents
    if mergeauth._retryable(text) or any(marker in text for marker in _RATE_LIMITS):
        return "transient_error"
    if any(code in text for code in ("http 401", "http 403", "resource not accessible", "bad credentials")):
        return "auth_error"
    if any(marker in text for marker in _LASTING_ERRORS):
        return "pending"
    if any(marker in text for marker in _NETWORK_ERRORS):
        return "transient_error"
    return "pending"


def _failed_step(job: dict | None, name: str, check_id: int, head: str) -> str | None:
    """The first failed step of ``job``, if it is the cancelled job behind check ``check_id`` of ``name`` at ``head``.

    A job's id is its check-run id. Anything missing or different gives None: the check stays "cancelled"."""
    if (not job or job.get("head_sha") != head or job.get("name") != name or job.get("status") != "completed"
            or job.get("conclusion") != "cancelled"
            or not str(job.get("check_run_url")).endswith(f"/check-runs/{check_id}")):
        return None
    steps = job.get("steps")
    for step in steps if isinstance(steps, list) else ():
        if isinstance(step, dict) and step.get("conclusion") == "failure" and isinstance(step.get("name"), str):
            text = " ".join(_safe_error(Exception(step["name"])).split())[:200]
            if text:
                return text
    return None


def _cancelled_after_failure(name: str, required, checks, jobs: dict, head: str) -> tuple[str, str] | None:
    """(failed step, job url) when the cancelled required check ``name`` failed before it was cancelled (#792).

    ``ci.cancel_run_on_failure`` makes a failing job cancel its own run. The newest job of the check decides: an
    older one that a later run superseded says nothing, and a newer success, running job or job cancelled from
    outside leaves the check "cancelled". Reads nothing: ``jobs`` is the listing the verdict already has."""
    found = None
    for item in required:
        context, app_id = item if isinstance(item, tuple) else (item, None)
        if context != name:
            continue
        matches = [c for c in checks if c.get("name") == name
                   and (app_id is None or (c.get("app") or {}).get("id") == app_id)]
        if app_id is None:
            matches += [j for j in jobs.values() if j.get("name") == name]
        if not matches or not all(mergeauth._positive_id(m.get("id")) for m in matches):
            return None
        newest = max(matches, key=lambda m: m["id"])
        if any(m.get("status") != "completed" for m in matches) or newest.get("conclusion") == "success":
            return None
        if newest.get("conclusion") != "cancelled":
            continue  # its own row names that conclusion
        job = jobs.get(newest["id"])
        step = _failed_step(job, name, newest["id"], head)
        if step is None:
            return None
        found = step, _safe_error(Exception(str(job.get("html_url") or "")))
    return found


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
            state = _classify(condition.evidence, repo)
            diagnostic = _safe_error(Exception(condition.evidence))
            if state == "auth_error":
                diagnostic = _profile_error(diagnostic)
            receipt = CIVerdict(state, head, base, references, run_refs, failed_jobs,
                                diagnostic, 60 if state == "transient_error" else None,
                                unrecognised_error=state == "pending")
        elif condition.met and not required:
            receipt = CIVerdict("pending", head, base, diagnostic="Required-check policy is empty; review cannot be authorized")
        elif condition.met:
            receipt = CIVerdict("passed", head, base, references, run_refs, failed_jobs,
                                _safe_evidence(condition.evidence, required))
        else:
            terminal_failure = any(f"'{outcome}'" in condition.evidence for outcome in (
                "failure", "error", "cancelled", "timed_out", "action_required", "startup_failure",
                "stale", "neutral", "skipped",
            ))
            state = "failed" if terminal_failure else "pending"
            diagnostic = _safe_evidence(condition.evidence, required)
            required_failures = []
            jobs = {job["id"]: job for rows in jobs_by_run.values() for job in rows
                    if mergeauth._positive_id(job.get("id"))}
            for row in getattr(condition, "failures", ())[:50] if state == "failed" else ():
                clean = {k: (_safe_error(v) if k == "url" else _NAME_TOKEN.sub("[redacted]", v))
                         for k, v in row.items()}
                after = (_cancelled_after_failure(row["name"], required, checks, jobs, head)
                         if row["conclusion"] == "cancelled" else None)
                if after:
                    clean["failed_step"], clean["url"] = after[0], after[1] or clean["url"]
                    diagnostic += f"; {clean['name'][:100]} was cancelled after step {after[0]!r} failed"
                required_failures.append(clean)
            receipt = CIVerdict(state, head, base, references, run_refs, failed_jobs, diagnostic,
                                60 if state == "pending" else None,
                                required_failures=tuple(required_failures))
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
        state = _classify(message, repo)
        if state == "auth_error":
            message = _profile_error(message)
        return CIVerdict(state, head, base, diagnostic=message,
                         retry_after=60 if state == "transient_error" else None,
                         unrecognised_error=state == "pending").to_dict()
