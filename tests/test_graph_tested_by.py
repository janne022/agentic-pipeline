"""TESTED_BY edges and the ``tests`` and ``untested`` queries (part of #421).

Small temp repos only, so these run with ``--noconftest``.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from agentic_pipeline.cli import main
from agentic_pipeline.graph_view import project_graph
from agentic_pipeline.impact import _is_test, impact_closure
from agentic_pipeline.repo_graph import build_graph, query_graph
from agentic_pipeline.repo_graph import extract as extraction
from agentic_pipeline.repo_graph import store as storage
from agentic_pipeline.repo_graph.featuremap import DEFAULT_MAX_BYTES
from agentic_pipeline.repo_graph.store import GraphStore
from agentic_pipeline.repo_graph.tested_by import is_test_file

CORE = """\
def run():
    return 1


def helper():
    return 2


class Box:
    def size(self):
        return 3
"""

FORMS = """\
import pkg.core
import pkg.core as m
from pkg.core import Box
from pkg.core import helper as h
from pkg import run


def test_dotted():
    pkg.core.helper()


def test_alias():
    m.helper()


def test_class():
    Box()


def test_from_alias():
    h()


def test_reexport():
    run()
"""

RELATIVE = """\
from .core import helper
from . import core


def test_rel_name():
    helper()


def test_rel_module():
    core.helper()
"""

NEGATIVE = """\
from pkg.other import run
from pkg.core import helper
import pkg.lonely


def test_other():
    run()


def test_import_only():
    assert helper is not None


def test_call_without_import():
    never_tested()
"""

TS_LIB = "export function render(): number {\n  return 1;\n}\n\nexport function other(): number {\n  return 2;\n}\n"
TS_SPEC = """\
import { render as r } from '../src/widget';
import * as w from '../src/widget';
import { missing } from '../src/nowhere';

it('named', () => {
  r();
});

it('namespace', () => {
  w.render();
});

missing();
"""


def _w(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def _repo(tmp_path: Path, name: str = "app") -> Path:
    repo = tmp_path / name
    _w(repo / "src" / "pkg" / "__init__.py", "from .core import run\n")
    _w(repo / "src" / "pkg" / "core.py", CORE)
    _w(repo / "src" / "pkg" / "other.py", "def run():\n    return 9\n")
    _w(repo / "src" / "pkg" / "lonely.py", "def never_tested():\n    return 0\n")
    _w(repo / "src" / "pkg" / "user.py", "from pkg.core import helper\n\n\ndef go():\n    return helper()\n")
    _w(repo / "src" / "pkg" / "test_local.py", RELATIVE)
    _w(repo / "tests" / "test_forms.py", FORMS)
    _w(repo / "tests" / "test_neg.py", NEGATIVE)
    return repo


@pytest.fixture(params=["duckdb", "sqlite"])
def backend(request, monkeypatch) -> str:
    if request.param == "sqlite":
        monkeypatch.setattr(storage, "duckdb_available", lambda: False)
    else:
        pytest.importorskip("duckdb")
    return request.param


def _rows(report) -> list[tuple]:
    store = GraphStore.open(report.store_path, mode="read")
    try:
        return [
            tuple(r) for r in store.connection.execute(
                "SELECT src, dst, resolved, confidence, pass_name, span_start, span_end, props_json "
                "FROM edges WHERE type = 'TESTED_BY' ORDER BY src, dst"
            ).fetchall()
        ]
    finally:
        store.close()


def _pairs(report) -> set[tuple[str, str]]:
    """(symbol, test) as ``file#path`` and ``file#test`` / ``file``."""
    def short(node_id: str) -> str:
        head, _, tail = node_id.partition("/")
        return tail

    return {(short(r[0]), short(r[1])) for r in _rows(report)}


def _line(text: str, needle: str) -> int:
    return text.splitlines().index(needle) + 1


def _snapshot(report) -> dict:
    store = GraphStore.open(report.store_path, mode="read")
    try:
        return {
            "nodes": store.all_nodes(),
            "edges": store.all_edges(),
            "tested": [
                list(r) for r in store.connection.execute(
                    "SELECT * FROM edges WHERE type = 'TESTED_BY' ORDER BY src, dst"
                ).fetchall()
            ],
        }
    finally:
        store.close()


