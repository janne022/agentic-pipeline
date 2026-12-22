"""archgate — the DECLARED ``architecture`` gate (#601, part 1).

A repository states its structure in the ``architecture:`` section of
``.apipe/pipeline.yaml`` (layers, forbidden dependencies, independent groups;
schema in ``manifest.ArchitectureSpec``, docs in ``docs/architecture-contracts.md``).
This gate fails a change that ADDS a dependency edge between two files that a
contract forbids.

How a breach is computed
------------------------
1. Every ``.py`` file (and ``.ts``/``.tsx`` when tree-sitter is installed) is read
   with the graph extractor's own per-file reader (``repo_graph.extract``); each
   ``DEPENDS_ON`` edge it records is the import statement and its line.
2. The extractor records the imported *module text*, not a file. This module
   resolves that text to a file of the repository (relative and dotted Python
   imports; relative, ``tsconfig`` ``paths`` and ``baseUrl`` TypeScript imports).
   An import that resolves to no repository file is external and is ignored.
3. A breach is a file -> file edge that a contract forbids. On a change the gate
   reads the tree at the merge base too and fails only for breaches present at
   head and absent at base; breaches present at both are a baseline count.
   ``APIPE_ARCHITECTURE_ALL=1`` fails on every breach.

What it does not see
--------------------
Python files are read with ``ast`` here: ``import a.b``, ``import a.b as c``,
``from pkg import mod`` (``pkg/mod.py`` when it exists) and relative forms are
edges. ``__import__`` and ``importlib.import_module`` are listed as
``not checked: <file>:<line> (dynamic import)``. TypeScript ``import ... from``,
``export ... from``, ``require("m")`` and ``import("m")`` are edges; a
``require(x)`` or ``import(x)`` with a non-literal argument is listed as not
checked, not an edge. A changed code file in
a language the graph does not extract is listed as ``not checked`` and never
counts as clean.

A changed Python file that a contract reads (a layer, a ``forbidden`` ``from`` or
an ``independent`` group) and that does not parse at head FAILS the gate: its
imports cannot be read, so they are not guessed from the extractor's
error-tolerant reading. An unchanged one keeps those extractor edges.

Self-contained on purpose (see init.VENDORED_MODULES): the extractor is imported
lazily, so the flat vendored copy imports with only pyyaml and FAILS, loudly, when
contracts are declared; run the gate where ``apipe`` is installed (release ``gate_source``).
"""

from __future__ import annotations

import ast
import io
import json
import posixpath
import re
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

#: Suffixes of files that are code, by language, so a changed one the graph does
#: not read can be named. Anything not here (docs, data) is not code.
CODE_SUFFIXES = {
    ".py": "python", ".ts": "typescript", ".tsx": "tsx", ".mts": "typescript",
    ".cts": "typescript", ".js": "javascript", ".jsx": "javascript",
    ".mjs": "javascript", ".cjs": "javascript", ".go": "go", ".rs": "rust",
    ".java": "java", ".kt": "kotlin", ".cs": "csharp", ".rb": "ruby",
    ".php": "php", ".swift": "swift", ".c": "c", ".h": "c", ".cpp": "cpp",
    ".vue": "vue", ".svelte": "svelte",
}
_TS_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")


class NoGraph(Exception):
    """The graph extractor is not available in this environment."""


# --------------------------------------------------------------------------
# Globs
# --------------------------------------------------------------------------


@lru_cache(maxsize=None)
def _glob_regex(pattern: str) -> re.Pattern[str]:
    pat = pattern.rstrip("/")
    out: list[str] = []
    i = 0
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
    return re.compile("".join(out))


def glob_matches(pattern: str, path: str) -> bool:
    """Whether a repo-relative POSIX path is covered by the glob.

    ``*`` stays inside a directory, ``**`` crosses them, and a pattern that names
    a directory covers every file below it.
    """
    rx = _glob_regex(pattern)
    if rx.fullmatch(path):
        return True
    parts = path.split("/")
    return any(rx.fullmatch("/".join(parts[:k])) for k in range(1, len(parts)))


