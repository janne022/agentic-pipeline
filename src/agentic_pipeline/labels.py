"""labels -- `apipe labels`: a label taxonomy for issues and PRs, kept in code.

Labels live in prefixed families, each with one colour band:

* ``type/``   what kind of change (bug, feature, refactor, docs, ...). Exclusive:
  an item gets at most one inferred ``type/`` label.
* ``status/`` where the item stands (blocked, needs-owner, ...). Never inferred;
  set by hand.
* ``risk/``   what a mistake costs (security, breaking). ``risk/security`` is
  inferred from changed paths only.
* ``area/``   repo-specific; declared in ``.apipe/labels.yaml`` and inferred
  from the title prefix and the changed paths.

``.apipe/labels.yaml`` is optional. Without it the built-in families apply.
Keys: ``version: 1``, ``extends: default|none``, ``exclusive: [family, ...]``,
``labels: [{name, color, description, match: {paths, title}}]`` and
``remove: [built-in name, ...]`` and ``max_path_labels`` (default 3). A repo label with a built-in name replaces
it in place; new labels follow the built-ins. ``paths`` are globs (``**`` spans
segments, ``*`` and ``?`` stay inside one); ``title`` entries are regexes
searched case-insensitively.

Commands (all take ``--repo`` and ``--gh-repo owner/name``, default: origin)::

    apipe labels list [--json]
    apipe labels check                      # exit 0 valid, 2 invalid
    apipe labels sync [--apply] [--prune]   # dry run unless --apply
    apipe labels suggest --issue N | --pr N [--json]
    apipe labels apply --issue N | --pr N | --all-open [--apply]
    apipe labels propose [--github] [--write]   # tailored taxonomy for review
    apipe labels work [--json]              # open issues: pickable vs held (read-only)

``hold: [name, ...]`` marks labels that belong to the owner (e.g. ``triage``
drafts). A hold label must exist in the taxonomy and have no ``match`` rules,
so ``apply`` never adds it (and never removes anything). ``work`` lists open
issues without a hold label as work and the rest as held; agents may review
held items but do not plan or implement them until the owner removes the label.

``propose`` prints a ``labels.yaml`` built from the repo layout (areas from
monorepo packages, ``src/<pkg>`` subpackages and top-level directories, at most
``MAX_PROPOSED_AREAS``); ``--github`` carries over the repo's existing non-default
labels (read-only REST); ``--write`` writes ``.apipe/labels.yaml.proposed``,
never ``labels.yaml``. ``apipe init`` writes the same file for the init agent to
review.

``apply`` only adds labels, never removes, and refuses labels the repo does not
have yet (run ``sync --apply`` first). GitHub is reached through ``gh api``
REST calls only (GraphQL is unavailable in some sessions); the runner is
injectable so tests never touch the network. Exit 2 on any error.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import yaml

CONFIG_PATH = ".apipe/labels.yaml"
_KEYS = {"version", "extends", "exclusive", "labels", "remove", "max_path_labels", "hold"}
DEFAULT_MAX_PATH_LABELS = 3
_HEX6 = re.compile(r"^[0-9a-fA-F]{6}$")


class LabelConfigError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class GhError(Exception):
    pass


@dataclass(frozen=True)
class Label:
    name: str
    color: str
    description: str
    family: str
    paths: tuple[str, ...] = ()
    title: tuple[str, ...] = ()


@dataclass(frozen=True)
class Taxonomy:
    labels: tuple[Label, ...] = field(default_factory=tuple)
    exclusive: tuple[str, ...] = ()
    max_path_labels: int = DEFAULT_MAX_PATH_LABELS
    hold: tuple[str, ...] = ()


def is_held(tax: Taxonomy, label_names) -> bool:
    """True when any of ``label_names`` is a hold label (the owner's, never agent work)."""
    return any(n in tax.hold for n in label_names)


def _family(name: str) -> str:
    return name.split("/", 1)[0] if "/" in name else ""


def _mk(name, color, desc, paths=(), title=()) -> Label:
    return Label(name, color, desc, _family(name), tuple(paths), tuple(title))


_SECURITY_PATHS = (
    "plugins/pipeline-guard/**",
    "src/agentic_pipeline/guard_hook.py",
    "src/agentic_pipeline/guard_plugin.py",
    "src/agentic_pipeline/secrets.py",
    "src/agentic_pipeline/mergeauth.py",
    "src/agentic_pipeline/merge*.py",
    "src/agentic_pipeline/protected_set.py",
    "src/agentic_pipeline/prompt_guard.py",
)

# Order matters: an exclusive family keeps the first match, so the specific
# kinds (epic, follow-up, refactor, docs) come before the broad ones (bug).
DEFAULT_LABELS: tuple[Label, ...] = (
    _mk("type/epic", "0e4a8c", "A tracking issue for a larger piece of work",
        title=[r"^epic\b", r"\[epic\]"]),
    _mk("type/follow-up", "7ab3e8", "Deferred from a review or an earlier change",
        title=[r"follow-?ups?\b"]),
    _mk("type/refactor", "5fa8e8", "Restructures code without changing behaviour",
        title=[r"refactor", r"\bsplit\b", r"\bmove\b.*\binto\b", r"_\w+Mixin",
               r"no behaviou?r change"]),
    _mk("type/docs", "9ecbf5", "Documentation only",
        title=[r"^docs?\b"]),
    _mk("type/bug", "0a3069", "Something is broken or behaves wrongly",
        title=[r"\bfix(es|ed)?\b", r"\bbugs?\b", r"\bfails?\b", r"\bbroken\b",
               r"\bcrash(es)?\b", r"\bregression\b"]),
    _mk("type/feature", "1d76db", "New capability",
        title=[r"^(add|feat\w*|implement|introduce|support)\b"]),
    _mk("type/test", "3b8fd9", "Tests only",
        title=[r"^tests?\b"]),
    _mk("type/ci", "2a5f9e", "CI and workflow changes",
        title=[r"^ci\b", r"\bgithub actions\b"]),
    _mk("type/chore", "bcd9f2", "Maintenance with no user-visible effect",
        title=[r"^chore\b", r"\bbump\b"]),
    _mk("status/blocked", "d9730d", "Waiting on something outside this item"),
    _mk("status/needs-owner", "f0a030", "Needs a decision from the owner"),
    _mk("status/ready-for-review", "f5c242", "Ready for independent review"),  # g0:allow:secrets labels-taxonomy label name, no credential
    _mk("status/changes-requested", "e0892b", "Review asked for changes"),  # g0:allow:secrets labels-taxonomy label name, no credential
    _mk("risk/security", "b60205", "Touches the guard, auth, secrets or merge paths",
        paths=_SECURITY_PATHS),
    _mk("risk/breaking", "e11d21", "Breaks an existing interface or behaviour"),
)
DEFAULT_EXCLUSIVE = ("type",)


# --- config ------------------------------------------------------------------


def _parse_label(entry, idx: int, errors: list[str]) -> Label | None:
    where = f"labels[{idx}]"
    if not isinstance(entry, dict):
        errors.append(f"{where}: must be a mapping")
        return None
    bad = set(entry) - {"name", "color", "description", "match"}
    if bad:
        errors.append(f"{where}: unknown keys {sorted(map(str, bad))}")
    ok = True
    name = entry.get("name")
    if not isinstance(name, str) or not name:
        errors.append(f"{where}: name must be a non-empty string")
        ok = False
    elif len(name) > 50:
        errors.append(f"{where}: name longer than 50 characters")
        ok = False
    color = entry.get("color")
    if not isinstance(color, str) or not _HEX6.match(color):
        errors.append(f"{where}: color must be 6 hex digits as a string (quote it)")
        ok = False
    desc = entry.get("description", "")
    if not isinstance(desc, str):
        errors.append(f"{where}: description must be a string")
        ok = False
    elif len(desc) > 100:
        errors.append(f"{where}: description longer than 100 characters")
        ok = False
    match = entry.get("match") or {}
    paths: list[str] = []
    titles: list[str] = []
    if not isinstance(match, dict) or set(match) - {"paths", "title"}:
        errors.append(f"{where}: match must be a mapping with only paths/title")
        ok = False
    else:
        for key, out in (("paths", paths), ("title", titles)):
            vals = match.get(key) or []
            if not isinstance(vals, list) or not all(isinstance(v, str) for v in vals):
                errors.append(f"{where}: match.{key} must be a list of strings")
                ok = False
                continue
            out.extend(vals)
        for rx in titles:
            try:
                re.compile(rx)
            except re.error as exc:
                errors.append(f"{where}: title regex {rx!r} does not compile: {exc}")
                ok = False
    if not ok:
        return None
    return _mk(name, color.lower(), desc, paths, titles)


def load_taxonomy(repo: str | Path) -> Taxonomy:
    path = Path(repo) / CONFIG_PATH
    if not path.is_file():
        return Taxonomy(DEFAULT_LABELS, DEFAULT_EXCLUSIVE)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise LabelConfigError([f"{CONFIG_PATH}: invalid YAML: {exc}"]) from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise LabelConfigError([f"{CONFIG_PATH}: top level must be a mapping"])
    errors: list[str] = []
    for key in sorted(set(map(str, data)) - _KEYS):
        errors.append(f"unknown key {key!r}")
    if data.get("version") != 1:
        errors.append("version must be 1")
    extends = data.get("extends", "default")
    if extends not in ("default", "none"):
        errors.append("extends must be 'default' or 'none'")
    base = list(DEFAULT_LABELS) if extends == "default" else []
    exclusive = DEFAULT_EXCLUSIVE if extends == "default" else ()
    if "exclusive" in data:
        ex = data["exclusive"]
        if not isinstance(ex, list) or not all(isinstance(e, str) for e in ex):
            errors.append("exclusive must be a list of strings")
        else:
            exclusive = tuple(ex)
    max_path = data.get("max_path_labels", DEFAULT_MAX_PATH_LABELS)
    if isinstance(max_path, bool) or not isinstance(max_path, int) or max_path < 1:
        errors.append("max_path_labels must be an integer of at least 1")
        max_path = DEFAULT_MAX_PATH_LABELS
    remove = data.get("remove", [])
    if not isinstance(remove, list) or not all(isinstance(r, str) for r in remove):
        errors.append("remove must be a list of strings")
        remove = []
    for r in remove:
        if r not in {lab.name for lab in base}:
            errors.append(f"remove: {r} is not a built-in label")
    base = [lab for lab in base if lab.name not in remove]
    raw = data.get("labels", [])
    if not isinstance(raw, list):
        errors.append("labels must be a list")
        raw = []
    mine: list[Label] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw):
        lab = _parse_label(entry, i, errors)
        if lab is None:
            continue
        if lab.name in seen:
            errors.append(f"labels[{i}]: duplicate label name {lab.name}")
            continue
        seen.add(lab.name)
        mine.append(lab)
    hold = data.get("hold", [])
    if not isinstance(hold, list) or not all(isinstance(h, str) for h in hold):
        errors.append("hold must be a list of strings")
        hold = []
    if errors:
        raise LabelConfigError(errors)
    by_name = {lab.name: lab for lab in mine}
    merged = [by_name.pop(lab.name, lab) for lab in base]
    merged.extend(lab for lab in mine if lab.name in by_name)
    effective = {lab.name: lab for lab in merged}
    for h in hold:
        lab = effective.get(h)
        if lab is None:
            errors.append(f"hold: {h} is not a label in the taxonomy")
        elif lab.paths or lab.title:
            errors.append(f"hold: {h} must have no match rules (apply must never add it)")
    if errors:
        raise LabelConfigError(errors)
    return Taxonomy(tuple(merged), exclusive, max_path, tuple(hold))


