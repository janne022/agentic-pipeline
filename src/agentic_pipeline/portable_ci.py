"""Read-only CI observation bound to a stable open pull request.

This function only observes GitHub. It does not authenticate a reviewer, hold a
lease, persist a wait, or authorize a handoff. A caller must independently check
ownership and re-read this evidence at the transition boundary.
"""
from __future__ import annotations

import re
from typing import Any

from . import ci_verdict, mergeauth

_SHA = re.compile(r"[0-9a-f]{40}")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def _snapshot(repo: str, number: int) -> tuple[str, str, str, str]:
    data = mergeauth.gh_api(f"repos/{repo}/pulls/{number}", attempts=1)
    if not isinstance(data, dict) or type(data.get("number")) is not int or data["number"] != number:
        raise ValueError("invalid pull request response")
    base = data.get("base")
    head = data.get("head")
    if not isinstance(base, dict) or not isinstance(head, dict) or not isinstance(base.get("repo"), dict):
        raise ValueError("invalid pull request response")
    source_repo = base["repo"].get("full_name")
    state, sha, branch, base_sha = data.get("state"), head.get("sha"), base.get("ref"), base.get("sha")
    if (not isinstance(source_repo, str) or source_repo.lower() != repo.lower()
            or state not in {"open", "closed"} or not isinstance(sha, str) or not _SHA.fullmatch(sha)
            or not isinstance(branch, str) or not branch.strip()
            or not isinstance(base_sha, str) or not _SHA.fullmatch(base_sha)):
        raise ValueError("invalid pull request response")
    return state, sha, branch, base_sha


def _required_policy(repo: str, branch: str) -> tuple[tuple[str, int | None], ...]:
    """Read and normalize required contexts without discarding app bindings."""
    checks = mergeauth.required_checks_for_branch(repo, branch)
    if not isinstance(checks, list):
        raise ValueError("invalid required-check policy")
    normalized = set()
    for check in checks:
        if isinstance(check, str):
            name, app_id = check, None
        elif isinstance(check, tuple) and len(check) == 2:
            name, app_id = check
        else:
            raise ValueError("invalid required-check policy")
        if (not isinstance(name, str) or not name.strip()
                or (app_id is not None and (type(app_id) is not int or app_id <= 0))):
            raise ValueError("invalid required-check policy")
        normalized.add((name, app_id))
    return tuple(sorted(normalized, key=lambda item: (item[0], str(item[1]))))


def observe_ci(repo: str, number: int, *, head: str, base_branch: str, base_sha: str) -> dict[str, Any]:
    """Observe current CI for an expected PR snapshot; never accept a supplied verdict.

    ``passed`` is a point-in-time observation, not permission to dispatch or
    merge. Results for closed, changed, malformed, or unreadable PRs fail closed.
    An empty required-check policy remains pending, even if other runs pass.
    PR and required-check policy are compared before and after the read. This
    cannot exclude changes that revert between reads or after return; recheck
    at the trusted handoff and release boundaries.
    """
    if (not isinstance(repo, str) or not _REPOSITORY.fullmatch(repo)
            or any(part in {".", ".."} for part in repo.split("/"))
            or type(number) is not int or number <= 0
            or not isinstance(head, str) or not _SHA.fullmatch(head)
            or not isinstance(base_sha, str) or not _SHA.fullmatch(base_sha)
            or not isinstance(base_branch, str) or not base_branch.strip()):
        return {"state": "invalid", "diagnostic": "invalid expected pull request identity"}
    expected = ("open", head, base_branch, base_sha)
    try:
        before = _snapshot(repo, number)
        if before != expected:
            return {"state": "stale", "diagnostic": "pull request does not match expected open snapshot"}
        policy_before = _required_policy(repo, base_branch)
        if not policy_before:
            return {"state": "pending", "diagnostic": "required-check policy is empty",
                    "repository": repo, "number": number, "head": head,
                    "base_branch": base_branch, "base_sha": base_sha, "required_checks": []}
        receipt = ci_verdict.verdict(repo, number)
        if not isinstance(receipt, dict):
            return {"state": "unavailable", "diagnostic": "invalid CI observation"}
        policy_after = _required_policy(repo, base_branch)
        after = _snapshot(repo, number)
        if after != expected:
            return {"state": "stale", "diagnostic": "pull request changed during CI observation"}
        if policy_after != policy_before:
            return {"state": "stale", "diagnostic": "required-check policy changed during CI observation"}
        state = receipt.get("state")
        if state not in {"passed", "pending", "failed", "auth_error", "transient_error"}:
            return {"state": "unavailable", "diagnostic": "invalid CI observation"}
        if state not in {"auth_error", "transient_error"} and (
                receipt.get("head") != head or receipt.get("base") != base_branch):
            return {"state": "stale", "diagnostic": "CI observation does not match expected snapshot"}
        # Diagnostics may include provider stderr containing credentials. Keep
        # only structured check references, never raw error text.
        safe_ci = {"state": state, "head": receipt.get("head"), "base": receipt.get("base")}
        for key in ("checks", "runs", "failed_jobs"):
            rows = receipt.get(key)
            if isinstance(rows, (list, tuple)):
                safe_ci[key] = [{k: row[k] for k in ("id", "run_id", "name", "status", "conclusion", "html_url") if k in row}
                                for row in rows if isinstance(row, dict)]
        return {"state": state, "repository": repo, "number": number, "head": head,
                "base_branch": base_branch, "base_sha": base_sha,
                "required_checks": [{"context": name, "app_id": app_id} for name, app_id in policy_before],
                "ci": safe_ci}
    except Exception as exc:
        category = ci_verdict._classify(str(exc), repo)
        return {"state": category if category in {"auth_error", "transient_error"} else "unavailable",
                "diagnostic": "GitHub evidence retrieval failed"}
