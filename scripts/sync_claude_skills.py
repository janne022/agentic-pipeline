"""Render the repository's skills into Claude Code project skills.

`skills/<name>/SKILL.md` is the source of truth (Hermes format). Claude Code
loads project skills from `.claude/skills/<name>/SKILL.md` and reads only the
`name` and `description` frontmatter keys, so each rendered copy keeps those two
keys plus the unchanged body, under a generated-file banner.

Skills whose procedure is driven by Hermes Kanban tools are not rendered: a
Claude Code session has no `kanban_*` tools, so their steps cannot be followed
as written. The `qa-judge` agent cites `skills/gatekeeper/SKILL.md` directly
for its acceptance method instead.

Usage:
    python scripts/sync_claude_skills.py          # write .claude/skills
    python scripts/sync_claude_skills.py --check  # exit 1 if out of date
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "skills"
TARGET = ROOT / ".claude" / "skills"
KANBAN_ONLY = frozenset({"gatekeeper", "pipeline-intake", "pipeline-worker"})
BANNER = (
    "<!-- Generated from skills/{name}/SKILL.md by scripts/sync_claude_skills.py; "
    "edit the source and re-run. -->\n"
)
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


def _field(frontmatter: str, key: str) -> str:
    match = re.search(rf"^{key}:\s*(.+)$", frontmatter, re.MULTILINE)
    if not match:
        raise ValueError(f"missing {key!r}")
    return match.group(1).strip()


def render(name: str) -> str:
    text = (SOURCE / name / "SKILL.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    match = _FRONTMATTER.match(text)
    if not match:
        raise ValueError(f"skills/{name}/SKILL.md has no frontmatter")
    frontmatter = match.group(1)
    body = text[match.end():]
    return (
        "---\n"
        f"name: {_field(frontmatter, 'name')}\n"
        f"description: {_field(frontmatter, 'description')}\n"
        "---\n"
        + BANNER.format(name=name)
        + body
    )


def expected() -> dict[str, str]:
    return {
        path.parent.name: render(path.parent.name)
        for path in sorted(SOURCE.glob("*/SKILL.md"))
        if path.parent.name not in KANBAN_ONLY
    }


def stale() -> list[str]:
    want = expected()
    problems = []
    for name, content in want.items():
        target = TARGET / name / "SKILL.md"
        if not target.is_file() or target.read_text(encoding="utf-8") != content:
            problems.append(f"{name}: out of date")
    if TARGET.is_dir():
        for extra in sorted(p.name for p in TARGET.iterdir() if p.is_dir()):
            if extra not in want:
                problems.append(f"{extra}: no source skill")
    return problems


def write() -> None:
    want = expected()
    if TARGET.is_dir():
        for extra in TARGET.iterdir():
            if extra.is_dir() and extra.name not in want:
                shutil.rmtree(extra)
    for name, content in want.items():
        target = TARGET / name / "SKILL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        problems = stale()
        for line in problems:
            print(line, file=sys.stderr)
        return 1 if problems else 0
    write()
    return 0


if __name__ == "__main__":
    sys.exit(main())
