"""station_update: `apipe update`, and the install record `.apipe/station.json`.

The station is the agentic-pipeline checkout that APIPE_HOME points to. A target
repo is installed from it (`apipe install claude`), so updating means: move the
station to a newer release (or main), then re-run the installer in each target.
The installer writes guard-protected files, so it is never run from inside a
Claude Code session.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.metadata
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

HOME_VAR = "APIPE_HOME"
STATION_FILE = Path(".apipe") / "station.json"
EXIT_UPDATE_AVAILABLE = 10
EXIT_IN_SESSION = 3
SHORT = 12
REPO_SLUG = "janne022/agentic-pipeline"  # g0:allow:secrets repository slug, not a credential
RELEASES_URL = f"https://api.github.com/repos/{REPO_SLUG}/releases?per_page=30"
DOWNLOAD_PREFIX = f"https://github.com/{REPO_SLUG}/releases/download/"
SUMS_NAME = "SHA256SUMS"
FETCH_TIMEOUT = 60
_WHEEL_RE = re.compile(r"^agentic_pipeline-(\d+\.\d+\.\d+)-[A-Za-z0-9_.-]+\.whl$")
_RELEASE_TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+)$")
_TAG_RE = re.compile(r"^refs/tags/v(\d+)\.(\d+)\.(\d+)$")
_VERSION_RE = re.compile(r'(?m)^version\s*=\s*"([^"]+)"')


def in_claude_session() -> bool:
    return os.environ.get("CLAUDECODE") == "1" or bool(os.environ.get("CLAUDE_CODE_ENTRYPOINT"))  # g0:allow:secrets env var name, not a secret


def _git(root: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8",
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


def package_version() -> str | None:
    """The installed package's version (a wheel); None when it is not installed."""
    try:
        return importlib.metadata.version(STATION_NAME)
    except importlib.metadata.PackageNotFoundError:
        return None


def station_state(root: Path | None) -> dict[str, str | None]:
    """root None: a release install (a wheel); there is no commit to record."""
    if root is None:
        return {"version": package_version(), "commit": None, "channel": "release",
                "source": "release"}
    return {"version": station_version(root), "commit": station_commit(root),
            "channel": station_channel(root), "source": "checkout"}


