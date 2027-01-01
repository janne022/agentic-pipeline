"""mergeauth — live GitHub evidence reads with named failure modes (t_690fe63b).

One module owns every read the merge decision and its executor use. The
credential here cannot read the Checks API or PR statusCheckRollup (403 for
fine-grained PATs); it CAN read the Actions runs list per head SHA and `gh
pr view`. Those are the sources of record, and every function here:

- reads LIVE at call time (no cache, no caller-supplied claim);
- treats a failure to read as a named outcome ("blocked: <why>"), never as
  a silent "unknown" that a caller might interpret as clean;
- records rate-limit-shaped failures as retryable, with a bounded backoff,
  then gives up with the whole retry receipt in the message.
"""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from . import gh_run

UNSET = "unset"
BARRIER = "barrier"
BLOCKED = "blocked"
POLL_ROUNDS = 10


class SourceError(Exception):
    """An evidence source could not be read. The message names the source."""


class SourceTimeout(SourceError):
    """A read did not finish in time (#771); it may be read again."""


class MergeStateUnknown(SourceError):
    """The re-reads after a merge command ended without showing whether the PR merged (#771)."""


class NotUnmerged(SourceError):
    """A read did not prove the PR unmerged (#789). ``merged`` says that it showed a merge."""

    def __init__(self, message: str, *, merged: bool = False) -> None:
        super().__init__(message)
        self.merged = merged


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _run_gh(args: list[str]) -> str:
    try:
        proc = gh_run.run(args)
    except subprocess.TimeoutExpired as exc:
        raise SourceTimeout(f"gh {' '.join(args)}: {gh_run.timeout_message(exc)}") from exc
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        if not stderr:
            err = "gh exited non-zero with no stderr"
            raise SourceError(f"gh {' '.join(args)}: {err}")
        if "unrecognized output" in stderr and "{" in (proc.stdout or ""):
            # gh emits TUI chatter ("unrecognized output") on piped work;
            # the JSON payload on stdout is still the answer.
            return proc.stdout
        raise SourceError(f"gh {' '.join(args)}: {stderr}")
    return proc.stdout


_RETRY_MARKERS = (
    "api rate limit exceeded",
    "secondary rate limit",
    "http 429",
    "http 502",
    "http 503",
    "http 504",
    "temporarily unavailable",
)


def _retryable(stderr: str) -> bool:
    lowered = (stderr or "").lower()
    return any(m in lowered for m in _RETRY_MARKERS)


def gh_api(
    endpoint: str,
    *,
    attempts: int = 6,
    sleep: Callable[[float], None] = _sleep,
) -> dict:
    """GET a REST endpoint through `gh api`, with receipted retries.

    Rate-limit-shaped failures retry with a growing pause, then give up as
    `blocked: rate-limited`. Any other failure raises the first time, and the
    message keeps the endpoint, so the reader knows what was requested.
    """
    receipts: list[str] = []
    for attempt in range(1, attempts + 1):
        try:
            return _load(_run_gh(["gh", "api", endpoint]))
        except SourceError as exc:
            if not _retryable(str(exc)):
                raise
            receipts.append(f"{attempt}: {exc}")
            if attempt < attempts:
                sleep(2.0 * attempt)
    header = f"blocked: rate-limited across {attempts} attempts: {endpoint}: "
    raise SourceError(header + "; ".join(receipts))


