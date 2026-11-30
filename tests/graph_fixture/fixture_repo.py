"""A small synthetic repository for the graph tests that used to read this one.

Those tests (the ``test_graph_*`` files that projected ``agentic-pipeline``
itself) paid for the real repository's graph: about nine minutes to build it and
80+ seconds per distinct projection. What they check are properties of the
projection - a cap bounds the payload, a flag agrees with the node array, a
scope narrows - and each holds on any repository that has the constructs the
property is about. This module builds one such repository, once per worker, and
names the constructs so a test can point at them.

The repository mirrors the *shapes* the real repository supplied, not its size:

* ``src/svc/graph_view.py`` (``A_FILE``) declares ``project_graph`` and the
  seed ``_budget``, makes many calls, is called from other files, and its
  neighbours are reached across files (depth 2 reaches further than depth 1);
* ``src/svc/storage.py`` is reached through a module alias
  (``storage.load_state(...)``, ``storage.GraphStore.open(...)``), the dotted
  CALLS shape; ``src/svc/cli.py`` reaches ``decisions`` through an
  ``as`` alias, the shape whose origin the call site cannot see;
* ``tests/`` holds pytest fixtures consumed as parameters, nested helpers handed
  to ``monkeypatch.setattr``/``patch(side_effect=...)``, an imported helper, and
  three ``http.server`` handlers (runner-invoked hooks);
* dead definitions (``as_query_dict``, ``Snapshot.counts``, ``G0Result.lines``)
  stay actionable while ``lines.append`` on a local list must not clear them;
* both unmatched directions exist, a matched ``runner-invoked`` row exists, and
  a TypeScript step file calls a fixture export.

The real repository's caps (250/400/500/800/1000) bind there because it is big.
Here ``LOW_CAPS`` makes them bind on the small population instead; a test that
needs a cap to *not* bind raises it, exactly as the originals did.
"""

from __future__ import annotations

import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from agentic_pipeline import graph_view

#: The file whose scope the originals used (``graph_view.py`` in the real tree).
A_FILE = "src/svc/graph_view.py"

#: Declared in ``A_FILE``, called from several other files.
SEED_CALLED = "project_graph"

#: Declared in ``A_FILE``; a symbol whose depth-1 neighbourhood is larger than
#: itself (it calls helpers and is called from other files).
SEED_SYMBOL = "_budget"

#: The file the originals named for "depth 0 must not reach past the seed".
G0_FILE = "src/svc/g0.py"

#: Caps small enough to bind on the fixture's population. The shipped caps
#: (``NODE_CAPS``) bind on the real repository only because it is large.
#: ``nodes`` stays at its shipped value: it must hold every cited row.
LOW_CAPS = {
    "contracts": 25,
    "edges": 300,
    "system_tree": 60,
    "service_interior": 40,
}

_FILLER_MODULES = 24


def _filler() -> dict[str, str]:
    """Plain modules: they raise the whole-graph size so a scope is a small
    fraction of it, and they hold the call chain a depth-2 scope walks."""
    files: dict[str, str] = {}
    for i in range(_FILLER_MODULES):
        nxt = (i + 1) % _FILLER_MODULES
        files[f"src/svc/mod_{i:02d}.py"] = (
            f"from . import mod_{nxt:02d}\n\n\n"
            f"def step_{i:02d}(value):\n"
            f"    return helper_{i:02d}(value) + 1\n\n\n"
            f"def helper_{i:02d}(value):\n"
            f"    return value * 2\n\n\n"
            f"def relay_{i:02d}(value):\n"
            f"    return mod_{nxt:02d}.step_{nxt:02d}(value)\n"
        )
    return files


