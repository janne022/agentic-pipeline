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
#: Bytes of the whole serialised result, as the CLI prints it.
DEFAULT_MAX_BYTES = 16 * 1024
#: A display string (query, names) longer than this many serialised bytes is
#: shortened with an explicit mark. Ids and paths are never shortened: a cut id
#: or path looks like a valid one, so a row with one over `MAX_KEY_BYTES` is
#: left out and counted instead.
MAX_STRING_BYTES = 512
MAX_KEY_BYTES = 1024

#: Lists of one scenario row, cut like any other list.
SCENARIO_LISTS = ("step_definitions", "unmatched", "ambiguous", "unknown")
#: Candidates and steps shown per row; the row says how many there are.
MAX_LISTED = 5
#: Rows read for one feature: scenarios (in file order) and `step_results` rows
#: (by scenario, line). A feature with more says so in its `limits`.
MAX_SCENARIOS = 1000
MAX_STEP_ROWS = 5000


def code_summary(definitions: int, not_evaluated: int, caveat: str, note: str | None) -> dict[str, Any]:
    """What the ``code`` field says about how far features are linked to code."""
    out: dict[str, Any] = {
        "linked": True,
        "what": (
            "each scenario lists the step definitions its steps match (a step that "
            "matches none, several, or may match a definition that was not "
            "evaluated is listed as unmatched, ambiguous or unknown and gives no "
            "link), and `code` lists the functions and classes those step "
            "definitions call directly or through an import they bind"
        ),
        "step_definitions": definitions,
        "step_definitions_not_evaluated": not_evaluated,
        "not_linked": (
            "code reached only through a helper, a method, an instance, a callback "
            "passed by name or a plugin; step files other than TypeScript and Python "
            "(for example .js); step definitions of other frameworks"
        ),
        "caveat": caveat,
    }
    if note:
        out["note"] = note
    return out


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


def _size(value: Any) -> int:
    """Bytes of ``value`` serialised the way the CLI prints a result."""
    return len(json.dumps(value, sort_keys=True).encode("utf-8"))


def _text_bytes(text: str) -> int:
    return _size(text) - 2


class _Shortened:
    """Shortens display strings with a mark and counts what it took out."""

    def __init__(self) -> None:
        self.strings = 0
        self.bytes = 0

    def __call__(self, text: str, limit: int = MAX_STRING_BYTES) -> str:
        if _text_bytes(text) <= limit:
            return text

        def build(keep: int) -> str:
            return f"{text[:keep]}...[shortened, {len(text) - keep} more characters]"

        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _text_bytes(build(mid)) <= limit:
                lo = mid
            else:
                hi = mid - 1
        out = build(lo)
        removed = _text_bytes(text) - _text_bytes(out)
        self.strings += 1
        self.bytes += max(removed, 0)
        return out


_LISTS = (
    "features", "decisions", "documents", "candidates", "scenarios", *SCENARIO_LISTS,
    "code", "paths",
)
_CHILDREN = ("decisions", "documents", "scenarios", "code", "paths")


def _keys_fit(name: str, row: Any) -> bool:
    """Whether every id or path of a row is short enough to be shown whole."""
    if name == "features":
        return _text_bytes(row["feature"]["id"]) <= MAX_KEY_BYTES
    if name in ("scenarios", "step_definitions", "code"):
        return _text_bytes(row["id"]) <= MAX_KEY_BYTES
    if name in ("unmatched", "ambiguous", "unknown"):
        return all(_text_bytes(c) <= MAX_KEY_BYTES for c in row.get("candidates", []))
    if name == "decisions":
        return all(
            _text_bytes(str(v)) <= MAX_KEY_BYTES
            for v in [row.get("node"), row.get("path"), *row.get("via", [])]
        )
    if name == "documents":
        return all(_text_bytes(str(v)) <= MAX_KEY_BYTES for v in [row["path"], *row.get("via", [])])
    if name == "paths":
        return _text_bytes(row) <= MAX_KEY_BYTES
    return True


