"""db-guard gate (C5): destructive DB ops must target names matching the pattern.

Op list = G-C union: DROP DATABASE|DROP SCHEMA|DROP TABLE|TRUNCATE|
CREATE DATABASE|migrate --down|db drop|db reset|db:schema:load|seed-fake-data.
Name extraction (t_0b7d66f8 c6): identifier following the SQL op, else last
path segment of --database / DATABASE_URL. Unparseable name = violation.
Pattern applied with UNANCHORED re.search (default `test|ci`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .g0 import Violation, parse_diff


@dataclass
class DbGuardResult:
    violations: list[Violation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def __iter__(self):
        return iter(self.violations)

    def __len__(self) -> int:
        return len(self.violations)


SQL_OPS = re.compile(
    r"\b(DROP\s+DATABASE|DROP\s+SCHEMA|DROP\s+TABLE|TRUNCATE(?:\s+TABLE)?|CREATE\s+DATABASE)\b\s*(.*?);?\s*$",
    re.I,
)
CLI_OPS = [
    re.compile(r"\bmigrate\s+--down\b", re.I),
    re.compile(r"\bdb\s+drop\b", re.I),
    re.compile(r"\bdb\s+reset\b", re.I),
    re.compile(r"\bdb:schema:load\b"),
    re.compile(r"\bseed-fake-data\b", re.I),
]
# command line naming a database explicitly
CLI_DB_FLAG = re.compile(r"--(?:database|db)[= ](\S+)")
CLI_DB_URL = re.compile(r"DATABASE_URL[=:]\s*(\S+)")
URL_DB = re.compile(r"[_a-zA-Z0-9.-]+/([A-Za-z0-9_.-]+?)(?:\?.*)?$")

_NAME = re.compile(r"[`\"'\[]?([A-Za-z0-9_.\-]+)[`\"'\]]?")


def _allowed(name: str, pattern: str) -> bool:
    return bool(re.search(pattern, name))


def _check(result: DbGuardResult, f, line_no: int, name: str | None, op: str, pattern: str) -> None:
    if name is None:
        result.violations.append(
            Violation(
                "db-name-unparseable",
                f.path,
                line_no,
                f"destructive op '{op}' with unparseable database name",
                gate="db-guard",
            )
        )
        return
    if _allowed(name, pattern):
        result.notes.append(f"db-guard: '{name}' matches pattern for {op}")
        return
    result.violations.append(
        Violation(
            "db-name-guard",
            f.path,
            line_no,
            f"destructive op '{op}' on non-matching database name '{name}' "
            f"(pattern: {pattern})",
            gate="db-guard",
        )
    )


def scan_db_guard(diff_text: str, pattern: str = "test|ci") -> DbGuardResult:
    """Scan ADDED lines for destructive DB ops; validate target names."""
    result = DbGuardResult()
    files = parse_diff(diff_text)
    for f in files:
        for line_no, text in f.added:
            stripped = text.strip()

            m = SQL_OPS.search(stripped)
            if m:
                op = re.sub(r"\s+", " ", m.group(1)).upper()
                rest = m.group(2).strip()
                nm = _NAME.match(rest) if rest else None
                # TRUNCATE TABLE <name> / DROP TABLE <name>: name follows op;
                # for TRUNCATE alone (no name) it is the table in context —
                # table ops still name-checked when a name is present.
                if rest and not nm:
                    _check(result, f, line_no, None, op, pattern)
                elif nm:
                    _check(result, f, line_no, nm.group(1), op, pattern)
                else:
                    _check(result, f, line_no, None, op, pattern)
                continue

            for cli in CLI_OPS:
                if not cli.search(stripped):
                    continue
                op = cli.pattern.replace("\\b", "").replace("\\s+", " ").strip()
                fm = CLI_DB_FLAG.search(stripped)
                if fm:
                    _check(result, f, line_no, fm.group(1), op, pattern)
                    continue
                um = CLI_DB_URL.search(stripped)
                if um:
                    dm = URL_DB.search(um.group(1))
                    name = dm.group(1) if dm else um.group(1)
                    _check(result, f, line_no, name, op, pattern)
                    continue
                # no explicit name: CLI ops target the configured DB -> unparseable
                # but still a name-guard violation (fail-closed per C5)
                result.violations.append(
                    Violation(
                        "db-name-guard",
                        f.path,
                        line_no,
                        f"destructive op '{op}' with no parseable target database "
                        f"(pattern: {pattern})",
                        gate="db-guard",
                    )
                )
                break
    return result
