"""Lookup and bounding for the ``feature-map`` graph query (part of #420).

Pure functions over decoded rows; the store supplies the rows. Standard
library only.
"""

from __future__ import annotations

import difflib
import json
from typing import Any

from ..manifest import normalise_feature_name

#: Approximate matches are suggestions, never the feature: few, scored, ordered.
MAX_CANDIDATES = 5
MIN_SCORE = 0.6
#: UTF-8 bytes of the serialised result, like the other bounded graph results.
DEFAULT_MAX_BYTES = 16 * 1024

CODE_NOT_LINKED = {
    "linked": False,
    "reason": (
        "step definitions and code are not linked to features yet (#421); "
        "an empty list here does not mean the feature has no code"
    ),
}


def match_features(
    value: str, features: list[dict[str, Any]]
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve ``value`` against feature node rows.

    Order: exact name or node id, then normalised name, then approximate. The
    first two return ``(how, matches, [])``; approximate names return
    ``("none", [], candidates)`` because a guess is not the feature.
    """
    exact = [f for f in features if value in (f["name"], f["id"])]
    if exact:
        return "exact", exact, []
    norm = normalise_feature_name(value)
    same = [f for f in features if normalise_feature_name(f["name"]) == norm]
    if same:
        return "normalised", same, []
    if not norm:
        return "none", [], []
    scored: dict[str, tuple[float, str]] = {}
    for f in features:
        key = normalise_feature_name(f["name"])
        score = difflib.SequenceMatcher(None, norm, key).ratio()
        if score >= MIN_SCORE and key not in scored:
            scored[key] = (round(score, 4), f["name"])
    ranked = sorted(scored.values(), key=lambda s: (-s[0], s[1]))[:MAX_CANDIDATES]
    return "none", [], [{"name": name, "score": score} for score, name in ranked]


def _size(result: dict[str, Any]) -> int:
    return len(json.dumps(result, sort_keys=True).encode("utf-8"))


def bound_result(result: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    """Cut whole rows from the lists of ``result`` until it fits ``max_bytes``.

    The rows of all lists go through ``mcp_server.bound_rows`` in priority
    order (decisions, documents, candidates, scenarios), so the tail is what is
    cut. What was left out is reported in ``omitted`` (counts and bytes).
    """
    from ..mcp_server import bound_rows

    if _size(result) <= max_bytes:
        result["omitted"] = {"rows": 0, "bytes": 0}
        return result
    order = ("decisions", "documents", "candidates", "scenarios")
    flat: list[tuple[str, int | None, Any]] = []
    for name in order:
        if name == "candidates":
            flat.extend((name, None, row) for row in result["candidates"])
            continue
        for index, entry in enumerate(result["features"]):
            flat.extend((name, index, row) for row in entry[name])
    skeleton = dict(result)
    skeleton["candidates"] = []
    skeleton["features"] = [{**e, "scenarios": [], "documents": [], "decisions": []}
                            for e in result["features"]]
    # Reserve room for `omitted` at its widest, so reporting the cut cannot
    # push the result back over the bound.
    skeleton["omitted"] = {
        "rows": len(flat), "bytes": _size(result), "by_list": {n: len(flat) for n in order},
    }
    budget = max(max_bytes - _size(skeleton), 0)
    kept, _, _ = bound_rows(flat, max_rows=len(flat), max_bytes=budget)

    def build(rows: list[tuple[str, int | None, Any]]) -> dict[str, Any]:
        out = dict(skeleton)
        out["candidates"] = [row for name, _, row in rows if name == "candidates"]
        out["features"] = [
            {
                **e,
                **{
                    name: [row for n, i, row in rows if n == name and i == index]
                    for name in ("scenarios", "documents", "decisions")
                },
            }
            for index, e in enumerate(skeleton["features"])
        ]
        left = flat[len(rows):]
        by_list = {n: sum(1 for x in left if x[0] == n) for n in order}
        out["omitted"] = {
            "rows": len(left),
            "bytes": sum(len(json.dumps(x[2], sort_keys=True).encode("utf-8")) for x in left),
            "by_list": {n: c for n, c in by_list.items() if c},
        }
        return out

    out = build(kept)
    # bound_rows sizes rows alone; separators and escaping can still tip it over.
    while kept and _size(out) > max_bytes:
        kept = kept[:-1]
        out = build(kept)
    return out
