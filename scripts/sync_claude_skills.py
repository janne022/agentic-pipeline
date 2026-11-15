"""Render the repository's skills into Claude Code project skills.

`skills/<name>/SKILL.md` is the source of truth (Hermes format). Claude Code
loads project skills from `.claude/skills/<name>/SKILL.md` and reads only the
`name` and `description` frontmatter keys, so each rendered copy keeps those two
keys plus the unchanged body, under a generated-file banner. A skill's other
files (`references/*.md` and the like, which its body cites by relative path)
are copied unchanged apart from line endings.

A skill folder that contains `VENDORED.md` is third-party content copied from
upstream (see that file). It is rendered byte for byte: frontmatter untouched
(Claude Code needs keys such as `user-invocable` and `allowed-tools`), no banner
in SKILL.md, no line-ending changes (launcher scripts and `.cmd` files depend on
them). The generated-file notice lives in the copied VENDORED.md instead.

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
VENDORED_NOTICE = (
    "\n---\n\nGenerated from skills/{name}/ by scripts/sync_claude_skills.py "
    "(byte-for-byte copy); edit nothing here, re-vendor the source instead.\n"
)
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
CRLF, LF = b"\r\n", b"\n"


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


def is_vendored(name: str) -> bool:
    return (SOURCE / name / "VENDORED.md").is_file()


def _raw_tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes().replace(CRLF, LF)
        for path in sorted(root.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


def _files(name: str) -> dict[str, bytes]:
    """Every file of one rendered skill, by path relative to the skill directory."""
    if is_vendored(name):
        files = _raw_tree(SOURCE / name)
        files["VENDORED.md"] += VENDORED_NOTICE.format(name=name).encode("utf-8")
        return files
    files = _tree(SOURCE / name)
    files["SKILL.md"] = render(name).encode("utf-8")
    return files


def expected() -> dict[str, dict[str, bytes]]:
    return {
        path.parent.name: _files(path.parent.name)
        for path in sorted(SOURCE.glob("*/SKILL.md"))
        if path.parent.name not in KANBAN_ONLY
    }


def stale() -> list[str]:
    want = expected()
    problems = []
    for name, files in want.items():
        read = _raw_tree if is_vendored(name) else _tree
        have = read(TARGET / name) if (TARGET / name).is_dir() else {}
        for rel in sorted(files.keys() | have.keys()):
            if rel not in have:
                problems.append(f"{name}/{rel}: missing")
            elif rel not in files:
                problems.append(f"{name}/{rel}: no source file")
            elif have[rel] != files[rel]:
                problems.append(f"{name}/{rel}: out of date")
    if TARGET.is_dir():
        for extra in sorted(p.name for p in TARGET.iterdir() if p.is_dir()):
            if extra not in want:
                problems.append(f"{extra}: no source skill")
    return problems


def write() -> None:
    want = expected()
    if TARGET.is_dir():
        shutil.rmtree(TARGET)
    for name, files in want.items():
        for rel, content in files.items():
            target = TARGET / name / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            source = SOURCE / name / rel
            if is_vendored(name) and source.is_file():
                shutil.copymode(source, target)  # keeps the launcher's executable bit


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