def _any(globs: tuple[str, ...], path: str) -> bool:
    return any(glob_matches(g, path) for g in globs)


def unmatched_globs(spec: Any, files: list[str] | set[str]) -> list[tuple[str, str]]:
    """``(path into the section, glob)`` for each glob that matches no file."""
    found: list[tuple[str, str]] = []

    def check(where: str, globs: tuple[str, ...]) -> None:
        for j, g in enumerate(globs):
            if not any(glob_matches(g, f) for f in files):
                found.append((f"{where}[{j}]", g))

    for i, layer in enumerate(spec.layers):
        check(f"architecture.layers[{i}].paths", layer.paths)
    for i, rule in enumerate(spec.forbidden):
        check(f"architecture.forbidden[{i}].from", rule.from_)
        check(f"architecture.forbidden[{i}].to", rule.to)
    for i, rule in enumerate(spec.independent):
        for k, group in enumerate(rule.groups):
            check(f"architecture.independent[{i}].groups[{k}]", group)
    return found


def tracked_files(repo_root: Path) -> list[str] | None:
    """The tracked files of the repository, or None when git cannot say."""
    proc = subprocess.run(
        ["git", "ls-files", "-z"], cwd=repo_root, capture_output=True, check=False
    )
    if proc.returncode != 0:
        return None
    return [p for p in proc.stdout.decode("utf-8", "replace").split("\0") if p]


# --------------------------------------------------------------------------
# Contracts -> breaches
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Breach:
    src: str
    dst: str
    line: int
    contract: str
    reason: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.src, self.dst, self.contract)

    def format(self) -> str:
        return (f"GATE:architecture:{self.src}:{self.line}: imports {self.dst}; "
                f"contract {self.contract!r}: {self.reason}")


def breaches_of(spec: Any, edges: dict[tuple[str, str], int]) -> dict[tuple[str, str, str], Breach]:
    """Every breach of ``spec`` among ``edges`` ((src, dst) -> import line)."""
    out: dict[tuple[str, str, str], Breach] = {}

    def add(src: str, dst: str, line: int, contract: str, reason: str) -> None:
        b = Breach(src, dst, line, contract, reason)
        out.setdefault(b.key, b)

    layer_cache: dict[str, int | None] = {}

    def layer_of(path: str) -> int | None:
        if path not in layer_cache:
            layer_cache[path] = next(
                (i for i, layer in enumerate(spec.layers) if _any(layer.paths, path)), None
            )
        return layer_cache[path]

    for (src, dst), line in sorted(edges.items()):
        a, b = layer_of(src), layer_of(dst)
        if a is not None and b is not None and b < a:
            lower, upper = spec.layers[a].name, spec.layers[b].name
            add(src, dst, line, lower,
                f"layer {upper!r} is above layer {lower!r}; a file of {lower!r} may "
                "depend only on its own layer and the layers below it")
        for rule in spec.forbidden:
            if _any(rule.from_, src) and _any(rule.to, dst):
                add(src, dst, line, rule.name, rule.reason)
        for rule in spec.independent:
            ga = [k for k, g in enumerate(rule.groups) if _any(g, src)]
            gb = [k for k, g in enumerate(rule.groups) if _any(g, dst)]
            if any(x != y for x in ga for y in gb):
                add(src, dst, line, rule.name, rule.reason)
    return out


# --------------------------------------------------------------------------
# Imports -> files
# --------------------------------------------------------------------------


