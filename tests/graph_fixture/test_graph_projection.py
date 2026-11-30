"""Behavior tests for the agent-readable graph projection.

The projection is what an agent reads instead of a raw node array: the same
connections a graph database would return, arranged as a system tree, a service
interior, and a contract table where an unmatched contract is a first-class
finding. One snapshot read feeds every view; nothing is re-derived per view and
nothing is invented to hide missing parser coverage.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from agentic_pipeline.graph_view import (
    GraphViewError,
    NODE_CAPS,
    VERIFICATION,
    project_graph,
    read_snapshot,
)


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _commit(repo: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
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
        cwd=repo,
        check=True,
    )
    return repo


def _seeded_repo(tmp_path: Path) -> Path:
    """A service with a real call graph, a doc, and a definition-free file.

    ``src/declarations.py`` holds only an import and a comment, so the parser
    yields a file node with no symbols. That is what degraded parser coverage
    actually looks like in this IR, and it must be surfaced rather than hidden.
    """
    repo = tmp_path / "fixture-repo"
    _write(
        repo / "src" / "app.py",
        "from .service import make_greeting\n\n"
        "def greet(name: str) -> str:\n"
        "    return make_greeting(name)\n\n"
        "def render() -> str:\n"
        "    return greet('Ada')\n",
    )
    _write(
        repo / "src" / "service.py",
        "class Greeter:\n"
        "    pass\n\n"
        "def make_greeting(name: str) -> str:\n"
        "    return f'Hello {name}'\n",
    )
    _write(
        repo / "src" / "declarations.py",
        "import os\n\n# Type declarations and constants only.\n",
    )
    _write(
        repo / "web" / "values.ts",
        "export function makeValue(): number {\n  return 1;\n}\n",
    )
    _write(repo / "src" / "README.md", "# Service\n\nService layer documentation.\n")
    return _commit(repo)


@pytest.fixture
def seeded(tmp_path: Path) -> Path:
    return _seeded_repo(tmp_path)


#: A framework handler, a look-alike that inherits no interface, and a verb hook
#: the interface does not dispatch. ``http.server`` calls ``do_<METHOD>`` and
#: ``log_message`` on the handler instance, so nothing in a repository names
#: them; ``NotAHandler`` is the control that keeps the rule from becoming a
#: name lookup, and ``do_PATCH`` is the control that keeps it from silencing a
#: whole class.
_HANDLER_SOURCE = """\
import http.server


class StatusHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        self.send_response(200)

    def log_message(self, format, *args):
        pass

    def do_PATCH(self):
        self.send_response(200)


class NotAHandler:
    def do_POST(self):
        return 1

    def log_message(self, format, *args):
        return None
