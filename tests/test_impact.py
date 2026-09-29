"""Behavior tests for `hpipe impact`: the bounded blast-radius closure.

The fixture mirrors the shape the closure exists to trace — a React client
whose only route to the backend is the typed api client (literal `/api/...`
strings), and a FastAPI backend mounted per slice with one router per feature
under `features/<slice>/`. Everything the closure claims must come from the
graph's edges or from literal text on a named line — never from a guess.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

from hermes_pipeline.cli import main
from hermes_pipeline.impact import impact_closure
from hermes_pipeline.repo_graph import build_graph


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _fixture_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "closure-repo"
    _write(
        repo / "web" / "src" / "lib" / "api.ts",
        "const API_BASE = ''\n"
        "async function request<T>(path: string, options?: RequestInit): Promise<T> {\n"
        "  const res = await fetch(`${API_BASE}${path}`, {\n"
        "    headers: { 'Content-Type': 'application/json' },\n"
        "    ...options,\n"
        "  })\n"
        "  return res.json() as Promise<T>\n"
        "}\n"
        "export const api = {\n"
        "  listShopping: () => request<string[]>(\"/api/shopping\"),\n"
        "  checkShopping: () => request<{ ok: boolean }>(\"/api/shopping/check\", { method: \"POST\" }),\n"
        "}\n",
    )
    _write(
        repo / "web" / "src" / "screens" / "ShoppingScreen.tsx",
        "import { api } from \"../lib/api\";\n"
        "export function ShoppingScreen() {\n"
        "  const a = api.listShopping();\n"
        "  const b = api.checkShopping();\n"
        "  return null;\n"
        "}\n",
    )
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "features" / "shopping" / "router.py",
        "from fastapi import APIRouter\n"
        "from .service import build_list\n"
        "from .check import toggle\n\n"
        "router = APIRouter()\n\n"
        "@router.get(\"/shopping\")\n"
        "def shopping_list():\n"
        "    return build_list()\n\n"
        "@router.post(\"/shopping/check\")\n"
        "def shopping_check():\n"
        "    return toggle()\n",
    )
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "features" / "shopping" / "service.py",
        "def build_list():\n"
        "    return []\n",
    )
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "features" / "shopping" / "check.py",
        "def toggle():\n"
        "    return True\n",
    )
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "main.py",
        "from fastapi import FastAPI\n"
        "from skafferi.features.shopping.router import router as shopping_router\n\n"
        "app = FastAPI()\n"
        "app.include_router(shopping_router, prefix=\"/api\")\n",
    )
    _write(repo / "docs" / "lonely.md", "Nothing points here.\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Impact Test", "-c", "user.email=impact@example.invalid",
         "commit", "-q", "-m", "seed"],
        cwd=repo, check=True,
    )
    build_graph(repo)  # the closure reads a snapshot; a query-only task never builds one
    return repo


class TestFrontendToBackendClosure:
    def test_frontend_seed_crosses_the_contract_into_its_slice(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(repo, ["web/src/screens/ShoppingScreen.tsx"])

        files = set(result["closure_files"])
        # The api client is reached through the call graph, not guessed.
        assert "web/src/lib/api.ts" in files
        # Both literals the screen's calls carry cross into the backend.
        crossed = {(c["verb"], c["path"]) for c in result["contracts"]}
        assert crossed == {("GET", "/api/shopping"), ("POST", "/api/shopping/check")}
        for contract in result["contracts"]:
            assert contract["client"]["file"] == "web/src/lib/api.ts"
            assert contract["server"]["file"].endswith("features/shopping/router.py")
            assert contract["client"]["line"] >= 1
            assert contract["server"]["line"] >= 1
            assert contract["provenance"]["resolved"] == "declared"
        # VSA: the slice folder is the owner, and its files are the surface.
        assert [s["slice"] for s in result["backend_slices"]] == ["shopping"]
        slice_files = {f["file"] for f in result["backend_slices"][0]["files"]}
        assert any(f.endswith("service.py") for f in slice_files)
        assert any(f.endswith("check.py") for f in slice_files)
        assert result["frontend_owners"] == ["web/src/screens"]

    def test_backend_seed_runs_the_same_crossing_in_reverse(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(
            repo, ["services/core/src/skafferi/features/shopping/router.py"]
        )

        files = set(result["closure_files"])
        assert "web/src/lib/api.ts" in files
        assert "web/src/screens/ShoppingScreen.tsx" in files
        assert {(c["verb"], c["path"]) for c in result["contracts"]} == {
            ("GET", "/api/shopping"),
            ("POST", "/api/shopping/check"),
        }

    def test_shared_kernel_files_are_named_with_their_import_edge(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(repo, ["web/src/screens/ShoppingScreen.tsx"])

        shared = {entry["file"] for entry in result["shared_kernel"]}
        assert "web/src/lib/api.ts" in shared
        for entry in result["shared_kernel"]:
            assert entry["import_edge"]["resolved"] in {"semantic", "syntactic", "declared"}
            assert entry["import_edge"]["pass_name"]

    def test_every_carried_edge_keeps_its_provenance(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(repo, ["web/src/screens/ShoppingScreen.tsx"])

        assert result["edges_used"]
        for edge in result["edges_used"]:
            assert edge["resolved"] in {"semantic", "syntactic", "declared"}
            assert isinstance(edge["confidence"], float)
            assert edge["pass_name"]
        # A name-match edge is never presented as certain.
        for edge in result["edges_used"]:
            if edge["resolved"] == "syntactic":
                assert edge["verified"] is False
        # A missing edge is never presented as independence.
        assert "not" in result["caveat"] and "independen" in result["caveat"]


class TestIsolatedResult:
    def test_isolated_change_is_reported_as_isolated_not_as_error(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(repo, ["docs/lonely.md"])

        assert result["isolated"] is True
        assert result["contracts"] == []
        assert result["closure_files"] == ["docs/lonely.md"]
        assert "not" in result["caveat"]  # isolated still says: not independence


class TestCli:
    def test_impact_command_emits_json_and_exits_zero(self, tmp_path: Path, capsys) -> None:
        repo = _fixture_repo(tmp_path)

        code = main(["impact", "web/src/screens/ShoppingScreen.tsx", "--repo", str(repo)])

        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["isolated"] is False
        assert payload["contracts"]

    def test_impact_without_a_graph_names_the_state_and_exits_two(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = tmp_path / "graphless"
        _write(repo / "a.py", "def a():\n    return 1\n")

        code = main(["impact", "a.py", "--repo", str(repo)])

        assert code == 2
        err = capsys.readouterr().err
        assert "hpipe graph build" in err