FILES: dict[str, str] = {
    "README.md": "# svc\n\nA small service used as a graph test fixture.\n",
    "docs/overview.md": "# Overview\n\nSee `src/svc/graph_view.py`.\n",
    "src/svc/__init__.py": '"""svc package."""\n',
    "src/svc/storage.py": '''\
"""Graph store access."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class Snapshot:
    files: dict = field(default_factory=dict)

    def counts(self):
        return len(self.files)


class GraphStore:
    def __init__(self, path):
        self.path = Path(path)

    @classmethod
    def open(cls, path):
        return cls(path)

    def dump(self):
        return asdict(Snapshot())


def load_state(path):
    return Snapshot(files={str(path): 1})


def read_history(path):
    return [str(path)]


def extract_repository(path):
    return {"root": str(path)}


def consumer_evidence(path):
    return {"seen": str(path)}


def violations_for(path):
    return []


def filter_records(rows):
    return [row for row in rows if row]


def pr_oid(ref):
    return str(ref)


def pull_fetch_head(ref):
    return str(ref)


def scan_repo(path):
    return [str(path)]
''',
    "src/svc/store_query.py": '''\
"""Query helpers over the store."""


def find_node(snapshot, name):
    return [name for name in snapshot if name]


def as_query_dict(rows):
    return {row: row for row in rows}
''',
    "src/svc/plug/__init__.py": '''\
"""A plugin package with a dynamic hook: ``from .plug import x`` is unproven."""


def __getattr__(name):
    raise AttributeError(name)
''',
    "src/svc/plug/decisions.py": '''\
"""Decision index."""


def index_text(repo):
    return str(repo)


def checklist_with_fallback(result):
    return dict(result)


def route_with_fallback(result):
    return dict(result)
''',
    "src/svc/service.py": '''\
"""Service layer: reaches storage through a module alias."""
from __future__ import annotations

from . import storage
from .graph_view import project_graph


def build(path):
    store = storage.GraphStore.open(path)
    state = storage.load_state(path)
    history = storage.read_history(path)
    repo = storage.extract_repository(path)
    evidence = storage.consumer_evidence(path)
    found = storage.violations_for(path)
    kept = storage.filter_records(history)
    oid = storage.pr_oid(path)
    head = storage.pull_fetch_head(path)
    scanned = storage.scan_repo(path)
    return store, state, repo, evidence, found, kept, oid, head, scanned


def describe(path):
    view = project_graph(path)
    return len(view)
''',
    "src/svc/cli.py": '''\
"""Command line: reaches decisions through an ``as`` alias."""
from __future__ import annotations

from pathlib import Path

from .plug import decisions as dec
from .graph_view import project_graph
from .service import build, describe


def main():
    repo = Path(".")
    text = dec.index_text(repo)
    checklist = dec.checklist_with_fallback({})
    route = dec.route_with_fallback({})
    build(repo)
    project_graph(repo)
    return text, checklist, route, describe(repo)


def undeclared_caller():
    return mystery_call(1)
''',
    "src/svc/__main__.py": '''\
from .cli import main

main()
''',
    "src/svc/g0.py": '''\
"""Gate runner: a callback parameter and a result with a dead method."""
from __future__ import annotations

from .graph_view import project_graph


class G0Result:
    def __init__(self):
        self.items = []

    def lines(self):
        return list(self.items)


def _maybe_allow(line, emit):
    emit(line)
    return line


def run(path):
    lines = []
    lines.append(str(path))
    result = G0Result()
    result.items.extend(lines)
    project_graph(path)

    def emit(line):
        lines.append(line)

    return _maybe_allow(str(path), emit)
''',
    "src/svc/jobs.py": '''\
"""Background work: a function handed to a thread, never called by name."""
from __future__ import annotations

import threading

from . import g0


def start(path):
    def worker():
        return g0.run(path)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread


def orphan_helper(value):
    return value
''',
    "src/svc/graph_view.py": '''\
"""The projection: many functions, several callers in other files."""
from __future__ import annotations

from . import storage


def project_graph(repo, file=None, symbol=None):
    state = _load(repo)
    nodes = _nodes(state)
    scoped = _scope(nodes, file, symbol)
    return _budget(scoped, 10)


def _load(repo):
    return storage.load_state(repo)


def _nodes(state):
    return _rows(state, "node")


def _rows(state, kind):
    return [_row(item, kind) for item in _items(state)]


def _items(state):
    return list(getattr(state, "files", {}))


def _row(item, kind):
    return {"id": item, "kind": kind}


def _scope(nodes, file, symbol):
    if file is None and symbol is None:
        return nodes
    return _filter(nodes, file or symbol)


def _filter(nodes, needle):
    return [n for n in nodes if needle in n["id"]]


def _budget(rows, cap):
    kept = _trim(rows, cap)
    return _tally(kept)


def _trim(rows, cap):
    return rows[:cap]


def _tally(rows):
    return {"rows": rows, "count": _count(rows)}


def _count(rows):
    return len(rows)


def _unused_edge_case(rows):
    return rows
''',
    "src/svc/api.py": '''\
"""Callers of the projection from yet another file."""
from .graph_view import _budget, project_graph


def handle(repo):
    return project_graph(repo)


def sample(rows):
    return _budget(rows, 3)
''',
    "tests/conftest.py": '''\
import pytest


@pytest.fixture
def seeded():
    return 1


@pytest.fixture
def real():
    return 2


@pytest.fixture
def guard():
    return 3


@pytest.fixture
def contract_task():
    return 4


@pytest.fixture
def whole():
    return 5


@pytest.fixture
def pr_view_ok():
    return True
''',
    "tests/test_service.py": '''\
import threading
from unittest.mock import patch

from svc import storage
from svc.graph_view import project_graph
from svc.store_query import find_node  # noqa: F401  imported to query the store


def test_build_uses_the_fixtures(seeded, real, guard, contract_task, whole):
    assert seeded and real and guard and contract_task and whole


def test_pr_view(pr_view_ok):
    assert pr_view_ok


def test_find(seeded):
    assert seeded


def test_project(seeded):
    assert project_graph(".") is not None


class TestHelpersHandedToPatchers:
    def test_explode_is_handed_to_monkeypatch(self, monkeypatch):
        def explode(*args, **kwargs):
            raise RuntimeError("no")

        monkeypatch.setattr(storage, "load_state", explode)

    def test_blocked_import_is_a_side_effect(self):
        real_import = __import__

        def blocked_import(name, *args, **kwargs):
            if name == "forbidden":
                raise ImportError(name)
            return real_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=blocked_import):
            pass


def test_threads():
    assert threading.active_count() >= 1
''',
    "tests/test_server.py": '''\
from http.server import BaseHTTPRequestHandler


class Trickle(BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(200)

    def log_message(self, format, *args):
        return None


class StatusHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(200)

    def log_message(self, format, *args):
        return None


class BodyHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(200)

    def log_message(self, format, *args):
        return None
''',
    "features/support/fixture.ts": (
        "export async function startFixture(mode = '') {\n  return mode;\n}\n"
    ),
    "features/support/steps.ts": (
        "import { readFileSync } from 'node:fs';\n"
        "import { startFixture } from './fixture.ts';\n\n"
        "export function givenARunningFixture() {\n"
        "  readFileSync('x');\n  return startFixture('a');\n}\n"
    ),
}