def _load_tsconfig(repo: Path) -> tuple[str, list[tuple[str, list[str]]]]:
    """``(baseUrl, [(pattern, [targets])])`` of the root tsconfig/jsconfig."""
    for name in ("tsconfig.json", "jsconfig.json"):
        path = repo / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            data = json.loads(text)
        except ValueError:
            stripped = re.sub(r"^\s*//.*$", "", text, flags=re.M)
            stripped = re.sub(r",(\s*[}\]])", r"\1", stripped)
            try:
                data = json.loads(stripped)
            except ValueError:
                continue
        opts = data.get("compilerOptions") if isinstance(data, dict) else None
        if not isinstance(opts, dict):
            continue
        base = opts.get("baseUrl")
        paths = opts.get("paths")
        rules = [
            (k, [t for t in v if isinstance(t, str)])
            for k, v in (paths.items() if isinstance(paths, dict) else [])
            if isinstance(v, list)
        ]
        return (base if isinstance(base, str) else ""), rules
    return "", []


class _Resolver:
    def __init__(self, repo: Path, files: list[str]):
        self.files = set(files)
        self.py: dict[str, str] = {}
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            parts = f[:-3].split("/")
            if parts[-1] == "__init__":
                parts = parts[:-1]
            if not parts:
                continue
            self.py.setdefault(".".join(parts), f)
            if parts[0] == "src" and len(parts) > 1:
                self.py.setdefault(".".join(parts[1:]), f)
        self.ts_base, self.ts_paths = _load_tsconfig(repo)

    def _module_file(self, path: str) -> str | None:
        for cand in (f"{path}.py", f"{path}/__init__.py"):
            if cand in self.files:
                return cand
        return None

    def python(self, src: str, target: str) -> str | None:
        target = target.strip()
        if target.startswith("."):
            dots = len(target) - len(target.lstrip("."))
            rest = [p for p in target[dots:].split(".") if p]
            base = src.split("/")[:-1]
            if dots > 1:
                base = base[: len(base) - (dots - 1)] if dots - 1 <= len(base) else []
            for k in range(len(rest), 0, -1):
                found = self._module_file("/".join([*base, *rest[:k]]))
                if found:
                    return found
            if not rest:
                return self._module_file("/".join(base)) if base else None
            return None
        parts = target.split(".")
        for k in range(len(parts), 0, -1):
            found = self.py.get(".".join(parts[:k]))
            if found:
                return found
        return None

    def python_exact(self, src: str, target: str) -> str | None:
        """The file of exactly this dotted module (no prefix fallback), or None."""
        if target.startswith("."):
            dots = len(target) - len(target.lstrip("."))
            rest = [p for p in target[dots:].split(".") if p]
            base = src.split("/")[:-1]
            if dots > 1:
                base = base[: len(base) - (dots - 1)] if dots - 1 <= len(base) else []
            return self._module_file("/".join([*base, *rest])) if rest else None
        return self.py.get(target)

    def _ts_file(self, path: str) -> str | None:
        path = posixpath.normpath(path)
        if path.startswith("../") or path == "..":
            return None
        cands = [path]
        if path.endswith((".js", ".jsx")):
            stem = path.rsplit(".", 1)[0]
            cands += [stem + ".ts", stem + ".tsx"]
        cands += [path + ext for ext in _TS_EXTENSIONS]
        cands += [f"{path}/index{ext}" for ext in _TS_EXTENSIONS]
        return next((c for c in cands if c in self.files), None)

    def typescript(self, src: str, target: str) -> str | None:
        spec = target.strip().strip("'\"`")
        if not spec:
            return None
        if spec.startswith("."):
            return self._ts_file(posixpath.join(posixpath.dirname(src), spec))
        for pattern, targets in self.ts_paths:
            star = pattern.find("*")
            if star < 0:
                hit = spec == pattern
                captured = ""
            else:
                head, tail = pattern[:star], pattern[star + 1:]
                hit = spec.startswith(head) and spec.endswith(tail) \
                    and len(spec) >= len(head) + len(tail)
                captured = spec[len(head):len(spec) - len(tail)] if hit else ""
            if hit:
                for t in targets:
                    found = self._ts_file(posixpath.join(self.ts_base or ".", t.replace("*", captured)))
                    if found:
                        return found
        if self.ts_base:
            return self._ts_file(posixpath.join(self.ts_base, spec))
        return None


# --------------------------------------------------------------------------
# Reading a tree
# --------------------------------------------------------------------------


