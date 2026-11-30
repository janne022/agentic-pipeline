"""A same-named parameter or local is not a consumer of an attribute (#343).

``_attribute_consumers`` counts ``receiver.member()`` as consuming any defined
symbol named ``receiver``. A parameter or an assigned local with that name is
a different binding, so it must not turn a dead attribute into a used one.
These fixtures are tiny so the regression shows in seconds, not only in the
slow real-repository projection test.
"""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from agentic_pipeline.graph_view import VERIFICATION, project_graph


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _repo(tmp_path: Path, consumer_source: str) -> Path:
    repo = tmp_path / "shadow-repo"
    _write(
        repo / "src" / "snap.py",
        "class Snap:\n"
        "    def __init__(self) -> None:\n"
        "        self._data = {}\n\n"
        "    @property\n"
        "    def counts(self) -> dict:\n"
        "        return dict(self._data)\n\n"
        "    def lines(self) -> list:\n"
        "        return []\n\n\n"
        "def make() -> Snap:\n"
        "    return Snap()\n",
    )
    _write(repo / "src" / "use.py", consumer_source)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Graph Test", "-c", "user.email=graph@example.invalid",
         "commit", "-q", "-m", "seed"],
        cwd=repo, check=True,
    )
    return repo


def _row(view: dict, symbol: str) -> dict:
    rows = [r for r in view["contracts"] if r["id"].rsplit("#", 1)[-1] == symbol]
    assert len(rows) == 1, f"{symbol} must appear once in the contract view"
    return rows[0]


_PARAMETER = (
    "from .snap import make\n\n\n"
    "def total(counts: dict) -> int:\n"
    "    return sum(counts.values())\n\n\n"
    "def keys(counts):\n"
    "    return list(counts.items())\n\n\n"
    "def run() -> int:\n"
    "    return total({}) + len(keys({})) + len(make().__class__.__name__)\n"
)

_LOCAL = (
    "from .snap import make\n\n\n"
    "def collect() -> list:\n"
    "    lines = []\n"
    "    lines.append('x')\n"
    "    counts = {}\n"
    "    counts.update(a=1)\n"
    "    return lines + list(counts.items())\n\n\n"
    "def run() -> int:\n"
    "    return len(collect()) + len(make().__class__.__name__)\n"
)


@pytest.mark.parametrize(
    ("source", "symbols"),
    [
        pytest.param(_PARAMETER, ("Snap.counts",), id="parameter"),
        pytest.param(_LOCAL, ("Snap.counts", "Snap.lines"), id="assigned-local"),
    ],
)
def test_same_named_binding_does_not_consume_dead_attribute(
    tmp_path: Path, source: str, symbols: tuple[str, ...]
) -> None:
    view = project_graph(_repo(tmp_path, source), build=True)

    for symbol in symbols:
        row = _row(view, symbol)
        assert row["actionable"] is True, (
            f"{symbol} is never read; a parameter or local named like it is a "
            "different binding and must not count as its consumer"
        )
        assert row["verification"] == VERIFICATION["none"], symbol


def test_attribute_read_through_a_receiver_still_consumes(tmp_path: Path) -> None:
    # Control: the fix must not silence real use. ``make().counts`` and
    # ``snap.lines()`` read the members through a receiver.
    source = (
        "from .snap import make\n\n\n"
        "def run() -> int:\n"
        "    snap = make()\n"
        "    return len(snap.counts) + len(snap.lines())\n"
    )
    view = project_graph(_repo(tmp_path, source), build=True)

    assert _row(view, "Snap.lines")["actionable"] is False
