#!/usr/bin/env python3
"""Release helper (standard library only). See docs/release.md.

    python scripts/release.py bump <patch|minor|major>
    python scripts/release.py tag

Never commits to main and never publishes: it prints the commands to run.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path


class ReleaseError(Exception):
    pass


def _run(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise ReleaseError(f"{' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout.strip()


def read_version(root: Path) -> str:
    with (root / "pyproject.toml").open("rb") as fh:
        version = tomllib.load(fh)["project"]["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ReleaseError(f"version {version!r} is not MAJOR.MINOR.PATCH")
    return version


def bump_version(version: str, part: str) -> str:
    major, minor, patch = (int(x) for x in version.split("."))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ReleaseError(f"unknown part {part!r}; use patch, minor or major")


def cmd_bump(root: Path, part: str) -> int:
    if part not in ("patch", "minor", "major"):
        raise ReleaseError(f"unknown part {part!r}; use patch, minor or major")
    old = read_version(root)
    _run(["uv", "version", "--bump", part], root)
    new = read_version(root)
    print(f"version {old} -> {new}")
    print("Next steps:")
    print(f"  1. git switch -c release/v{new}")
    print(f"  2. commit pyproject.toml and uv.lock as 'Release v{new}'")
    print("  3. open a PR, get a qa-judge verdict, merge it to main")
    print("  4. git switch main, pull --ff-only, then: python scripts/release.py tag")
    return 0


def cmd_tag(root: Path, remote: str = "origin", branch: str = "main") -> int:
    current = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)
    if current != branch:
        raise ReleaseError(f"on branch {current!r}; release tags are made on {branch!r}")
    if _run(["git", "status", "--porcelain"], root):
        raise ReleaseError("working tree is not clean")
    _run(["git", "fetch", remote, branch], root)
    head = _run(["git", "rev-parse", "HEAD"], root)
    upstream = _run(["git", "rev-parse", f"{remote}/{branch}"], root)
    if head != upstream:
        raise ReleaseError(f"{branch} is not at {remote}/{branch}; update it first")
    tag = f"v{read_version(root)}"
    if _run(["git", "tag", "--list", tag], root):
        raise ReleaseError(f"tag {tag} already exists; bump the version first")
    if _run(["git", "ls-remote", "--tags", remote, f"refs/tags/{tag}"], root):
        raise ReleaseError(f"tag {tag} already exists on {remote}")
    _run(["git", "tag", "-a", tag, "-m", f"Release {tag}"], root)
    print(f"created annotated tag {tag} at {head}")
    print("Publish the release by pushing the tag:")
    print(f"  git push {remote} refs/tags/{tag}")
    return 0


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description="agentic-pipeline release helper")
    sub = parser.add_subparsers(dest="cmd", required=True)
    bump = sub.add_parser("bump", help="bump the pyproject version")
    bump.add_argument("part", choices=["patch", "minor", "major"])
    sub.add_parser("tag", help="create the annotated release tag")
    args = parser.parse_args(argv)
    root = root or Path(__file__).resolve().parent.parent
    try:
        if args.cmd == "bump":
            return cmd_bump(root, args.part)
        return cmd_tag(root)
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
