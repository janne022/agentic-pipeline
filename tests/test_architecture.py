"""Architecture contracts (#599): layers, forbidden imports and banned calls.

The contracts live in ``[tool.apipe.architecture]`` of ``pyproject.toml``, each with
its reason and each exception with the issue that removes it. This file is the
checker: it parses every module of ``src/agentic_pipeline`` with ``ast`` (offline,
no new dependency; a run takes well under a second) and reports every breach, so
a new import or call that crosses a layer fails the required ``unit`` job.

Why not import-linter: it would add a dependency and lock churn, and its
``layers``/``forbidden`` contracts cannot say "module-scope imports are standard
library only", "this call is banned outside one module" or "``shell=True``".
One AST walk expresses all of those.

Contract kinds (``kind`` of a ``[[tool.apipe.architecture.contracts]]`` entry):

- ``stdlib-only``: every import of ``modules`` is the standard library or one of
  ``modules`` itself, at any scope.
- ``forbidden``: no module of ``sources`` reaches a module of ``targets`` through
  any chain of imports (lazy imports included).
- ``not-imported``: no module imports a module of ``targets``.
- ``banned-call``: no module of ``modules`` makes a call named in ``calls`` (a
  dotted name, or ``kw:shell=True`` for a keyword argument), except in ``except_modules``.

An exception names the edge or call it allows (``importer``/``imported`` or
``module``/``call``) and an ``issue``; a stale exception fails too.
"""
from __future__ import annotations

import ast
import fnmatch
import sys
import tomllib
from collections import deque
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PKG = "agentic_pipeline"


# --- the module graph -----------------------------------------------------------------

