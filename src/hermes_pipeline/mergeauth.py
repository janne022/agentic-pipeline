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
from typing import Callable

UNSET = "unset"
BARRIER = "barrier"
BLOCKED = "blocked"
POLL_ROUNDS = 10


class SourceError(Exception):
    """An evidence source could not be read. The message names the source."""


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _run_gh(args: list[str]) -> str:
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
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
    "rate limit",
    "secondary rate",
    "http 429",
    "http 403",
    "http 502",
    "http 503",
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
        data = _load(_run_gh(argv))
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


def _gh_api_pages(endpoint: str, *, attempts: int = 6,
                  sleep: Callable[[float], None] = _sleep) -> list[dict]:
    """Read every REST page; a partial or malformed page is an evidence error."""
    argv = ["gh", "api", endpoint, "--paginate", "--slurp"]
    receipts: list[str] = []
    for attempt in range(1, attempts + 1):
        try:
            raw = _run_gh(argv)
            pages = json.loads(raw)
            if isinstance(pages, dict):
                pages = [pages]
            elif isinstance(pages, list) and pages and isinstance(pages[0], list):
                pages = [page for group in pages for page in group]
            if not isinstance(pages, list) or not all(isinstance(page, dict) for page in pages):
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


def actions_runs_for_sha(repo: str, head_sha: str) -> list[dict]:
    """Workflow runs for a head SHA — all pages from the Actions API."""
    endpoint = f"repos/{repo}/actions/runs?head_sha={head_sha}&per_page=100"
    return [row for page in _gh_api_pages(endpoint)
            for row in page.get("workflow_runs", [])]


def run_job_outcomes(repo_owner: str, run_id: int, *, attempts: int = 6,
                     sleep: Callable[[float], None] = _sleep) -> list[dict]:
    """All job rows for one workflow run: name/status/conclusion."""
    endpoint = f"repos/{repo_owner}/actions/runs/{run_id}/jobs?per_page=100"
    return [row for page in _gh_api_pages(endpoint, attempts=attempts, sleep=sleep)
            for row in page.get("jobs", [])]


def merge_sha_after_rebase(
    repo: str,
    number: int,
    before_sha: str,
    *,
    sleep: Callable[[float], None] = _sleep,
    rounds: int = POLL_ROUNDS,
) -> str | None:
    """Poll `gh pr view --json mergeCommit` until it moves off `before_sha`.

    Rebase is server-side: the PR head ref goes first, the underlying merge
    commit appears after. A fast reader sees `mergeCommit: null` and must
    wait, not conclude. Returns the post-rebase commit oid, or None when the
    polling budget expires (the executor treats that as the timed-out branch).
    """
    fields = ",".join(["mergeCommit", "state", "mergedAt"])
    argv = ["gh", "pr", "view", str(number), "--repo", repo, "--json", fields]
    for _ in range(rounds):
        sleep(4.0)
        data = _load(_run_gh(argv))
        merged_at = data.get("mergedAt")
        oid = (data.get("mergeCommit") or {}).get("oid")
        if merged_at and oid and oid != before_sha:
            return oid
        if data.get("state") != "OPEN":
            break
        continue
    return None