def _assert_matches_full(repo: Path, tmp_path: Path, incremental) -> None:
    full_repo = tmp_path / "full" / repo.name
    shutil.rmtree(full_repo.parent, ignore_errors=True)
    shutil.copytree(repo, full_repo, ignore=shutil.ignore_patterns("graph"))
    full = build_graph(full_repo, incremental=False)
    a, b = _snapshot(incremental), _snapshot(full)
    assert a["tested"] == b["tested"]
    assert a["nodes"] == b["nodes"]
    # Rows that tie on every sort column (two imports of one module) have no
    # fixed order in either build, so compare them as sets of whole rows.
    rows = lambda snap: sorted(json.dumps(e, sort_keys=True) for e in snap["edges"])  # noqa: E731
    assert rows(a) == rows(b)


def _tests(report, value: str) -> dict:
    return query_graph(report.store_path, "tests", value)


def _untested(report) -> dict:
    return query_graph(report.store_path, "untested", "")


# --------------------------------------------------------------------------
# The edges
# --------------------------------------------------------------------------


class TestEdges:
    def test_each_import_form_links_the_function_to_the_test_that_calls_it(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _repo(tmp_path)
        report = build_graph(repo, incremental=False)

        pairs = _pairs(report)

        for name, holder in [
            ("helper", "test_dotted"), ("helper", "test_alias"), ("Box", "test_class"),
            ("helper", "test_from_alias"), ("run", "test_reexport"),
        ]:
            assert (f"src/pkg/core.py#{name}", f"tests/test_forms.py#{holder}") in pairs, (name, holder)

    def test_relative_imports_link(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        pairs = _pairs(report)

        assert ("src/pkg/core.py#helper", "src/pkg/test_local.py#test_rel_name") in pairs
        assert ("src/pkg/core.py#helper", "src/pkg/test_local.py#test_rel_module") in pairs

    def test_the_edge_has_the_span_of_the_call_and_its_provenance(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        row = next(
            r for r in _rows(report)
            if r[0].endswith("core.py#helper") and r[1].endswith("#test_alias")
        )

        line = _line(FORMS, "    m.helper()")
        assert (row[2], row[3], row[4]) == ("syntactic", 0.8, "tested-by-import-call")
        assert (row[5], row[6]) == (line, line)
        assert json.loads(row[7]) == {"call": "m.helper", "via": "import"}

    def test_a_name_re_exported_through_init_links_with_lower_confidence(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        row = next(r for r in _rows(report) if r[1].endswith("#test_reexport"))

        assert row[0] == "python:app/src/pkg/core.py#run"
        assert row[3] == 0.7
        assert json.loads(row[7])["via"] == "reexport"

    def test_a_call_outside_a_test_function_targets_the_test_file(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _repo(tmp_path)
        _w(repo / "tests" / "test_top.py", "from pkg.core import helper\n\nhelper()\n")
        report = build_graph(repo, incremental=False)

        assert ("src/pkg/core.py#helper", "tests/test_top.py") in _pairs(report)

    def test_same_name_in_an_unrelated_module_gives_no_edge(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        pairs = _pairs(report)

        assert ("src/pkg/other.py#run", "tests/test_neg.py#test_other") in pairs
        assert not [p for p in pairs if p[0] == "src/pkg/core.py#run" and "test_neg" in p[1]]

    def test_an_import_without_a_call_and_a_call_without_an_import_give_no_edge(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        pairs = _pairs(report)

        assert not [p for p in pairs if "test_neg" in p[1] and p[0].endswith("#helper")]
        assert not [p for p in pairs if p[0].endswith("lonely.py#never_tested")]
        assert not [p for p in pairs if p[0].endswith("#never_tested")]

    def test_only_test_files_link_and_methods_do_not(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        sources = {s for s, _ in _pairs(report)}

        assert not [s for s in sources if "user.py" in s]
        assert not [s for s in sources if s.endswith("#Box.size")]
        assert all(not t.startswith("src/pkg/user.py") for _, t in _pairs(report))

    def test_typescript_named_and_namespace_imports(self, tmp_path: Path, backend: str) -> None:
        repo = tmp_path / "web"
        _w(repo / "src" / "widget.ts", TS_LIB)
        _w(repo / "tests" / "widget.spec.ts", TS_SPEC)
        report = build_graph(repo, incremental=False)

        rows = _rows(report)

        assert [(r[0], r[1]) for r in rows] == [
            ("typescript:web/src/widget.ts#render", "file:web/tests/widget.spec.ts")
        ]
        # first call of the two (the named import), span of the call
        assert rows[0][5] == _line(TS_SPEC, "  r();")

    def test_a_module_in_a_directory_named_like_the_test_dir_is_found_by_its_own_path(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = tmp_path / "side"
        _w(repo / "tests" / "support.py", "def util():\n    return 1\n")
        _w(repo / "tests" / "test_x.py", "from support import util\n\n\ndef test_x():\n    util()\n")
        report = build_graph(repo, incremental=False)

        # the helper is itself a test-directory file: it is not code under test
        assert _pairs(report) == set()


class TestStoringTheRows:
    ODD = "a'b \"c\" \\ ; -- ü 😀 %s ?"

    def test_values_with_quotes_and_symbols_round_trip(self, tmp_path: Path, backend: str) -> None:
        from agentic_pipeline.repo_graph.ir import EdgeRecord

        path = tmp_path / ("x.sqlite3" if backend == "sqlite" else "x.duckdb")
        store = GraphStore.open(path, mode="write")
        try:
            store._create_schema()
            edges = [
                EdgeRecord(f"{self.ODD}{i}", self.ODD, "TESTED_BY", "syntactic", 0.8,
                           "tested-by-import-call", i, i, {"call": self.ODD})
                for i in range(1200)
            ]
            store._replace_tested_by(edges)
            store._replace_tested_by(edges[:1100])
            rows = store.connection.execute(
                "SELECT src, dst, confidence, span_start, props_json FROM edges "
                "WHERE type = 'TESTED_BY' ORDER BY span_start"
            ).fetchall()
        finally:
            store.close()

        assert len(rows) == 1100
        assert rows[5][0] == f"{self.ODD}5" and rows[5][1] == self.ODD
        assert rows[5][2] == 0.8 and rows[5][3] == 5
        assert json.loads(rows[5][4]) == {"call": self.ODD}

    def test_a_path_with_a_quote_links(self, tmp_path: Path, backend: str) -> None:
        repo = _repo(tmp_path)
        _w(repo / "tests" / "test_it's.py", "from pkg.core import helper\n\nhelper()\n")

        report = build_graph(repo, incremental=False)

        assert ("src/pkg/core.py#helper", "tests/test_it's.py") in _pairs(report)

    def test_a_value_with_a_nul_is_left_out_not_stored(self, tmp_path: Path, backend: str) -> None:
        from agentic_pipeline.repo_graph.ir import EdgeRecord

        path = tmp_path / ("x.sqlite3" if backend == "sqlite" else "x.duckdb")
        store = GraphStore.open(path, mode="write")
        try:
            store._create_schema()
            store._replace_tested_by([
                EdgeRecord("a\x00b", "c", "TESTED_BY", "syntactic", 0.8, "p", 1, 1, {}),
                EdgeRecord("ok", "c", "TESTED_BY", "syntactic", 0.8, "p", 1, 1, {}),
            ])
            rows = store.connection.execute(
                "SELECT src FROM edges WHERE type = 'TESTED_BY'"
            ).fetchall()
        finally:
            store.close()

        assert rows == [("ok",)]


class TestOneDefinitionOfATestFile:
    @pytest.mark.parametrize(
        "path, expected",
        [
            ("tests/test_a.py", True),
            ("pkg/test_a.py", True),
            ("pkg/tests/helpers.py", True),
            ("src/a.py", False),
            ("src/contests.py", False),
            ("web/a.test.ts", False),
        ],
    )
    def test_the_rule_impact_always_used(self, path: str, expected: bool) -> None:
        assert is_test_file(path) is expected
        assert _is_test(path) is expected


# --------------------------------------------------------------------------
# Incremental builds equal a full rebuild
# --------------------------------------------------------------------------


def _remove(repo: Path, relative: str) -> None:
    (repo / relative).unlink()


def _rename(repo: Path, old: str, new: str) -> None:
    (repo / new).parent.mkdir(parents=True, exist_ok=True)
    (repo / old).rename(repo / new)


CASES = {
    "code file edited": lambda r: _w(r / "src/pkg/core.py", CORE.replace("def helper", "def helper2")),
    "code file renamed": lambda r: _rename(r, "src/pkg/core.py", "src/pkg/core2.py"),
    "code file deleted": lambda r: _remove(r, "src/pkg/core.py"),
    "test file edited": lambda r: _w(r / "tests/test_forms.py", FORMS.replace("    h()\n", "    pass\n")),
    "test file renamed": lambda r: _rename(r, "tests/test_forms.py", "tests/test_forms_new.py"),
    "test file deleted": lambda r: _remove(r, "tests/test_forms.py"),
    "init edited": lambda r: _w(r / "src/pkg/__init__.py", "from .other import run\n"),
    "init deleted": lambda r: _remove(r, "src/pkg/__init__.py"),
    "init emptied": lambda r: _w(r / "src/pkg/__init__.py", ""),
    "unrelated file added": lambda r: _w(r / "src/pkg/new.py", "def fresh():\n    return 1\n"),
    "test file gains a link": lambda r: _w(
        r / "tests/test_neg.py", NEGATIVE.replace("    assert helper is not None\n", "    helper()\n")
    ),
}


class TestIncrementalEqualsFull:
    @pytest.mark.parametrize("case", sorted(CASES))
    def test_after_the_change(self, tmp_path: Path, backend: str, case: str) -> None:
        repo = _repo(tmp_path)
        build_graph(repo, incremental=False)

        CASES[case](repo)
        report = build_graph(repo)

        _assert_matches_full(repo, tmp_path, report)

    def test_the_changes_really_change_the_edges(self, tmp_path: Path, backend: str) -> None:
        repo = _repo(tmp_path)
        before = _pairs(build_graph(repo, incremental=False))
        CASES["init edited"](repo)
        after = _pairs(build_graph(repo))
        # run() in test_forms now reaches other.run, not core.run
        assert before != after
        assert ("src/pkg/other.py#run", "tests/test_forms.py#test_reexport") in after
        assert ("src/pkg/core.py#run", "tests/test_forms.py#test_reexport") not in after

    def test_two_changes_in_a_row_and_back(self, tmp_path: Path, backend: str) -> None:
        repo = _repo(tmp_path)
        first = build_graph(repo, incremental=False)
        start = _snapshot(first)["tested"]

        CASES["code file deleted"](repo)
        build_graph(repo)
        _w(repo / "src/pkg/core.py", CORE)
        report = build_graph(repo)

        assert _snapshot(report)["tested"] == start

    def test_facts_stored_without_bindings_are_parsed_again(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _repo(tmp_path)
        report = build_graph(repo, incremental=False)
        start = _snapshot(report)["tested"]
        state = storage._state_path(report.store_path)
        data = json.loads(state.read_text(encoding="utf-8"))
        for facts in data["files"].values():
            facts.pop("bindings", None)
        state.write_text(json.dumps(data), encoding="utf-8")

        again = build_graph(repo)

        assert _snapshot(again)["tested"] == start
        assert again.files_indexed >= 1

    def test_an_unchanged_build_writes_nothing(self, tmp_path: Path, backend: str) -> None:
        repo = _repo(tmp_path)
        build_graph(repo, incremental=False)
        again = build_graph(repo)
        assert again.files_indexed == 0
        assert len(_rows(again)) == len(_snapshot(again)["tested"]) > 0


# --------------------------------------------------------------------------
# The queries
# --------------------------------------------------------------------------


class TestTestsQuery:
    def test_by_name_with_spans_and_provenance(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        result = _tests(report, "helper")

        assert result["match"] == "exact"
        (symbol,) = result["symbols"]
        assert symbol["id"] == "python:app/src/pkg/core.py#helper"
        assert symbol["span"] == [5, 6]
        names = {t["name"]: t for t in symbol["tests"]}
        assert {"test_dotted", "test_alias", "test_from_alias", "test_rel_name",
                "test_rel_module"} <= set(names)
        one = names["test_alias"]
        line = _line(FORMS, "    m.helper()")
        assert one["file"] == "tests/test_forms.py"
        assert one["edge"]["span"] == [line, line]
        assert one["edge"]["resolved"] == "syntactic"
        assert one["edge"]["pass_name"] == "tested-by-import-call"
        assert result["omitted"] == {"rows": 0, "bytes": 0}
        assert "missing edge is not proof" in result["caveat"]

    def test_by_node_id(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        result = _tests(report, "python:app/src/pkg/core.py#Box")

        (symbol,) = result["symbols"]
        assert [t["name"] for t in symbol["tests"]] == ["test_class"]

    def test_one_entry_per_symbol_sharing_the_name(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        result = _tests(report, "run")

        by_file = {s["file"]: [t["name"] for t in s["tests"]] for s in result["symbols"]}
        assert by_file["src/pkg/core.py"] == ["test_reexport"]
        assert by_file["src/pkg/other.py"] == ["test_other"]

    def test_a_symbol_without_tests_and_an_unknown_name(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        assert _tests(report, "never_tested")["symbols"][0]["tests"] == []
        none = _tests(report, "nothing_here")
        assert none["symbols"] == [] and none["match"] == "none"

    def test_a_test_node_does_not_show_the_link_in_neighbors(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        code = query_graph(report.store_path, "neighbors", "python:app/src/pkg/core.py#helper")
        test = query_graph(report.store_path, "neighbors", "python:app/tests/test_forms.py#test_alias")

        assert [e for e in code if e["type"] == "TESTED_BY"]
        assert not [e for e in test if e["type"] == "TESTED_BY"]

    def test_the_cli_prints_both_queries(self, tmp_path: Path, backend: str, capsys) -> None:
        repo = _repo(tmp_path)
        build_graph(repo, incremental=False)

        assert main(["graph", "query", "--repo", str(repo), "tests", "Box"]) == 0
        printed = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert printed["symbols"][0]["tests"][0]["name"] == "test_class"
        assert main(["graph", "query", "--repo", str(repo), "untested"]) == 0
        printed = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert "symbols" in printed


class TestUntestedQuery:
    def test_lists_the_function_without_a_test_not_the_one_with(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        result = _untested(report)

        ids = [s["id"] for s in result["symbols"]]
        assert "python:app/src/pkg/lonely.py#never_tested" in ids
        assert "python:app/src/pkg/core.py#helper" not in ids
        assert "python:app/src/pkg/core.py#Box" not in ids
        # a method, and anything in a test file, is not listed
        assert "python:app/src/pkg/core.py#Box.size" not in ids
        assert not [i for i in ids if "/tests/" in i or "test_local" in i]
        assert "missing edge is not proof" in result["caveat"]
        assert result["total"] == len(ids)

    def test_the_order_is_fixed(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_repo(tmp_path), incremental=False)

        ids = [s["id"] for s in _untested(report)["symbols"]]

        keyed = [(s["file"], s["span"][0], s["id"]) for s in _untested(report)["symbols"]]
        assert keyed == sorted(keyed)
        assert ids == [s["id"] for s in _untested(report)["symbols"]]

    def test_a_large_fixture_stays_within_the_byte_bound_and_reports_omissions(
        self, tmp_path: Path, backend: str, capsys
    ) -> None:
        repo = tmp_path / "big"
        _w(repo / "src" / "many.py", "".join(f"def f{i}():\n    return {i}\n\n\n" for i in range(900)))
        report = build_graph(repo, incremental=False)
        assert main(["graph", "query", "--repo", str(repo), "untested"]) == 0
        line = capsys.readouterr().out.strip().splitlines()[-1]

        result = json.loads(line)

        assert len(line.encode("utf-8")) <= DEFAULT_MAX_BYTES
        kept = len(result["symbols"])
        assert result["total"] == 900 and 0 < kept < 900
        assert result["omitted"]["rows"] == 900 - kept
        assert result["omitted"]["by_list"] == {"symbols": 900 - kept}
        assert result["omitted"]["bytes"] > 0
        assert [s["name"] for s in result["symbols"]] == [f"f{i}" for i in range(kept)]
        assert report.files_indexed >= 1

    def test_long_and_non_ascii_names_stay_within_the_bound(
        self, tmp_path: Path, backend: str, capsys
    ) -> None:
        repo = tmp_path / "odd"
        long = "n" * 700  # a display string over 512 bytes, an id under 1024
        text = f"def {long}():\n    return 1\n\n\ndef größe_é():\n    return 2\n\n\n"
        text += "".join(f"def {'ü' * 40}{i}():\n    return {i}\n\n\n" for i in range(300))
        _w(repo / "src" / "odd.py", text)
        build_graph(repo, incremental=False)

        assert main(["graph", "query", "--repo", str(repo), "untested"]) == 0
        line = capsys.readouterr().out.strip().splitlines()[-1]

        result = json.loads(line)
        assert len(line.encode("utf-8")) <= DEFAULT_MAX_BYTES
        shown = [s for s in result["symbols"] if s["name"].startswith("nnn")]
        assert shown and "shortened" in shown[0]["name"]
        assert result["omitted"]["strings_shortened"] >= 1

    @pytest.mark.parametrize("arg", ["x" * 100_000, "\ud800b", "😀", "ü" * 5000, "n" * 3000])
    def test_odd_query_arguments_print_valid_json_within_the_bound(
        self, tmp_path: Path, backend: str, capsys, arg: str
    ) -> None:
        repo = _repo(tmp_path)
        _w(repo / "src" / "odd.py", f"def {'n' * 3000}():\n    return 1\n")
        build_graph(repo, incremental=False)

        assert main(["graph", "query", "--repo", str(repo), "tests", arg]) == 0
        line = capsys.readouterr().out.strip().splitlines()[-1]

        result = json.loads(line)
        assert len(line.encode("utf-8")) <= DEFAULT_MAX_BYTES
        assert result["symbols"] == [] or result["symbols"][0]["name"]

    def test_a_long_name_that_matches_is_shortened_and_the_bound_holds(
        self, tmp_path: Path, backend: str, capsys
    ) -> None:
        repo = _repo(tmp_path)
        long = "n" * 3000
        _w(repo / "src" / "odd.py", f"def {long}():\n    return 1\n")
        _w(repo / "tests" / "test_odd.py", f"from odd import {long}\n\n\ndef test_it():\n    {long}()\n")
        build_graph(repo, incremental=False)

        assert main(["graph", "query", "--repo", str(repo), "tests", long]) == 0
        line = capsys.readouterr().out.strip().splitlines()[-1]

        result = json.loads(line)
        assert len(line.encode("utf-8")) <= DEFAULT_MAX_BYTES
        assert result["query"].endswith("more characters]")
        # the id is longer than a key may be, so the row is left out whole
        assert result["symbols"] == []
        assert result["omitted"]["by_list"] == {"symbols": 1, "tests": 1}

    def test_a_long_name_under_the_key_limit_is_shortened_and_counted(
        self, tmp_path: Path, backend: str, capsys
    ) -> None:
        repo = _repo(tmp_path)
        long = "n" * 700
        _w(repo / "src" / "odd.py", f"def {long}():\n    return 1\n")
        _w(repo / "tests" / "test_odd.py", f"from odd import {long}\n\n\ndef test_it():\n    {long}()\n")
        build_graph(repo, incremental=False)

        assert main(["graph", "query", "--repo", str(repo), "tests", long]) == 0
        line = capsys.readouterr().out.strip().splitlines()[-1]

        result = json.loads(line)
        assert len(line.encode("utf-8")) <= DEFAULT_MAX_BYTES
        (symbol,) = result["symbols"]
        assert "shortened" in symbol["name"] and symbol["tests"][0]["name"] == "test_it"
        assert result["omitted"]["strings_shortened"] >= 2

    def test_many_tests_for_one_symbol_are_cut_whole_and_counted(
        self, tmp_path: Path, backend: str, capsys
    ) -> None:
        repo = _repo(tmp_path)
        body = "from pkg.core import helper\n\n\n" + "".join(
            f"def test_case_{i}_{'x' * 40}():\n    helper()\n\n\n" for i in range(400)
        )
        _w(repo / "tests" / "test_many.py", body)
        build_graph(repo, incremental=False)

        assert main(["graph", "query", "--repo", str(repo), "tests", "helper"]) == 0
        line = capsys.readouterr().out.strip().splitlines()[-1]

        result = json.loads(line)
        assert len(line.encode("utf-8")) <= DEFAULT_MAX_BYTES
        kept = len(result["symbols"][0]["tests"])
        assert 0 < kept < 405
        assert result["omitted"]["by_list"] == {"tests": 405 - kept}


class TestWithoutTreeSitter:
    def test_nothing_links_and_the_queries_say_so(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(extraction, "tier_a_available", lambda: False)
        repo = _repo(tmp_path)

        report = build_graph(repo, incremental=False)

        assert _rows(report) == []
        for result in (_untested(report), _tests(report, "helper")):
            assert result["symbols"] == []
            assert "without tree-sitter" in result["note"]
            assert "not mean" in result["note"]


# --------------------------------------------------------------------------
# What the new edges must not change
# --------------------------------------------------------------------------


def _git_commit_all(repo: Path) -> None:
    if not (repo / ".git").exists():
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "c"],
        cwd=repo, check=True,
    )


def _without_links(report) -> None:
    store = GraphStore.open(report.store_path, mode="write")
    try:
        store.connection.execute("DELETE FROM edges WHERE type = 'TESTED_BY'")
        store.connection.commit()
    finally:
        store.close()


class TestConsumersAreUnchanged:
    def test_orphans_impact_the_view_and_counts_are_the_same_without_the_pass(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _repo(tmp_path)
        _w(repo / "docs" / "stray.md", "Isolated notes.\n")
        _git_commit_all(repo)
        _w(repo / "src" / "pkg" / "extra.py", "def extra():\n    return 1\n")
        _git_commit_all(repo)
        report = build_graph(repo, incremental=False)
        assert _rows(report)

        def observe() -> dict:
            store = GraphStore.open(report.store_path, mode="read")
            try:
                facts = store.all_facts()
                counts = store.connection.execute(
                    "SELECT COUNT(*) FROM edges WHERE type <> 'TESTED_BY'"
                ).fetchone()[0]
            finally:
                store.close()
            view = project_graph(repo)
            return {
                "orphans": query_graph(report.store_path, "orphans", ""),
                "impact": [
                    impact_closure(repo, [p])
                    for p in ("src/pkg/core.py", "src/pkg/other.py", "tests/test_forms.py")
                ],
                "view": view,
                "facts": facts,
                "count": counts,
                "references": query_graph(report.store_path, "references", "helper"),
                "test_neighbors": query_graph(
                    report.store_path, "neighbors", "file:app/tests/test_forms.py"
                ),
            }

        with_links = observe()
        _without_links(report)
        without = observe()

        assert with_links["orphans"]
        assert with_links == without

    def test_every_test_file_stays_as_orphaned_as_before(self, tmp_path: Path, backend: str) -> None:
        repo = _repo(tmp_path)
        _git_commit_all(repo)
        _w(repo / "tests" / "test_lone.py", "def test_lone():\n    assert True\n")
        _git_commit_all(repo)
        report = build_graph(repo, incremental=False)

        paths = [row["path"] for row in query_graph(report.store_path, "orphans", "")]

        assert "tests/test_lone.py" in paths