def _extractor() -> Any:
    """The graph extractor module beside this one, or NoGraph.

    The installed package has ``repo_graph.extract``; the flat vendored runner
    ships none. ``__package__`` tells the two apart (see contractorphans).
    """
    module = f"{__package__}.repo_graph.extract" if __package__ else "repo_graph.extract"
    try:
        return __import__(module, fromlist=["extract_file"])
    except ImportError as exc:
        raise NoGraph(str(exc)) from exc


def extractable_suffixes(extract: Any) -> dict[str, str]:
    """Suffix -> language of the files whose imports the graph records here."""
    out = {".py": "python"}
    if extract.tier_a_available():
        out.update({".ts": "typescript", ".tsx": "tsx"})
    return out


_TS_DYNAMIC = (
    (re.compile(r"""\brequire\s*\(\s*(?!['"])"""), "require"),
    (re.compile(r"""\bimport\s*\(\s*(?!['"])"""), "dynamic import"),
)


def _may_breach_from(spec: Any, path: str) -> bool:
    """Whether some contract can be broken by an import written in ``path``."""
    return (
        any(_any(layer.paths, path) for layer in spec.layers)
        or any(_any(rule.from_, path) for rule in spec.forbidden)
        or any(_any(group, path) for rule in spec.independent for group in rule.groups)
    )


