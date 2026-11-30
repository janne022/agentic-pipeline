#!/usr/bin/env python3
"""Run only the pytest files a pull request's diff can affect.

Usage:

    python tools/affected_tests.py run [--repo R] [--base REF] [--head REF]
        [--universe GLOB ...] [--exclude GLOB ...] [--changed PATH ...]
        [--explain | --dry-run] -- <pytest cmd without test paths>

The universe is every `test_*.py` / `*_test.py` file under `tests/` that matches
any `--universe` glob (default: all) and no `--exclude` glob. Full mode appends
the whole universe to the command, selected mode appends the selected subset.
An empty selection exits 0 without running the command. `run` exits with the
wrapped command's status.

The mode is FULL (fail closed) unless every check below passes:

* the event is `pull_request` (`GITHUB_EVENT_NAME`) and `APIPE_TESTS_FULL` is not 1;
* the base can be fetched and diffed (`git diff --name-status -M base...head`);
* the changed set is non-empty and at most MAX_CHANGED files;
* no changed path is a full trigger (test config, dependency pins, CI, the
  pipeline, this tool, the graph extractor, fixtures);
* every changed `.py` parses;
* the selection is below FULL_THRESHOLD_PERCENT of the universe;
* nothing in the analysis raised.

Selection is a static over-approximation (see the plan for the full rules):
import edges (incl. function-local and relative imports, parent packages),
string constants naming a module, `[project.scripts]` names, and string
constants that mention a changed path (substring, contiguous path components,
glob). Test files reachable backwards from the changed files are selected.
Accepted gaps: behaviour that depends on a file only through a computed string
(neither the path, nor a component, nor a glob appears as a constant), and a
test that reads state outside the repository.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

MAX_CHANGED = 150
FULL_THRESHOLD_PERCENT = 70
LIST_LIMIT = 50

PKG = "src/agentic_pipeline"  # g0:allow:secrets docs/decisions/agentic-pipeline-rename.md: package path, not a secret
TRIGGER_BASENAMES = {
    "conftest.py",
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    "pytest.ini",
    "setup.cfg",
    "tox.ini",
}
TRIGGER_EXACT = {
    ".apipe/pipeline.yaml",
    "tools/affected_tests.py",
    "tools/graph_cache.py",
    f"{PKG}/__init__.py",
}
TRIGGER_PREFIXES = (
    ".github/",
    ".apipe/pipeline/",
    f"{PKG}/repo_graph/",
    "tests/fixtures/",
)
SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".worktrees",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".hg",
}
GLOB_CHARS = frozenset("*?[")
# A pattern made only of these (`*`, `**`, `*/*`) names no file in particular and
# would match every changed path, so it is not treated as a mention.
GLOB_ONLY = frozenset("*?[]!/")
MAX_CODE_STRING = 200_000
DOTTED_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
IMPORT_TOKEN = re.compile(
    r"(?:\bimport|\bfrom|(?<![\w-])-m)\s+([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)"
)
MAX_STRING = 300 # longer constants (docstrings) only take part in substring checks


@dataclass
class Decision:
    mode: str  # "full" | "selected"
    reason: str
    changed: list[str] = field(default_factory=list)
    universe: list[str] = field(default_factory=list)
    selected: list[str] = field(default_factory=list)


class GitError(RuntimeError):
    pass


# --- universe ------------------------------------------------------------------


def _glob_regex(glob: str) -> re.Pattern[str]:
    """Path glob: `*` and `?` stay inside a segment, `**` crosses segments."""
    out: list[str] = []
    i = 0
    while i < len(glob):
        c = glob[i]
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if glob.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = glob.find("]", i + 2)
            if j == -1:
                out.append(re.escape(c))
            else:
                body = glob[i + 1 : j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out) + r"\Z")


def _is_test_file(name: str) -> bool:
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def list_universe(
    repo: Path, universe: Sequence[str] = (), exclude: Sequence[str] = ()
) -> list[str]:
    include = [_glob_regex(g) for g in universe]
    skip = [_glob_regex(g) for g in exclude]
    out: list[str] = []
    root = Path(repo) / "tests"
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if not _is_test_file(name):
                continue
            rel = (Path(dirpath) / name).relative_to(repo).as_posix()
            if include and not any(p.match(rel) for p in include):
                continue
            if any(p.match(rel) for p in skip):
                continue
            out.append(rel)
    return sorted(out)


# --- git -----------------------------------------------------------------------


def _git(repo: Path, *args: str, timeout: int = 600) -> str:
    try:
        proc = subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, text=True, timeout=timeout
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitError(f"git {' '.join(args)}: {exc}") from exc
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout


def git_changed(repo: Path, base: str, head: str = "HEAD") -> list[str]:
    """Paths changed on `head` since its merge-base with `base` (renames: both names)."""
    raw = _git(repo, "diff", "--name-status", "-M", "-z", f"{base}...{head}")
    fields = raw.split("\0")
    paths: set[str] = set()
    i = 0
    while i < len(fields) and fields[i]:
        status = fields[i]
        if status[0] in "RC":
            paths.update(f for f in fields[i + 1 : i + 3] if f)
            i += 3
        else:
            paths.update(f for f in fields[i + 1 : i + 2] if f)
            i += 2
    return sorted(paths)


def fetch_base(repo: Path, base_ref: str) -> str:
    """Fetch the PR base branch like the gate jobs do; returns the local ref."""
    shallow_file = Path(_git(repo, "rev-parse", "--git-path", "shallow").strip())
    shallow = (shallow_file if shallow_file.is_absolute() else repo / shallow_file).is_file()
    args = ["fetch", "--no-tags"]
    if shallow:
        args.append("--unshallow")
    args += ["origin", f"+refs/heads/{base_ref}:refs/remotes/origin/{base_ref}"]
    _git(repo, *args)
    return f"origin/{base_ref}"


# --- analysis ------------------------------------------------------------------


def trigger_reason(path: str) -> str | None:
    base = path.rsplit("/", 1)[-1]
    if base in TRIGGER_BASENAMES:
        return f"{path} is a test/dependency configuration file"
    if base == "__init__.py" and path.startswith("tests/"):
        return f"{path} changes test package layout"
    if path in TRIGGER_EXACT or path.startswith(TRIGGER_PREFIXES):
        return f"{path} is a full-suite trigger"
    return None


def names_for_path(rel: str) -> set[str]:
    """Dotted names a `.py` path can be imported as (over-approximate, pure)."""
    if not rel.endswith(".py"):
        return set()
    parts = rel[: -len(".py")].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return set()
    if parts[0] == "src" and len(parts) > 1:
        return {".".join(parts[1:]), ".".join(parts)}
    return {".".join(parts[i:]) for i in range(len(parts))}


def _package_parts(rel: str) -> list[str]:
    parts = rel[: -len(".py")].split("/")
    if parts[0] == "src" and len(parts) > 1:
        parts = parts[1:]
    return parts[:-1]


def _expand(name: str) -> Iterable[str]:
    parts = name.split(".")
    for i in range(1, len(parts) + 1):
        yield ".".join(parts[:i])


def _norm_string(s: str) -> str:
    s = s.replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.strip("/")


@dataclass
class Module:
    path: str
    refs: set[str]
    strings: list[str]  # normalised
    raw_strings: set[str]


def _parse_module(repo: Path, rel: str) -> Module:
    text = (repo / rel).read_text(encoding="utf-8", errors="replace")
    refs: set[str] = set()
    strings: list[str] = []
    raw: set[str] = set()
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        # An unchanged file we cannot parse: regex imports, whole text as one string.
        for m in re.finditer(r"^\s*(?:from|import)\s+([A-Za-z_][\w.]*)", text, re.M):
            refs.update(_expand(m.group(1)))
        return Module(rel, refs, [_norm_string(text)], set())
    pkg = _package_parts(rel)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                refs.update(_expand(alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                keep = len(pkg) - (node.level - 1)
                base = pkg[: max(keep, 0)]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            if module:
                refs.update(_expand(module))
            for alias in node.names:
                if alias.name != "*":
                    refs.update(_expand(f"{module}.{alias.name}" if module else alias.name))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            raw.add(node.value)
            strings.append(_norm_string(node.value))
    return Module(rel, refs, strings, raw)


def _scan_files(repo: Path) -> list[str]:
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if name.endswith(".py"):
                out.append((Path(dirpath) / name).relative_to(repo).as_posix())
    return sorted(out)


def _console_scripts(repo: Path) -> dict[str, str]:
    try:
        data = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    scripts = data.get("project", {}).get("scripts", {})
    return {
        str(name): str(target).split(":", 1)[0].strip()
        for name, target in scripts.items()
        if isinstance(target, str)
    }


def _path_keys(path: str) -> set[str]:
    """Contiguous runs of path components, as `a/b/c` strings."""
    parts = path.split("/")
    keys = {"/".join(parts[i : j + 1]) for i in range(len(parts)) for j in range(i, len(parts))}
    if path.endswith(".py") and parts[0] in ("src", "tests") and len(parts) > 1:
        keys.discard(parts[0])
    return keys


def _mentions(strings: Iterable[str], path: str, keys: set[str], extra: set[str]) -> bool:
    base = path.rsplit("/", 1)[-1]
    for s in strings:
        if not s:
            continue
        if path in s or s in keys or s in extra:
            return True
        if len(s) <= MAX_STRING and GLOB_CHARS & set(s) and set(s) - GLOB_ONLY:
            if fnmatch.fnmatchcase(path, s) or fnmatch.fnmatchcase(base, s):
                return True
    return False


def _select(repo: Path, changed: Sequence[str], universe: Sequence[str]) -> set[str]:
    repo = Path(repo)
    scanned = _scan_files(repo)
    modules = {rel: _parse_module(repo, rel) for rel in scanned}
    scripts = _console_scripts(repo)

    alias_index: set[str] = set()
    for rel in scanned:
        alias_index |= names_for_path(rel)
    for mod in modules.values():
        for s in mod.raw_strings:
            if len(s) <= MAX_STRING:
                if s in alias_index:
                    mod.refs.update(_expand(s))  # dynamic import by name
                if s in scripts:
                    mod.refs.update(_expand(scripts[s]))  # console script -> its module
            if len(s) > MAX_CODE_STRING:
                continue
            # Code strings (`python -c "from pkg.cli import main"`, `-m pkg.x`):
            # any dotted token, or a bare name after import/from/-m, that is a
            # known module name is a dependency.
            tokens = set(DOTTED_TOKEN.findall(s)) | set(IMPORT_TOKEN.findall(s))
            for token in tokens:
                known = [p for p in _expand(token) if p in alias_index]
                if known:  # `pkg.cli.main` names module pkg.cli
                    mod.refs.update(_expand(known[-1]))

    referencers: dict[str, set[str]] = {}
    for rel, mod in modules.items():
        for name in mod.refs:
            referencers.setdefault(name, set()).add(rel)

    seeds: set[str] = set()
    universe_set = set(universe)
    for path in changed:
        if path in universe_set:
            seeds.add(path)
        if path.endswith(".py"):
            if path in modules:
                seeds.add(path)
            for name in names_for_path(path):  # also covers deleted/renamed-away files
                seeds |= referencers.get(name, set())

    for path in changed:
        keys = _path_keys(path)
        extra: set[str] = set()
        suffix_owner = ""
        if not path.endswith(".py") and path.startswith("src/"):
            parts = path.split("/")[1:-1]
            extra |= {".".join(parts[:i]) for i in range(1, len(parts) + 1)}
            suffix = Path(path).suffix
            if suffix:
                suffix_owner = suffix
        for rel, mod in modules.items():
            if _mentions(mod.strings, path, keys, extra):
                seeds.add(rel)
            elif suffix_owner and rel.startswith("src/"):
                # A loader living in an ancestor directory of a packaged data file.
                if path.startswith(rel.rsplit("/", 1)[0] + "/") and suffix_owner in mod.strings:
                    seeds.add(rel)

    visited = set(seeds)
    queue = list(seeds)
    while queue:
        node = queue.pop()
        for name in names_for_path(node):
            for dep in referencers.get(name, ()):
                if dep not in visited:
                    visited.add(dep)
                    queue.append(dep)
    return visited & universe_set


def decide(
    repo: Path,
    env: Mapping[str, str] | None = None,
    *,
    base: str | None = None,
    head: str | None = None,
    changed: Sequence[str] | None = None,
    universe: Sequence[str] = (),
    exclude: Sequence[str] = (),
) -> Decision:
    """Pick the mode and selection. Never raises: any failure is a FULL decision."""
    env = os.environ if env is None else env
    repo = Path(repo)
    files: list[str] = []
    changed_list: list[str] = list(changed) if changed is not None else []

    def full(reason: str) -> Decision:
        return Decision("full", reason, changed_list, files, list(files))

    try:
        files = list_universe(repo, universe, exclude)
        if env.get("APIPE_TESTS_FULL") == "1":
            return full("APIPE_TESTS_FULL=1")
        if env.get("GITHUB_EVENT_NAME") != "pull_request":
            return full(f"event is {env.get('GITHUB_EVENT_NAME') or 'not set'}, not pull_request")
        if changed is None:
            try:
                if base is None:
                    base_ref = env.get("GITHUB_BASE_REF")
                    if not base_ref:
                        return full("no --base and GITHUB_BASE_REF is not set")
                    base = fetch_base(repo, base_ref)
                changed_list = git_changed(repo, base, head or "HEAD")
            except GitError as exc:
                return full(f"cannot diff against base: {exc}")
        if not changed_list:
            return full("changed set is empty")
        if len(changed_list) > MAX_CHANGED:
            return full(f"{len(changed_list)} changed files exceeds {MAX_CHANGED}")
        triggers = [r for r in map(trigger_reason, changed_list) if r]
        if triggers:
            return full("; ".join(triggers[:3]))
        for path in changed_list:
            if path.endswith(".py") and (repo / path).is_file():
                try:
                    ast.parse((repo / path).read_text(encoding="utf-8", errors="replace"))
                except (SyntaxError, ValueError) as exc:
                    return full(f"changed {path} does not parse: {exc}")
        chosen = sorted(_select(repo, changed_list, files))
        if files and len(chosen) * 100 >= FULL_THRESHOLD_PERCENT * len(files):
            return full(
                f"selection {len(chosen)}/{len(files)} is at least "
                f"{FULL_THRESHOLD_PERCENT}% of the universe"
            )
        return Decision("selected", "diff analysed", changed_list, files, chosen)
    except Exception as exc:  # noqa: BLE001 - fail closed to the full suite
        return full(f"internal error, running everything: {type(exc).__name__}: {exc}")


# --- reporting and CLI -----------------------------------------------------------


def format_decision(d: Decision) -> str:
    lines = [
        "affected-tests",
        f"mode: {d.mode}",
        f"reason: {d.reason}",
        f"changed: {len(d.changed)}",
        f"selected/universe: {len(d.selected)}/{len(d.universe)}",
    ]
    shown = d.selected[:LIST_LIMIT]
    lines.append("selected files:" if shown else "selected files: none")
    lines += [f"  {p}" for p in shown]
    if len(d.selected) > len(shown):
        lines.append(f"  ... and {len(d.selected) - len(shown)} more")
    return "\n".join(lines) + "\n"


def _report(d: Decision, env: Mapping[str, str]) -> None:
    text = format_decision(d)
    print(text, end="", flush=True)
    summary = env.get("GITHUB_STEP_SUMMARY")
    if summary:
        try:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write("```\n" + text + "```\n")
        except OSError as exc:
            print(f"warning: cannot write step summary: {exc}", file=sys.stderr)


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    args_list = list(sys.argv[1:] if argv is None else argv)
    if "--" in args_list:
        cut = args_list.index("--")
        args_list, cmd = args_list[:cut], args_list[cut + 1 :]
    else:
        cmd = []
    parser = argparse.ArgumentParser(description="Run only the affected pytest files.")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="select tests and run the wrapped command")
    run.add_argument("--repo", default=".")
    run.add_argument("--base")
    run.add_argument("--head")
    run.add_argument("--universe", action="append", default=[])
    run.add_argument("--exclude", action="append", default=[])
    run.add_argument("--changed", action="append", help="explicit changed path (skips git)")
    run.add_argument("--explain", action="store_true", help="print the decision, run nothing")
    run.add_argument("--dry-run", action="store_true", help="same as --explain")
    args = parser.parse_args(args_list)

    repo = Path(args.repo).resolve()
    decision = decide(
        repo, env, base=args.base, head=args.head, changed=args.changed,
        universe=args.universe, exclude=args.exclude,
    )
    _report(decision, env)
    if args.explain or args.dry_run:
        return 0
    if not cmd:
        print("error: no command given after --", file=sys.stderr)
        return 2
    if not decision.selected:
        print("no affected tests; not running the command", flush=True)
        return 0
    try:
        code = subprocess.run([*cmd, *decision.selected], cwd=repo).returncode
    except OSError as exc:
        print(f"error: cannot run {cmd[0]}: {exc}", file=sys.stderr)
        return 127
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main())