def _load(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SourceError(f"invalid JSON from gh: {exc}") from exc


def pr_mergeability(
    repo: str,
    number: int,
    *,
    sleep: Callable[[float], None] = _sleep,
    initial_wait: float = 4.0,
    rounds: int = POLL_ROUNDS,
) -> dict:
    """Resolve `gh pr view` mergeability, re-polling while GitHub computes.

    `--json` encodes every UNKNOWN flavor as the null value, so the poll is:
    re-request while mergeable is null; give up with a named blocked verdict
    when the polling budget is spent. Each non-final round's state stays in
    the message so a reader can tell "held UNKNOWN and resolved" from
    "UNKNOWN in every round and still blocked".
    """
    fields = ",".join(["mergeable", "mergeStateStatus"])
    argv = ["gh", "pr", "view", str(number), "--repo", repo, "--json", fields]
    receipts: list[str] = []
    for attempt in range(1, rounds + 1):
        if attempt == 1 and initial_wait:
            sleep(initial_wait)
        try:
            data = _load(_run_gh(argv))
        except SourceTimeout as exc:
            receipts.append(f"{gh_run.TIMED_OUT}: {exc}")
            sleep(3.0)
            continue
        raw_m = data.get("mergeable")
        raw_s = data.get("mergeStateStatus")
        if raw_m is not None:
            return {
                "mergeable": raw_m,
                "mergeStateStatus": raw_s or UNSET,
                "polls": len(receipts),
            }
        receipts.append(raw_s or "null")
        sleep(3.0)
    raise SourceError(
        f"blocked: mergeable never resolved for PR #{number} in {rounds} rounds; "
        f"last states seen: {receipts}"
    )


def pr_base_branch(repo: str, number: int) -> str:
    """Read the PR's actual base branch; caller defaults are not evidence."""
    data = _load(_run_gh(["gh", "pr", "view", str(number), "--repo", repo,
                          "--json", "baseRefName"]))
    branch = data.get("baseRefName")
    if not isinstance(branch, str) or not branch:
        raise SourceError(f"PR #{number} has no readable baseRefName")
    return branch


def _gh_api_pages(endpoint: str, *, attempts: int = 6,
                  sleep: Callable[[float], None] = _sleep) -> list[dict]:
    """Read every REST page; a partial or malformed page is an evidence error."""
    argv = ["gh", "api", endpoint, "--paginate", "--slurp"]
    receipts: list[str] = []
    for attempt in range(1, attempts + 1):
        try:
            raw = _run_gh(argv)
            pages = _load(raw)
            if not isinstance(pages, list) or not pages or not all(
                isinstance(page, (dict, list)) for page in pages
            ):
                raise SourceError(f"invalid paginated JSON from {endpoint}: malformed page")
            return pages
        except SourceError as exc:
            if not _retryable(str(exc)):
                raise
            receipts.append(f"{attempt}: {exc}")
            if attempt < attempts:
                sleep(2.0 * attempt)
    raise SourceError(f"blocked: rate-limited across {attempts} attempts: {endpoint}: "
                      + "; ".join(receipts))


def _array_rows(pages: list, endpoint: str, identity: Callable) -> list[dict]:
    """gh's successful --paginate exhausts Link; validate every array page.

    Array endpoints do not declare totals. Nonterminal pages must be full
    (all callers request per_page=100); duplicates/missing identities refuse.
    """
    if not pages or not all(isinstance(page, list) for page in pages):
        raise SourceError(f"malformed array page from {endpoint}")
    if any(len(page) != 100 for page in pages[:-1]) or len(pages[-1]) > 100:
        raise SourceError(f"truncated array page from {endpoint}")
    rows = [row for page in pages for row in page]
    if not all(isinstance(row, dict) for row in rows):
        raise SourceError(f"malformed row from {endpoint}")
    ids = [identity(row) for row in rows]
    if any(value is None for value in ids):
        raise SourceError(f"missing or malformed id from {endpoint}")
    if len(ids) != len(set(ids)):
        raise SourceError(f"duplicate id across pages from {endpoint}")
    return rows


def _positive_id(value) -> bool:
    return type(value) is int and value > 0


def _rows_from_pages(pages: list[dict], key: str, endpoint: str) -> list[dict]:
    rows = []
    declared = set()
    if not pages:
        raise SourceError(f"missing pages from {endpoint}")
    for page in pages:
        if not isinstance(page, dict):
            raise SourceError(f"malformed {key} page from {endpoint}")
        values = page.get(key)
        if not isinstance(values, list) or not all(isinstance(row, dict) for row in values):
            raise SourceError(f"malformed {key} page from {endpoint}")
        total = page.get("total_count")
        if type(total) is not int or total < 0:
            raise SourceError(f"missing or malformed total_count from {endpoint}")
        declared.add(total)
        rows.extend(values)
    if len(declared) != 1:
        raise SourceError(f"inconsistent total_count from {endpoint}")
    if not all(_positive_id(row.get("id")) for row in rows):
        raise SourceError(f"missing or malformed id from {endpoint}")
    ids = [row["id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise SourceError(f"duplicate id across pages from {endpoint}")
    if len(rows) != next(iter(declared)):
        raise SourceError(f"incomplete pagination from {endpoint}: expected {next(iter(declared))}, got {len(rows)}")
    return rows


def actions_runs_for_sha(repo: str, head_sha: str) -> list[dict]:
    """Workflow runs for a head SHA — all pages from the Actions API."""
    endpoint = f"repos/{repo}/actions/runs?head_sha={head_sha}&per_page=100"
    return _rows_from_pages(_gh_api_pages(endpoint), "workflow_runs", endpoint)


# -- the full suite (#829) -------------------------------------------------------

SUITE_SUCCESS = "success"
SUITE_RUNNING = "running"
SUITE_FAILED = "failed"
SUITE_NONE = "none"
SUITE_UNREADABLE = "unreadable"
_UNFINISHED = ("queued", "in_progress", "waiting", "pending", "requested")


class DispatchUnknown(SourceError):
    """A workflow dispatch ended without showing whether GitHub took it."""


@dataclass(frozen=True)
class SuiteEvidence:
    """What GitHub shows about the full suite on one head."""

    state: str  # one of SUITE_*
    detail: str = ""
    run_id: int | None = None


def full_suite_evidence(repo: str, workflow: str, head: str) -> SuiteEvidence:
    """The newest run of ``.github/workflows/<workflow>`` that was dispatched on ``head``, read live.

    Only ``SUITE_SUCCESS`` lets a merge go on. Anything that cannot be read or does not have the expected
    shape is ``SUITE_UNREADABLE``."""
    path = f".github/workflows/{workflow}"
    try:
        runs = actions_runs_for_sha(repo, head)
        for run in runs:
            if run.get("head_sha") != head or not all(isinstance(run.get(key), str) for key in ("path", "event")):
                raise SourceError(f"a malformed or stale workflow run for {head[:12]}")
        mine = [run for run in runs if run["path"] == path and run["event"] == "workflow_dispatch"]
        if not mine:
            return SuiteEvidence(SUITE_NONE, f"no dispatched run of {workflow} at {head[:12]}")
        for run in mine:
            if not (_positive_id(run.get("run_number")) and isinstance(run.get("status"), str)
                    and isinstance(run.get("html_url"), str) and run["html_url"]):
                raise SourceError(f"a malformed run {run['id']} of {workflow}")
        newest = max(mine, key=lambda run: (run["run_number"], run["id"]))
        if newest["id"] != max(run["id"] for run in mine):
            raise SourceError(f"the runs of {workflow} do not show which one is the newest")
        status, conclusion = newest["status"], newest.get("conclusion")
        where = f"run {newest['id']} ({newest['html_url']})"
        if status in _UNFINISHED:
            return SuiteEvidence(SUITE_RUNNING, f"{where} is {status}", newest["id"])
        if status != "completed" or not isinstance(conclusion, str) or not conclusion:
            raise SourceError(f"{where} has status {status!r} and conclusion {conclusion!r}")
        state = SUITE_SUCCESS if conclusion == "success" else SUITE_FAILED
        return SuiteEvidence(state, f"{where} ended {conclusion}", newest["id"])
    except (SourceError, OSError, ValueError, AttributeError, TypeError, KeyError) as exc:
        return SuiteEvidence(SUITE_UNREADABLE, f"{type(exc).__name__}: {exc}")


def pr_branch_at(repo: str, number: int, head: str) -> str:
    """The branch of PR ``number``, only if it is a branch of ``repo`` itself that reads as ``head``."""
    data = gh_api(f"repos/{repo}/pulls/{number}")
    ref = data.get("head") if isinstance(data, dict) else None
    owner = ref.get("repo") if isinstance(ref, dict) else None
    name = owner.get("full_name") if isinstance(owner, dict) else None
    if not isinstance(name, str) or name.casefold() != repo.casefold():
        raise SourceError(f"the branch of PR #{number} does not read as a branch of {repo}")
    branch = ref.get("ref")
    if ref.get("sha") != head or not isinstance(branch, str) or not branch:
        raise SourceError(f"PR #{number} does not read as a branch at {head[:12]}")
    return branch


def dispatch_workflow(repo: str, workflow: str, branch: str, head: str) -> None:
    """Start ``workflow`` on ``branch`` with ``head_sha``; never retried here.

    ``SourceError``: GitHub turned it down. ``DispatchUnknown``: it may or may not have started."""
    argv = ["gh", "api", "--method", "POST", f"repos/{repo}/actions/workflows/{workflow}/dispatches",
            "-f", f"ref={branch}", "-f", f"inputs[head_sha]={head}"]
    try:
        proc = gh_run.run(argv)
    except subprocess.TimeoutExpired as exc:
        raise DispatchUnknown(gh_run.timeout_message(exc)) from exc
    except (OSError, ValueError) as exc:
        raise DispatchUnknown(f"{type(exc).__name__}: {exc}") from exc
    if proc.returncode == 0:
        return
    why = (proc.stderr or "").strip() or f"gh exited {proc.returncode}"
    raise (DispatchUnknown if proc.returncode < 0 else SourceError)(why)


def _no_classic_rules(repo: str) -> bool:
    """Accept only a complete, administrator-visible empty classic-rule list."""
    parts = repo.split("/")
    if len(parts) != 2 or not all(parts):
        raise SourceError("invalid repository for classic branch protection")
    query = ("query($owner:String!,$name:String!){repository(owner:$owner,name:$name)"
             "{viewerPermission branchProtectionRules(first:1){totalCount "
             "pageInfo{hasNextPage} nodes{pattern}}}}")
    data = _load(_run_gh(["gh", "api", "graphql", "-f", f"query={query}",
                          "-f", f"owner={parts[0]}", "-f", f"name={parts[1]}"]))
    if not isinstance(data, dict) or data.get("errors"):
        raise SourceError("classic branch protection rules unreadable")
    repository = (data.get("data") or {}).get("repository") if isinstance(data.get("data"), dict) else None
    if not isinstance(repository, dict) or repository.get("viewerPermission") != "ADMIN":
        raise SourceError("classic branch protection requires administrator visibility")
    rules = repository.get("branchProtectionRules")  # g0:allow:secrets #132 public GraphQL field
    if not isinstance(rules, dict) or type(rules.get("totalCount")) is not int:
        raise SourceError("malformed classic branch protection rule list")
    page = rules.get("pageInfo")
    return (rules["totalCount"] == 0 and rules.get("nodes") == []
            and isinstance(page, dict) and page.get("hasNextPage") is False)


def required_checks_for_branch(repo: str, branch: str) -> list[str]:
    """Required check names from the target branch's active rulesets.

    A successful empty ruleset read means there is no configured check rule;
    unreadable policy is an error, not an empty policy.
    """
    from urllib.parse import quote

    endpoint = f"repos/{repo}/rules/branches/{quote(branch, safe='')}?per_page=100"
    required = set()
    rules = _array_rows(_gh_api_pages(endpoint), endpoint, lambda rule: (
        (rule["ruleset_id"], rule["type"])
        if _positive_id(rule.get("ruleset_id")) and isinstance(rule.get("type"), str)
        and rule["type"] else None))
    for rule in rules:
        if rule["type"] == "required_status_checks":
            parameters = rule.get("parameters")
            checks = parameters.get("required_status_checks") if isinstance(parameters, dict) else None
            if not isinstance(checks, list):
                raise SourceError(f"malformed required checks in {endpoint}")
            for check in checks:
                if not isinstance(check, dict):
                    raise SourceError(f"malformed required check in {endpoint}")
                name, app_id = check.get("context"), check.get("integration_id")
                if not isinstance(name, str) or not name or (app_id is not None and not _positive_id(app_id)):
                    raise SourceError(f"malformed required check in {endpoint}")
                required.add((name, app_id))
    protection = (f"repos/{repo}/branches/{quote(branch, safe='')}"
                  "/protection/required_status_checks")  # g0:allow:secrets t_28a25e85
    try:
        # This endpoint is a singleton object, not a paginated collection.
        # gh still exhausts any Link response; never silently drop another object.
        policies = _gh_api_pages(protection)
        if len(policies) != 1 or not isinstance(policies[0], dict):
            raise SourceError(f"malformed branch protection policy in {protection}")
        policy = policies[0]
    except SourceError as exc:
        if "HTTP 403" in str(exc) or "HTTP 404" in str(exc):
            # Ordinary branch metadata can prove legacy protection is absent
            # without granting Administration:read. Rulesets were read above.
            info = gh_api(f"repos/{repo}/branches/{quote(branch, safe='')}")
            if isinstance(info, dict) and info.get("name") == branch and info.get("protected") is False:
                return sorted(required, key=lambda item: (item[0], str(item[1])))
            protection_info = info.get("protection") if isinstance(info, dict) else None
            if ("HTTP 404" in str(exc) and isinstance(info, dict) and info.get("name") == branch
                    and isinstance(protection_info, dict) and protection_info.get("enabled") is False
                    and _no_classic_rules(repo)):
                return sorted(required, key=lambda item: (item[0], str(item[1])))
        raise
    else:
        contexts = policy.get("contexts")
        checks = policy.get("checks")
        if not isinstance(contexts, list) or not isinstance(checks, list) or not all(
            isinstance(check, dict) for check in checks
        ):
            raise SourceError(f"malformed branch protection checks in {protection}")
        checked_names = {check.get("context") for check in checks
                         if isinstance(check, dict)}
        for name in contexts:
            if not isinstance(name, str) or not name:
                raise SourceError(f"malformed required context in {protection}")
            if name not in checked_names:
                required.add((name, None))
        for check in checks:
            name = check.get("context")
            app_id = check.get("app_id")
            if "app_id" not in check:
                raise SourceError(f"missing app binding in {protection}")
            if app_id == -1:
                app_id = None  # REST's documented "any app" sentinel.
            if not isinstance(name, str) or not name or (app_id is not None and not _positive_id(app_id)):
                raise SourceError(f"malformed required check in {protection}")
            required.add((name, app_id))
    return sorted(required, key=lambda item: (item[0], str(item[1])))


def check_runs_for_sha(repo: str, sha: str) -> list[dict]:
    """All commit check-runs, preserving app identity and head SHA."""
    endpoint = f"repos/{repo}/commits/{sha}/check-runs?per_page=100&filter=all"
    return _rows_from_pages(_gh_api_pages(endpoint), "check_runs", endpoint)


def commit_statuses_for_sha(repo: str, sha: str) -> list[dict]:
    """Read every commit status, newest first, at the immutable commit SHA."""
    endpoint = f"repos/{repo}/commits/{sha}/statuses?per_page=100"
    rows = _array_rows(_gh_api_pages(endpoint), endpoint,
                       lambda row: row.get("id") if _positive_id(row.get("id")) else None)
    if any(not isinstance(row.get("context"), str) or not row["context"]
           or row.get("state") not in {"error", "failure", "pending", "success"} for row in rows):
        raise SourceError(f"malformed commit status from {endpoint}")
    return rows


def run_job_outcomes(repo_owner: str, run_id: int, *, attempts: int = 6,
                     sleep: Callable[[float], None] = _sleep) -> list[dict]:
    """All job rows for one workflow run: name/status/conclusion."""
    endpoint = f"repos/{repo_owner}/actions/runs/{run_id}/jobs?per_page=100&filter=all"
    return _rows_from_pages(_gh_api_pages(endpoint, attempts=attempts, sleep=sleep),
                            "jobs", endpoint)


def run_attempt_jobs(repo: str, run_id: int, attempt: int) -> list[dict]:
    """The job rows of one attempt of a workflow run (#838)."""
    endpoint = f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"
    return _rows_from_pages(_gh_api_pages(endpoint), "jobs", endpoint)


def pulls_of_branch(repo: str, branch: str) -> list[dict]:
    """Every pull request, open or closed, whose head is `branch` of `repo` itself (#838)."""
    from urllib.parse import quote

    owner = repo.split("/")[0]
    endpoint = f"repos/{repo}/pulls?state=all&head={owner}:{quote(branch, safe='/')}&per_page=100"
    return _array_rows(_gh_api_pages(endpoint), endpoint,
                       lambda row: row.get("number") if _positive_id(row.get("number")) else None)


def issue_events(repo: str, number: int) -> list[dict]:
    """The events of one issue or pull request (#838)."""
    endpoint = f"repos/{repo}/issues/{number}/events?per_page=100"
    return _array_rows(_gh_api_pages(endpoint), endpoint,
                       lambda row: row.get("id") if _positive_id(row.get("id")) else None)


def merge_sha_after_rebase(
    repo: str,
    number: int,
    before_sha: str,
    *,
    sleep: Callable[[float], None] = _sleep,
    rounds: int = POLL_ROUNDS,
    enough_unmerged: int | None = None,
) -> str | None:
    """Poll `gh pr view --json mergeCommit` until it moves off `before_sha`.

    Rebase is server-side: the PR head ref goes first, the underlying merge
    commit appears after. A fast reader sees `mergeCommit: null` and must
    wait, not conclude. Returns the post-rebase commit oid, or None when the
    last read succeeded and shows the PR not merged (OPEN or CLOSED).

    ``enough_unmerged`` ends the polling after that many reads that show the PR
    not merged (#789); only for a command whose refusal says nothing was merged.

    Raises `MergeStateUnknown` when the polling ends otherwise (#771): the last
    read timed out, failed, was unreadable, or showed a merge without its
    commit. Not knowing is never reported as "not merged".
    """
    fields = ",".join(["mergeCommit", "state", "mergedAt"])
    argv = ["gh", "pr", "view", str(number), "--repo", repo, "--json", fields]
    unknown = "no read of the PR state was made"  # empty after a read that shows "not merged"
    unmerged = 0
    for _ in range(rounds):
        sleep(4.0)
        try:
            data = _load(_run_gh(argv))
            state, merged_at = data.get("state"), data.get("mergedAt")
            oid = (data.get("mergeCommit") or {}).get("oid")
        # any failed read leaves the state unknown: gh, its start, its bytes, its JSON, its shape
        except (SourceError, OSError, ValueError, AttributeError) as exc:
            unknown = f"{type(exc).__name__}: {exc}"
            continue
        if merged_at and oid and oid != before_sha:
            return oid
        if state in ("OPEN", "CLOSED") and not merged_at:
            unknown = ""
            unmerged += 1
            if state == "CLOSED" or unmerged == enough_unmerged:
                break
        else:
            unknown = f"PR #{number} reads as state {state!r} without a landed merge commit"
    if unknown:
        raise MergeStateUnknown(unknown)
    return None


def pr_merge_state(repo: str, number: int) -> dict:
    """One read of PR ``number``, without polling (#855): ``state`` (OPEN, CLOSED or MERGED), ``merged``,
    ``head_sha`` and ``merge_sha`` (None: GitHub names no merge commit). `SourceError` when it cannot be read."""
    argv = ["gh", "pr", "view", str(number), "--repo", repo, "--json", "state,mergedAt,mergeCommit,headRefOid"]
    try:
        data = _load(_run_gh(argv))
        state, merged_at, head = data["state"], data["mergedAt"], data["headRefOid"]
        oid = (data["mergeCommit"] or {}).get("oid")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SourceError(f"PR #{number} could not be read: {type(exc).__name__}: {exc}") from exc
    if state not in ("OPEN", "CLOSED", "MERGED") or not isinstance(head, str) or not head:
        raise SourceError(f"PR #{number} reads as state {state!r} on head {head!r}")
    return {"state": state, "merged": state == "MERGED" or merged_at is not None, "head_sha": head,
            "merge_sha": oid if isinstance(oid, str) and oid else None}


def unmerged_reads(
    repo: str,
    number: int,
    head_sha: str,
    *,
    sleep: Callable[[float], None],
    rounds: int = POLL_ROUNDS,
) -> list[dict]:
    """Proof for `resolve-unmerged` (#789): every one of ``rounds`` reads, with a pause before each,
    succeeds and shows PR ``number`` OPEN or CLOSED, without ``mergedAt``, a merge commit or an armed
    auto-merge, on ``head_sha``. Anything else raises `NotUnmerged` at once.
    """
    fields = ["state", "mergedAt", "mergeCommit", "headRefOid", "autoMergeRequest"]
    argv = ["gh", "pr", "view", str(number), "--repo", repo, "--json", ",".join(fields)]
    reads = []
    for _ in range(rounds):
        sleep(4.0)
        try:
            data = _load(_run_gh(argv))
        except (SourceError, OSError, ValueError) as exc:
            raise NotUnmerged(f"the PR could not be read: {type(exc).__name__}: {exc}") from exc
        if not isinstance(data, dict) or any(name not in data for name in fields):
            raise NotUnmerged(f"the read of PR #{number} lacks one of {fields}")
        if data["state"] == "MERGED" or data["mergedAt"] is not None or data["mergeCommit"] is not None:
            commit = data["mergeCommit"].get("oid") if isinstance(data["mergeCommit"], dict) else None
            raise NotUnmerged(f"PR #{number} reads as merged (merge commit {commit})", merged=True)
        if data["state"] not in ("OPEN", "CLOSED"):
            raise NotUnmerged(f"PR #{number} reads as state {data['state']!r}")
        if data["headRefOid"] != head_sha:
            raise NotUnmerged(f"PR #{number} is on head {data['headRefOid']}, not the requested {head_sha}")
        if data["autoMergeRequest"] is not None:
            raise NotUnmerged(f"PR #{number} has auto-merge armed, so it may still merge")
        reads.append({"read_at": datetime.now(timezone.utc).isoformat(), **{name: data[name] for name in fields}})
    return reads
