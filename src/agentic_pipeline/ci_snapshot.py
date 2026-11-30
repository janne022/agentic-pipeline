"""Read-only GitHub PR and CI snapshot diagnostic, never release authority.

An observation can become stale immediately, and its caller and CI reader are
not authenticated by this module. Policy or PR identity can change between or
after reads. Do not use it to advance pipeline state.
Run with ``python -m agentic_pipeline.ci_snapshot --help``.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import argparse
import json
import re
import sys

from . import ci_verdict, mergeauth, portable_ci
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
    observation = portable_ci.observe_ci(repo, number, head=expected_head,
                                         base_branch=expected_base, base_sha=before.base_sha)
    after = _snapshot(repo, number, expected_head, expected_base)
    if before != after:
        raise SourceError("PR snapshot changed during CI observation")
    if not isinstance(observation, dict):
        raise SourceError("invalid portable CI observation")
    state = observation.get("state")
    if state in {"invalid", "stale", "unavailable"}:
        raise SourceError("portable CI observation unavailable or stale")
    result = observation.get("ci")
    no_receipt = result is None
    if result is None and state in {"pending", "auth_error", "transient_error"}:
        result = {"state": state, "head": "", "base": "", "diagnostic": observation.get("diagnostic", "")}
    if not isinstance(result, dict) or result.get("state") not in {"passed", "failed", "pending", "auth_error", "transient_error"}:
        raise SourceError("CI observation does not match PR snapshot")
    if result["state"] != state:
        raise SourceError("CI observation has inconsistent state")
    head, base, state = result.get("head"), result.get("base"), result["state"]
    # An early authentication or transient read failure has no PR identity in
    # the CI receipt. Preserve the diagnostic, but never accept conflicting IDs.
    if state in {"auth_error", "transient_error"} or (state == "pending" and no_receipt):
        matches = head in ("", before.head_sha) and base in ("", before.base_ref)
    else:
        matches = head == before.head_sha and base == before.base_ref
    if not matches:
        raise SourceError("CI observation does not match PR snapshot")
    if state in {"pending", "auth_error", "transient_error"} and (head == "" or base == ""):
        # The identity is verified against the stable snapshot above, so echo it where the receipt lacks it.
        result = {**result, "head": head or before.head_sha, "base": base or before.base_ref}
    return {"authoritative": False, "snapshot": asdict(before), "ci": result,
            "required_checks": observation.get("required_checks", [])}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only GitHub PR/CI diagnostic; never authorizes review or merge")
    parser.add_argument("--repo", required=True, help="GitHub OWNER/REPO")
    parser.add_argument("--pr", required=True, type=int, help="pull request number")
    parser.add_argument("--expected-head", required=True, help="full expected PR head SHA")
    parser.add_argument("--expected-base", required=True, help="expected target branch name")
    args = parser.parse_args(argv)
    try:
        result = diagnose(args.repo, args.pr, expected_head=args.expected_head, expected_base=args.expected_base)
    except (SourceError, ValueError) as exc:
        print(json.dumps({"authoritative": False, "error": ci_verdict._safe_error(exc)}, sort_keys=True), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
