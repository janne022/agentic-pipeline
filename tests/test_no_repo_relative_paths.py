"""Ratchet: package code must not climb out of its package dir to find data.

``Path(__file__).parents[2]`` is the repo root in a checkout and a directory in
site-packages in an installed wheel. Every such multi-level climb in
``src/agentic_pipeline`` is listed in ALLOWLIST with the reason and the follow-up
that removes it. A new hit fails; an entry that matches nothing also fails, so
the list only shrinks. ``tests/test_wheel_install.py`` carries one strict xfail
per user-visible step these entries break (none are left for the asset steps).

Key format: ``"<path relative to src/agentic_pipeline>:<substring of the line>"``.
An entry may match several lines in the file (one substring, several hits).
"""

from __future__ import annotations

import re
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "src" / "agentic_pipeline"
HIT = re.compile(r"parents\[|\.parent\.parent")

ALLOWLIST: dict[str, str] = {
    "assets.py:here.parents[2]": "the resolver for every module that may import assets: "
    "identity-checked source layout (<root>/src/agentic_pipeline + pyproject.toml), "
    "else the packaged data; those modules ask assets.path()",
    "guard_hook.py:cand = here.parents[2]": "guard_hook must run on the standard "
    "library alone (guard-stdlib-only contract, #605) so it cannot import assets; "
    "_checkout_root duplicates assets.checkout_root with the same identity check, and "
    "tests/test_guard_hook_root.py::test_checkout_root_matches_assets keeps the two equal",
    "agent_roles.py:target = args.target or Path(__file__)": "default --target is the "
    "checkout's .claude/agents; follow-up: require --target or use the cwd repo",
    "_controller_core.py:self.root = (root or Path(__file__)": "Controller default root is "
    "the checkout; follow-up: make root explicit or cwd-based",
    "native_adapter.py:matrix_controller.db\", root=Path(__file__)": "simulation harness "
    "(2 sites) runs from a checkout only; follow-up: pass the root in explicitly",
    "native_adapter.py:chaos.db\", root=Path(__file__)": "chaos harness (2 sites) runs from "
    "a checkout only; follow-up: pass the root in explicitly",
    "native_adapter.py:shadow_controller.db\", root=Path(__file__)": "shadow harness runs "
    "from a checkout only; follow-up: pass the root in explicitly",
    "manifest.py:repo_root = manifest_path.parent.parent": "manifest at <repo>/.apipe/"
    "pipeline.yaml: climbs the target repo layout, not the package; follow-up: derive from "
    "an explicit repo argument",
    "init.py:ROOT = HERE.parent.parent": "inside the template text of the vendored "
    "run_gate script written into a target repo (.apipe/pipeline -> repo root); not "
    "executed from the package; legitimate, remove if the template changes",
    "station_update.py:cand = pkg.parent.parent": "dev-checkout fallback; identity-checked, "
    "returns None in an installed wheel (PR #332)",
}


def _hits() -> list[tuple[str, int, str]]:
    found = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG).as_posix()
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if HIT.search(line):
                found.append((rel, no, line))
    return found


def _entry_matches(key: str, rel: str, line: str) -> bool:
    path, _, needle = key.partition(":")
    return rel == path and needle in line


def test_every_repo_relative_climb_is_allowlisted():
    unlisted = [f"{rel}:{no}: {line.strip()}" for rel, no, line in _hits()
                if not any(_entry_matches(k, rel, line) for k in ALLOWLIST)]
    assert not unlisted, (
        "new repo-relative path climb(s) in the package; use package data or an explicit "
        "root, or allowlist with a reason and follow-up:\n" + "\n".join(unlisted))


def test_allowlist_has_no_stale_entries():
    hits = _hits()
    stale = [k for k in ALLOWLIST
             if not any(_entry_matches(k, rel, line) for rel, _no, line in hits)]
    assert not stale, "allowlist entries that match nothing (remove them):\n" + "\n".join(stale)