def load_modules(src: Path, pkg: str = PKG) -> dict[str, Path]:
    """Dotted module name (without the package prefix) -> file; ``""`` is the package itself."""
    mods: dict[str, Path] = {}
    for path in sorted((src / pkg).rglob("*.py")):
        parts = list(path.relative_to(src / pkg).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        mods[".".join(parts)] = path
    return mods


def imports_of(name: str, path: Path, mods: dict[str, Path], pkg: str = PKG) -> set[str]:
    """Imports of one module: own modules as their short name, others as top-level name."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    is_pkg = path.name == "__init__.py"
    found: set[str] = set()

    def own(dotted: str) -> str | None:
        if dotted == pkg:
            return ""
        if dotted.startswith(pkg + "."):
            return dotted[len(pkg) + 1:]
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                short = own(alias.name)
                found.add(short if short is not None and short in mods else alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = ([*name.split(".")] if name else [])
                if not is_pkg:
                    parts = parts[:-1]
                parts = parts[:len(parts) - (node.level - 1)] if node.level > 1 else parts
                base = ".".join([*parts, *(node.module.split(".") if node.module else [])])
            else:
                short = own(node.module or "")
                if short is None:
                    found.add((node.module or "").split(".")[0])
                    continue
                base = short
            hit = False
            for alias in node.names:
                sub = f"{base}.{alias.name}" if base else alias.name
                if sub in mods:
                    found.add(sub)
                    hit = True
            if not hit and base in mods:
                found.add(base)
    found.discard(name)
    return found


def build_graph(mods: dict[str, Path]) -> dict[str, set[str]]:
    return {n: imports_of(n, p, mods) for n, p in mods.items()}


def matches(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def is_stdlib(top: str) -> bool:
    return top in sys.stdlib_module_names or top == "__future__"


# --- contract checks ------------------------------------------------------------------

def _excepted_edges(contract: dict) -> set[tuple[str, str]]:
    return {(e["importer"], e["imported"]) for e in contract.get("exceptions", [])}


def check_stdlib_only(contract: dict, graph: dict[str, set[str]]) -> tuple[list[str], set]:
    allowed = _excepted_edges(contract)
    used: set = set()
    problems: list[str] = []
    mods = contract["modules"]
    for name in sorted(graph):
        if not matches(name, mods):
            continue
        for imp in sorted(graph[name]):
            if imp in graph:
                if matches(imp, mods):
                    continue
            elif is_stdlib(imp):
                continue
            if (name, imp) in allowed:
                used.add((name, imp))
                continue
            problems.append(f"{name} imports {imp}, which is neither standard library nor one of {mods}")
    return problems, used


def check_forbidden(contract: dict, graph: dict[str, set[str]]) -> tuple[list[str], set]:
    # An exception names the edge and the one forbidden ``target`` it lets through. The
    # search goes through the edge; a breach is suppressed only if its path crossed an
    # excepted edge whose ``target`` is the module reached, so a new target fails.
    excepted = {(e["importer"], e["imported"]): e.get("target") for e in contract.get("exceptions", [])}
    used: set = set()
    problems: list[str] = []
    targets = contract["targets"]
    for src in sorted(graph):
        if not matches(src, contract["sources"]):
            continue
        # state: (module, excepted edges crossed so far); path kept for the report
        start = (src, frozenset())
        parent: dict[tuple, tuple | None] = {start: None}
        queue = deque([start])
        while queue:
            state = queue.popleft()
            cur, crossed = state
            for nxt in sorted(graph.get(cur, ())):
                if nxt not in graph:
                    continue
                now = crossed | {(cur, nxt)} if (cur, nxt) in excepted else crossed
                nstate = (nxt, now)
                if nstate in parent:
                    continue
                parent[nstate] = state
                if matches(nxt, targets) and not matches(nxt, contract["sources"]):
                    cover = [e for e in now if excepted[e] == nxt]
                    if cover:
                        used.update(cover)
                        continue
                    chain, at = [], nstate
                    while at is not None:
                        chain.append(at[0])
                        at = parent[at]
                    problems.append("import chain " + " -> ".join(reversed(chain)))
                    continue
                queue.append(nstate)
    return sorted(set(problems)), used


def check_not_imported(contract: dict, graph: dict[str, set[str]]) -> tuple[list[str], set]:
    allowed = _excepted_edges(contract)
    used: set = set()
    problems: list[str] = []
    for name in sorted(graph):
        for imp in sorted(graph[name]):
            if imp in graph and matches(imp, contract["targets"]) and not matches(name, contract["targets"]):
                if (name, imp) in allowed:
                    used.add((name, imp))
                else:
                    problems.append(f"{name} imports {imp}, an entry point")
    return problems, used


def _dotted(node: ast.AST) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _aliases(tree: ast.AST) -> dict[str, str]:
    """Local name -> the dotted name it stands for, from absolute imports of one module."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    names[a.asname] = a.name
                else:  # ``import os.path`` binds ``os``
                    top = a.name.split(".")[0]
                    names[top] = top
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            for a in node.names:
                names[a.asname or a.name] = f"{node.module}.{a.name}"
    return names


def _resolve(dotted: str, names: dict[str, str]) -> str:
    head, _, rest = dotted.partition(".")
    if head in names:
        return names[head] + ("." + rest if rest else "")
    return dotted


def calls_of(path: Path) -> set[str]:
    """Call names of a module with import aliases resolved, plus ``kw:name=True``.

    Also ``getattr(<module>, "<literal>")``, reported as ``<module>.<literal>``.
    Limits (a follow-up, #611): ``shell=True`` through ``**kwargs`` or a variable, and
    dynamic imports (``importlib.import_module``, ``__import__``) are not seen.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names = _aliases(tree)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            callee = _dotted(node.func)
            if callee:
                found.add(_resolve(callee, names))
                if callee == "getattr" and len(node.args) >= 2:
                    base = _dotted(node.args[0])
                    attr = node.args[1]
                    if base and isinstance(attr, ast.Constant) and isinstance(attr.value, str):
                        found.add(_resolve(base, names) + "." + attr.value)
            for kw in node.keywords:
                if kw.arg and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    found.add(f"kw:{kw.arg}=True")
    return found


def check_banned_call(contract: dict, mods: dict[str, Path]) -> tuple[list[str], set]:
    allowed = {(e["module"], e["call"]) for e in contract.get("exceptions", [])}
    used: set = set()
    problems: list[str] = []
    for name in sorted(mods):
        if not matches(name, contract["modules"]) or matches(name, contract.get("except_modules", [])):
            continue
        for call in sorted(c for c in calls_of(mods[name]) if matches(c, contract["calls"])):
            if (name, call) in allowed:
                used.add((name, call))
            else:
                problems.append(f"{name} calls {call}")
    return problems, used


def run_contract(contract: dict, mods: dict[str, Path], graph: dict[str, set[str]]) -> list[str]:
    """All problems of one contract: breaches and stale exceptions."""
    kind = contract["kind"]
    if kind == "stdlib-only":
        problems, used = check_stdlib_only(contract, graph)
        declared = _excepted_edges(contract)
    elif kind == "forbidden":
        problems, used = check_forbidden(contract, graph)
        declared = _excepted_edges(contract)
    elif kind == "not-imported":
        problems, used = check_not_imported(contract, graph)
        declared = _excepted_edges(contract)
    elif kind == "banned-call":
        problems, used = check_banned_call(contract, mods)
        declared = {(e["module"], e["call"]) for e in contract.get("exceptions", [])}
    else:
        return [f"unknown contract kind {kind!r}"]
    for exc in contract.get("exceptions", []):
        if not str(exc.get("issue", "")).startswith("#") or not exc.get("why"):
            problems.append(f"exception {exc} names no issue (#n) or no reason")
    problems += [f"stale exception {e}: the code no longer needs it, remove it" for e in sorted(declared - used)]
    return problems


# --- the real repository --------------------------------------------------------------

def load_config() -> list[dict]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["tool"]["apipe"]["architecture"]["contracts"]


@pytest.fixture(scope="module")
def repo():
    mods = load_modules(ROOT / "src")
    return mods, build_graph(mods)


CONTRACTS = load_config()


@pytest.mark.parametrize("contract", CONTRACTS, ids=[c["name"] for c in CONTRACTS])
def test_contract_holds(contract, repo):
    assert contract.get("reason"), "every contract states its reason"
    mods, graph = repo
    problems = run_contract(contract, mods, graph)
    assert not problems, f"{contract['name']} ({contract['reason']}):\n  " + "\n  ".join(problems)


def test_the_layers_of_the_ticket_are_all_written_down():
    names = {c["name"] for c in CONTRACTS}
    assert {"guard-stdlib-only", "guard-isolated", "repo-graph-is-a-library",
            "controller-git-through-one-module", "entry-points-are-not-imported",
            "no-os-system", "no-shell-true"} <= names


# --- the checker itself: a deliberate breach fails ------------------------------------

@pytest.fixture
def fake(tmp_path):
    pkg = tmp_path / PKG
    (pkg / "repo_graph").mkdir(parents=True)
    for rel, text in {
        "__init__.py": "",
        "guard_a.py": "import json\n",
        "controller.py": "",
        "cli.py": "",
        "repo_graph/__init__.py": "",
        "repo_graph/x.py": "",
        "helper.py": "from . import controller\n",
    }.items():
        (pkg / rel).write_text(text, encoding="utf-8")
    return pkg


def _run(fake, contract, edits=None):
    for rel, text in (edits or {}).items():
        (fake / rel).write_text(text, encoding="utf-8")
    mods = load_modules(fake.parent)
    return run_contract(contract, mods, build_graph(mods))


STD = {"name": "n", "kind": "stdlib-only", "modules": ["guard_*"], "reason": "r"}
FORB = {"name": "n", "kind": "forbidden", "sources": ["guard_*"], "targets": ["controller"], "reason": "r"}
NOTIMP = {"name": "n", "kind": "not-imported", "targets": ["cli"], "reason": "r"}
BAN = {"name": "n", "kind": "banned-call", "modules": ["*"], "calls": ["os.system", "kw:shell=True"], "reason": "r"}


def test_clean_fixture_passes(fake):
    for c in (STD, FORB, NOTIMP, BAN):
        assert _run(fake, c) == []


def test_third_party_import_in_stdlib_only_layer_fails(fake):
    assert _run(fake, STD, {"guard_a.py": "def f():\n    import yaml\n"})


def test_transitive_import_of_forbidden_layer_fails(fake):
    out = _run(fake, FORB, {"guard_a.py": "from . import helper\n"})
    assert out and "guard_a -> helper -> controller" in out[0]


def test_import_of_an_entry_point_fails(fake):
    assert _run(fake, NOTIMP, {"helper.py": "from .cli import main\n"})


def test_banned_calls_fail(fake):
    assert _run(fake, BAN, {"helper.py": "import os\nos.system('x')\n"})
    assert _run(fake, BAN, {"helper.py": "import subprocess\nsubprocess.run('x', shell=True)\n"})


BAN2 = {**BAN, "calls": ["os.system", "os.popen", "os.spawn*", "subprocess.run", "subprocess.Popen", "kw:shell=True"]}


@pytest.mark.parametrize("src", [
    "import subprocess as sp\nsp.run(['x'])\n",
    "from subprocess import Popen as P\nP(['x'])\n",
    "from subprocess import run\nrun(['x'])\n",
    "from os import system\nsystem('x')\n",
    "import os as o\no.system('x')\n",
    "import os\nos.popen('x')\n",
    "import os\nos.spawnv(0, 'x', [])\n",
    "import os\ngetattr(os, 'system')('x')\n",
    "import subprocess as sp\ngetattr(sp, 'run')(['x'])\n",
])
def test_banned_call_forms_are_resolved(fake, src):
    assert _run(fake, BAN2, {"helper.py": src})


@pytest.mark.parametrize("src", [
    "import os.path as p\np.join('a', 'b')\n",
    "import os.path\nos.path.join('a')\n",
    "from os import path\npath.join('a')\n",
    "def run(x):\n    return x\nrun(1)\n",
    "import os\ngetattr(os, 'getcwd')()\n",
])
def test_unrelated_calls_are_not_banned(fake, src):
    assert _run(fake, BAN2, {"helper.py": src}) == []


CTRL_GIT = {
    "name": "controller-git-through-one-module", "kind": "banned-call",
    "modules": ["controller", "_controller_*"], "except_modules": ["_controller_git"],
    "calls": ["subprocess.run", "subprocess.Popen"], "reason": "r",
}


@pytest.mark.parametrize("call", ["subprocess.Popen(['git', 'status'])", "subprocess.run(['git', 'status'])"])
def test_controller_module_cannot_call_git_directly(fake, call):
    """With the #608 exception gone, a new direct subprocess call in a controller module fails (#574)."""
    src = f"import subprocess\n{call}\n"
    assert _run(fake, CTRL_GIT, {"_controller_verification.py": src})
    assert _run(fake, CTRL_GIT, {"_controller_verification.py": "", "_controller_git.py": src}) == []


CHAIN_EXC = {"importer": "guard_a", "imported": "helper", "target": "controller", "issue": "#1", "why": "w"}


def test_exception_lets_only_its_named_target_through(fake):
    forb = {**FORB, "targets": ["controller", "cli"], "exceptions": [CHAIN_EXC]}
    known = {"guard_a.py": "from . import helper\n"}
    assert _run(fake, forb, known) == []  # helper -> controller is the known breach
    out = _run(fake, forb, {**known, "helper.py": "from . import controller, cli\n"})
    assert len(out) == 1 and "guard_a -> helper -> cli" in out[0]  # the new target behind the edge fails


def test_exception_does_not_hide_a_direct_path(fake):
    forb = {**FORB, "exceptions": [CHAIN_EXC]}
    out = _run(fake, forb, {"guard_a.py": "from . import helper, controller\n"})
    assert out == ["import chain guard_a -> controller"]


def test_exception_goes_stale_when_unused(fake):
    forb = {**FORB, "exceptions": [CHAIN_EXC]}
    assert any("stale" in p for p in _run(fake, forb))


def test_exception_needs_an_issue_and_goes_stale(fake):
    exc = {"importer": "guard_a", "imported": "yaml", "issue": "#1", "why": "w"}
    edits = {"guard_a.py": "def f():\n    import yaml\n"}
    assert _run(fake, {**STD, "exceptions": [exc]}, edits) == []
    assert _run(fake, {**STD, "exceptions": [{**exc, "issue": ""}]}, edits)
    assert any("stale" in p for p in _run(fake, {**STD, "exceptions": [exc]}, {"guard_a.py": "import json\n"}))
