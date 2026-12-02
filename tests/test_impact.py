"""Behavior tests for `apipe impact`: the bounded blast-radius closure.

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

import pytest

from agentic_pipeline.cli import main
from agentic_pipeline.impact import _route_joins, impact_closure
from agentic_pipeline.repo_graph import (
    GraphError,
    active_graph_store_path,
    build_graph,
    graph_facts,
)

#: The fixture's crossing set: every (verb, path) the screen's calls reach.
CROSSED = {
    ("GET", "/api/shopping"),
    ("POST", "/api/shopping/check"),
    ("GET", "/api/shopping/search"),
    ("GET", "/api/recipes"),
    ("POST", "/api/barcode/{code}"),
}

#: The members behind those crossings, one per crossing.
MEMBERS = {"listShopping", "checkShopping", "searchShopping", "listRecipes", "resolveBarcode"}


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
        # A route whose path carries a query in a `${x ? ... : \"\"}` tail: the
        # reader must read the path, not stop at the tail's space.
        "  listShopping: (limit?: number) =>\n"
        "    request<string[]>(`/api/shopping${limit ? `?limit=${limit}` : \"\"}`),\n"
        "  checkShopping: () => request<{ ok: boolean }>(\"/api/shopping/check\", { method: \"POST\" }),\n"
        # A path plus query plus a glued tail — the shape a real api client
        # writes for its search routes.
        "  searchShopping: (q: string) =>\n"
        "    request<string[]>(`/api/shopping/search?q=${encodeURIComponent(q)}${limit ? `&limit=${limit}` : \"\"}`),\n"
        # A member whose parameter type spans lines: the route literal sits
        # well below the declaration, so the reader must scan back to the
        # enclosing `<name>: (` to name the crossing.
        "  listRecipes: (params?: {\n"
        "    tag?: string\n"
        "    q?: string\n"
        "  }) =>\n"
        "    request<string[]>(`/api/recipes${params ? \"?tag=\" : \"\"}`),\n"
        # A call whose verb sits on the line after the route literal: the
        # method key belongs to the call, not to the line it was written on.
        "  resolveBarcode: (code: string) =>\n"
        "    request<unknown>(`/api/barcode/${code}`, {\n"
        "      method: \"POST\",\n"
        "    }),\n"
        "  inventoryCount: () => request<number>(\"/api/inventory/count\"),\n"
        # A literal that runs past the line: no line-based reader can read its
        # path, so it must be named as unreadable, never assumed independent.
        "  historyShopping: (id: number) => request<unknown>(\n"
        "    `/api/shopping/${id}/history\n"
        "     ?full=1`),\n"
        # A route whose verb is a variable: the verb is unreadable, so the
        # join fails closed and the line is named.
        "  verbUnreadable: (id: number, verb: string) =>\n"
        "    request<unknown>(`/api/shopping/${id}`, { method: verb }),\n"
        "  removeShopping: (id: number) =>\n"
        "    request<{ removed: number }>(`/api/shopping/${id}`, { method: \"DELETE\" }),\n"
        "}\n",
    )
    _write(
        repo / "web" / "src" / "screens" / "ShoppingScreen.tsx",
        "import { api } from \"../lib/api\";\n"
        "export function ShoppingScreen() {\n"
        "  // inventoryCount is rendered elsewhere; naming it here is not a call\n"
        "  const a = api.listShopping();\n"
        "  const b = api.checkShopping();\n"
        "  const c = api.searchShopping(\"milk\");\n"
        "  const d = api.historyShopping(1);\n"
        "  const e = api.verbUnreadable(1, \"POST\");\n"
        "  const f = api.listRecipes({ tag: \"x\" });\n"
        "  const g = api.resolveBarcode(\"123\");\n"
        # A display template that happens to start with a slash: not a route,
        # and not something to train a reviewer to ignore on stderr.
        "  const label = count ? `/ ${count}` : `${count}`;\n"
        "  return null;\n"
        "}\n",
    )
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "features" / "shopping" / "router.py",
        "from fastapi import APIRouter\n"
        "from .service import build_list\n"
        "from .check import toggle, remove_item\n\n"
        "router = APIRouter()\n\n"
        "@router.get(\"/shopping\")\n"
        "def shopping_list():\n"
        "    return build_list()\n\n"
        "@router.post(\"/shopping/check\")\n"
        "def shopping_check():\n"
        "    return toggle()\n\n"
        "@router.get(\"/shopping/search\")\n"
        "def shopping_search(q: str = \"\"):\n"
        "    return build_list()\n\n"
        "@router.get(\"/shopping/{item_id}/history\")\n"
        "def shopping_history(item_id: int):\n"
        "    return build_list()\n\n"
        "@router.delete(\"/shopping/{item_id}\")\n"
        "def shopping_remove(item_id: int):\n"
        "    return remove_item(item_id)\n\n"
        "@router.get(\"/recipes\")\n"
        "def recipe_list():\n"
        "    return build_list()\n\n"
        "@router.post(\"/barcode/{code}\")\n"
        "def barcode_resolve(code: str):\n"
        "    return build_list()\n",
    )
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "features" / "shopping" / "service.py",
        "def build_list():\n"
        "    resp = _fetch()\n"
        "    return clean(resp.json())\n"
        "\n"
        "def clean(value):\n"
        "    return normalize_text(value)\n"
        "\n"
        "def _fetch():\n"
        "    return None\n",
    )
    # A sibling module: `clean()` calls `normalize_text()` without importing it.
    # The call graph links the two files, but no import edge backs it — the
    # syntactic-provenance row the payload must label, never verify.
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "features" / "shopping" / "normalize.py",
        "def normalize_text(value):\n"
        "    return value\n",
    )
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "features" / "shopping" / "check.py",
        "def toggle():\n"
        "    return True\n"
        "\n"
        "def remove_item(item_id):\n"
        "    return {\"removed\": item_id}\n",
    )
    # A slice's own test file: it defines a name (`FakeResponse.json`) that
    # production code calls by bare name, and it imports the app assembly
    # point, the way every test of the app does.
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "features" / "shopping" / "tests"
        / "test_service.py",
        "from skafferi.main import app\n"
        "\n"
        "\n"
        "class FakeResponse:\n"
        "    def json(self):\n"
        "        return {}\n"
        "\n"
        "\n"
        "def test_app_is_wired():\n"
        "    assert app is not None\n",
    )
    # An unrelated slice: no client calls its route, so nothing may pull it in.
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "features" / "inventory" / "router.py",
        "from fastapi import APIRouter\n"
        "from .service import count\n\n"
        "router = APIRouter()\n\n"
        "@router.get(\"/inventory/count\")\n"
        "def inventory_count():\n"
        "    return count()\n",
    )
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "features" / "inventory" / "service.py",
        "def count():\n"
        "    return 0\n",
    )
    _write(
        repo / "services" / "core" / "src" / "skafferi" / "main.py",
        "from fastapi import FastAPI\n"
        "from skafferi.features.shopping.router import router as shopping_router\n"
        "from skafferi.features.inventory.router import router as inventory_router\n\n"
        "app = FastAPI()\n"
        "app.include_router(shopping_router, prefix=\"/api\")\n"
        "app.include_router(inventory_router, prefix=\"/api\")\n",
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
        # Every literal the screen's calls carry crosses into the backend —
        # including the two whose path sits behind a `${x ? ... : ""}` tail.
        crossed = {(c["verb"], c["path"]) for c in result["contracts_crossed"]}
        assert crossed == CROSSED
        for contract in result["contracts_crossed"]:
            assert contract["client"]["file"] == "web/src/lib/api.ts"
            assert contract["server"]["file"].endswith("features/shopping/router.py")
            assert contract["client"]["line"] >= 1
            assert contract["server"]["line"] >= 1
            assert contract["provenance"]["resolved"] == "declared"
            # The crossing names the call that makes it.
            assert [c["file"] for c in contract["callers"]] == [
                "web/src/screens/ShoppingScreen.tsx"
            ]
            assert all(c["lines"] for c in contract["callers"])
        assert {c["member"] for c in result["contracts_crossed"]} == MEMBERS
        # The member name is read across a declaration whose parameter type
        # spans lines, and the verb is read from the call rather than only
        # from the line its route literal was written on.
        attributed = {
            (c["verb"], c["path"]): c["member"] for c in result["contracts_crossed"]
        }
        assert attributed[("GET", "/api/recipes")] == "listRecipes"
        assert attributed[("POST", "/api/barcode/{code}")] == "resolveBarcode"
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
        assert {(c["verb"], c["path"]) for c in result["contracts_crossed"]} == CROSSED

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
            # `verified` means "a resolver used symbol or type information";
            # declared and syntactic rows are labeled, never verified.
            assert edge["verified"] is (edge["resolved"] == "semantic")
        # The low-provenance branch is exercised, not just declared: `clean()`
        # calls a sibling module without importing it, so that row is
        # syntactic and never presented as certain.
        syntactic = [e for e in result["edges_used"] if e["resolved"] == "syntactic"]
        assert syntactic, "the fixture must exercise a low-provenance edge"
        assert all(e["verified"] is False for e in syntactic)
        # A missing edge is never presented as independence.
        assert "not" in result["caveat"] and "independen" in result["caveat"]


class TestBoundedWidth:
    def test_a_test_files_name_collision_does_not_pull_the_assembly_point(
        self, tmp_path: Path
    ) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(repo, ["web/src/screens/ShoppingScreen.tsx"])

        files = set(result["closure_files"])
        # `resp.json()` in service.py shares a bare name with FakeResponse.json
        # in the slice's own test file. Following that edge walks into the
        # tests, out of them into the app assembly point, and from there into
        # every mounted slice — the whole backend, from one screen.
        assert "services/core/src/skafferi/features/shopping/tests/test_service.py" not in files
        assert "services/core/src/skafferi/main.py" not in files
        # The unrelated slice is the evidence that nothing else came along.
        assert [s["slice"] for s in result["backend_slices"]] == ["shopping"]

    def test_naming_a_member_without_calling_it_crosses_nothing(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(repo, ["web/src/screens/ShoppingScreen.tsx"])

        # The screen's comment names inventoryCount; a name is not a call.
        crossed = {(c["verb"], c["path"]) for c in result["contracts_crossed"]}
        assert crossed == CROSSED

    def test_a_route_file_in_scope_does_not_make_its_uncalled_routes_crossed(
        self, tmp_path: Path
    ) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(repo, ["web/src/screens/ShoppingScreen.tsx"])

        # The shopping route file is in scope (the screen calls three of its
        # routes) and declares a fourth (`removeShopping`) that nothing in the
        # closure calls. It belongs to the superset, never to the crossings.
        in_scope = {
            (c["verb"], c["path"]) for c in result["contracts_in_scope"]
            if c["server"]["file"].endswith("features/shopping/router.py")
        }
        assert in_scope == CROSSED | {
            ("DELETE", "/api/shopping/{item_id}"),
        }
        assert ("DELETE", "/api/shopping/{item_id}") not in {
            (c["verb"], c["path"]) for c in result["contracts_crossed"]
        }

    def test_a_route_file_in_scope_brings_all_of_its_contracts(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(
            repo, ["services/core/src/skafferi/features/shopping/router.py"]
        )

        # Reached from the server side, the client comes in, and so does every
        # contract that route file declares — not just the first one by line
        # order. The screens behind the client follow from the members crossed.
        assert {(c["verb"], c["path"]) for c in result["contracts_crossed"]} == CROSSED
        assert "web/src/screens/ShoppingScreen.tsx" in result["closure_files"]


class TestUnreadableClientLines:
    def test_a_route_line_the_reader_cannot_read_is_named_not_dropped(
        self, tmp_path: Path
    ) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(repo, ["web/src/screens/ShoppingScreen.tsx"])

        # The screen calls `historyShopping`, whose template literal runs past
        # its line, and `verbUnreadable`, whose verb is a variable. Neither
        # join is readable, so neither may be invented as a crossing — and
        # neither may vanish: the reader gets the line, so an unreadable line
        # never looks like independence.
        assert ("GET", "/api/shopping/{item_id}/history") not in {
            (c["verb"], c["path"]) for c in result["contracts_crossed"]
        }
        read = result["unread_client_lines"]
        assert [(u["file"], u["reason"]) for u in read] == [
            ("web/src/lib/api.ts", "path"),
            ("web/src/lib/api.ts", "verb"),
        ]
        assert "/api/shopping/${id}/history" in read[0]["text"]
        assert "/api/shopping/${id}" in read[1]["text"]
        assert all(u["line"] >= 1 for u in read)

    def test_no_unreadable_line_is_reported_when_every_literal_reads(
        self, tmp_path: Path
    ) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(
            repo, ["services/core/src/skafferi/features/inventory/service.py"]
        )

        # The field is always present, and it is scoped to the closure: a
        # change that never reaches the client reports nothing, so the field
        # stays a signal about this change rather than repo-wide noise.
        assert result["unread_client_lines"] == []

    def test_a_display_template_starting_with_a_slash_is_not_a_route_line(
        self, tmp_path: Path
    ) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(repo, ["web/src/screens/ShoppingScreen.tsx"])

        # `/ ${count}` in a display template is not a client route: flagging
        # it would put a note on stderr that is never actionable, and a note
        # a reviewer learns to ignore is worse than no note.
        assert [u["file"] for u in result["unread_client_lines"]] == [
            "web/src/lib/api.ts", "web/src/lib/api.ts",
        ]

    def test_a_join_with_no_readable_member_is_named_not_silent(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "memberless"
        # A module-level route literal with no member declaration above it:
        # the join is real (the route is declared on both sides), but there is
        # no member name a caller could use, so it cannot be a crossing.
        _write(repo / "web" / "src" / "lib" / "boot.ts", "void fetch(`/api/ping`)\n")
        _write(
            repo / "services" / "core" / "src" / "skafferi" / "features" / "ping" / "router.py",
            "from fastapi import APIRouter\n\nrouter = APIRouter()\n\n"
            "@router.get(\"/ping\")\ndef ping():\n    return None\n",
        )
        _write(
            repo / "services" / "core" / "src" / "skafferi" / "main.py",
            "from fastapi import FastAPI\n"
            "from skafferi.features.ping.router import router as ping_router\n\n"
            "app = FastAPI()\n"
            "app.include_router(ping_router, prefix=\"/api\")\n",
        )
        nodes = [
            {"file": "web/src/lib/boot.ts"},
            {"file": "services/core/src/skafferi/features/ping/router.py"},
            {"file": "services/core/src/skafferi/main.py"},
        ]

        joins, unreadable = _route_joins(repo, nodes)

        assert [(j["verb"], j["path"], j["members"]) for j in joins] == [
            ("GET", "/api/ping", []),
        ]
        assert [(u["reason"], u["line"]) for u in unreadable] == [("member", 1)]


class TestIsolatedResult:
    def test_isolated_change_is_reported_as_isolated_not_as_error(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)

        result = impact_closure(repo, ["docs/lonely.md"])

        assert result["isolated"] is True
        assert result["contracts_crossed"] == []
        assert result["contracts_in_scope"] == []
        assert result["closure_files"] == ["docs/lonely.md"]
        assert "not" in result["caveat"]  # isolated still says: not independence


def _error_of(repo: Path, target: str) -> str:
    try:
        impact_closure(repo, [target])
    except GraphError as exc:
        return str(exc)
    raise AssertionError(f"{target!r} was accepted as a seed")


class TestValidTargetForms:
    """What worked before the outside-repo refusal, and must keep working."""

    def test_repo_relative_path(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        assert impact_closure(repo, ["docs/lonely.md"])["closure_files"] == ["docs/lonely.md"]

    def test_dot_slash_path_keeps_its_reported_form(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        assert impact_closure(repo, ["./docs/lonely.md"])["closure_files"] == ["./docs/lonely.md"]

    def test_absolute_path_inside_repo_is_reported_relative(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        result = impact_closure(repo, [str(repo.resolve() / "docs" / "lonely.md")])
        assert result["closure_files"] == ["docs/lonely.md"]

    def test_node_id_and_symbol_name(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        by_name = impact_closure(repo, ["ShoppingScreen"])
        assert "web/src/screens/ShoppingScreen.tsx" in by_name["closure_files"]
        node = next(
            n for n in graph_facts(active_graph_store_path(repo.resolve()))["nodes"]
            if n["name"] == "ShoppingScreen" and n.get("id")
        )
        by_id = impact_closure(repo, [node["id"]])
        assert "web/src/screens/ShoppingScreen.tsx" in by_id["closure_files"]

    def test_snapshot_file_deleted_from_disk(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        (repo / "docs" / "lonely.md").unlink()
        assert impact_closure(repo, ["docs/lonely.md"])["closure_files"] == ["docs/lonely.md"]


class TestOutsideRepoTargets:
    def test_dotdot_existing_and_missing_give_the_same_error(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        (tmp_path / "exists.txt").write_text("x", encoding="utf-8")
        present = _error_of(repo, "../exists.txt")
        absent = _error_of(repo, "../nothing.txt")
        assert present.replace("exists.txt", "N") == absent.replace("nothing.txt", "N")
        assert "no snapshot match" in present

    def test_absolute_path_outside(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        outside = tmp_path / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        assert "no snapshot match" in _error_of(repo, str(outside))

    def test_dotdot_that_climbs_out_after_descending(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        (tmp_path / "x").write_text("x", encoding="utf-8")
        assert "no snapshot match" in _error_of(repo, "docs/../../x")

    def test_symlink_inside_pointing_outside(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        secret = tmp_path / "secret.txt"
        secret.write_text("x", encoding="utf-8")
        try:
            (repo / "docs" / "link.txt").symlink_to(secret)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks cannot be created here")
        assert "no snapshot match" in _error_of(repo, "docs/link.txt")

    def test_sibling_directory_sharing_the_repo_path_prefix(self, tmp_path: Path) -> None:
        repo = _fixture_repo(tmp_path)
        sibling = Path(str(repo.resolve()) + "2")
        (sibling / "docs").mkdir(parents=True)
        (sibling / "docs" / "lonely.md").write_text("x", encoding="utf-8")
        assert "no snapshot match" in _error_of(repo, str(sibling / "docs" / "lonely.md"))
        assert "no snapshot match" in _error_of(repo, "../closure-repo2/docs/lonely.md")


class TestCli:
    def test_impact_command_emits_json_and_exits_zero(self, tmp_path: Path, capsys) -> None:
        repo = _fixture_repo(tmp_path)

        code = main(["impact", "web/src/screens/ShoppingScreen.tsx", "--repo", str(repo)])

        assert code == 0
        out, err = capsys.readouterr()
        payload = json.loads(out)
        assert payload["isolated"] is False
        assert payload["contracts_crossed"]
        assert payload["contracts_in_scope"]
        # A client line nobody could read is loud: in the payload and on
        # stderr, so a bounded review never mistakes it for independence.
        assert payload["unread_client_lines"]
        assert "could not be read" in err

    def test_impact_without_a_graph_names_the_state_and_exits_two(
        self, tmp_path: Path, capsys
    ) -> None:
        repo = tmp_path / "graphless"
        _write(repo / "a.py", "def a():\n    return 1\n")

        code = main(["impact", "a.py", "--repo", str(repo)])

        assert code == 2
        err = capsys.readouterr().err
        assert "apipe graph build" in err
