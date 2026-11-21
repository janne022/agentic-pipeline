"""station_update: `hpipe update`, and the install record `.hermes/station.json`.

The station is the hermes-pipeline checkout that HPIPE_HOME points to. A target
repo is installed from it (`hpipe install claude`), so updating means: move the
station to a newer release (or main), then re-run the installer in each target.
The installer writes guard-protected files, so it is never run from inside a
Claude Code session.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

HOME_VAR = "HPIPE_HOME"
STATION_FILE = Path(".hermes") / "station.json"
EXIT_UPDATE_AVAILABLE = 10
EXIT_IN_SESSION = 3
SHORT = 12
_TAG_RE = re.compile(r"^refs/tags/v(\d+)\.(\d+)\.(\d+)$")
_VERSION_RE = re.compile(r'(?m)^version\s*=\s*"([^"]+)"')


def in_claude_session() -> bool:
    return os.environ.get("CLAUDECODE") == "1" or bool(os.environ.get("CLAUDE_CODE_ENTRYPOINT"))  # g0:allow:secrets env var name, not a secret


def _git(root: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          check=check)


def _vtuple(text: str) -> tuple[int, ...]:
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", text)
    return tuple(int(x) for x in m.groups()) if m else ()


def station_version(root: Path) -> str | None:
    try:
        text = (root / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return None
    m = _VERSION_RE.search(text)
    return m.group(1) if m else None


def station_commit(root: Path) -> str | None:
    r = _git(root, "rev-parse", "HEAD")
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def station_channel(root: Path) -> str:
    """release when HEAD is exactly a v* tag, main on branch main, else dev."""
    if _git(root, "describe", "--tags", "--exact-match", "--match", "v*", "HEAD").returncode == 0:
        return "release"
    branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    return "main" if branch == "main" else "dev"


def station_state(root: Path) -> dict[str, str | None]:
    return {"version": station_version(root), "commit": station_commit(root),
            "channel": station_channel(root)}


def record_text(root: Path, installed_at: str | None = None) -> str:
    s = station_state(root)
    # 12 hex chars: a full sha in a committed file trips the target's secrets gate
    short = s["commit"][:SHORT] if s["commit"] else None
    data = {"version": s["version"], "commit": short, "channel": s["channel"],
            "installed_at": installed_at or dt.datetime.now(dt.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ")}
    return json.dumps(data, indent=2) + "\n"


def read_record(target: Path) -> dict[str, Any] | None:
    """None when the file is missing or unreadable (old install)."""
    try:
        data = json.loads((target / STATION_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


STATION_NAME = "hermes-pipeline"


def station_problem(cand: Path) -> str | None:
    """Why cand is not a hermes-pipeline checkout, or None when it is one."""
    if not cand.is_dir():
        return f"{cand} is not a directory"
    missing = []
    if not (cand / ".git").exists():
        missing.append(".git")
    try:
        project = tomllib.loads((cand / "pyproject.toml").read_text(encoding="utf-8"))
        name = project.get("project", {}).get("name")
    except (OSError, ValueError):
        missing.append("a readable pyproject.toml")
        name = None
    else:
        if name != STATION_NAME:
            missing.append(f"pyproject.toml [project] name == {STATION_NAME!r} (found {name!r})")
    if not (cand / "src" / "hermes_pipeline" / "__init__.py").is_file():
        missing.append("src/hermes_pipeline/__init__.py")
    return f"{cand} is not a hermes-pipeline checkout; missing: {', '.join(missing)}" \
        if missing else None


def _is_station(cand: Path) -> bool:
    return station_problem(cand) is None


def _dev_checkout(here: Path) -> Path | None:
    """The checkout root when `here` is <root>/src/hermes_pipeline/<file>, else None.

    Computed directly, never by scanning ancestors: a wheel installed under some other
    project's .venv is not inside <cand>/src/hermes_pipeline, so it yields None.
    """
    pkg = here.parent
    if pkg.name != "hermes_pipeline" or pkg.parent.name != "src":
        return None
    cand = pkg.parent.parent
    return cand if _is_station(cand) else None


def resolve_station(explicit: Path | None) -> tuple[Path | None, str | None]:
    """(station, error). explicit / HPIPE_HOME must pass the identity check."""
    if explicit is not None:
        cand = explicit
    elif os.environ.get(HOME_VAR):
        cand = Path(os.environ[HOME_VAR])
    else:
        root = _dev_checkout(Path(__file__).resolve())
        if root is None:
            return None, ("no station checkout (use --station or set HPIPE_HOME to a git "
                          "checkout of hermes-pipeline)")
        return root, None
    cand = cand.resolve()
    problem = station_problem(cand)
    return (None, problem) if problem else (cand, None)


def _label(version: str | None, commit: str | None) -> str:
    return f"{version or '?'}/{(commit or '?')[:10]}"


def doctor_lines(target: Path, root: Path) -> tuple[list[str], list[str]]:
    """(findings, other lines) comparing the target's station.json with the station."""
    rec = read_record(target)
    if rec is None:
        return [], ["note: no station.json (installed before the install record existed)"]
    now = station_state(root)
    have = str(rec.get("commit") or "")
    same = rec.get("version") == now["version"] and (
        now["commit"] is None or now["commit"].startswith(have[:SHORT]) and bool(have))
    if same:
        return [], [f"ok: target installed from the current station "
                    f"{_label(now['version'], now['commit'])}"]
    return [f"target installed from station {_label(rec.get('version'), rec.get('commit'))}, "
            f"station is now {_label(now['version'], now['commit'])}; run "
            f"hpipe install claude --force outside the session"], []


