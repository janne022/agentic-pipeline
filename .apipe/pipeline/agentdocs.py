"""agentdocs — shared, pure helpers for per-service agent docs.

Two helpers moved here unchanged so both the package and the vendored gate
copy can use them:

* ``service_dirs`` — the sibling, non-nested service directories of a repo
  (formerly ``conventions._service_dirs``).
* ``apply_managed_block`` — insert or replace a marker-delimited managed block
  in a text file (generalised from ``install_claude.apply_block``).

Self-contained on purpose: stdlib only and no package imports, so the copy
``apipe init`` vendors to ``.apipe/pipeline/agentdocs.py`` is byte-identical
to this file.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path

# Service-shaped markers per D-V5: a directory holding one of these is a
# service candidate. `*.csproj`/`*.sln`/`*.slnx` are matched by suffix; the
# rest are exact names.
SERVICE_MARKERS = (
    "pyproject.toml",
    "package.json",
    "go.mod",
    "Cargo.toml",
)
SERVICE_MARKER_SUFFIXES = (".csproj", ".sln", ".slnx")

# Dependency/vendored directories that are never services (qa-judge round-1
# blocker 2): a `package.json` inside `node_modules` is an installed
# dependency, not a service the repo owns. Virtualenvs and build outputs
# (`dist/`, `target/`, ...) carry the same stray-marker hazard for the same
# reason.
DEPENDENCY_DIR_NAMES = frozenset({
    "node_modules", ".venv", "venv", "dist", "build", "target",
})

# Problem strings returned by `apply_managed_block`; callers map them to their
# own wording.
PROBLEM_UNBALANCED = "unbalanced managed-block markers"
PROBLEM_DIFFERS = "managed block differs"
PROBLEM_REPEATED = "managed-block markers repeated on lines"  # the numbers follow
PROBLEM_LOOKALIKE = "managed-block markers indented or inside a code fence, on lines"  # same

# A code fence line: its run of backticks or tildes, then the rest.
_FENCE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})(.*)")


def service_dirs(root: Path, extra_skip: frozenset[str] = frozenset()) -> list[str]:
    """Sibling directories holding a service marker, NOT nested inside one
    another (D-V5). A service marker inside an already-selected service's
    subtree does not make a new service: `web/api/pyproject.toml` inside the
    `web/` (package.json) service is one polyglot service, not two.

    Dependency directories (`node_modules`, virtualenvs, build outputs, plus
    any `extra_skip` names) are pruned first: a stray `package.json` under
    `node_modules/express/` is an installed dependency, not a service the repo
    declares.

    A marker at the repo ROOT is the repo itself, not a sibling service dir.
    """
    skip = DEPENDENCY_DIR_NAMES | extra_skip
    candidates: set[str] = set()
    for path in root.rglob("*"):
        rel_parts = path.relative_to(root).parts
        if any(part in skip for part in rel_parts[:-1]):
            continue  # inside a dependency dir: not a declared service
        if not path.is_file() or path.parent == root:
            continue
        name = path.name
        if name in SERVICE_MARKERS or name.endswith(SERVICE_MARKER_SUFFIXES):
            candidates.add(path.parent.relative_to(root).as_posix())
    # Drop candidates strictly nested inside another candidate: the nesting
    # rule is load-bearing (D-V5).
    dirs = sorted(candidates, key=lambda d: (d.count("/"), d))
    return [d for d in dirs if not any(k != d and d.startswith(k + "/") for k in dirs)]


def _marker_lines(text: str, marker: str, own: str) -> tuple[list[int], list[int], list[int], bool]:
    """Where `marker` is a whole line outside a closed code fence; then the lines that only look
    like it, indented by hand or in a closed fence; then whether one of the fenced ones is
    followed by `own`, so that it starts a block the installer wrote."""
    found: list[int] = []
    indented: list[int] = []
    fenced: list[int] = []
    held: list[tuple[int, bool, bool]] = []  # inside a fence that may never close
    fence, pos, written = "", 0, False
    lines = text.split("\n")
    for i, line in enumerate(lines):
        m = _FENCE.match(line)
        if fence:
            if m and m[1].startswith(fence) and not m[2].strip():
                fenced += [at for at, _, _ in held]
                written = written or any(ours for _, _, ours in held)
                fence, held = "", []
        elif m:
            fence = m[1]
        bom = pos == 0 and line.startswith("\ufeff")
        if line[bom:].strip() == marker:
            exact = line[bom:].rstrip() == marker
            if fence:
                ours = bool(own) and i + 1 < len(lines) and lines[i + 1].strip() == own
                held.append((pos + bom, exact, ours))
            else:
                (found if exact else indented).append(pos + bom)
        pos += len(line) + 1
    # an unclosed fence hides nothing
    found += [at for at, exact, _ in held if exact]
    indented += [at for at, exact, _ in held if not exact]
    return found, indented, fenced, written


def find_block(text: str, begin: str, end: str,
               own: str = "") -> tuple[tuple[int, int] | None, str | None]:
    """((start, stop), None) of the one block, its last line ending included;
    (None, None) without markers; (None, problem) when they cannot be trusted.

    With `own`, the line the installer writes under its begin marker: when there is no one
    good block, a marker indented by hand, or a fenced block of the installer's, is a problem
    too."""
    starts, indented, fenced, written = _marker_lines(text, begin, own)
    stops, stop_indented, stop_fenced, _ = _marker_lines(text, end, own)

    def numbers(found: list[int]) -> str:
        return ", ".join(str(text.count("\n", 0, at) + 1) for at in sorted(found))

    one = len(starts) == 1 and len(stops) == 1 and starts[0] < stops[0]
    likes = indented + stop_indented + (fenced + stop_fenced if written else [])
    if own and likes and not one:
        return None, f"{PROBLEM_LOOKALIKE} {numbers(starts + stops + likes)}"
    if len(starts) > 1 or len(stops) > 1:
        return None, f"{PROBLEM_REPEATED} {numbers(starts + stops)}"
    if not starts and not stops:
        return None, None
    if not one:
        return None, f"{PROBLEM_UNBALANCED} on lines {numbers(starts + stops)}"
    newline = text.find("\n", stops[0])
    return (starts[0], len(text) if newline == -1 else newline + 1), None


def apply_managed_block(
    text: str | None, begin: str, end: str, body: str, force: bool, own: str = ""
) -> tuple[str, list[str]]:
    """Insert or replace the block delimited by ``begin``/``end``.

    ``body`` is the full block text (markers included). Returns the new text
    and a list of problems (empty on success). A differing existing block
    needs ``force``; markers that cannot be trusted (see ``find_block``, also for
    ``own``) are reported and the text is left untouched, also with ``force``. Problems start with a PROBLEM_* constant;
    callers may relabel them.
    """
    text = text or ""
    span, problem = find_block(text, begin, end, own)
    if problem:
        return text, [problem]
    if span is None:
        sep = ""
        if text:
            sep = ("\n" if text.endswith("\n") else "\n\n")
        return text + sep + body, []
    start, stop = span
    if text[start:stop] == body:
        return text, []
    if not force:
        return text, [PROBLEM_DIFFERS]
    return text[:start] + body + text[stop:], []


# --- per-service agent docs generator ---------------------------------------

BEGIN = "<!-- apipe:agents BEGIN -->"
END = "<!-- apipe:agents END -->"
GRAPH_BEGIN = "<!-- apipe:agents-graph BEGIN -->"
GRAPH_END = "<!-- apipe:agents-graph END -->"
IMPORT_BEGIN = "<!-- apipe:agents-import BEGIN -->"
IMPORT_END = "<!-- apipe:agents-import END -->"
FIX_COMMAND = "apipe docs agents --write"
EXCLUDED_DIRS = frozenset({".worktrees", ".apipe", ".claude", ".git"})
IMPORT_LINE = "@AGENTS.md"
GRAPH_OMITTED = "_Graph summary omitted: no graph snapshot at generation time._"
_JS_SCRIPTS = ("build", "dev", "lint", "test", "typecheck")
_DASH = "—"


def scope_matches(scope: str, path: str) -> bool:
    """Same semantics as ``decisions.scope_matches`` (duplicated: no imports)."""
    if scope == "*":
        return True
    candidate = path.replace("\\", "/").lstrip("./")
    prefix = scope.replace("\\", "/").strip()
    while prefix.startswith("./"):
        prefix = prefix[2:]
    if "*" in prefix:
        return fnmatch.fnmatch(candidate, prefix) or fnmatch.fnmatch(
            candidate, prefix.rstrip("/") + "/*")
    normalised = prefix.rstrip("/")
    return candidate == normalised or candidate.startswith(normalised + "/")


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_toml(path: Path) -> dict:
    try:
        import tomllib
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception:  # missing, unreadable, malformed or no tomllib: omit
        return {}


def _readme_purpose(directory: Path) -> str:
    try:
        text = (directory / "README.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    para: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", "!", "[!", "<")):
            if para:
                break
            continue
        para.append(s)
    return " ".join(para)


def _purpose(directory: Path) -> str:
    purpose = _readme_purpose(directory)
    if not purpose:
        d = _read_json(directory / "package.json").get("description")
        purpose = d if isinstance(d, str) else ""
    if not purpose:
        project = _read_toml(directory / "pyproject.toml").get("project")
        d = project.get("description") if isinstance(project, dict) else None
        purpose = d if isinstance(d, str) else ""
    return " ".join(purpose.split())


def _str_list(value: object) -> list[str]:
    return [x for x in value if isinstance(x, str)] if isinstance(value, list) else []


def _pyproject_names(data: dict) -> set[str]:
    strings: list[str] = []
    project = data.get("project")
    if isinstance(project, dict):
        strings += _str_list(project.get("dependencies"))
        opt = project.get("optional-dependencies")
        if isinstance(opt, dict):
            for v in opt.values():
                strings += _str_list(v)
    groups = data.get("dependency-groups")
    if isinstance(groups, dict):
        for v in groups.values():
            strings += _str_list(v)
    names: set[str] = set()
    for item in strings:
        name = ""
        for ch in item.strip():
            if ch.isalnum() or ch in "_.-":
                name += ch
            else:
                break
        if name:
            names.add(name.lower())
    tool = data.get("tool")
    if isinstance(tool, dict):
        names |= {str(k).lower() for k in tool}
    return names


def _commands(directory: Path) -> list[str]:
    cmds: list[str] = []
    scripts = _read_json(directory / "package.json").get("scripts")
    if isinstance(scripts, dict):
        for name in _JS_SCRIPTS:
            body = scripts.get(name)
            if isinstance(body, str):
                cmds.append(f"`npm run {name}` {_DASH} `{body}`")
    names = _pyproject_names(_read_toml(directory / "pyproject.toml"))
    if "pytest" in names:
        cmds.append("`pytest`")
    if "ruff" in names:
        cmds.append("`ruff check .`")
    return sorted(cmds)


def render_service_doc(root: Path, rel: str, decisions: list[dict]) -> str:
    """The checked core block for directory ``rel`` ('.' is the repo root)."""
    directory = root if rel == "." else root / rel
    path = "" if rel == "." else rel
    name = "repository root" if rel == "." else rel.rsplit("/", 1)[-1]
    lines = [
        BEGIN,
        f"<!-- Generated by `{FIX_COMMAND}`; edit outside this block. -->",
        f"## {name}",
        "",
        f"Path: `{rel}`",
    ]
    purpose = _purpose(directory)
    if purpose:
        lines += ["", f"Purpose: {purpose}"]
    cmds = _commands(directory)
    if cmds:
        lines += ["", "### Commands", ""] + [f"- {c}" for c in cmds]
    mine = sorted(
        (d for d in decisions if scope_matches(str(d.get("scope", "")), path)),
        key=lambda d: (str(d.get("id", "")), str(d.get("scope", ""))),
    )
    if mine:
        lines += ["", "### Accepted decisions", ""]
        lines += [f"- {d.get('id', '')} {_DASH} {d.get('title', '')} ({d.get('scope', '')})"
                  for d in mine]
    lines += [END, ""]
    return "\n".join(lines)


def render_graph_block(summary: dict | None) -> str:
    """The unchecked graph block. ``summary`` is one directory's entry."""
    lines = [GRAPH_BEGIN]
    if not summary:
        lines.append(GRAPH_OMITTED)
    else:
        lines += ["## Code graph", ""]
        entry = summary.get("entry_points") or []
        imports = summary.get("imports") or []
        if entry:
            lines.append("- Entry points: " + ", ".join(f"`{e}`" for e in entry))
        if imports:
            lines.append("- Top imports: " + ", ".join(f"`{i}`" for i in imports))
        if not entry and not imports:
            lines.append("- No entry points or imports recorded.")
    lines += [GRAPH_END, ""]
    return "\n".join(lines)


