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
- The comment names a hex SHA of at least 7 characters (git's own minimum
  abbreviation). Which SHA it names decides staleness: a citation that is a
  prefix of `head_sha` covers that head (`names_head`).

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

# A SHA citation as reviewers actually write it: 7-40 hex anywhere in the
# comment body. A citation inside a code fence, table cell, or bullet list all
# count: the contract is that the SHA appears, not where it appears.
#
# The floor is 7 because that is git's own minimum abbreviation (`core.abbrev`
# never goes below 7). Requiring the full 40 read the conventional short
# citation — what every reviewer actually writes, `Head 7348959acd` — as no
# citation at all, so approved PRs read as unreviewed (t_23fd4143).
CITATION_RE = re.compile(r"\b[0-9a-f]{7,40}\b")

# The full 40-hex SHA, as a real verdict body posts its head. Deliberately
# narrower than CITATION_RE: a posted body also carries CI run ids, sha256
# fingerprints and base/other refs, so the full-width read is what names "the
# head this body posts" — the verdict corpus fixture derives the head from it.
SHA_RE = re.compile(r"\b[0-9a-f]{40}\b")


def names_head(shas: list[str], head: str) -> bool:
    """True when any cited SHA names `head`.

    Citations are conventionally short, so the comparison is prefix-based in
    one direction only: a citation may be any prefix of the head, the head is
    never truncated to meet a citation. 7 hex characters is the ambiguity
    floor CITATION_RE enforces — below it a hex run is prose, not a citation.

    ponytail: a 7-hex citation can collide with a different commit sharing
    that prefix. Raise the floor, or resolve the abbreviation against the
    repository, if a real verdict ever lands on a colliding head.
    """
    return any(head.startswith(s) for s in shas)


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
            ["gh", "api", endpoint, "--paginate", "--slurp"],
            capture_output=True, text=True, check=False,
        )
        if proc.returncode == 0:
            pages = _load(proc.stdout)
            if pages and isinstance(pages[0], dict):
                pages = [pages]
            if not all(isinstance(page, list) for page in pages):
                raise ReviewGhError("issues-comments pagination returned a non-list page")
            rows = [row for page in pages for row in page]
            if not all(isinstance(row, dict) for row in rows):
                raise ReviewGhError("issues-comments pagination returned malformed row")
            ids = [row["id"] for row in rows if "id" in row]
            if ids and len(ids) != len(rows):
                raise ReviewGhError("issues-comments pagination returned incomplete IDs")
            if len(ids) != len(set(ids)):
                raise ReviewGhError("issues-comments pagination returned duplicate ids")
            return rows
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


# Markdown emphasis around the label is tolerated (t_79a27aa7): the house
# posted `**Reviewer: `qa-judge`.**` on PR #16 and the gate read it as no
# review at all. Only the label's emphasis is optional — the marker still
# starts a line, still names the reviewing agent, and the same words inside a
# sentence still do not match (there is no space allowed between the emphasis
# and the label, so a `* reviewer:` bullet is not read as emphasis either).
#
# THE ACCEPTED VERDICT VOCABULARY (t_4ec91239) — the one place to change it:
#
#   `## QA review`                    plain verdict
#   `## QA review round 2`            plain verdict, round named after
#   `## QA round N re-review`         re-review of an earlier round
#   `## QA round N follow-up`         the reply to a round's findings
#   `reviewer: <agent>`               the machine label (any emphasis)
#
# The heading is matched as a stable PREFIX — `## QA ` plus a review-ish word
# (`review`/`re-review`, or `follow-up`) with an optional `round N` on either
# side — rather than enumerating today's phrasings. qa-judge's real verdicts
# (PR #41: `## QA round 2 re-review — APPROVE at ...`) were dropped by the old
# literal `## QA review` before any SHA was read, so an approved head read as
# stale. A heading with no verdict word (`## QA notes`) is still not a marker.
VERDICT_RE = re.compile(
    r"(?im)^\s*[*_]{0,3}(?:"
    r"##+\s*QA\s+(?:(?:round\s+\d+)\s+)?"
    r"(?:re[-\s]?review|review|follow[-\s]?up)\b"
    r"|reviewer\s*:\s*[@`]?[A-Za-z0-9._-]+"
    r")"
)

# The verdict's SIGN (t_7bbedf51). Citing the head is not enough: a blocking
# verdict must not open the merge gate. Negative is matched first, so a body
# carrying both signs inside itself reads as blocking — fail closed.
#
# Two things in a real verdict body are NOT its verdict:
#
#   * quoted material. PR #53's APPROVE quotes the grep that describes this
#     very bug, so `REQUEST[ _-]?changes` matched a *string the review is
#     about*. Fences and inline spans are blanked before matching.
#   * the house label "Round-1 blocking: fixed at the root". The `-` before
#     the round number is a word boundary, so a bare `\b` read a round number
#     as this review's blocking count (PRs #44, #26 round 2s).
#     ponytail: `(?<![\w-])` covers the hyphenated label only; "Round 1
#     blocking" written with a space still reads as a count. Over-blocking is
#     the safe direction, and no posted verdict uses that shape.
#
# The count matters, not the word: `0 blocking` is a clean sheet, `1 blocking`
# is a blocking finding, and "blocking" alone names nothing.
_FENCE_RE = re.compile(r"(?ms)^\s*(?:```|~~~).*?^\s*(?:```|~~~)\s*$")
_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")
NEGATIVE_SIGN_RE = re.compile(
    r"request[ _-]?changes"                 # REQUEST CHANGES / REQUEST_CHANGES
    r"|changes[ _-]?requested"              # CHANGES_REQUESTED
    r"|(?<![\w-])[1-9]\d*\s+blocking\b"     # "2 blocking, 3 advisory"
    r"|\bblocking\b\s*[:—–-]\s*[1-9]\d*\b",  # "Blocking: 2 findings"
    re.I,
)
POSITIVE_SIGN_RE = re.compile(
    r"\bapprove[ds]?\b|\blgtm\b|\b0\s+blocking\b", re.I
)


def unquoted(body: str) -> str:
    """`body` with fenced blocks and inline code spans blanked out.

    A review that *quotes* a string — a grep pattern, a diff line, the
    requirement it was written against — is not declaring that string as its
    verdict. PR #53's APPROVE quotes `grep -rn 'REQUEST_CHANGES|APPROVE'
    src/`; reading the quote is what made an approval look blocking.
    """
    return _CODE_SPAN_RE.sub(" ", _FENCE_RE.sub(" ", body))


def _sign(body: str) -> tuple[str | None, str]:
    """The sign, and the text that decided it (the evidence names the match)."""
    text = unquoted(body)
    negative = NEGATIVE_SIGN_RE.search(text)
    if negative:
        return "negative", negative.group(0)
    positive = POSITIVE_SIGN_RE.search(text)
    if positive:
        return "positive", positive.group(0)
    return None, ""


def verdict_sign(body: str) -> str | None:
    """`"negative"`, `"positive"`, or `None` for a body that names no sign.

    Negative wins: a body carrying both a `REQUEST CHANGES` and an `APPROVE`
    is a blocking review. An unsigned body is not negative — a plain
    non-author comment is still a review (`review_comments` keeps it).
    """
    return _sign(body)[0]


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
        shas = sorted(set(CITATION_RE.findall(body)))
        sign, matched = _sign(body)
        rows.append({"author": login, "shas": shas, "verdict": verdict,
                     "sign": sign, "sign_match": matched,
                     "created_at": comment.get("created_at"),
                     "id": comment.get("id"),
                     "html_url": comment.get("html_url")})
    return rows