def record_text(root: Path | None, installed_at: str | None = None,
                skills: dict[str, str] | None = None) -> str:
    """`skills`: path -> short content hash of each first-party skill file the install wrote."""
    s = station_state(root)
    # 12 hex chars: a full sha in a committed file trips the target's secrets gate
    short = s["commit"][:SHORT] if s["commit"] else None
    data = {"version": s["version"], "commit": short, "channel": s["channel"],
            "source": s["source"], "installed_at": installed_at or dt.datetime.now(dt.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ")}
    if skills is not None:
        data["skills"] = dict(sorted(skills.items()))
    return json.dumps(data, indent=2) + "\n"


def read_record(target: Path) -> dict[str, Any] | None:
    """None when the file is missing or unreadable (old install)."""
    try:
        data = json.loads((target / STATION_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


STATION_NAME = "agentic-pipeline"


def station_problem(cand: Path) -> str | None:
    """Why cand is not a agentic-pipeline checkout, or None when it is one."""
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
    if not (cand / "src" / "agentic_pipeline" / "__init__.py").is_file():
        missing.append("src/agentic_pipeline/__init__.py")
    return f"{cand} is not a agentic-pipeline checkout; missing: {', '.join(missing)}" \
        if missing else None


def _is_station(cand: Path) -> bool:
    return station_problem(cand) is None


def _dev_checkout(here: Path) -> Path | None:
    """The checkout root when `here` is <root>/src/agentic_pipeline/<file>, else None.

    Computed directly, never by scanning ancestors: a wheel installed under some other
    project's .venv is not inside <cand>/src/agentic_pipeline, so it yields None.
    """
    pkg = here.parent
    if pkg.name != "agentic_pipeline" or pkg.parent.name != "src":
        return None
    cand = pkg.parent.parent
    return cand if _is_station(cand) else None


def running_checkout() -> Path | None:
    """The station checkout the running package comes from, None for a wheel."""
    return _dev_checkout(Path(__file__).resolve())


def resolve_station(explicit: Path | None) -> tuple[Path | None, str | None]:
    """(station, error). explicit / APIPE_HOME must pass the identity check."""
    if explicit is not None:
        cand = explicit
    elif os.environ.get(HOME_VAR):
        cand = Path(os.environ[HOME_VAR])
    else:
        root = _dev_checkout(Path(__file__).resolve())
        if root is None:
            return None, ("no station checkout (use --station or set APIPE_HOME to a git "
                          "checkout of agentic-pipeline)")
        return root, None
    cand = cand.resolve()
    problem = station_problem(cand)
    return (None, problem) if problem else (cand, None)


def _label(version: str | None, commit: str | None) -> str:
    return f"{version or '?'}/{(commit or '?')[:10]}"


def doctor_lines(target: Path, root: Path | None) -> tuple[list[str], list[str]]:
    """(findings, other lines) comparing the target's station.json with the station.

    root None is a release install: the version alone says whether it is current.
    """
    rec = read_record(target)
    if rec is None:
        return [], ["note: no station.json (installed before the install record existed)"]
    now = station_state(root)
    have = str(rec.get("commit") or "")
    if root is None:
        same = rec.get("version") == now["version"] and rec.get("source") == "release"
    else:
        same = rec.get("version") == now["version"] and (
            now["commit"] is None or now["commit"].startswith(have[:SHORT]) and bool(have))
    if same:
        return [], [f"ok: target installed from the current station "
                    f"{_label(now['version'], now['commit'])}"]
    return [f"target installed from station {_label(rec.get('version'), rec.get('commit'))}, "
            f"station is now {_label(now['version'], now['commit'])}; run "
            f"apipe install claude --force outside the session"], []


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
    return subprocess.run(["uv", "run", "--quiet", "--project", str(station), "apipe",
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


API_HOST = "api.github.com"


class _DropAuthOnHostChange(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but never carry Authorization to a different host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc.lower() != \
                urllib.parse.urlsplit(req.full_url).netloc.lower():
            new.remove_header("Authorization")
        return new


def _fetch(url: str, token: str | None = None) -> bytes:
    """GET url over https. The token is sent only to the GitHub API host."""
    if not url.startswith("https://"):
        raise OSError(f"refusing a non-https url: {url}")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "apipe-update"}
    if token and urllib.parse.urlsplit(url).netloc.lower() == API_HOST:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(_DropAuthOnHostChange)
    with opener.open(req, timeout=FETCH_TIMEOUT) as resp:  # noqa: S310 - https only
        return resp.read()


def _uv_tool_install(wheel: Path) -> int:
    return subprocess.run(["uv", "tool", "install", "--force", str(wheel)]).returncode


def latest_release_assets(fetch: Any, token: str | None
                          ) -> tuple[str, dict[str, str]] | None:
    """(version, {asset name: download url}) of the newest vX.Y.Z release, else None."""
    listing = json.loads(fetch(RELEASES_URL, token).decode("utf-8"))
    best: tuple[tuple[int, ...], str, dict[str, str]] | None = None
    for rel in listing if isinstance(listing, list) else []:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        m = _RELEASE_TAG_RE.match(str(rel.get("tag_name", "")))
        if not m:
            continue
        key = _vtuple(m.group(1))
        assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])
                  if isinstance(a, dict) and isinstance(a.get("name"), str)
                  and isinstance(a.get("browser_download_url"), str)}
        if best is None or key > best[0]:
            best = (key, m.group(1), assets)
    return (best[1], best[2]) if best else None


def _parse_sums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            out[parts[1].strip().lstrip("*")] = parts[0].lower()
    return out


def release_update(args: argparse.Namespace) -> int:
    """`apipe update` for a release install: no checkout, the wheel comes from GitHub."""
    if args.channel != "release":
        print("apipe update: channel main needs a station checkout (set APIPE_HOME or use "
              "--station); a release install follows the release channel", file=sys.stderr)
        return 2
    token = os.environ.get("GITHUB_TOKEN") or None
    current = package_version()
    try:
        found = latest_release_assets(_fetch, token)
    except (OSError, ValueError, KeyError) as exc:
        print(f"apipe update: cannot read the releases of {REPO_SLUG}: {exc}", file=sys.stderr)
        return 2
    latest = found[0] if found else None
    available = latest is not None and _vtuple(latest) > _vtuple(current or "")
    print(f"installed version: {current or '?'}")
    print(f"latest release: {'v' + latest if latest else 'none'}")
    print(f"update available (release channel): {'yes' if available else 'no'}")
    if args.check:
        return EXIT_UPDATE_AVAILABLE if available else 0
    if not available or found is None:
        return 0 if latest else 1
    if args.apply:
        print("apipe update: --apply is not supported for a release install; run the "
              "printed install command outside the session", file=sys.stderr)
        return 2
    _version, assets = found
    wheels = [n for n in assets if _WHEEL_RE.match(n) and _WHEEL_RE.match(n).group(1) == latest]
    if SUMS_NAME not in assets or len(wheels) != 1:
        print(f"apipe update: release v{latest} lacks {SUMS_NAME} or exactly one wheel",
              file=sys.stderr)
        return 1
    wheel_name = wheels[0]
    for name in (SUMS_NAME, wheel_name):
        if not assets[name].startswith(DOWNLOAD_PREFIX):
            print(f"apipe update: refusing {name}: not a download of {REPO_SLUG}",
                  file=sys.stderr)
            return 1
    try:
        sums = _parse_sums(_fetch(assets[SUMS_NAME]).decode("utf-8"))
        data = _fetch(assets[wheel_name])
    except (OSError, ValueError) as exc:
        print(f"apipe update: download failed: {exc}", file=sys.stderr)
        return 2
    want = sums.get(wheel_name)
    got = hashlib.sha256(data).hexdigest()
    if want is None or want != got:
        print(f"apipe update: sha256 of {wheel_name} does not match {SUMS_NAME} "
              f"(expected {want or 'no entry'}, got {got}); not installing", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="apipe-update-") as tmp:
        wheel = Path(tmp) / wheel_name
        wheel.write_bytes(data)
        if _uv_tool_install(wheel) != 0:
            print("apipe update: `uv tool install` failed", file=sys.stderr)
            return 1
    print(f"installed agentic-pipeline {latest}")
    if args.target is not None:
        target = args.target.resolve()
        print(f"next, outside the Claude session: apipe install claude --force "
              f"--repo {shlex.quote(str(target))}")
    else:
        print("next, in each target repo, outside the Claude session: "
              "apipe install claude --force --repo <target>")
    return 0


def update_main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="apipe update")
    p.add_argument("--check", action="store_true", help="report only; exit 10 if an update exists")
    p.add_argument("--channel", choices=("release", "main"), default="release")
    p.add_argument("--station", type=Path, default=None)
    p.add_argument("--target", type=Path, default=None,
                   help="a target repo; prints the command that re-installs it")
    p.add_argument("--apply", action="store_true",
                   help="with --target: run the install (never inside a Claude Code session)")
    args = p.parse_args(argv)
    if args.station is None and not os.environ.get(HOME_VAR) and running_checkout() is None:
        return release_update(args)
    root, problem = resolve_station(args.station)
    if root is None:
        print(f"apipe update: {problem}", file=sys.stderr)
        return 2
    st, err = _status(root, args.channel)
    if st is None:
        print(f"apipe update: {err}", file=sys.stderr)
        return 2
    _print_status(st, args.channel)
    if args.check:
        return EXIT_UPDATE_AVAILABLE if st["available"] else 0

    if _git(root, "status", "--porcelain").stdout.strip():
        print("apipe update: the station tree is not clean; commit or stash first",
              file=sys.stderr)
        return 1
    branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    if not branch and station_channel(root) != "release":
        print("apipe update: the station is detached at a commit that is not a release tag",
              file=sys.stderr)
        return 1
    if args.channel == "release":
        if st["latest"] is None:
            print("apipe update: origin has no v* release tag yet", file=sys.stderr)
            return 1
        r = _git(root, "checkout", "--detach", st["latest"])
    else:
        if branch != "main":
            print("apipe update: channel main needs the station on branch main",
                  file=sys.stderr)
            return 1
        r = _git(root, "pull", "--ff-only", "origin", "main")
    if r.returncode != 0:
        print(f"apipe update: {r.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"station now at {_label(station_version(root), station_commit(root))}")
    if _uv_sync(root) != 0:
        print("apipe update: `uv sync` failed in the station", file=sys.stderr)
        return 1
    if args.target is None:
        return 0
    target = args.target.resolve()
    cmd = f"apipe install claude --force --repo {shlex.quote(str(target))}"
    if args.apply:
        if in_claude_session():
            print("apipe update: inside a Claude Code session; not running the installer "
                  "(it writes guard-protected files).", file=sys.stderr)
            print(f"run outside the session: {cmd}")
            return EXIT_IN_SESSION
        return _run_install(root, target)
    print(f"next, outside the Claude session: {cmd}")
    return 0