"""


def _handler_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "handler-repo"
    _write(repo / "src" / "handlers.py", _HANDLER_SOURCE)
    return _commit(repo)


@pytest.fixture
def handlers(tmp_path: Path) -> Path:
    return _handler_repo(tmp_path)


class TestSnapshotDiscipline:
    def test_missing_snapshot_names_the_state_and_the_build_command(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "no-snapshot"
        repo.mkdir()

        with pytest.raises(GraphViewError) as excinfo:
            read_snapshot(repo)

        message = str(excinfo.value)
        assert "no graph snapshot" in message
        assert "apipe graph build --repo" in message

    def test_missing_snapshot_reports_the_fact_without_building(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "no-snapshot"
        repo.mkdir()

        with pytest.raises(GraphViewError):
            read_snapshot(repo)

        assert not (repo / ".apipe" / "graph").exists()

    def test_read_snapshot_reports_the_mode_backend_and_counts(self, seeded: Path) -> None:
        snapshot = read_snapshot(seeded, build=True)

        assert snapshot["repo"] == "fixture-repo"
        assert snapshot["node_count"] > 0
        assert snapshot["edge_count"] > 0
        assert snapshot["mode"] in {"tier-a", "stdlib"}
        assert snapshot["backend"] in {"duckdb", "sqlite"}


class TestProvenanceHonesty:
    def test_every_edge_carries_its_resolution_and_confidence(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        assert view["edges"], "the fixture has edges"
        for edge in view["edges"]:
            assert edge["resolved"] in {"semantic", "syntactic", "declared"}
            assert 0.0 <= edge["confidence"] <= 1.0

    def test_unverified_edges_are_marked_and_verified_ones_are_not(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        unverified = [e for e in view["edges"] if e["verified"] is False]
        verified = [e for e in view["edges"] if e["verified"] is True]
        assert unverified, "a name-match CALLS edge is unverified"
        assert verified, "a declared import edge is verified"
        for edge in unverified:
            assert edge["confidence"] < 1.0
        for edge in verified:
            assert edge["confidence"] == 1.0

    def test_provenance_vocabulary_teaches_the_model_in_text(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        vocabulary = view["provenance"]
        assert vocabulary["semantic"]["verified"] is True
        assert vocabulary["syntactic"]["verified"] is False
        assert vocabulary["syntactic"]["reading"].lower().count("unverified") >= 1
        for entry in vocabulary.values():
            assert entry["reading"], "every provenance kind must say how to read it"

    def test_a_low_confidence_edge_is_never_readable_as_a_fact(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        calls = [e for e in view["edges"] if e["type"] == "CALLS"]

        for edge in calls:
            assert edge["resolved"] == "syntactic"
            assert edge["verified"] is False


class TestSystemTree:
    def test_tree_hierarchy_is_service_module_file_symbol(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        system = view["system_tree"]

        assert system["kind"] == "service"
        assert system["name"] == "fixture-repo"
        modules = [c for c in system["children"] if c["kind"] == "module"]
        assert modules, "the spine must show module nodes"
        files = [c for child in modules for c in child["children"] if c["kind"] == "file"]
        assert files, "a module must expand to files"
        symbols = [c for f in files for c in f["children"] if c["kind"] == "symbol"]
        assert symbols, "a file must expand to its symbols"

    def test_module_node_carries_the_file_count_it_owns(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        modules = [c for c in view["system_tree"]["children"] if c["kind"] == "module"]

        for module in modules:
            assert module["file_count"] == len(
                [c for c in module["children"] if c["kind"] == "file"]
            )

    def test_every_file_node_carries_its_doc_pointer(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        files = [n for n in view["nodes"] if n["type"] == "file" and n["lang"] == "python"]

        pointed = [n for n in files if n.get("doc")]
        assert pointed, "src/README.md heads src/ and files must point at it"
        for node in pointed:
            assert node["doc"] == "src/README.md"

    def test_symbol_nodes_carry_span_and_kind(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        symbols = [n for n in view["nodes"] if n["type"] in {"function", "class"}]

        assert symbols
        for node in symbols:
            assert node["span"] is not None and len(node["span"]) == 2
            assert node["file"]


class TestServiceInterior:
    def test_interior_lists_entry_points_with_spans(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        interior = view["service_interior"]

        assert interior["service"] == "fixture-repo"
        entry_points = interior["entry_points"]
        assert entry_points, "public callables are entry points"
        for entry in entry_points:
            assert entry["span"] is not None
            assert entry["verified"] is False or entry["verified"] is True

    def test_interior_groups_call_structure_under_entry_points(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        interior = view["service_interior"]

        with_callees = [e for e in interior["entry_points"] if e["calls"]]
        assert with_callees, "app.py calls another symbol"
        for entry in with_callees:
            for call in entry["calls"]:
                assert "resolved" in call
                assert "confidence" in call

    def test_interior_reports_the_contract_rim(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        interior = view["service_interior"]

        assert interior["contracts"], "the rim lists contracts"
        for contract in interior["contracts"]:
            assert contract["matched"] in {True, False}


class TestContractMatching:
    def test_unmatched_contracts_are_flagged_in_both_directions(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        contracts = view["contracts"]

        published_without_consumer = [c for c in contracts if not c["consumers"]]
        consumed_without_publisher = [c for c in contracts if not c["publishers"]]
        assert published_without_consumer, "an exported symbol nobody calls is a finding"
        assert consumed_without_publisher, "an unresolved import target is a finding"
        for contract in contracts:
            assert contract["matched"] is bool(
                contract["publishers"] and contract["consumers"]
            )
            if contract["matched"]:
                assert contract["unmatched_reason"] is None

        imported = next(c for c in contracts if c["name"] == "make_greeting")
        assert imported["matched"]
        # ``make_greeting(name)`` is called through a relative from-import of a
        # top-level function, which the source establishes: a call-edge, not
        # an import-only match.
        assert imported["verification"] == VERIFICATION["call_edge"]
        assert imported["edge"] is not None

    def test_matched_contract_names_publisher_consumer_and_evidence(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        matched = [c for c in view["contracts"] if c["matched"]]

        assert matched, "greet is defined and called"
        for contract in matched:
            assert contract["publishers"] and contract["consumers"]
            if contract["edge"] is not None:
                assert contract["edge"]["resolved"] == "syntactic"
                assert contract["edge"]["confidence"] < 1.0
            else:
                assert contract["verification"] == VERIFICATION["import"]
                assert "no connecting graph edge" in contract["classification_reading"]

    def test_unmatched_contract_states_which_side_is_missing(self, seeded: Path) -> None:
        from agentic_pipeline import graph_view

        view = project_graph(seeded, build=True)
        contracts = view["contracts"]

        for contract in contracts:
            if contract["matched"]:
                continue
            # Asserted against the module's own constants rather than repeated
            # literals, so the vocabulary has exactly one definition.
            assert contract["unmatched_reason"] in {
                graph_view.UNMATCHED_PUBLISHED,
                graph_view.UNMATCHED_CONSUMED,
            }

    def test_contract_rows_are_sorted_unmatched_first(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        contracts = view["contracts"]

        flags = [not c["matched"] for c in contracts]
        assert flags == sorted(flags, reverse=True), "findings must be readable first"


class TestContractClassification:
    def test_a_builtin_call_is_not_reported_as_a_missing_contract(
        self, seeded: Path
    ) -> None:
        view = project_graph(seeded, build=True)
        rows = {r["name"]: r for r in view["contracts"]}

        builtins_row = rows.get("print")
        if builtins_row is not None:
            assert builtins_row["classification"] in {"stdlib-or-builtin", "external"}
            assert builtins_row["actionable"] is False

    def test_an_attribute_call_is_classified_not_left_bare(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        dotted = [r for r in view["contracts"] if "." in r["name"]]
        for row in dotted:
            assert row["classification"] == "attribute-call"
            assert row["actionable"] is False

    def test_every_contract_row_carries_a_classification(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        assert view["contracts"]
        for row in view["contracts"]:
            assert row["classification"] in {
                "local-contract",
                "local-unresolved",
                "stdlib-or-builtin",
                "external",
                "attribute-call",
                "runner-invoked",
            }

    def test_actionable_counts_are_reported_separately_from_noise(
        self, seeded: Path
    ) -> None:
        view = project_graph(seeded, build=True)

        summary = view["contract_summary"]
        assert summary["total"] == len(view["contracts"])
        assert summary["actionable"] == sum(
            1 for r in view["contracts"] if r["actionable"]
        )
        assert summary["by_classification"]

    def test_a_real_unresolved_local_symbol_stays_actionable(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)
        actionables = [r for r in view["contracts"] if r["actionable"]]

        for row in actionables:
            assert row["unmatched_reason"] is not None

    def test_a_method_called_through_a_receiver_is_not_reported_as_unconsumed(
        self, seeded: Path
    ) -> None:
        view = project_graph(seeded, build=True)
        rows = {r["name"]: r for r in view["contracts"]}

        # A method invoked as self.method(...) or store.method(...) is a real
        # consumer. The extractor records that call text as an attribute call,
        # so a name-keyed consumer list must not then claim the method has no
        # consumer at all - the row would be claiming a fact the graph has.
        for name in ("close", "open", "query", "format"):
            row = rows.get(name)
            if row is None or not row["in_graph"]:
                continue
            assert row["consumers"], (
                f"{name} is a graph definition reported with no consumer; an "
                "attribute call counts as a consumer"
            )

    def test_an_imported_symbol_is_not_reported_as_unresolved(
        self, seeded: Path
    ) -> None:
        view = project_graph(seeded, build=True)
        rows = {r["name"]: r for r in view["contracts"]}

        for name in ("Path", "dataclass", "asdict", "field"):
            if name in rows:
                assert rows[name]["actionable"] is False, (
                    f"{name} is imported or built in; it is not a missing contract"
                )

    def test_a_name_bound_by_a_local_assignment_is_not_a_missing_contract(
        self, seeded: Path
    ) -> None:
        view = project_graph(seeded, build=True)
        rows = {r["name"]: r for r in view["contracts"]}

        # The extractor records call-shaped text, so a call to a name that is
        # bound by an enclosing assignment is a resolution the graph cannot see.
        # It must not be presented as a definition the repository is missing.
        for name in ("real_import", "handler", "target"):
            if name in rows:
                assert rows[name]["actionable"] is False

    def test_a_classmethod_implicit_receiver_is_not_a_missing_definition(
        self, seeded: Path
    ) -> None:
        view = project_graph(seeded, build=True)
        rows = {r["name"]: r for r in view["contracts"]}

        # ``cls(...)`` inside a classmethod names the implicit first argument,
        # which the interpreter supplies; it is not an undefined symbol.
        row = rows.get("cls")
        if row is not None:
            assert row["actionable"] is False

    def test_classification_never_claims_a_builtin_is_actionable(
        self, seeded: Path
    ) -> None:
        view = project_graph(seeded, build=True)

        for row in view["contracts"]:
            if row["classification"] == "stdlib-or-builtin":
                assert row["actionable"] is False


class TestFrameworkHandlerHooks:
    """A hook the framework dispatches by name is not an unconsumed contract."""

    @staticmethod
    def _by_symbol(view: dict) -> dict[str, dict]:
        return {r["id"].rsplit("#", 1)[-1]: r for r in view["contracts"]}

    def test_a_handler_hook_is_classified_runner_invoked(self, handlers: Path) -> None:
        view = project_graph(handlers, build=True)
        rows = self._by_symbol(view)

        # ``http.server`` calls both on the handler instance, so no line of the
        # repository names them. They are the same shape as a test method: a
        # definition the framework invokes, and the row has to say so rather
        # than report a consumer the graph could not see.
        for symbol in ("StatusHandler.do_POST", "StatusHandler.log_message"):
            row = rows[symbol]
            assert row["classification"] == "runner-invoked", symbol
            assert row["actionable"] is False, symbol
            assert row["verification"] == VERIFICATION["runner"], symbol

    def test_a_hook_the_interface_does_not_dispatch_stays_a_finding(
        self, handlers: Path
    ) -> None:
        view = project_graph(handlers, build=True)
        rows = self._by_symbol(view)

        # Nothing routes PATCH, and no ``http.server`` handler class implements
        # do_PATCH. Clearing it would silence the class rather than the hook.
        row = rows["StatusHandler.do_PATCH"]
        assert row["classification"] == "local-contract"
        assert row["actionable"] is True
        assert row["verification"] == VERIFICATION["none"]

    def test_a_same_named_method_on_a_non_handler_stays_a_finding(
        self, handlers: Path
    ) -> None:
        view = project_graph(handlers, build=True)
        rows = self._by_symbol(view)

        # The rule reads the class statement's own base list. Classified by
        # method name instead, these two would be cleared for being spelled
        # like a hook.
        for symbol in ("NotAHandler.do_POST", "NotAHandler.log_message"):
            row = rows[symbol]
            assert row["classification"] == "local-contract", symbol
            assert row["actionable"] is True, symbol

    def test_a_class_statement_in_a_docstring_does_not_opt_the_class_in(
        self, tmp_path: Path
    ) -> None:
        # `_CLASS_BASES_RE` reads a class statement out of source. A class
        # whose *docstring* spells one was read as inheriting the interface,
        # which cleared the very methods this class of test keeps as findings.
        sneaky = tmp_path / "sneaky-repo"
        _write(
            sneaky / "src" / "sneaky.py",
            '''\
class Sneaky:
    """A class that inherits nothing.

    class Sneaky(http.server.BaseHTTPRequestHandler):
        pass
    """

    def do_POST(self):
        return 1

    def log_message(self, format, *args):
        return None
''',
        )
        _commit(sneaky)
        rows = self._by_symbol(project_graph(sneaky, build=True))

        for symbol in ("Sneaky.do_POST", "Sneaky.log_message"):
            row = rows[symbol]
            assert row["classification"] == "local-contract", symbol
            assert row["actionable"] is True, symbol

    def test_the_hooks_are_stated_with_a_reading_in_the_vocabulary(
        self, handlers: Path
    ) -> None:
        view = project_graph(handlers, build=True)

        # A reader scripts against the vocabulary, so a class of evidence that
        # clears rows is published with the reading that says what it is worth.
        summary = view["contract_summary"]
        assert summary["verifications"][VERIFICATION["runner"]]


class TestBounding:
    def test_every_view_declares_a_documented_node_cap(self) -> None:
        # ``nodes`` is capped in its own right. It used to borrow the
        # ``system_tree`` cap, which meant the node array had no cap of its own
        # in ``caps`` and no truncation entry, so the cut through it could not
        # be reported at all.
        assert set(NODE_CAPS) == {
            "system_tree",
            "nodes",
            "service_interior",
            "contracts",
            "edges",
        }
        for name, cap in NODE_CAPS.items():
            assert isinstance(cap, int) and cap > 0, f"{name} must declare a positive cap"

    def test_caps_are_published_in_the_projection(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        assert view["caps"] == dict(NODE_CAPS)

    def test_truncation_reports_shown_of_total_and_never_silently_cuts(
        self, seeded: Path
    ) -> None:
        view = project_graph(seeded, build=True)

        for name, info in view["truncation"].items():
            assert set(info) >= {"shown", "total", "truncated"}
            assert info["shown"] <= info["total"]
            assert info["truncated"] is (info["shown"] < info["total"])

    def test_small_graph_is_never_marked_truncated(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        for info in view["truncation"].values():
            assert info["truncated"] is False

    def test_a_graph_over_the_cap_is_truncated_and_says_so(self, seeded: Path) -> None:
        from agentic_pipeline import graph_view

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["contracts"] = 1
            view = project_graph(seeded, build=True)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        info = view["truncation"]["contracts"]
        assert info["truncated"] is True
        assert info["shown"] == 1
        assert info["total"] > 1


class TestDegradedCoverage:
    def test_definition_free_parser_file_is_surfaced_not_hidden(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        degraded = view["degraded"]
        assert degraded, "src/declarations.py yields no symbols and must be surfaced"
        assert any("declarations.py" in entry["file"] for entry in degraded)
        for entry in degraded:
            assert entry["reason"]

    def test_coverage_counts_agree_with_the_degraded_list(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        assert view["coverage"]["degraded"] == len(view["degraded"])
        assert view["coverage"]["files"] == len(view["files"])
        assert view["coverage"]["degraded"] >= 1

    def test_a_file_with_symbols_is_not_reported_as_degraded(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        degraded_files = {entry["file"] for entry in view["degraded"]}
        assert "src/app.py" not in degraded_files

    def test_a_stdlib_mode_snapshot_declares_itself_degraded(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        assert view["coverage"]["mode"] in {"tier-a", "stdlib"}
        if view["coverage"]["mode"] == "stdlib":
            assert view["coverage"]["degraded"] > 0


class TestZeroMatchDiscipline:
    def test_a_query_value_with_no_rows_reports_no_recorded_match(self, seeded: Path) -> None:
        from agentic_pipeline.graph_view import find_node, lookup_result

        result = lookup_result(read_snapshot(seeded, build=True), "definition", "not_a_symbol")

        assert result["match"] == "no-recorded-match"
        assert result["rows"] == []
        assert "absent from source" in result["reading"]

    def test_a_resolved_symbol_reports_the_rows_it_found(self, seeded: Path) -> None:
        from agentic_pipeline.graph_view import lookup_result

        result = lookup_result(read_snapshot(seeded, build=True), "definition", "greet")

        assert result["match"] == "recorded"
        assert result["rows"]


class TestDeterminism:
    def test_two_projections_of_the_same_snapshot_are_identical(self, seeded: Path) -> None:
        first = project_graph(seeded, build=True)
        second = project_graph(seeded, build=True)

        assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)

    def test_projection_is_json_serialisable_without_custom_encoders(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        assert json.loads(json.dumps(view, sort_keys=True)) == view

    def test_projection_carries_no_absolute_paths(self, seeded: Path) -> None:
        view = project_graph(seeded, build=True)

        assert str(seeded) not in json.dumps(view, sort_keys=True)


class TestNoSnapshotProjection:
    def test_projection_without_a_snapshot_refuses_rather_than_guessing(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "empty-repo"
        repo.mkdir()

        with pytest.raises(GraphViewError) as excinfo:
            project_graph(repo, build=False)

        assert "apipe graph build --repo" in str(excinfo.value)

    def test_a_missing_repo_is_reported_as_a_path_problem(self, tmp_path: Path) -> None:
        with pytest.raises(GraphViewError) as excinfo:
            read_snapshot(tmp_path / "does-not-exist")

        assert "does not exist" in str(excinfo.value)
