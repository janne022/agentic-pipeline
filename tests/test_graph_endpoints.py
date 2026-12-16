"""Endpoint nodes with EXPOSES and CALLS edges (first slice of #422).

Small temp repos only. `apipe impact` must read the same as before the build
emitted the nodes.
"""

from __future__ import annotations

from pathlib import Path
import subprocess

from agentic_pipeline.impact import impact_closure
from agentic_pipeline.repo_graph import build_graph, graph_facts, active_graph_store_path, query_graph
from agentic_pipeline.repo_graph import extract as extraction

from test_impact import _fixture_repo, _write

SERVER = (
    "from fastapi import APIRouter\n"
    "router = APIRouter()\n\n"
    "@router.get(\"/items\")\n"
    "def list_items():\n"
    "    return []\n"
)


def _repo(tmp_path: Path, client: str) -> Path:
    repo = tmp_path / "ep-repo"
    _write(repo / "svc" / "router.py", SERVER)
    _write(repo / "web" / "api.ts", client)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "s"],
        cwd=repo, check=True,
    )
    build_graph(repo)
    return repo


def _facts(repo: Path) -> dict:
    return graph_facts(active_graph_store_path(repo))


def _route_edges(facts: dict, kind: str) -> list[dict]:
    return [e for e in facts["edges"] if e["type"] == kind and e["dst"].startswith("route:")]


def test_route_and_call_give_one_endpoint_with_one_exposes_and_one_calls(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "export const listItems = () => request(`/items`)\n")
    facts = _facts(repo)

    endpoints = [n for n in facts["nodes"] if n["type"] == "endpoint"]
    assert [n["id"] for n in endpoints] == ["route:GET /items"]
    exposes = _route_edges(facts, "EXPOSES")
    calls = _route_edges(facts, "CALLS")
    assert [e["dst"] for e in exposes] == ["route:GET /items"]
    assert [e["dst"] for e in calls] == ["route:GET /items"]
    assert "svc/router.py" in exposes[0]["src"]
    assert "web/api.ts" in calls[0]["src"]
    assert exposes[0]["span"] == [4, 4]
    assert calls[0]["span"] == [1, 1]
    assert calls[0]["resolved"] == "declared"


def test_unreadable_verb_is_route_question_mark_and_joins_nothing(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path,
        "export const send = (m: string) => request(`/items`, { method: m })\n",
    )
    facts = _facts(repo)

    ids = {n["id"] for n in facts["nodes"] if n["type"] == "endpoint"}
    assert "route:? /items" in ids
    assert [e["dst"] for e in _route_edges(facts, "CALLS")] == ["route:? /items"]
    assert not any(e["dst"] == "route:? /items" for e in _route_edges(facts, "EXPOSES"))
    # The server's GET route has no caller: the unreadable call did not join it.
    assert not any(e["dst"] == "route:GET /items" for e in _route_edges(facts, "CALLS"))


def test_impact_output_is_unchanged_by_the_endpoint_pass(tmp_path: Path, monkeypatch) -> None:
    with_nodes = _fixture_repo(tmp_path / "a")
    assert any(n["type"] == "endpoint" for n in _facts(with_nodes)["nodes"])
    monkeypatch.setattr(extraction, "derive_endpoints", lambda *a, **k: ((), ()))
    without = _fixture_repo(tmp_path / "b")
    assert not any(n["type"] == "endpoint" for n in _facts(without)["nodes"])

    for target in ("web/src/screens/ShoppingScreen.tsx",
                   "services/core/src/skafferi/features/shopping/router.py"):
        left = impact_closure(with_nodes, [target])
        right = impact_closure(without, [target])
        assert left == right


def _twin_repos(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    """The same repo built with and without the endpoint pass."""
    client = "export const listItems = () => request(`/items`)\n"
    with_nodes = _repo(tmp_path / "a", client)
    assert any(n["type"] == "endpoint" for n in _facts(with_nodes)["nodes"])
    monkeypatch.setattr(extraction, "derive_endpoints", lambda *a, **k: ((), ()))
    without = _repo(tmp_path / "b", client)
    assert not any(n["type"] == "endpoint" for n in _facts(without)["nodes"])
    return with_nodes, without


def _query(repo: Path, kind: str, value: str = ""):
    return query_graph(active_graph_store_path(repo), kind, value)


def test_references_and_neighbors_ignore_the_endpoint_pass(tmp_path: Path, monkeypatch) -> None:
    with_nodes, without = _twin_repos(tmp_path, monkeypatch)
    holders = {e["src"] for e in _route_edges(_facts(with_nodes), "EXPOSES")}
    holders |= {e["src"] for e in _route_edges(_facts(with_nodes), "CALLS")}
    assert holders
    for node in sorted(holders):
        for kind in ("references", "neighbors"):
            assert _query(with_nodes, kind, node) == _query(without, kind, node)
            assert not any(
                str(e["dst"]).startswith("route:") for e in _query(with_nodes, kind, node)
            )


def test_neighbors_of_a_route_id_show_its_edges(tmp_path: Path) -> None:
    repo = _repo(tmp_path, "export const listItems = () => request(`/items`)\n")
    kinds = sorted(e["type"] for e in _query(repo, "neighbors", "route:GET /items"))
    assert kinds == ["CALLS", "EXPOSES"]


def test_orphans_ignore_the_endpoint_pass(tmp_path: Path, monkeypatch) -> None:
    with_nodes, without = _twin_repos(tmp_path, monkeypatch)
    left, right = _query(with_nodes, "orphans"), _query(without, "orphans")
    assert left == right
    assert not any(str(item).count("route:") for item in left)