def bound_listing(
    result: dict[str, Any], top: str, child: str | None, max_bytes: int
) -> dict[str, Any]:
    """The same bound for a result that is one list of rows, each with an optional list.

    ``result[top]`` holds rows with ``id``, ``file`` and ``name``; with ``child``
    each row has ``result[top][i][child]``, rows of the same shape. The whole
    ``result`` as printed fits ``max_bytes``: ``query`` and names are shortened
    with a mark, rows are kept in order while they fit (a row that does not fit
    is skipped and smaller ones after it are still tried), and a row whose id or
    file is longer than ``MAX_KEY_BYTES`` is left out, never cut. Everything cut
    is counted in ``omitted`` (``by_list`` names the lists).
    """
    shorten = _Shortened()
    cost: dict[int, tuple[int, int]] = {}

    def short(row: dict[str, Any]) -> dict[str, Any]:
        before = (shorten.strings, shorten.bytes)
        out = {**row, "name": shorten(row["name"])}
        cost[id(out)] = (shorten.strings - before[0], shorten.bytes - before[1])
        return out

    def keys_fit(row: dict[str, Any]) -> bool:
        return all(_text_bytes(str(row.get(k) or "")) <= MAX_KEY_BYTES for k in ("id", "file"))

    query = shorten(result["query"]) if "query" in result else None
    query_cost = (shorten.strings, shorten.bytes)
    rows = [short(r) for r in result[top]]
    kids = {
        id(r): [short(c) for c in r[child]] if child else [] for r in rows
    }
    skeleton = {**result, top: []}
    if query is not None:
        skeleton["query"] = query
    wide = 10**9
    skeleton["omitted"] = {
        "rows": wide, "bytes": wide, "strings_shortened": wide,
        "by_list": {n: wide for n in (top, child) if n},
    }
    remaining = max_bytes - _size(skeleton)
    cut = {top: 0, **({child: 0} if child else {})}
    cut_bytes = 0
    kept_short = [query_cost[0], query_cost[1]]

    def room(row: Any) -> bool:
        nonlocal remaining
        need = _size(row) + 2
        if need > remaining:
            return False
        remaining -= need
        return True

    def keep_short(row: dict[str, Any]) -> None:
        strings, size = cost.get(id(row), (0, 0))
        kept_short[0] += strings
        kept_short[1] += size

    kept: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for row in rows:
        header = {**row, **({child: []} if child else {})}
        if keys_fit(row) and room(header):
            kept.append((header, row))
            keep_short(row)
            continue
        cut[top] += 1
        cut_bytes += _size(header)
        for c in kids[id(row)]:
            cut[child] += 1
            cut_bytes += _size(c)
    for header, row in kept:
        for c in kids[id(row)]:
            if keys_fit(c) and room(c):
                header[child].append(c)
                keep_short(c)
            else:
                cut[child] += 1
                cut_bytes += _size(c)
    dropped = sum(cut.values())
    omitted: dict[str, Any] = {"rows": dropped, "bytes": cut_bytes + kept_short[1]}
    if dropped:
        omitted["by_list"] = {n: c for n, c in cut.items() if c}
    if kept_short[0]:
        omitted["strings_shortened"] = kept_short[0]
    return {**skeleton, top: [h for h, _ in kept], "omitted": omitted}


