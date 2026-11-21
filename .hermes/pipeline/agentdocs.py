"""agentdocs — shared, pure helpers for per-service agent docs.

Two helpers moved here unchanged so both the package and the vendored gate
copy can use them:

* ``service_dirs`` — the sibling, non-nested service directories of a repo
  (formerly ``conventions._service_dirs``).
* ``apply_managed_block`` — insert or replace a marker-delimited managed block
  in a text file (generalised from ``install_claude.apply_block``).

Self-contained on purpose: stdlib only and no package imports, so the copy
``hpipe init`` vendors to ``.hermes/pipeline/agentdocs.py`` is byte-identical
to this file.
"""

from __future__ import annotations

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
            candidates.add(str(path.parent.relative_to(root)))
    # Drop candidates strictly nested inside another candidate: the nesting
    # rule is load-bearing (D-V5).
    dirs = sorted(candidates, key=lambda d: (d.count("/"), d))
    return [d for d in dirs if not any(k != d and d.startswith(k + "/") for k in dirs)]


def apply_managed_block(
    text: str | None, begin: str, end: str, body: str, force: bool
) -> tuple[str, list[str]]:
    """Insert or replace the block delimited by ``begin``/``end``.

    ``body`` is the full block text (markers included). Returns the new text
    and a list of problems (empty on success). A differing existing block
    needs ``force``; unbalanced markers are reported and the text is left
    untouched. Problems are the PROBLEM_* constants; callers may relabel them.
    """
    text = text or ""
    start = text.find(begin)
    stop = text.find(end, start + 1) if start != -1 else -1
    if start == -1 or stop == -1:
        if start != -1 or text.find(end) != -1:
            return text, [PROBLEM_UNBALANCED]
        sep = ""
        if text:
            sep = ("\n" if text.endswith("\n") else "\n\n")
        return text + sep + body, []
    stop += len(end)
    if text[stop:stop + 1] == "\n":
        stop += 1
    if text[start:stop] == body:
        return text, []
    if not force:
        return text, [PROBLEM_DIFFERS]
    return text[:start] + body + text[stop:], []
