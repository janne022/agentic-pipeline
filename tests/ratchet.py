"""Shared ratchet for tests/test_lint.py and tests/test_types.py (#600).

A baseline is a TOML file of ``[[finding]]`` tables (``rule``, ``file``, ``count``).
The check fails when a (rule, file) pair has more findings than the baseline allows
(a new or grown finding), and when it has fewer (a fixed finding the baseline still
lists), so the baseline only ever shrinks. Regenerate it with the module's
``--write-baseline`` after fixing, never to admit a new finding.
"""
from __future__ import annotations

import tomllib
from collections import Counter
from pathlib import Path

Key = tuple[str, str]


def load(path: Path) -> Counter[Key]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    out: Counter[Key] = Counter()
    for row in data.get("finding", []):
        out[(row["rule"], row["file"])] += int(row["count"])
    return out


def dump(path: Path, header: str, found: Counter[Key]) -> None:
    lines = [header.rstrip() + "\n"]
    for (rule, file), count in sorted(found.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        lines.append(f'\n[[finding]]\nrule = "{rule}"\nfile = "{file}"\ncount = {count}\n')
    path.write_text("".join(lines), encoding="utf-8", newline="\n")


def diff(found: Counter[Key], base: Counter[Key]) -> list[str]:
    problems: list[str] = []
    for key in sorted(set(found) | set(base)):
        now, allowed = found.get(key, 0), base.get(key, 0)
        if now > allowed:
            problems.append(f"NEW {key[0]} in {key[1]}: {now} found, {allowed} baselined")
        elif now < allowed:
            problems.append(
                f"FIXED {key[0]} in {key[1]}: {now} found, {allowed} baselined; "
                "lower the baseline (--write-baseline)"
            )
    return problems
