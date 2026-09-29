"""mergereview — the delegated-review-as-PR-comment evidence (t_690fe63b D-M1b).

Card D-M1(b): a PR is mergeable only when a delegated review is POSTED as a
PR comment by a non-author, at the reviewed head SHA. This module reads that
evidence from the issues-comments API at run time. An unreadable source is a
named failure (`ReviewGhError`), not a silent "no review"; a missing or
wrong-author review is a data answer the caller turns into `not yet`.

What satisfies D-M1b (bound to the gatekeeper skill, not to prose markers):

- The comment is on the PR's issue-comments list (a PR review IS an issue
  comment for this purpose; the card says "posted as a PR comment").
- Its author is not the PR's author. Gatekeeper Pitfalls: "A PR comment
  written by the author is evidence, not an independent review."
- The comment names a 40-hex SHA. Which SHA it names decides staleness:
  `head_sha` in the reviewed set -> the review covers that head.

Author identity comes from `gh api .../issues/<n>/comments` (`user.login`)
against `gh pr view --json author`. `gh` is the only transport this
credential reliably has (GraphQL statusCheckRollup is 403), so it is used
here too, through the same subprocess seam style as mergeauth.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from typing import Callable

# 40-hex anywhere in the comment body. A comment inside a code fence, table
# cell, or bullet list all count: the contract is that the SHA appears, not
# where it appears.
SHA_RE = re.compile(r"\b[0-9a-f]{40}\b")


class ReviewGhError(Exception):
    """A `gh` read failed in a way that is not a policy answer."""


def _sleep(seconds: float) -> None:
    import time
    time.sleep(seconds)


def _load(text: str) -> list[dict]:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReviewGhError(f"invalid JSON from gh: {exc}") from exc
    if not isinstance(parsed, list):
        raise ReviewGhError("issues-comments endpoint did not return a list")
    return parsed


def pr_author(repo: str, number: int) -> str:
    """The PR author's login, via `gh pr view --json author`."""
    argv = [
        "gh", "pr", "view", str(number), "--repo", repo, "--json", "author",
    ]
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise ReviewGhError(
            f"gh {' '.join(argv)}: {(proc.stderr or '').strip()}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ReviewGhError(f"invalid JSON from gh: {exc}") from exc
    author = (data.get("author") or {}).get("login")
    if not isinstance(author, str) or not author:
        raise ReviewGhError(
            f"gh pr view {number}: no author login in the response"
        )
    return author


def issue_comments(
    repo: str,
    number: int,
    *,
    attempts: int = 6,
    sleep: Callable[[float], None] = _sleep,
) -> list[dict]:
    """Every issue comment on PR <number>, oldest first, via gh api."""
    endpoint = f"repos/{repo}/issues/{number}/comments?per_page=100"
    last = ""
    for attempt in range(1, attempts + 1):
        proc = subprocess.run(
            ["gh", "api", endpoint],
            capture_output=True, text=True, check=False,
        )
        if proc.returncode == 0:
            return _load(proc.stdout)
        last = (proc.stderr or "").strip()
        lowered = last.lower()
        if any(
            m in lowered
            for m in ("rate limit", "secondary rate", "http 403",
                      "http 502", "http 503")
        ):
            if attempt < attempts:
                sleep(2.0 * attempt)
                continue
            break  # budget exhausted -> fall through to the blocked verdict
        raise ReviewGhError(f"gh api {endpoint}: {last}")
    raise ReviewGhError(
        f"blocked: rate-limited across {attempts} attempts: {endpoint}: {last}"
    )


@dataclass
class ReviewEvidence:
    """The review-post fact, and the reads that established it."""

    present: bool
    author: str | None = None
    per_sha: dict[str, list[str]] = field(default_factory=dict)
    pr_author: str | None = None
    note: str = ""

    def citations_for(self, sha: str) -> list[str]:
        """Authors whose comments cite `sha` — the reviewed-head set."""
        return sorted(self.per_sha.get(sha, []))


VERDICT_RE = re.compile(
    r"(?im)^\s*(?:##+\s*QA review\b|reviewer\s*:\s*[@`]?[A-Za-z0-9._-]+)"
)

# The verdict's SIGN (t_7bbedf51). Citing the head is not enough: a blocking
# verdict must not open the merge gate. Negative is matched first, so a body
# carrying both signs inside itself reads as blocking — fail closed.
#
# The count matters, not the word: `0 blocking` is a clean sheet, `1 blocking`
# is a blocking finding, and "blocking" alone names nothing.
NEGATIVE_SIGN_RE = re.compile(
    r"request[ _-]?changes|changes[ _-]?requested|\b[1-9]\d*\s+blocking\b",
    re.I,
)
POSITIVE_SIGN_RE = re.compile(
    r"\bapprove[ds]?\b|\blgtm\b|\b0\s+blocking\b", re.I
)


def verdict_sign(body: str) -> str | None:
    """`"negative"`, `"positive"`, or `None` for a body that names no sign.

    Negative wins: a body carrying both a `REQUEST CHANGES` and an `APPROVE`
    is a blocking review. An unsigned body is not negative — a plain
    non-author comment is still a review (`review_comments` keeps it).
    """
    if NEGATIVE_SIGN_RE.search(body):
        return "negative"
    if POSITIVE_SIGN_RE.search(body):
        return "positive"
    return None


def review_comments(
    repo: str, number: int, *, sleep: Callable[[float], None] = _sleep
) -> list[dict]:
    """Review comments as author-tagged rows, including Hermes' own verdicts.

    A NON-author comment is always a candidate.

    The author's own comment is a candidate only when it carries a Hermes
    verdict marker (janne 2026-09-27: reviews happen inside Hermes). Hermes
    posts every comment as the repository owner, so the GitHub account cannot
    establish independence here — the marker does, and it names the reviewing
    agent, which is distinct from the implementer by construction. A plain
    author comment still does not count, so the gate has not been widened to
    "any comment".
    """
    author = pr_author(repo, number)
    rows: list[dict] = []
    for comment in issue_comments(repo, number, sleep=sleep):
        user = comment.get("user") or {}
        login = user.get("login")
        if not isinstance(login, str) or not login:
            continue
        body = comment.get("body") or ""
        verdict = bool(VERDICT_RE.search(body))
        if login == author and not verdict:
            continue
        shas = sorted(set(SHA_RE.findall(body)))
        rows.append({"author": login, "shas": shas, "verdict": verdict,
                     "sign": verdict_sign(body),
                     "created_at": comment.get("created_at")})
    return rows