# --- inference ---------------------------------------------------------------


def _glob_re(pat: str) -> re.Pattern:
    out, i = [], 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def _is_doc(path: str) -> bool:
    return path.lower().endswith(".md") or path.startswith("docs/")


def infer_labels(tax: Taxonomy, title: str, paths: list[str] | None) -> list[str]:
    """Labels for an item, in taxonomy order.

    Per family, title matches win: when any label of a family matches the
    title, path matches in that family are ignored. Otherwise path matches
    count, unless the diff is broad: when more than ``max_path_labels`` labels
    of any one family match by path (before title matches are applied), the
    diff is too broad (a stale or stacked branch) to say anything, and no
    path match counts in any family.
    """
    docs_only = bool(paths) and all(_is_doc(p) for p in paths)
    by_title: set[str] = set()
    by_path: dict[str, list[str]] = {}
    for lab in tax.labels:
        if any(re.search(rx, title or "", re.I) for rx in lab.title):
            by_title.add(lab.name)
        if (paths and any(_glob_re(g).match(p) for g in lab.paths for p in paths)) \
                or (docs_only and lab.name == "type/docs"):
            by_path.setdefault(lab.family, []).append(lab.name)
    if any(len(names) > tax.max_path_labels for names in by_path.values()):
        by_path = {}
    title_families = {lab.family for lab in tax.labels if lab.name in by_title}
    keep = set(by_title)
    for fam, names in by_path.items():
        if fam not in title_families:
            keep.update(names)
    got: list[str] = []
    taken: set[str] = set()
    for lab in tax.labels:
        if lab.name not in keep:
            continue
        if lab.family in tax.exclusive:
            if lab.family in taken:
                continue
            taken.add(lab.family)
        got.append(lab.name)
    return got