def _import_block() -> str:
    return f"{IMPORT_BEGIN}\n{IMPORT_LINE}\n{IMPORT_END}\n"


def _has_import_outside_fences(text: str) -> bool:
    fence = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(("```", "~~~")):
            marker = s[:3]
            if not fence:
                fence = marker
            elif fence == marker:
                fence = ""
            continue
        if not fence and s == IMPORT_LINE:
            return True
    return False


# --- files that hide AGENTS.md ----------------------------------------------

# Without a root CLAUDE.md, either of these stops Claude Code from reading AGENTS.md.
PRIVATE_MD = "CLAUDE.local.md"
HIDES_AGENTS_MD = (".claude/CLAUDE.md", PRIVATE_MD)

_SPAN = re.compile(r"(?<!`)(`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)\1(?!`)", re.DOTALL)
_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
_AT_PATH = re.compile(r"(?<!\S)@((?:\\ |\S)+)")


class UnreadableError(ValueError):
    """A file that has to be looked at cannot be read as UTF-8 text."""


def fenced_lines(lines: list[str]) -> list[bool]:
    """For each line, whether it opens, closes or stands in a code fence."""
    out: list[bool] = []
    fence = ""
    for line in lines:
        m = _FENCE.match(line.lstrip(" \t>-*+"))
        if fence:
            if m and m[1].startswith(fence) and not m[2].strip():
                fence = ""
            out.append(True)
        else:
            fence = m[1] if m else ""
            out.append(bool(m))
    return out


