"""``apipe routing show``: read-only, offline view of the effective model policy.

Every row comes from ``resolve_route``; this module has no resolver of its own.
Exit codes: 0 all rows resolved, 1 a routing error (typed code printed), 2 the
policy is untrusted, missing or invalid.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .model_routing import (
    STAGES,
    ModelPolicyError,
    RoutingError,
    load_model_policy,
    policy_root,
    resolve_route,
)

_COLUMNS = ("stage", "role", "tier", "provider", "model", "route_layer", "binding_layer")


def _role_keys(policy: dict[str, Any], harness: str | None) -> list[tuple[str, str]]:
    keys = set(policy.get("routes", {}))
    keys |= set(((policy.get("harnesses") or {}).get(harness or "") or {}).get("routes", {}))
    pairs = [tuple(k.split(":", 1)) for k in keys if ":" in k]
    return sorted(pairs, key=lambda p: (STAGES.index(p[0]), p[1]))  # type: ignore[arg-type,return-value]


def _targets(policy: dict[str, Any], harness: str | None, stage: str | None,
             role: str | None) -> list[tuple[str, str | None]]:
    if stage is None and role is None:
        return [(s, None) for s in STAGES] + _role_keys(policy, harness)
    if role is None:
        return [(stage, None)]  # type: ignore[list-item]
    return [(stage, role)] if stage is not None else [(s, role) for s in STAGES]


def _row(policy: dict[str, Any], stage: str, role: str | None, harness: str | None) -> dict[str, Any]:
    row: dict[str, Any] = {"stage": stage, "role": role}
    try:
        res = resolve_route(policy, stage, role, harness)
    except RoutingError as exc:
        row["error"] = exc.code
        row["message"] = str(exc)
        return row
    row.update(tier=res.tier, provider=res.provider, model=res.model,
               route_layer=res.route_layer, binding_layer=res.binding_layer)
    return row


def _text(rows: list[dict[str, Any]]) -> str:
    table = [list(_COLUMNS)]
    for r in rows:
        if "error" in r:
            table.append([r["stage"], r["role"] or "-", f"error: {r['error']}", "", "", "", ""])
        else:
            table.append([str(r[c]) if r[c] is not None else "-" for c in _COLUMNS])
    widths = [max(len(line[i]) for line in table) for i in range(len(_COLUMNS))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(line, widths)).rstrip() for line in table)


def show_main(repo: Path, harness: str | None, stage: str | None, role: str | None,
              as_json: bool) -> int:
    root = policy_root(Path(repo))
    if root is None:
        print("apipe routing show: model policy root is untrusted (linked worktree or not a git checkout)",
              file=sys.stderr)
        return 2
    try:
        policy = load_model_policy(root)
    except ModelPolicyError as exc:
        print(f"apipe routing show: {exc}", file=sys.stderr)
        return 2
    rows = [_row(policy, s, r, harness) for s, r in _targets(policy, harness, stage, role)]
    failed = [r for r in rows if "error" in r]
    # An unknown name the caller typed is a usage error, not a row to list.
    unknown = [r for r in failed if r["error"] in ("unknown_stage", "unknown_role", "unknown_harness")]
    if unknown:
        seen: set[str] = set()
        for r in unknown:
            if r["error"] not in seen:
                seen.add(r["error"])
                print(f"apipe routing show: {r['error']}: {r['message']}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps({"harness": harness, "rows": rows}, indent=2, sort_keys=True))
    else:
        print(_text(rows))
    return 1 if failed else 0