# --- gh ----------------------------------------------------------------------

Gh = Callable[..., str]


def _default_gh(args: list[str], input: str | None = None) -> str:
    try:
        proc = subprocess.run(["gh", *args], input=input, capture_output=True,
                              text=True, encoding="utf-8", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GhError(f"gh failed: {exc}") from exc
    if proc.returncode != 0:
        raise GhError(proc.stderr.strip() or f"gh exited {proc.returncode}")
    return proc.stdout


def parse_remote_slug(url: str) -> str:
    u = url.strip()
    if u.endswith(".git"):
        u = u[:-4]
    m = re.search(r"([^/:]+)/([^/:]+)/*$", u)
    if not m:
        raise GhError(f"cannot derive owner/name from remote {url!r}")
    return f"{m.group(1)}/{m.group(2)}"


def _origin_slug(repo: str | Path) -> str:
    proc = subprocess.run(["git", "remote", "get-url", "origin"], cwd=str(repo),
                          capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise GhError("no origin remote; pass --gh-repo owner/name")
    return parse_remote_slug(proc.stdout)


def _json_pages(text: str) -> list:
    """`gh api --paginate` prints one JSON array per page, back to back."""
    dec, i, out = json.JSONDecoder(), 0, []
    text = text.strip()
    while i < len(text):
        val, j = dec.raw_decode(text, i)
        out.extend(val) if isinstance(val, list) else out.append(val)
        i = j
        while i < len(text) and text[i].isspace():
            i += 1
    return out


def _get_list(gh: Gh, path: str) -> list:
    return _json_pages(gh(["api", "--paginate", path]))


def _enc(name: str) -> str:
    return urllib.parse.quote(name, safe="")


def _write(gh: Gh, method: str, path: str, body: dict | None) -> None:
    args = ["api", "-X", method, path]
    if body is None:
        gh(args)
    else:
        gh([*args, "--input", "-"], input=json.dumps(body))


# --- commands ----------------------------------------------------------------


def _sync(tax: Taxonomy, gh: Gh, slug: str, apply: bool, prune: bool) -> int:
    existing = {lab["name"].lower(): lab
                for lab in _get_list(gh, f"repos/{slug}/labels?per_page=100")}
    wanted = {lab.name.lower() for lab in tax.labels}
    managed = {lab.family for lab in tax.labels if lab.family}
    for lab in tax.labels:
        cur = existing.get(lab.name.lower())
        if cur is None:
            verb = "create"
            if apply:
                _write(gh, "POST", f"repos/{slug}/labels",
                       {"name": lab.name, "color": lab.color, "description": lab.description})
        elif (str(cur.get("color", "")).lower() != lab.color
              or (cur.get("description") or "") != lab.description):
            verb = "update"
            if apply:
                _write(gh, "PATCH", f"repos/{slug}/labels/{_enc(cur['name'])}",
                       {"name": lab.name, "new_name": lab.name, "color": lab.color,
                        "description": lab.description})
        else:
            verb = "unchanged"
        print(f"{verb} {lab.name}")
    if prune:
        for key, cur in sorted(existing.items()):
            if key in wanted or _family(cur["name"]) not in managed:
                continue
            print(f"delete {cur['name']}")
            if apply:
                _write(gh, "DELETE", f"repos/{slug}/labels/{_enc(cur['name'])}", None)
    if not apply:
        print("dry run; pass --apply to write")
    return 0


def _item(gh: Gh, slug: str, num: int, want_pr: bool | None) -> dict:
    row = json.loads(gh(["api", f"repos/{slug}/issues/{num}"]))
    return _describe(gh, slug, row, want_pr)


def _describe(gh: Gh, slug: str, row: dict, want_pr: bool | None = None) -> dict:
    is_pr = bool(row.get("pull_request")) if want_pr is None else want_pr
    paths = None
    if is_pr:
        files = _get_list(gh, f"repos/{slug}/pulls/{row['number']}/files?per_page=100")
        paths = [f["filename"] for f in files]
    return {"number": row["number"], "title": row.get("title", ""),
            "current": [lab["name"] for lab in row.get("labels", [])], "paths": paths}


def _additions(tax: Taxonomy, item: dict) -> list[str]:
    current = set(item["current"])
    held = {_family(n) for n in current}
    out = []
    for name in infer_labels(tax, item["title"], item["paths"]):
        fam = _family(name)
        if name in current or name in tax.hold or (fam in tax.exclusive and fam in held):
            continue
        out.append(name)
    return out


def _items(args, gh: Gh, slug: str) -> list[dict]:
    if getattr(args, "all_open", False):
        rows = _get_list(gh, f"repos/{slug}/issues?state=open&per_page=100")
        return [_describe(gh, slug, r) for r in rows]
    if args.pr is not None:
        return [_item(gh, slug, args.pr, True)]
    return [_item(gh, slug, args.issue, None)]


def _add_target(p: argparse.ArgumentParser, allow_all: bool) -> None:
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--issue", type=int)
    g.add_argument("--pr", type=int)
    if allow_all:
        g.add_argument("--all-open", action="store_true")


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=".")
    common.add_argument("--gh-repo", default=None, help="owner/name (default: origin)")
    p = argparse.ArgumentParser(prog="apipe labels", description="Manage issue/PR labels")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list", parents=[common])
    s.add_argument("--json", action="store_true")
    sub.add_parser("check", parents=[common])
    s = sub.add_parser("sync", parents=[common])
    s.add_argument("--apply", action="store_true")
    s.add_argument("--prune", action="store_true")
    s = sub.add_parser("suggest", parents=[common])
    _add_target(s, False)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("apply", parents=[common])
    _add_target(s, True)
    s.add_argument("--apply", action="store_true")
    s = sub.add_parser("work", parents=[common])
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("propose", parents=[common])
    s.add_argument("--github", action="store_true",
                   help="carry over the repo's existing GitHub labels (read-only)")
    s.add_argument("--write", action="store_true",
                   help="write .apipe/labels.yaml.proposed instead of printing")
    return p


# --- proposal ----------------------------------------------------------------

MAX_PROPOSED_AREAS = 20
PROPOSED_PATH = ".apipe/labels.yaml.proposed"
_MONOREPO_PARENTS = ("packages", "apps", "services", "libs")
_SKIP_DIRS = {"docs", "doc", "tests", "test", "node_modules", "dist", "build",
              "vendor", "third_party", "__pycache__", "venv", "env", "target",
              "coverage", "out", "site-packages", "src", *_MONOREPO_PARENTS}
_GITHUB_DEFAULTS = {"bug", "documentation", "duplicate", "enhancement",
                    "good first issue", "help wanted", "invalid", "question", "wontfix"}
_PROPOSAL_HEADER = """\
# Proposed label taxonomy, generated by `apipe init` / `apipe labels propose`.
# This is a starting point, not a decision. Review it before use:
#   - rename or merge the area/* labels to this repo's real components;
#   - add the title prefixes the team uses;
#   - keep or drop the labels carried over from GitHub (no match rules);
#   - then commit it as .apipe/labels.yaml and run `apipe labels sync --apply`.
# Without .apipe/labels.yaml only the built-in labels apply.
"""


def _sanitise(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _subdirs(path: Path) -> list[Path]:
    try:
        return sorted((p for p in path.iterdir() if p.is_dir()), key=lambda p: p.name)
    except OSError:
        return []


def _detect_areas(root: Path) -> list[tuple[str, str]]:
    """(raw name, glob dir) pairs, sorted by raw name, first one wins per area."""
    found: list[tuple[str, str]] = []
    for parent in _MONOREPO_PARENTS:
        for d in _subdirs(root / parent):
            if not d.name.startswith("."):
                found.append((d.name, f"{parent}/{d.name}"))
    for pkg in _subdirs(root / "src"):
        if not (pkg / "__init__.py").is_file():
            continue
        for d in _subdirs(pkg):
            if (d / "__init__.py").is_file() and not d.name.startswith((".", "_")):
                found.append((d.name, f"src/{pkg.name}/{d.name}"))
    for d in _subdirs(root):
        if not d.name.startswith(".") and d.name.lower() not in _SKIP_DIRS:
            found.append((d.name, d.name))
    return sorted(found, key=lambda t: (t[0], t[1]))


def propose_labels(repo_root: str | Path, existing: list[dict] | None = None) -> str:
    """Deterministic YAML text that loads as a valid ``.apipe/labels.yaml``.

    Areas come from the repo layout; ``existing`` GitHub labels (other than
    GitHub's defaults and built-in names) are carried over without match rules
    and win over a detected area of the same name.
    """
    root = Path(repo_root)
    builtin = {lab.name for lab in DEFAULT_LABELS}
    carried: dict[str, dict] = {}
    for lab in existing or []:
        name, color = lab.get("name"), str(lab.get("color") or "")
        if (not isinstance(name, str) or not name or len(name) > 50
                or name.lower() in _GITHUB_DEFAULTS or name in builtin
                or not _HEX6.match(color) or name in carried):
            continue
        carried[name] = {"name": name, "color": color.lower(),
                         "description": str(lab.get("description") or "")[:100]}
    areas: dict[str, dict] = {}
    for raw, directory in _detect_areas(root):
        slug = _sanitise(raw)[:45].strip("-")
        name = f"area/{slug}"
        if not slug or name in areas or name in carried:
            continue
        areas[name] = {"name": name, "color": "c5def5",
                       "description": f"Changes under {directory}/"[:100],
                       "match": {"paths": [f"{directory}/**"],
                                 "title": [f"^{re.escape(raw)}\\b"]}}
    kept = dict(list(areas.items())[:MAX_PROPOSED_AREAS])
    dropped = [n for n in areas if n not in kept]
    header = _PROPOSAL_HEADER
    if dropped:
        header += (f"# Capped at {MAX_PROPOSED_AREAS} areas; not proposed: "
                   f"{', '.join(dropped)}\n")
    body = yaml.safe_dump({"version": 1, "extends": "default",
                           "labels": [*kept.values(), *carried.values()]},
                          sort_keys=False, allow_unicode=True)
    return header + body


def _propose(args, gh: Gh) -> int:
    existing = None
    if args.github:
        slug = args.gh_repo or _origin_slug(args.repo)
        existing = _get_list(gh, f"repos/{slug}/labels?per_page=100")
    text = propose_labels(args.repo, existing)
    if args.write:
        out = Path(args.repo) / PROPOSED_PATH
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print(f"wrote {out}")
    else:
        print(text, end="")
    return 0


def labels_main(argv: list[str], gh: Gh | None = None) -> int:
    gh = gh or _default_gh
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    try:
        if args.cmd == "propose":
            return _propose(args, gh)
        tax = load_taxonomy(args.repo)
        if args.cmd == "check":
            print(f"ok: {len(tax.labels)} labels")
            return 0
        if args.cmd == "list":
            if args.json:
                print(json.dumps([{"name": lab.name, "color": lab.color,
                                   "description": lab.description} for lab in tax.labels]))
            else:
                for lab in tax.labels:
                    print(f"{lab.name}\t#{lab.color}\t{lab.description}")
            return 0
        slug = args.gh_repo or _origin_slug(args.repo)
        if args.cmd == "sync":
            return _sync(tax, gh, slug, args.apply, args.prune)
        if args.cmd == "work":
            return _work(args, tax, gh, slug)
        if args.cmd == "suggest":
            item = _items(args, gh, slug)[0]
            out = {"number": item["number"], "title": item["title"],
                   "current": item["current"], "add": _additions(tax, item)}
            if args.json:
                print(json.dumps(out))
            else:
                print(f"#{out['number']} {out['title']}: add {', '.join(out['add']) or '-'}")
            return 0
        return _apply(args, tax, gh, slug)
    except LabelConfigError as exc:
        for e in exc.errors:
            print(f"labels: {e}", file=sys.stderr)
        return 2
    except (GhError, ValueError) as exc:
        print(f"labels: {exc}", file=sys.stderr)
        return 2


def _work(args, tax: Taxonomy, gh: Gh, slug: str) -> int:
    """Open issues split into pickable work and held (hold label) items. Read-only."""
    work, held = [], []
    for row in _get_list(gh, f"repos/{slug}/issues?state=open&per_page=100"):
        if row.get("pull_request"):
            continue
        names = [lab["name"] for lab in row.get("labels", [])]
        entry = {"number": row["number"], "title": row.get("title", ""), "labels": names}
        hold = [n for n in names if n in tax.hold]
        if hold:
            held.append({**entry, "hold": hold})
        else:
            work.append(entry)
    if args.json:
        print(json.dumps({"work": work, "held": held}))
    else:
        for e in work:
            print(f"#{e['number']} {e['title']}")
        for e in held:
            print(f"#{e['number']} {e['title']} [held: {', '.join(e['hold'])}]")
    return 0


def _apply(args, tax: Taxonomy, gh: Gh, slug: str) -> int:
    plans = [(it, _additions(tax, it)) for it in _items(args, gh, slug)]
    todo = [(it, add) for it, add in plans if add]
    if args.apply and todo:
        have = {lab["name"].lower()
                for lab in _get_list(gh, f"repos/{slug}/labels?per_page=100")}
        missing = sorted({n for _, add in todo for n in add if n.lower() not in have})
        if missing:
            print(f"labels: not on the repo: {', '.join(missing)}; "
                  "run `apipe labels sync --apply` first", file=sys.stderr)
            return 2
    for it, add in plans:
        line = f"#{it['number']} {it['title'][:60]}: add {', '.join(add) or '-'}"
        print(line)
        if args.apply and add:
            _write(gh, "POST", f"repos/{slug}/issues/{it['number']}/labels", {"labels": add})
    if not args.apply:
        print("dry run; pass --apply to write")
    return 0