def bound_result(result: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    """Make the whole ``result`` fit ``max_bytes`` (as the CLI prints it).

    Display strings (the query, names) are shortened with a mark. Rows of the
    lists (features, then their decisions, documents, candidates, scenarios and
    paths) are kept in that order while they fit; a row that does not fit, or
    whose id or path is too long to show whole, is skipped and the smaller rows
    after it are still tried. Everything cut is counted in ``omitted``.
    """
    shorten = _Shortened()
    # What shortening took out of a row counts only if the row is kept: a row
    # that is left out is counted whole in `omitted`.
    cost: dict[int, tuple[int, int]] = {}

    def short(row: dict[str, Any]) -> dict[str, Any]:
        before = (shorten.strings, shorten.bytes)
        out = {**row, "name": shorten(row["name"])}
        cost[id(out)] = (shorten.strings - before[0], shorten.bytes - before[1])
        return out

    entries = []
    nested_rows: list[dict[str, Any]] = []
    for e in result["features"]:
        feature = short(e["feature"])
        scenarios = []
        for scenario in e["scenarios"]:
            row = short(scenario)
            for name in SCENARIO_LISTS:
                row[name] = [short(r) for r in scenario.get(name, [])]
                nested_rows.extend(row[name])
            scenarios.append(row)
        code = [short(c) for c in e.get("code", [])]
        entries.append({**e, "feature": feature, "scenarios": scenarios, "code": code})
    candidates = [short(c) for c in result["candidates"]]
    query = shorten(result["query"])
    kept_short = [shorten.strings, shorten.bytes]
    for out in (*(e["feature"] for e in entries), *(s for e in entries for s in e["scenarios"]),
                *candidates, *nested_rows, *(c for e in entries for c in e["code"])):
        kept_short[0] -= cost[id(out)][0]
        kept_short[1] -= cost[id(out)][1]

    def keep_short(row: dict[str, Any]) -> None:
        strings, size = cost.get(id(row), (0, 0))
        kept_short[0] += strings
        kept_short[1] += size
    skeleton = {**result, "query": query, "features": [], "candidates": []}
    wide = 10**9
    skeleton["omitted"] = {
        "rows": wide, "bytes": wide, "strings_shortened": wide,
        "by_list": {n: wide for n in _LISTS},
    }
    remaining = max_bytes - _size(skeleton)
    cut = {n: 0 for n in _LISTS}
    cut_bytes = 0

    def room(row: Any) -> bool:
        # A list element costs its own size plus the ", " that precedes it.
        nonlocal remaining
        need = _size(row) + 2
        if need > remaining:
            return False
        remaining -= need
        return True

    def drop(name: str, row: Any) -> None:
        nonlocal cut_bytes
        cut[name] += 1
        cut_bytes += _size(row)

    kept: list[tuple[dict[str, Any], dict[str, Any]]] = []  # (header, source entry)
    for entry in entries:
        header = {**entry, **{n: [] for n in _CHILDREN}}
        if _keys_fit("features", entry) and room(header):
            kept.append((header, entry))
            keep_short(entry["feature"])
            continue
        drop("features", header)
        for name in _CHILDREN:
            for row in entry[name]:
                drop(name, row)
                if name == "scenarios":
                    for nested in SCENARIO_LISTS:
                        for sub in row[nested]:
                            drop(nested, sub)
    kept_candidates: list[dict[str, Any]] = []
    kept_scenarios: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for name in ("decisions", "documents", "candidates", "scenarios", *SCENARIO_LISTS, "code", "paths"):
        if name == "candidates":
            for row in candidates:
                if room(row):
                    kept_candidates.append(row)
                    keep_short(row)
                else:
                    drop(name, row)
            continue
        if name in SCENARIO_LISTS:
            for head, source in kept_scenarios:
                for row in source[name]:
                    if _keys_fit(name, row) and room(row):
                        head[name].append(row)
                        keep_short(row)
                    else:
                        drop(name, row)
            continue
        for header, source in kept:
            for row in source[name]:
                if name == "scenarios":
                    head = {**row, **{n: [] for n in SCENARIO_LISTS}}
                    if _keys_fit(name, row) and room(head):
                        header[name].append(head)
                        kept_scenarios.append((head, row))
                        keep_short(row)
                    else:
                        drop(name, head)
                        for nested in SCENARIO_LISTS:
                            for sub in row[nested]:
                                drop(nested, sub)
                elif _keys_fit(name, row) and room(row):
                    header[name].append(row)
                    keep_short(row)
                else:
                    drop(name, row)
    rows = sum(cut.values())
    omitted: dict[str, Any] = {"rows": rows, "bytes": cut_bytes + kept_short[1]}
    if rows:
        omitted["by_list"] = {n: c for n, c in cut.items() if c}
    if kept_short[0]:
        omitted["strings_shortened"] = kept_short[0]
    return {**skeleton, "features": [h for h, _ in kept], "candidates": kept_candidates,
            "omitted": omitted}