def _prose(text: str, keep_indented: bool = False) -> str:
    """`text` without what Claude Code takes no import from: code fences and spans,
    comments. Every line indented by four counts as code, which errs towards "not
    imported"; `keep_indented` errs the other way."""
    raw = text.lstrip("\ufeff").splitlines()
    lines = ["" if code or not keep_indented and line.startswith(("    ", "\t")) else line
             for line, code in zip(raw, fenced_lines(raw), strict=True)]
    # "x", not a blank: what follows a span directly is no import
    return _COMMENT.sub(" ", _SPAN.sub("x", "\n".join(lines)))


def _resolved(path: Path) -> Path:
    """`..` taken out of the text of the path first, then links followed."""
    parts: list[str] = []
    for part in path.absolute().parts:
        if part == ".." and len(parts) > 1:
            parts.pop()
        else:
            parts.append(part)
    return Path(*parts).resolve()


def _imports_agents_md(root: Path, path: Path, text: str) -> bool:
    want = _resolved(root / "AGENTS.md")
    for token in _AT_PATH.findall(_prose(text)):
        token = token.replace("\\ ", " ")
        names = [token]
        bare = token.rstrip(".,;:!?")  # a sentence may end after the path
        try:
            if bare != token and not (path.parent / token).exists():
                names.append(bare)
            for name in names:
                at = Path(name).expanduser() if name.startswith("~/") else Path(name)
                if _resolved(path.parent / at) == want:
                    return True
        except (OSError, ValueError, RuntimeError):  # not a path: no import
            continue
    return False