def build_fixture_repo(dest: Path) -> Path:
    """Write ``FILES`` (plus the filler modules) under ``dest`` and commit them."""
    for relative, text in {**FILES, **_filler()}.items():
        path = dest / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
    subprocess.run(["git", "add", "-A"], cwd=dest, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Graph Test",
            "-c",
            "user.email=graph@example.invalid",
            "commit",
            "-q",
            "-m",
            "seed",
        ],
        cwd=dest,
        check=True,
    )
    return dest


@pytest.fixture(scope="session")
def fx_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The fixture repository, built and indexed once per worker.

    Never this repository: the path is under pytest's temp root, so nothing here
    can read or write ``.apipe/graph`` of the checkout.
    """
    repo = build_fixture_repo(tmp_path_factory.mktemp("graph-fixture-repo"))
    graph_view.project_graph(repo, build=True)
    return repo


@contextmanager
def caps(**overrides: int):
    """``NODE_CAPS`` with ``overrides`` applied, restored on exit."""
    original = dict(graph_view.NODE_CAPS)
    try:
        graph_view.NODE_CAPS.update(overrides)
        yield
    finally:
        graph_view.NODE_CAPS.clear()
        graph_view.NODE_CAPS.update(original)


def project_low(repo: Path, **kwargs):
    """A projection under ``LOW_CAPS`` (the fixture's stand-in for shipped caps)."""
    with caps(**LOW_CAPS):
        return graph_view.project_graph(repo, **kwargs)


def project_lifted(repo: Path):
    """The projection with the contracts cap lifted, so no row is cut by it.

    The measurement tests count over the whole population: a capped payload
    does not *contain* the row an assertion is about.
    """
    with caps(contracts=100_000):
        return graph_view.project_graph(repo, build=True)
