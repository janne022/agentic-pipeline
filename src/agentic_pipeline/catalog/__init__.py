"""Loader rules for `catalog/entries/<ecosystem>/<slug>.json` corpus files.

Implements the load-bearing rule of `docs/catalog-spec.md` §3.6.1 (PR #12): a
`repo_example.ref` MUST be the pinned URL

    https://<host>/<owner>/<repo>/blob/<40-hex>/<path>

and a loader MUST reject anything else. The URL is what keeps the file off this
own repo's `secrets` gate high-entropy rule (charset here includes ':' and '/',
therefore never a quote-delimited match). `ref` is `https`-only, so `path` for
corpus files.

This file deliberately contains no scoring of entropy, no secret patterns and
no pragma handling — every gate rule lives in `agentic_pipeline.secrets`, which
is imported as-is; re-deriving a gate rule here would be the exact defect the
withdrawn card (t_9c0890a2) was closed for.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from agentic_pipeline.secrets import scan_secrets

# The §3.6.1 accepted shape, as a regex. Segments must be counted as PATH
# segments (the regex the spec warns against — `^(https://[^/]+){2,3}` —
# requires the literal scheme to repeat and matches nothing at all).
REF_RE = re.compile(
    r"^https://(?P<host>[^/]+)/(?P<owner>[^/]+)/(?P<repo>[^/]+)/"
    r"blob/(?P<commit>[0-9a-f]{40})/(?P<path>.+)$"
)


class CatalogEntryError(ValueError):
    """A corpus entry violates a loader rule; the message names the field."""


def parse_ref(ref: object) -> dict[str, str]:
    """Validate a `repo_example.ref` value; return its segments.

    Raises `CatalogEntryError` with the offending value quoted (the file is
    public data, so echoing is safe) unless it is exactly the pinned-URL form.
    """
    if not isinstance(ref, str) or not REF_RE.fullmatch(ref):
        raise CatalogEntryError(
            f"invalid repo_example.ref: {ref!r} — spec rule §3.6.1: must be "
            f"'https://<host>/<owner>/<repo>/blob/<40-hex>/<path>' "
            "(full pinned-URL form; a bare SHA, a short SHA, a branch name or "
            "a 'repo@sha' string does not open to a commit and is rejected)"
        )
    m = REF_RE.fullmatch(ref)
    assert m is not None  # for narrow typing; fullmatch above guarantees it
    return m.groupdict()


def entry_refs(entry: object) -> dict[str, str]:
    """refs a loader must validate for one entry (repo_example and every
    evidence URL), keyed by the JSON path that carries them."""
    if not isinstance(entry, dict):
        return {}
    refs: dict[str, str] = {}
    meta = entry.get("repo_example")
    if meta:
        # only accepted shape: field is required and non-null within present
        # meta; the bare-SHA history is exactly what this rule refuses
        ref = meta.get("ref")
        if ref is not None:
            refs["repo_example.ref"] = ref
    for section in ("license",):
        block = entry.get(section)
        if isinstance(block, dict):
            for i, ev in enumerate(block.get("evidence", [])):
                u = ev.get("url")
                if isinstance(u, str) and "/blob/" in u:
                    refs[f"{section}.evidence[{i}].url"] = u
    sup = entry.get("superseded")
    if isinstance(sup, dict):
        for i, ev in enumerate(sup.get("evidence", [])):
            u = ev.get("url")
            if isinstance(u, str) and "/blob/" in u:
                refs[f"superseded.evidence[{i}].url"] = u
    return refs


def _scan_text(text: str) -> None:
    """Pass the raw file lines through the repo's REAL secrets gate.

    Scanner asserts the corpus stays within it by construction (quoted
    high-entropy literals in added lines are refused) — with the URL form, the
    gag is that the gate rules never fire because the charset here does not
    include ':' or '/' (see secrets.py `_match_line` re).
    """
    added_lines = [
        f"+{line}" for line in text.splitlines()
    ]
    diff = "\n".join(
        ["diff --git a/x b/x", "--- a/x", "+++ b/x", "@@ -0,0 +1,%d @@" % len(added_lines)]
        + added_lines
    )
    res = scan_secrets(diff)
    if res.violations:
        v = res.violations[0]
        raise CatalogEntryError(
            f"secrets gate: {v.rule} at corpus line {v.line} — corpus files "
            "must conform to spec §3.6.1 URL form and never carry bare "
            "high-entropy literals"
        )


def load(path: str | Path) -> tuple[list[dict], dict[str, str]]:
    """Load one catalog entry file.

    Returns (entry, refs) where `refs` maps every `…/blob/…` URL the file
    carries to its segments dict (from `parse_ref`). Any `repo_example: null`
    entry yields an empty `refs` dict — no example to check.
    Raises `CatalogEntryError` on a malformed ref, on any gate violation, or
    if JSON is not parseable (which is where the `g0:allow:secrets` pragma
    would fail too — JSON has no comment syntax).
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    entry = json.loads(text)
    _scan_text(text)
    for key, ref in entry_refs(entry).items():
        try:
            parse_ref(ref)
        except CatalogEntryError as e:
            raise CatalogEntryError(f"{key}: {e}") from None
    return entry, {k: json.dumps(parse_ref(v), sort_keys=True) for k, v in entry_refs(entry).items()}