def relative_imports(text: str) -> list[str]:
    """The `@path`s of `text` that are looked up from the folder of the file holding it,
    so that they mean something else once the text is in a file of another folder."""
    out: list[str] = []
    for token in _AT_PATH.findall(_prose(text, keep_indented=True)):
        name = token.replace("\\ ", " ").rstrip(".,;:!?")
        if name and not re.match(r"~|/|[A-Za-z]:", name) and name not in out:
            out.append(name)
    return out


def hiding_agents_md(root: Path) -> list[str]:
    """The names among HIDES_AGENTS_MD under `root` that exist and do not import the
    root AGENTS.md. Raises UnreadableError. Imports through further files are not
    followed, and directories above `root` are not looked at."""
    out: list[str] = []
    for name in HIDES_AGENTS_MD:
        path = root / name
        try:
            text = _read(path)
            if text is None or _resolved(path) == _resolved(root / "AGENTS.md"):
                continue
        except (OSError, UnicodeDecodeError, RuntimeError) as exc:
            raise UnreadableError(f"cannot read {path}: {exc}") from exc
        if not _imports_agents_md(root, path, text):
            out.append(name)
    return out


def private_note(root: Path) -> str | None:
    """What to tell one developer whose private file keeps Claude Code from reading
    AGENTS.md; never a problem of the repository."""
    root = Path(root)
    if (root / "CLAUDE.md").exists():
        return None
    try:
        if PRIVATE_MD not in hiding_agents_md(root):
            return None
    except UnreadableError:  # `check` and `write` report it
        return None
    return (f"{PRIVATE_MD} hides AGENTS.md from Claude Code in this checkout; add "
            f"`{IMPORT_LINE}` to it")


def targets(services: list[str], vendored: list[str] = ()) -> list[str]:
    """Repo root plus services, minus excluded and vendored directories."""
    out: set[str] = set()
    vend = [v.replace("\\", "/").strip("/") for v in vendored]
    for raw in services:
        rel = raw.replace("\\", "/").strip("/")
        if not rel or rel == ".":
            continue
        if any(p in EXCLUDED_DIRS for p in rel.split("/")):
            continue
        if any(rel == v or rel.startswith(v + "/") for v in vend):
            continue
        out.add(rel)
    return ["."] + sorted(out)