def _python_imports(resolver: "_Resolver", rel: str, source: bytes) -> tuple[dict[str, int], list[tuple[int, str]]] | None:
    """``(imported file -> first line, dynamic imports)`` of one Python file, by ``ast``.

    Covers ``import a.b.c``, ``import a.b as c``, ``from x import y`` (``y`` is a
    submodule file when it exists, else ``x`` is the target) and relative forms.
    ``__import__`` and ``importlib.import_module`` are returned as dynamic.
    None when the source does not parse. It is read as bytes so that a byte order
    mark or a coding line is honoured, as Python does.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    found: dict[str, int] = {}
    dynamic: list[tuple[int, str]] = []

    def add(dst: str | None, line: int) -> None:
        if dst and (dst not in found or line < found[dst]):
            found[dst] = line

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add(resolver.python(rel, alias.name), node.lineno)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            base = resolver.python(rel, module) if module.strip(".") or node.level else None
            for alias in node.names:
                sub = None
                if alias.name != "*" and module:
                    joined = module + alias.name if module.endswith(".") else f"{module}.{alias.name}"
                    sub = resolver.python_exact(rel, joined)
                add(sub or base, node.lineno)
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
            if name in ("__import__", "import_module"):
                dynamic.append((node.lineno, name))
    return found, dynamic


def read_edges(
    repo: Path, extract: Any, changed: frozenset[str] = frozenset()
) -> tuple[dict[tuple[str, str], int], list[str], list[str], list[str]]:
    """``(edges, files, unreadable, dynamic)`` of the tree at ``repo``.

    ``edges`` maps ``(importing file, imported file)`` to the first import line.
    Python files are read with ``ast`` (plain ``import``, ``from pkg import mod``);
    the extractor supplies the TypeScript edges. A Python file that does not parse
    is listed as unparsable; it gives no edges when it is in ``changed`` and the
    extractor's edges otherwise. ``dynamic`` lists ``<file>:<line> (<what>)`` of
    the imports no static reading resolves.
    """
    files = extract.discover_files(repo)
    resolver = _Resolver(repo, files)
    suffixes = extractable_suffixes(extract)
    edges: dict[tuple[str, str], int] = {}
    unreadable: list[str] = []
    dynamic: list[str] = []

    def put(rel: str, dst: str | None, line: int) -> None:
        if dst is None or dst == rel:
            return
        key = (rel, dst)
        if key not in edges or (line and line < edges[key]):
            edges[key] = line

    for rel in files:
        suffix = posixpath.splitext(rel)[1].lower()
        if suffix not in suffixes:
            continue
        if suffix == ".py":
            parsed = _python_imports(resolver, rel, (repo / rel).read_bytes())
            if parsed is not None:
                found, dyn = parsed
                for dst, line in found.items():
                    put(rel, dst, line)
                dynamic += [f"{rel}:{line} (dynamic import)" for line, _what in sorted(dyn)]
                continue
            dynamic.append(f"{rel} (unparsable)")
            if rel in changed:
                # No edges are guessed for a changed file; ``run`` fails it.
                continue
        else:
            text = (repo / rel).read_text(encoding="utf-8", errors="replace")
            for rx, what in _TS_DYNAMIC:
                for m in rx.finditer(text):
                    dynamic.append(f"{rel}:{text.count(chr(10), 0, m.start()) + 1} ({what})")
        try:
            facts = extract.extract_file(repo, rel, repo.name)
        except Exception:  # noqa: BLE001 — one unreadable file must not hide the rest
            unreadable.append(rel)
            continue
        for edge in facts.edges:
            if edge.type != "DEPENDS_ON":
                continue
            dst = (resolver.python(rel, edge.dst) if suffix == ".py"
                   else resolver.typescript(rel, edge.dst))
            put(rel, dst, edge.span[0] if edge.span else 0)
    return edges, files, unreadable, sorted(set(dynamic))


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, check=False)


def _extract_tar(data: bytes, dest: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar:
            name = member.name
            if name.startswith(("/", "\\")) or ".." in name.split("/"):
                continue
            if member.isfile() or member.isdir():
                # Names are checked above and links are skipped.
                tar.extract(member, dest, filter="data")


def read_base_edges(repo: Path, base: str, extract: Any) -> tuple[dict[tuple[str, str], int], str] | None:
    """The edges of the tree at the merge base of ``base`` and HEAD, or None."""
    merge = _git(repo, "merge-base", base, "HEAD")
    rev = merge.stdout.decode().strip() if merge.returncode == 0 and merge.stdout.strip() else base
    archive = _git(repo, "archive", "--format=tar", rev)
    if archive.returncode != 0:
        return None
    with tempfile.TemporaryDirectory(prefix="apipe-arch-base-") as tmp:
        root = Path(tmp) / repo.name
        root.mkdir()
        _extract_tar(archive.stdout, root)
        edges, _files, _bad, _dyn = read_edges(root, extract)
    return edges, rev


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------


def run(
    repo_root: Path,
    spec: Any,
    changed: list[str],
    base: str | None = None,
    *,
    all_breaches: bool = False,
    strict: bool = False,
) -> tuple[list[str], list[str]]:
    """Run the gate. Returns ``(violations, notes)``.

    ``changed`` are the files the change touched (not deleted ones), ``base`` the
    ref the change is measured from. A note containing ``skipped`` means the gate
    could not look (the runner reports SKIP, never a pass).
    """
    repo_root = Path(repo_root)
    if spec is None:
        return [], ["architecture: no architecture contracts"]
    try:
        extract = _extractor()
    except NoGraph:
        # Declared contracts that nothing can evaluate must not read as green.
        return [
            "GATE:architecture:.apipe/pipeline.yaml:0: the architecture contracts "
            "cannot be checked by this runner (the vendored runner has no graph "
            "extractor); run the gate where `apipe` is installed: set `gate_source` "
            "to a release in .apipe/pipeline.yaml, or run `apipe gate architecture`"
        ], ["architecture: not evaluated: no graph extractor in this runner"]

    violations: list[str] = []
    notes: list[str] = []
    head_edges, files, unreadable, dynamic = read_edges(repo_root, extract, frozenset(changed))

    if strict:
        known = tracked_files(repo_root) or files
        for where, glob in unmatched_globs(spec, known):
            violations.append(f"GATE:architecture:.apipe/pipeline.yaml:0: {where}: "
                              f"glob {glob!r} matches no tracked file")

    head = breaches_of(spec, head_edges)
    notes.append(
        f"architecture: {len(spec.names())} contract(s); {len(head_edges)} dependency "
        f"edge(s) between repository files; {len(head)} breach(es) at head"
    )

    if all_breaches:
        violations += [b.format() for b in head.values()]
    elif base is None:
        notes.append("architecture: no base ref named, so every breach is reported")
        violations += [b.format() for b in head.values()]
    else:
        base_read = read_base_edges(repo_root, base, extract)
        if base_read is None:
            notes.append(f"architecture: base {base} could not be read, so every breach is reported")
            violations += [b.format() for b in head.values()]
        else:
            base_edges, rev = base_read
            before = breaches_of(spec, base_edges)
            added = [b for k, b in head.items() if k not in before]
            existing = [k for k in head if k in before]
            violations += [b.format() for b in added]
            notes.append(
                f"architecture: baseline: {len(existing)} existing breach(es) at base "
                f"{rev[:10]} not failed; {len(added)} added"
            )
            for key in sorted(existing):
                b = head[key]
                notes.append(f"architecture: baseline {b.src}:{b.line} -> {b.dst} "
                             f"({b.contract!r})")

    for f in sorted(set(changed)):
        if f"{f} (unparsable)" in dynamic and _may_breach_from(spec, f):
            violations.append(
                f"GATE:architecture:{f}:0: could not be checked: the file does not parse "
                f"with Python {sys.version_info.major}.{sys.version_info.minor}, so its "
                "imports were not read; fix the syntax error"
            )

    suffixes = extractable_suffixes(extract)
    not_checked = {f"not checked: {f} (unreadable by the graph)" for f in unreadable if f in changed}
    for f in sorted(set(changed)):
        suffix = posixpath.splitext(f)[1].lower()
        lang = CODE_SUFFIXES.get(suffix)
        if lang is not None and suffix not in suffixes and (repo_root / f).exists():
            not_checked.add(f"not checked: {f} ({lang})")
    for item in dynamic:
        where = re.split(r":\d+ \(| \(", item, maxsplit=1)[0]
        if where in changed or all_breaches or base is None:
            not_checked.add(f"not checked: {item}")
    notes.extend(sorted(not_checked))
    if any("(typescript)" in n or "(tsx)" in n for n in not_checked) \
            and ".ts" not in suffixes:
        notes.append("architecture: tree-sitter is not installed, so TypeScript is not read")
    return violations, notes


def changed_files(diff: str) -> list[str]:
    """Paths the diff adds or modifies (not deletions)."""
    from .g0 import parse_diff

    return sorted({f.path for f in parse_diff(diff) if not f.deleted})


def main(argv: list[str] | None = None) -> int:
    """``python -m <package>.archgate [--all] [--strict] [--base REF]``.

    Runs from the repository at the current directory, against the manifest there.
    Without ``--base`` there is no base ref, so every breach is reported.
    """
    import argparse

    from .manifest import ManifestError, load_validate

    parser = argparse.ArgumentParser(prog="archgate")
    parser.add_argument("--all", action="store_true", help="fail on every breach, not only added ones")
    parser.add_argument("--strict", action="store_true", help="a glob that matches no tracked file is an error")
    parser.add_argument("--base", help="the ref the change is measured from")
    args = parser.parse_args(argv)
    root = Path.cwd()
    try:
        manifest = load_validate(root / ".apipe" / "pipeline.yaml")
    except ManifestError as exc:
        for e in exc.errors:
            print(f"config error: {e}", file=sys.stderr)
        return 2
    changed: list[str] = []
    if args.base:
        # -z: git quotes a non-ASCII path otherwise, and it would not match.
        proc = _git(root, "diff", "--name-only", "-z", "--diff-filter=d", f"{args.base}...HEAD")
        changed = [p for p in proc.stdout.decode("utf-8", "replace").split("\0") if p]
    violations, notes = run(root, manifest.architecture, changed, args.base,
                            all_breaches=args.all, strict=args.strict)
    for line in violations:
        print(line)
    for line in notes:
        print(f"note: {line}")
    print("FAIL: architecture" if violations else "PASS: architecture")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