def latest_release(root: Path) -> str | None:
    r = _git(root, "ls-remote", "--tags", "origin", "v*")
    if r.returncode != 0:
        return None
    best: tuple[int, ...] = ()
    for line in r.stdout.splitlines():
        parts = line.split()
        m = _TAG_RE.match(parts[1]) if len(parts) == 2 else None
        if m:
            best = max(best, tuple(int(x) for x in m.groups()))
    return "v" + ".".join(map(str, best)) if best else None


def _uv_sync(root: Path) -> int:
    return subprocess.run(["uv", "sync"], cwd=root).returncode


def _run_install(station: Path, target: Path) -> int:
    return subprocess.run(["uv", "run", "--quiet", "--project", str(station), "hpipe",
                           "install", "claude", "--force", "--repo", str(target)]).returncode


def _status(root: Path, channel: str) -> tuple[dict[str, Any] | None, str | None]:
    """(status, error). Fetches tags and origin/main first."""
    f = _git(root, "fetch", "--tags", "--quiet", "origin")
    if f.returncode != 0:
        return None, f"git fetch origin failed: {f.stderr.strip()}"
    latest = latest_release(root)
    behind = _git(root, "rev-list", "--count", "HEAD..origin/main")
    n = int(behind.stdout.strip()) if behind.returncode == 0 and behind.stdout.strip() else 0
    version = station_version(root)
    if channel == "release":
        avail = latest is not None and _vtuple(latest) > _vtuple(version or "")
    else:
        avail = n > 0
    return {"version": version, "commit": station_commit(root), "latest": latest,
            "behind": n, "available": avail}, None


def _print_status(st: dict[str, Any], channel: str) -> None:
    print(f"station version: {st['version']} commit {(st['commit'] or '?')[:10]}")
    print(f"latest release: {st['latest'] or 'none'}")
    print(f"commits behind origin/main: {st['behind']}")
    print(f"update available ({channel} channel): {'yes' if st['available'] else 'no'}")


def update_main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="hpipe update")
    p.add_argument("--check", action="store_true", help="report only; exit 10 if an update exists")
    p.add_argument("--channel", choices=("release", "main"), default="release")
    p.add_argument("--station", type=Path, default=None)
    p.add_argument("--target", type=Path, default=None,
                   help="a target repo; prints the command that re-installs it")
    p.add_argument("--apply", action="store_true",
                   help="with --target: run the install (never inside a Claude Code session)")
    args = p.parse_args(argv)
    root, problem = resolve_station(args.station)
    if root is None:
        print(f"hpipe update: {problem}", file=sys.stderr)
        return 2
    st, err = _status(root, args.channel)
    if st is None:
        print(f"hpipe update: {err}", file=sys.stderr)
        return 2
    _print_status(st, args.channel)
    if args.check:
        return EXIT_UPDATE_AVAILABLE if st["available"] else 0

    if _git(root, "status", "--porcelain").stdout.strip():
        print("hpipe update: the station tree is not clean; commit or stash first",
              file=sys.stderr)
        return 1
    branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    if not branch and station_channel(root) != "release":
        print("hpipe update: the station is detached at a commit that is not a release tag",
              file=sys.stderr)
        return 1
    if args.channel == "release":
        if st["latest"] is None:
            print("hpipe update: origin has no v* release tag yet", file=sys.stderr)
            return 1
        r = _git(root, "checkout", "--detach", st["latest"])
    else:
        if branch != "main":
            print("hpipe update: channel main needs the station on branch main",
                  file=sys.stderr)
            return 1
        r = _git(root, "pull", "--ff-only", "origin", "main")
    if r.returncode != 0:
        print(f"hpipe update: {r.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"station now at {_label(station_version(root), station_commit(root))}")
    if _uv_sync(root) != 0:
        print("hpipe update: `uv sync` failed in the station", file=sys.stderr)
        return 1
    if args.target is None:
        return 0
    target = args.target.resolve()
    cmd = f"hpipe install claude --force --repo {shlex.quote(str(target))}"
    if args.apply:
        if in_claude_session():
            print("hpipe update: inside a Claude Code session; not running the installer "
                  "(it writes guard-protected files).", file=sys.stderr)
            print(f"run outside the session: {cmd}")
            return EXIT_IN_SESSION
        return _run_install(root, target)
    print(f"next, outside the Claude session: {cmd}")
    return 0
