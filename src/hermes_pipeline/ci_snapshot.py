"""Read-only GitHub PR and CI snapshot diagnostic, never release authority.

An observation can become stale immediately, and its caller and CI reader are
not authenticated by this module. Do not use it to advance pipeline state.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re

from . import ci_verdict, mergeauth
from .mergeauth import SourceError

_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")


def _valid_repo(repo: object) -> bool:
    return isinstance(repo, str) and _REPO.fullmatch(repo) is not None and all(
        part not in {".", ".."} for part in repo.split("/")
    )


@dataclass(frozen=True)
class PullSnapshot:
    number: int
    pull_id: int
    repository: str
    repository_id: int
    base_ref: str
    base_sha: str
    head_ref: str
    head_sha: str
    head_repository: str
    head_repository_id: int


def _snapshot(repo: str, number: int, expected_head: str, expected_base: str) -> PullSnapshot:
    raw = mergeauth.gh_api(f"repos/{repo}/pulls/{number}")
    if not isinstance(raw, dict):
        raise SourceError("malformed PR snapshot")
    head, base = raw.get("head"), raw.get("base")
    if not isinstance(head, dict) or not isinstance(base, dict):
        raise SourceError("malformed PR snapshot")
    head_repo, base_repo = head.get("repo"), base.get("repo")
    if not isinstance(head_repo, dict) or not isinstance(base_repo, dict):
        raise SourceError("PR repository identity unavailable")
    base_name, head_name = base_repo.get("full_name"), head_repo.get("full_name")
    if (type(raw.get("number")) is not int or raw["number"] != number
            or type(raw.get("id")) is not int or raw["id"] <= 0
            or raw.get("state") != "open" or "merged_at" not in raw or raw["merged_at"] is not None
            or not isinstance(base_name, str) or base_name.lower() != repo.lower()
            or not _valid_repo(head_name)
            or type(base_repo.get("id")) is not int or base_repo["id"] <= 0
            or type(head_repo.get("id")) is not int or head_repo["id"] <= 0
            or base.get("ref") != expected_base or head.get("sha") != expected_head
            or not isinstance(base.get("sha"), str) or _SHA.fullmatch(base["sha"]) is None
            or not isinstance(head.get("ref"), str) or not head["ref"]):
        raise SourceError("PR snapshot is closed, retargeted, stale or malformed")
    return PullSnapshot(number, raw["id"], base_name.lower(), base_repo["id"], base["ref"], base["sha"],
                        head["ref"], head["sha"], head_name.lower(), head_repo["id"])


def diagnose(repo: str, number: int, *, expected_head: str, expected_base: str) -> dict:
    """Observe a stable expected PR around CI reads; raises on identity uncertainty.

    This is a diagnostic only: even ``ci.state == 'passed'`` must not be used
    as an authenticated CI receipt or an authorization to review or merge.
    """
    if (not _valid_repo(repo)
            or type(number) is not int or number <= 0
            or not isinstance(expected_head, str) or _SHA.fullmatch(expected_head) is None
            or not isinstance(expected_base, str) or not expected_base.strip()
            or expected_base != expected_base.strip()):
        raise ValueError("expected repository, PR number, head SHA and base ref")
    before = _snapshot(repo, number, expected_head, expected_base)
    result = ci_verdict.verdict(repo, number)
    after = _snapshot(repo, number, expected_head, expected_base)
    if before != after:
        raise SourceError("PR snapshot changed during CI observation")
    if (not isinstance(result, dict) or result.get("head") != before.head_sha
            or result.get("base") != before.base_ref
            or result.get("state") not in {"passed", "failed", "pending", "auth_error", "transient_error"}):
        raise SourceError("CI observation does not match PR snapshot")
    return {"authoritative": False, "snapshot": asdict(before), "ci": result}