def _read(path: Path) -> str | None:
    if not path.exists():
        return None
    return path.read_bytes().decode("utf-8")


def _inside(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _build(root, rel, decisions, graph, with_graph, force):
    """(files, problems): files are (relpath, new_text, old_text_or_None)."""
    prefix = "" if rel == "." else rel + "/"
    files: list = []
    problems: list[str] = []
    agents_rel, claude_rel = prefix + "AGENTS.md", prefix + "CLAUDE.md"
    for fr in (agents_rel, claude_rel):
        if not _inside(root, root / fr):
            problems.append(f"{fr}: resolves outside the repository")
    # AGENTS.md only: Claude Code loads it natively when there is no CLAUDE.md, so
    # none is created. An existing root one gets the import; without it, a file of
    # HIDES_AGENTS_MD that keeps AGENTS.md from being read is a problem.
    if problems:
        return files, problems
    old = _read(root / agents_rel)
    text, probs = apply_managed_block(
        old, BEGIN, END, render_service_doc(root, rel, decisions), force)
    if with_graph and not probs:
        text, probs = apply_managed_block(
            text, GRAPH_BEGIN, GRAPH_END,
            render_graph_block((graph or {}).get(rel)), True)
    problems += [f"{agents_rel}: {p}" for p in probs]
    if not probs:
        files.append((agents_rel, text, old))
    if rel != ".":
        return files, problems
    old = _read(root / claude_rel)
    if old is None:
        try:
            for name in hiding_agents_md(root):
                if name != PRIVATE_MD:  # private: `private_note` only
                    problems.append(f"{name}: hides AGENTS.md from Claude Code; add "
                                    "`@../AGENTS.md` to it")
        except UnreadableError as exc:
            problems.append(str(exc))
        return files, problems
    if (IMPORT_BEGIN not in old and IMPORT_END not in old
            and _has_import_outside_fences(old)):
        text, probs = old, []
    else:
        text, probs = apply_managed_block(old, IMPORT_BEGIN, IMPORT_END, _import_block(), force)
    problems += [f"{claude_rel}: {p}" for p in probs]
    if not probs:
        files.append((claude_rel, text, old))
    return files, problems


def _plan(root, services, decisions, graph, vendored, with_graph, force):
    files: list = []
    problems: list[str] = []
    for rel in targets(services, vendored):
        f, p = _build(root, rel, decisions, graph, with_graph, force)
        files += f
        problems += p
    return files, problems


def plan_files(root: Path, services: list[str], decisions: list[dict],
               graph_summary: dict | None = None,
               vendored: list[str] = ()) -> list[tuple[str, str]]:
    """(relpath, full content) for every file `write` would produce."""
    files, _ = _plan(Path(root), services, decisions, graph_summary, vendored, True, True)
    return [(rel, text) for rel, text, _old in files]


def check(root: Path, services: list[str], decisions: list[dict],
          vendored: list[str] = ()) -> list[str]:
    """Problems with the checked blocks; the graph block is not compared."""
    files, problems = _plan(Path(root), services, decisions, None, vendored, False, False)
    out = list(problems)
    for rel in targets(services, vendored):
        if rel == ".":
            continue
        claude = Path(root) / rel / "CLAUDE.md"
        if not _inside(Path(root), claude):
            continue
        old = _read(claude)
        if (old is not None and IMPORT_BEGIN not in old and IMPORT_END not in old
                and not _has_import_outside_fences(old)):
            out.append(f"{rel}/CLAUDE.md: hides AGENTS.md; delete it or import @AGENTS.md")
    for rel, text, old in files:
        if old is None:
            out.append(f"{rel}: missing")
        elif text != old:
            out.append(f"{rel}: stale")
    return sorted(out)


def write(root: Path, services: list[str], decisions: list[dict],
          graph_summary: dict | None = None,
          vendored: list[str] = ()) -> tuple[list[tuple[str, str]], list[str]]:
    """Write all files; on any problem write nothing. Returns
    ([(relpath, 'changed' | 'unchanged')], problems)."""
    root = Path(root)
    files, problems = _plan(root, services, decisions, graph_summary, vendored, True, True)
    if problems:
        return [], sorted(problems)
    results = []
    for rel, text, old in files:
        if text == old:
            results.append((rel, "unchanged"))
            continue
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
        results.append((rel, "changed"))
    return results, []
