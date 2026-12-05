"""Shared ratchet for tests/test_lint.py and tests/test_types.py (#600, #618).

A baseline is a TOML file of ``[[finding]]`` tables (``rule``, ``file``, ``text``,
``count``). A finding is keyed by its fingerprint ``(rule, file, text)``: ``text`` is
the source line the finding points at with all whitespace removed. The line number is
not part of the key, so inserting or deleting unrelated lines does not disturb the
baseline, while swapping one finding for another of the same rule in the same file
changes the key. Identical lines in one file share a key and count up.

The check fails when a fingerprint has more findings than the baseline allows (NEW)
and when it has fewer (FIXED), so the baseline only ever shrinks. Regenerate it with
``--write-baseline`` of the test module after fixing, never to admit a new finding.
"""
from __future__ import annotations

import re
import tomllib
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

Key = tuple[str, str, str]
Found = dict[Key, list[int]]

_WS = re.compile(r"\s+")


def normalise(text: str) -> str:
    """Remove every whitespace character; nothing else (case and quotes stay)."""
    return _WS.sub("", text)


def collect(root: Path, items: Iterable[tuple[str, str, int]]) -> Found:
    """Group ``(rule, posix file relative to root, 1-based line)`` by fingerprint."""
    lines: dict[str, list[str]] = {}
    found: Found = {}
    for rule, rel, line in items:
        if rel not in lines:
            path = root / rel
            lines[rel] = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []
        src = lines[rel]
        text = normalise(src[line - 1]) if 0 < line <= len(src) else ""
        found.setdefault((rule, rel, text), []).append(line)
    return found


def load(path: Path) -> Counter[Key]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    out: Counter[Key] = Counter()
    for row in data.get("finding", []):
        out[(row["rule"], row["file"], row["text"])] += int(row["count"])
    return out


def _q(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def dump(path: Path, header: str, found: Found) -> None:
    out = [header.rstrip() + "\n"]
    for (rule, file, text), lines in sorted(found.items(), key=lambda kv: (kv[0][1], kv[0][0], kv[0][2])):
        out.append(
            f"\n[[finding]]\nrule = {_q(rule)}\nfile = {_q(file)}\ntext = {_q(text)}\ncount = {len(lines)}\n"
        )
    path.write_text("".join(out), encoding="utf-8", newline="\n")


def diff(found: Found, base: Counter[Key]) -> list[str]:
    problems: list[str] = []
    for key in sorted(set(found) | set(base)):
        rule, file, text = key
        lines = sorted(found.get(key, []))
        now, allowed = len(lines), base.get(key, 0)
        if now > allowed:
            where = ", ".join(f"{file}:{n}" for n in lines)
            problems.append(f"NEW {rule} at {where}: `{text}` ({now} found, {allowed} baselined)")
        elif now < allowed:
            problems.append(
                f"FIXED {rule} in {file}: `{text}` ({now} found, {allowed} baselined); "
                "lower the baseline (--write-baseline)"
            )
    return problems
