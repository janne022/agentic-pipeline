"""Step definitions in the repository graph (part of #421).

Three layers: the matcher on plain data (no build), the gherkin reader, and
small temp repos built with both store backends. Everything here works with
``--noconftest``.
"""

from __future__ import annotations

import json
from pathlib import Path
import random
import shutil
import time

import pytest

from agentic_pipeline.repo_graph import build_graph, query_graph
from agentic_pipeline.repo_graph import extract as extraction
from agentic_pipeline.repo_graph import store as storage
from agentic_pipeline.repo_graph.gherkin import parse_feature
from agentic_pipeline.repo_graph.orphans import inbound_references
from agentic_pipeline.repo_graph.store import GraphStore
from agentic_pipeline.repo_graph.stepmatch import (
    BEHAVE,
    CUCUMBER,
    PYTEST_BDD,
    Matcher,
    StepDef,
    compile_pattern,
    effective_keywords,
    match_scenario,
    regex_problem,
)

# --------------------------------------------------------------------------
# The matcher, on plain data
# --------------------------------------------------------------------------


def _expr(text: str, step: str) -> bool:
    compiled = compile_pattern(CUCUMBER, "expression", text)
    assert compiled.evaluated, compiled.reason
    return compiled.matches(step)


class TestPatternForms:
    def test_plain_text_is_exact(self) -> None:
        assert _expr("I am here", "I am here")
        assert not _expr("I am here", "I am here too")
        assert not _expr("I am here", "i am here")

    def test_cucumber_parameters(self) -> None:
        assert _expr("I have {int} cukes", "I have -3 cukes")
        assert not _expr("I have {int} cukes", "I have x cukes")
        assert _expr("price {float}", "price 3.5")
        assert _expr("a {word} b", "a hello b")
        assert not _expr("a {word} b", "a two words b")
        assert _expr("say {string}", 'say "hi there"')
        assert _expr("say {string}", "say 'hi'")
        assert not _expr("say {string}", "say hi")
        assert _expr("anything {}", "anything at all")

    def test_optional_text_and_alternation(self) -> None:
        assert _expr("I have {int} cuke(s)", "I have 1 cuke")
        assert _expr("I have {int} cuke(s)", "I have 2 cukes")
        assert _expr("I eat/drink it", "I eat it")
        assert _expr("I eat/drink it", "I drink it")
        assert not _expr("I eat/drink it", "I sleep it")

    def test_escapes_in_expressions(self) -> None:
        assert _expr(r"cost \(net\)", "cost (net)")
        assert _expr(r"a\/b", "a/b")

    def test_custom_parameter_type_is_not_evaluated_with_the_reason(self) -> None:
        compiled = compile_pattern(CUCUMBER, "expression", "I am {color}")
        assert not compiled.evaluated
        assert "custom parameter type {color}" in compiled.reason

    def test_parse_and_cfparse_fields(self) -> None:
        for kind in ("parse", "cfparse"):
            compiled = compile_pattern(PYTEST_BDD, kind, "I have {n:d} {what}")
            assert compiled.evaluated
            assert compiled.matches("I have 3 cukes")
            assert compiled.matches("i HAVE 3 Cukes"), "parse ignores case"
            assert not compiled.matches("I have x cukes")
        assert compile_pattern(PYTEST_BDD, "parse", "{{literal}} {a:w}").matches("{literal} abc")

    def test_parse_format_outside_the_simple_fields_is_not_evaluated(self) -> None:
        for text in ("{n:Color}", "{n:3d}", "{n:Number+}", "{a}{b}"):
            assert not compile_pattern(PYTEST_BDD, "cfparse", text).evaluated, text

    def test_pytest_bdd_string_is_exact_and_case_sensitive(self) -> None:
        compiled = compile_pattern(PYTEST_BDD, "literal", "I have {n}")
        assert compiled.matches("I have {n}")
        assert not compiled.matches("I have 3")

    def test_regular_expressions(self) -> None:
        js = compile_pattern(CUCUMBER, "regex", r"I eat (\d+) of them")
        assert js.matches("then I eat 3 of them today"), "Cucumber.js does not anchor"
        assert not js.matches("I eat x of them")
        anchored = compile_pattern(CUCUMBER, "regex", r"^I eat (\d+)$")
        assert anchored.matches("I eat 3") and not anchored.matches("so I eat 3")
        py = compile_pattern(PYTEST_BDD, "regex", r"I eat (?P<n>\d+)")
        assert py.matches("I eat 3") and not py.matches("so I eat 3"), "pytest-bdd matches the whole text"
        assert compile_pattern(CUCUMBER, "regex", r"^hello$", "i").matches("HELLO")

    def test_flags_and_syntax_python_reads_differently_are_not_evaluated(self) -> None:
        assert not compile_pattern(CUCUMBER, "regex", "a", "g").evaluated
        assert not compile_pattern(CUCUMBER, "regex", "a", "u").evaluated
        assert not compile_pattern(CUCUMBER, "regex", r"(?<n>a)").evaluated
        assert not compile_pattern(CUCUMBER, "regex", r"\p{L}+").evaluated
        assert not compile_pattern(CUCUMBER, "regex", r"(").evaluated
        assert not compile_pattern(PYTEST_BDD, "regex", "a", "i").evaluated
        assert not compile_pattern(BEHAVE, "regex", "a").evaluated

    def test_a_pattern_the_extractor_could_not_read_keeps_its_reason(self) -> None:
        compiled = compile_pattern(CUCUMBER, "unknown", None, "", "computed pattern (identifier)")
        assert compiled.reason == "computed pattern (identifier)"


class TestSlowPatterns:
    SLOW = [
        (r"^(a+)+$", "a" * 40 + "!"),
        (r"^(a|a)*$", "a" * 40 + "!"),
        (r"^(a|aa)+$", "a" * 40 + "!"),
        (r"^(\w+\s?)*$", "word " * 8 + "!"),
        (r"^(.*)*x$", "a" * 60),
        (r"^(a*)*$", "a" * 40 + "!"),
        (r"(x+x+)+y", "x" * 40),
        (r"^\d+\d+\d+\d+$", "1" * 60 + "x"),
        (r"(a?){50}a{50}", "a" * 50),
        (r"(?=(a+)+b)a", "a" * 40),
        (r"^(a+)\1$", "a" * 40 + "!"),
    ]

    @pytest.mark.parametrize("pattern,text", SLOW)
    def test_known_slow_patterns_are_not_evaluated_and_cost_nothing(
        self, pattern: str, text: str
    ) -> None:
        started = time.perf_counter()
        for flavor in (CUCUMBER, PYTEST_BDD):
            compiled = compile_pattern(flavor, "regex", pattern)
            assert not compiled.evaluated, (flavor, pattern)
            result = Matcher(
                [StepDef("d", flavor, None, "regex", pattern)]
            ).match(None, text)
            assert result.status == "unknown"
        # Far above the cost of what is done here; a slow pattern would take hours.
        assert time.perf_counter() - started < 2.0

    def test_harmless_patterns_stay_evaluated(self) -> None:
        for pattern in (r"^I have (\d+) cukes$", r"^(?:a|b) and (\w+)$", r"(x+)y", r"^a{2,5}b?$"):
            assert regex_problem(pattern, js=True) is None, pattern

    def test_long_patterns_and_long_step_text_are_limited(self) -> None:
        assert "longer" in regex_problem("a" * 400, js=False)
        assert not compile_pattern(CUCUMBER, "expression", "x" * 400).evaluated
        matcher = Matcher([StepDef("d", CUCUMBER, None, "expression", "short")])
        assert matcher.match(None, "y" * 500).status == "unknown"

    def test_the_slow_text_would_in_fact_be_slow(self) -> None:
        """Documents why the check exists: the same pattern is exponential in `re`."""
        import re

        started = time.perf_counter()
        assert re.fullmatch(r"(a+)+$", "a" * 20 + "!") is None
        # No assertion on the time: it is the reason, not the result.
        assert time.perf_counter() - started >= 0


class TestMatching:
    @staticmethod
    def _matcher(*defs: tuple[str, str, str | None, str, str]) -> Matcher:
        return Matcher([StepDef(i, f, k, kind, v) for i, f, k, kind, v in defs])

    def test_keyword_does_not_matter_in_cucumber(self) -> None:
        matcher = self._matcher(("d", CUCUMBER, None, "expression", "x"))
        for keyword in ("given", "when", "then"):
            assert matcher.match(keyword, "x").status == "matched"

    def test_keyword_matters_in_pytest_bdd_and_behave(self) -> None:
        matcher = self._matcher(
            ("g", PYTEST_BDD, "given", "literal", "x"),
            ("w", BEHAVE, "when", "parse", "x"),
            ("s", BEHAVE, None, "parse", "y"),
        )
        assert [d.id for d in matcher.match("given", "x").definitions] == ["g"]
        assert [d.id for d in matcher.match("when", "x").definitions] == ["w"]
        assert matcher.match("then", "x").status == "unmatched"
        assert matcher.match("then", "y").status == "matched", "behave step ignores the keyword"

    def test_and_and_but_take_the_keyword_before_them_and_star_has_none(self) -> None:
        assert effective_keywords(["Given", "And", "When", "But", "*", "Then", "And"]) == [
            "given", "given", "when", "when", None, "then", "then",
        ]
        assert effective_keywords(["And", "Given"]) == [None, "given"]

    def test_a_leading_and_is_unknown_when_only_a_keyed_definition_matches(self) -> None:
        matcher = self._matcher(("g", PYTEST_BDD, "given", "literal", "x"))
        result = matcher.match(None, "x")
        assert result.status == "unknown" and "leading" in result.reason

    def test_matched_ambiguous_unmatched_unknown(self) -> None:
        matcher = self._matcher(
            ("a", CUCUMBER, None, "expression", "same"),
            ("b", CUCUMBER, None, "regex", "^same$"),
            ("c", CUCUMBER, None, "expression", "only {int}"),
            ("u", CUCUMBER, None, "expression", "custom {thing}"),
        )
        assert matcher.match("given", "only 3").status == "matched"
        ambiguous = matcher.match("given", "same")
        assert ambiguous.status == "ambiguous"
        assert [d.id for d in ambiguous.definitions] == ["a", "b"]
        unknown = matcher.match("given", "something else")
        assert unknown.status == "unknown"
        assert [d.id for d in unknown.definitions] == ["u"]
        assert Matcher([StepDef("x", CUCUMBER, None, "expression", "a")]).match(
            "given", "b"
        ).status == "unmatched"

    def test_a_definition_that_was_not_evaluated_never_hides_a_match(self) -> None:
        matcher = self._matcher(
            ("a", CUCUMBER, None, "expression", "x"),
            ("u", CUCUMBER, None, "expression", "{thing} y"),
        )
        assert matcher.match("given", "x").status == "matched"

    def test_a_keyed_unevaluated_definition_of_another_keyword_cannot_match(self) -> None:
        matcher = Matcher([StepDef("u", PYTEST_BDD, "given", "unknown", None, "", "computed")])
        assert matcher.match("when", "x").status == "unmatched"
        assert matcher.match("given", "x").status == "unknown"


def _steps(*items: tuple[str, str, int]) -> list[dict]:
    return [{"keyword": k, "text": t, "line": n} for k, t, n in items]


class TestScenarioMatching:
    def test_background_steps_are_matched_for_the_scenario(self) -> None:
        matcher = Matcher([
            StepDef("bg", CUCUMBER, None, "expression", "setup"),
            StepDef("s", CUCUMBER, None, "expression", "act"),
        ])
        linked, problems = match_scenario(
            matcher, _steps(("Given", "setup", 3)), _steps(("When", "act", 7))
        )
        assert {k: v.lines for k, v in linked.items()} == {"bg": [3], "s": [7]}
        assert problems == []

    def test_outline_steps_are_matched_per_example_row(self) -> None:
        matcher = Matcher([
            StepDef("one", CUCUMBER, None, "expression", "I eat 1"),
            StepDef("two", CUCUMBER, None, "expression", "I eat 2"),
        ])
        examples = [{"header": ["n"], "rows": [["1"], ["2"], ["3"]], "truncated": False}]
        linked, problems = match_scenario(
            matcher, [], _steps(("When", "I eat <n>", 5)), examples
        )
        assert sorted(linked) == ["one", "two"]
        assert [(p["line"], p["status"]) for p in problems] == [(5, "unmatched")]

    def test_rows_beyond_the_limit_make_a_parameterised_step_unknown_not_matched(self) -> None:
        matcher = Matcher([StepDef("one", CUCUMBER, None, "expression", "I eat {int}")])
        examples = [{"header": ["n"], "rows": [["1"]], "truncated": True}]
        linked, problems = match_scenario(matcher, [], _steps(("When", "I eat <n>", 5)), examples)
        assert sorted(linked) == ["one"]
        assert [p["status"] for p in problems] == ["unknown"]

    def test_an_outline_without_rows_is_matched_as_written(self) -> None:
        matcher = Matcher([StepDef("d", CUCUMBER, None, "expression", "I eat <n>")])
        linked, _ = match_scenario(matcher, [], _steps(("When", "I eat <n>", 5)), [])
        assert sorted(linked) == ["d"]


# --------------------------------------------------------------------------
# The Gherkin reader
# --------------------------------------------------------------------------

RULES = """\
Feature: Rules
  Background:
    Given feature background

  Scenario: top level
    When top

  Rule: first
    Background:
      Given rule background

    Scenario Outline: in rule
      When <a> and <b>
        | a | b |
        | data table | row |
      Then doc
        \"\"\"
        Given not a step
        \"\"\"

      Examples: one
        | a | b |
        | 1 | 2 |
        | 3 | x \\| y |

      Examples: two
        | a | b |
        | 5 | 6 |

  Rule: second
    Scenario: elsewhere
      Then plain
"""


class TestGherkin:
    def test_background_of_the_feature_and_of_the_rule_belong_to_their_scenarios(self) -> None:
        feature = parse_feature(RULES)
        by_name = {s.name: s for s in feature.scenarios}

        assert [s.text for s in by_name["top level"].background] == ["feature background"]
        assert [s.text for s in by_name["in rule"].background] == [
            "feature background", "rule background",
        ]
        assert [s.text for s in by_name["elsewhere"].background] == ["feature background"]

    def test_data_table_and_doc_string_lines_are_not_steps(self) -> None:
        scenario = next(s for s in parse_feature(RULES).scenarios if s.name == "in rule")

        assert [(s.keyword, s.text) for s in scenario.steps] == [
            ("When", "<a> and <b>"), ("Then", "doc"),
        ]

    def test_example_tables_keep_header_and_rows(self) -> None:
        scenario = next(s for s in parse_feature(RULES).scenarios if s.name == "in rule")

        assert [(t.header, t.rows) for t in scenario.examples] == [
            (("a", "b"), (("1", "2"), ("3", "x | y"))),
            (("a", "b"), (("5", "6"),)),
        ]

    def test_example_rows_are_limited(self) -> None:
        rows = "\n".join(f"      | {i} |" for i in range(250))
        text = f"Feature: F\n  Scenario Outline: o\n    When <n>\n    Examples:\n      | n |\n{rows}\n"
        scenario = parse_feature(text).scenarios[0]

        assert len(scenario.examples[0].rows) == 100
        assert scenario.examples[0].truncated


# --------------------------------------------------------------------------
# Small repositories
# --------------------------------------------------------------------------

LIB_TS = """\
export function cook(n: number): number {
  return n;
}

export function plate(): string {
  return 'plate';
}

export function untouched(): number {
  return 0;
}
"""

STEPS_TS = """\
import { Given as G, When, Then, defineStep } from '@cucumber/cucumber';
import * as cucumber from '@cucumber/cucumber';
import { cook, plate } from '../../src/lib';

G('I have {int} cukes', async function (n: number) {
  cook(n);
});

When(/^I eat (\\d+)$/, () => {
  plate();
});

Then('it works', function () {});
Then('twice', () => {});
Then('twice', () => {});
defineStep('anything goes', () => {});
cucumber.Given('namespaced', () => {});
When(`template`, () => {});
When('a' + 'b', () => {});
When('custom {color}', () => {});
"""

FEATURE = """\
Feature: Cukes
  Background:
    Given I have 5 cukes

  Scenario: first
    When I eat 3
    Then it works
    And nothing like this
    Then twice

  Scenario: second
    When I eat 4
    Then it works
"""


def _w(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    return path


def _cucumber_repo(tmp_path: Path, name: str = "app") -> Path:
    repo = tmp_path / name
    _w(repo / "src" / "lib.ts", LIB_TS)
    _w(repo / "features" / "support" / "steps.ts", STEPS_TS)
    _w(repo / "features" / "cukes.feature", FEATURE)
    return repo


@pytest.fixture(params=["duckdb", "sqlite"])
def backend(request, monkeypatch) -> str:
    if request.param == "sqlite":
        monkeypatch.setattr(storage, "duckdb_available", lambda: False)
    else:
        pytest.importorskip("duckdb")
    return request.param


@pytest.fixture(autouse=True)
def _tree_sitter() -> None:
    if not extraction.tier_a_available():
        pytest.skip("tree-sitter is not installed")


def _fm(report, name: str = "Cukes") -> dict:
    return query_graph(report.store_path, "feature-map", name)["features"][0]


def _scenario(entry: dict, name: str) -> dict:
    return next(s for s in entry["scenarios"] if s["name"] == name)


def _patterns(scenario: dict) -> list[str]:
    return [d["name"] for d in scenario["step_definitions"]]


def _edges(report, edge_type: str) -> list[tuple]:
    store = GraphStore.open(report.store_path, mode="read")
    try:
        return [
            tuple(r) for r in store.connection.execute(
                "SELECT src, dst, resolved, confidence, pass_name, span_start, props_json "
                f"FROM edges WHERE type = '{edge_type}' ORDER BY src, dst"
            ).fetchall()
        ]
    finally:
        store.close()


class TestCucumberRepository:
    def test_a_definition_matched_by_two_scenarios_links_to_both(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        entry = _fm(report)

        assert "/^I eat (\\d+)$/" in _patterns(_scenario(entry, "first"))
        assert "/^I eat (\\d+)$/" in _patterns(_scenario(entry, "second"))
        edges = _edges(report, "STEP_DEFINED_BY")
        eat = [e for e in edges if e[1].endswith("#step@L9C0")]
        assert len(eat) == 2
        assert {e[0].rsplit("/", 1)[-1] for e in eat} == {"first", "second"}

    def test_the_edge_carries_the_step_lines_and_a_lower_confidence_for_placeholders(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        rows = {(e[0].rsplit("/", 1)[-1], e[1].rsplit("#", 1)[-1]): e for e in _edges(report, "STEP_DEFINED_BY")}

        parameterised = rows[("first", "step@L5C0")]
        assert (parameterised[2], parameterised[3], parameterised[4]) == ("syntactic", 0.8, "step-match")
        assert json.loads(parameterised[6])["lines"] == [3]
        plain = rows[("first", "step@L13C0")]
        assert plain[3] == 0.95
        assert json.loads(plain[6])["lines"] == [7]

    def test_unmatched_ambiguous_and_unknown_steps_are_listed_and_never_guessed(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        first = _scenario(_fm(report), "first")

        assert [(s["line"], s["name"]) for s in first["ambiguous"]] == [(9, "twice")]
        assert len(first["ambiguous"][0]["candidates"]) == 2
        # `custom {color}` and the computed pattern were not evaluated and could
        # match, so the step with no match is unknown, not unmatched.
        assert [(s["line"], s["name"]) for s in first["unknown"]] == [(8, "nothing like this")]
        assert first["unmatched"] == []
        assert not any("twice" in p for p in _patterns(first))

    def test_without_unevaluated_definitions_a_step_with_no_match_is_unmatched(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        _w(repo / "features" / "support" / "steps.ts", STEPS_TS.replace(
            "When('a' + 'b', () => {});\nWhen('custom {color}', () => {});\n", ""
        ))

        report = build_graph(repo, incremental=False)

        first = _scenario(_fm(report), "first")
        assert [s["name"] for s in first["unmatched"]] == ["nothing like this"]
        assert first["unknown"] == []

    def test_definitions_are_nodes_with_pattern_keyword_span_and_the_reason_when_not_evaluated(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)
        store = GraphStore.open(report.store_path, mode="read")
        try:
            nodes = store.connection.execute(
                "SELECT name, span_start, span_end, props_json FROM nodes WHERE type = 'step' "
                "ORDER BY span_start"
            ).fetchall()
        finally:
            store.close()

        props = {n[0]: json.loads(n[3]) for n in nodes}
        assert len(nodes) == 10
        assert nodes[0][1:3] == (5, 7)
        assert props["'I have {int} cukes'"]["keyword"] == "Given", "the alias does not hide the keyword"
        assert props["'I have {int} cukes'"]["evaluated"] is True
        assert props["'anything goes'"]["keyword"] == "defineStep"
        assert props["'namespaced'"]["keyword"] == "Given"
        assert props["`template`"]["value"] == "template"
        computed = props["'a' + 'b'"]
        assert computed["evaluated"] is False and "computed" in computed["reason"]
        assert "{color}" in props["'custom {color}'"]["reason"]

    def test_code_a_step_calls_is_in_the_feature_map_of_the_feature(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        entry = _fm(report)

        assert [c["name"] for c in entry["code"]] == ["cook", "plate"]
        assert entry["code"][0]["steps_total"] == 1
        top = query_graph(report.store_path, "feature-map", "Cukes")["code"]
        assert top["linked"] is True and top["step_definitions"] == 10
        assert top["step_definitions_not_evaluated"] == 2
        assert "static trace" in top["caveat"]

    def test_the_tests_query_shows_step_definitions_and_their_scenarios(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        result = query_graph(report.store_path, "tests", "plate")

        test = result["symbols"][0]["tests"][0]
        assert test["type"] == "step" and test["name"] == "/^I eat (\\d+)$/"
        assert sorted(s["name"] for s in test["scenarios"]) == ["first", "second"]
        assert test["scenarios"][0]["lines"] == [6]

    def test_a_step_file_that_is_not_a_test_file_gets_no_edge_to_the_file_node(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        tested = _edges(report, "TESTED_BY")

        assert tested and all("#step@" in e[1] for e in tested)

    def test_untouched_code_stays_untested(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)

        names = {s["name"] for s in query_graph(report.store_path, "untested", "")["symbols"]}

        assert "untouched" in names and "cook" not in names

    def test_a_repository_without_step_definitions_reports_nothing_unmatched(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        (repo / "features" / "support" / "steps.ts").unlink()

        report = build_graph(repo, incremental=False)

        first = _scenario(_fm(report), "first")
        assert first["step_definitions"] == first["unmatched"] == first["unknown"] == []
        top = query_graph(report.store_path, "feature-map", "Cukes")["code"]
        assert top["step_definitions"] == 0 and "no step definition" in top["note"]

    def test_a_function_named_given_that_is_not_from_cucumber_is_not_a_step(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        _w(repo / "features" / "support" / "fake.ts", (
            "import { Given } from './local';\n"
            "function When(p: string, f: () => void) {}\n"
            "Given('fake one', () => {});\nWhen('fake two', () => {});\n"
        ))

        report = build_graph(repo, incremental=False)

        store = GraphStore.open(report.store_path, mode="read")
        try:
            count = store.connection.execute(
                "SELECT COUNT(*) FROM nodes WHERE type = 'step' AND file LIKE '%fake.ts'"
            ).fetchone()[0]
        finally:
            store.close()
        assert count == 0


PY_STEPS = """\
import re
import pytest_bdd
from pytest_bdd import given as g, when, then, parsers
from app.lib import cook, plate


@g("I have cukes")
def have():
    cook()


@when(parsers.parse("I eat {n:d} of them"), target_fixture="eaten")
@when("I eat one")
def eat(n=1):
    plate()


@then(parsers.re(r"it is (?P<state>\\w+)"))
def state():
    return 1


@then(re.compile(r"compiled"))
def compiled():
    return 1


@pytest_bdd.then("namespaced")
def namespaced():
    return 1


@then(f"computed {1}")
def computed():
    return 1


@then("shared")
def shared_a():
    return 1


@then("shared")
def shared_b():
    return 1


@given("not imported")
def not_imported():
    return 1
"""

PY_FEATURE = """\
Feature: Py cukes
  Scenario: py first
    Given I have cukes
    When I eat 5 of them
    Then it is fine
    And compiled
    And namespaced
    And shared
    And never defined
    When I eat one
    Then not imported
"""


def _py_repo(tmp_path: Path, name: str = "pyapp") -> Path:
    repo = tmp_path / name
    _w(repo / "app" / "__init__.py", "")
    _w(repo / "app" / "lib.py", "def cook():\n    return 1\n\n\ndef plate():\n    return 2\n")
    _w(repo / "steps" / "test_steps.py", PY_STEPS)
    _w(repo / "features" / "py.feature", PY_FEATURE)
    return repo


class TestPytestBddRepository:
    def test_each_pattern_form_and_the_keyword_rules(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_py_repo(tmp_path), incremental=False)

        scenario = _scenario(_fm(report, "Py cukes"), "py first")

        linked = {d["name"]: d["lines"] for d in scenario["step_definitions"]}
        assert linked['"I have cukes"'] == [3]
        assert linked['parsers.parse("I eat {n:d} of them")'] == [4]
        assert linked['"I eat one"'] == [10]
        assert linked['parsers.re(r"it is (?P<state>\\w+)")'] == [5]
        assert linked['re.compile(r"compiled")'] == [6]
        assert linked['"namespaced"'] == [7], "And takes the keyword Then"
        assert [(s["line"], s["name"]) for s in scenario["ambiguous"]] == [(8, "shared")]
        # Not given by pytest_bdd: `given` was never imported, so nothing defines it.
        names = {s["name"] for s in scenario["unknown"] + scenario["unmatched"]}
        assert {"never defined", "not imported"} <= names

    def test_the_computed_pattern_is_kept_not_evaluated_with_a_reason(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_py_repo(tmp_path), incremental=False)
        store = GraphStore.open(report.store_path, mode="read")
        try:
            rows = store.connection.execute(
                "SELECT name, props_json FROM nodes WHERE type = 'step' ORDER BY span_start, id"
            ).fetchall()
        finally:
            store.close()

        props = {name: json.loads(raw) for name, raw in rows}
        assert len(rows) == 9
        computed = props['f"computed {1}"']
        assert computed["evaluated"] is False and "f-string" in computed["reason"]
        assert all(p["flavor"] == "pytest-bdd" for p in props.values())

    def test_stacked_decorators_give_one_node_each_and_both_get_the_calls(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_py_repo(tmp_path), incremental=False)

        result = query_graph(report.store_path, "tests", "plate")

        names = sorted(t["name"] for t in result["symbols"][0]["tests"])
        assert names == ['"I eat one"', 'parsers.parse("I eat {n:d} of them")']

    def test_code_called_by_a_python_step_is_in_the_feature_map(self, tmp_path: Path, backend: str) -> None:
        report = build_graph(_py_repo(tmp_path), incremental=False)

        assert sorted(c["name"] for c in _fm(report, "Py cukes")["code"]) == ["cook", "plate"]


BEHAVE_STEPS = """\
from behave import given, when, then, step, use_step_matcher


@given("I have {n:d} items")
def have(context, n):
    return 1


@step("it is shared")
def shared(context):
    return 1
"""

BEHAVE_FEATURE = """\
Feature: Behave
  Scenario: b
    Given I have 3 items
    Then it is shared
    When it is shared
    Then I have 3 items
"""


class TestBehaveRepository:
    def test_given_keyword_matters_and_step_does_not(self, tmp_path: Path, backend: str) -> None:
        repo = tmp_path / "bh"
        _w(repo / "features" / "steps" / "s.py", BEHAVE_STEPS.replace(", use_step_matcher", ""))
        _w(repo / "features" / "b.feature", BEHAVE_FEATURE)

        report = build_graph(repo, incremental=False)

        scenario = _scenario(_fm(report, "Behave"), "b")
        assert {d["name"]: d["lines"] for d in scenario["step_definitions"]} == {
            '"I have {n:d} items"': [3], '"it is shared"': [4, 5],
        }
        assert [s["line"] for s in scenario["unmatched"]] == [6]

    def test_use_step_matcher_makes_every_behave_pattern_unknown(self, tmp_path: Path, backend: str) -> None:
        repo = tmp_path / "bh"
        _w(repo / "features" / "steps" / "s.py", BEHAVE_STEPS + "\nuse_step_matcher('re')\n")
        _w(repo / "features" / "b.feature", BEHAVE_FEATURE)

        report = build_graph(repo, incremental=False)

        scenario = _scenario(_fm(report, "Behave"), "b")
        assert scenario["step_definitions"] == []
        assert {s["line"] for s in scenario["unknown"]} == {3, 4, 5, 6}


# --------------------------------------------------------------------------
# The rest of the graph is as it was
# --------------------------------------------------------------------------


class TestOtherResultsAreUnchanged:
    def test_whole_graph_readers_see_no_step_nodes_and_no_step_edges(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)
        store = GraphStore.open(report.store_path, mode="read")
        try:
            nodes, edges = store.all_nodes(), store.all_edges()
            facts = store.all_facts()
        finally:
            store.close()

        assert not [n for n in nodes if n["type"] == "step"]
        assert not [e for e in edges if e["type"] in ("TESTED_BY", "STEP_DEFINED_BY")]
        assert facts["nodes"] == nodes
        assert not [e for e in facts["edges"] if e["type"] in ("TESTED_BY", "STEP_DEFINED_BY")]
        assert not [e for e in edges if "#step@" in e["src"] + e["dst"]]

    def test_the_graph_of_a_repo_without_the_step_file_is_the_same_but_for_the_step_file(
        self, tmp_path: Path, backend: str
    ) -> None:
        with_steps = build_graph(_cucumber_repo(tmp_path, "a"), incremental=False)
        without = _cucumber_repo(tmp_path, "b")
        _w(without / "features" / "support" / "steps.ts", "export const x = 1;\n")
        plain = build_graph(without, incremental=False)

        def shape(report) -> tuple:
            store = GraphStore.open(report.store_path, mode="read")
            try:
                return (
                    sorted(n["type"] for n in store.all_nodes() if n["file"] != "features/support/steps.ts"),
                    sorted(
                        (e["type"]) for e in store.all_edges()
                        if "steps.ts" not in e["src"] and "steps.ts" not in e["dst"]
                        and e["type"] != "CALLS"
                    ),
                )
            finally:
                store.close()

        assert shape(with_steps) == shape(plain)

    def test_neighbors_of_a_scenario_show_its_step_edges_and_the_step_shows_none(
        self, tmp_path: Path, backend: str
    ) -> None:
        report = build_graph(_cucumber_repo(tmp_path), incremental=False)
        scenario = next(s for s in _fm(report)["scenarios"] if s["name"] == "second")

        shown = query_graph(report.store_path, "neighbors", scenario["id"])
        step_id = scenario["step_definitions"][0]["id"]
        on_step = query_graph(report.store_path, "neighbors", step_id)

        assert {e["type"] for e in shown} >= {"STEP_DEFINED_BY", "CONTAINS"}
        assert not [e for e in on_step if e["type"] in ("STEP_DEFINED_BY",)]

    def test_inbound_references_leave_out_the_coverage_edges(self) -> None:
        nodes = [
            {"id": "f:a", "type": "file", "file": "src/a.py", "name": "a.py"},
            {"id": "f:b", "type": "file", "file": "tests/test_a.py", "name": "test_a.py"},
            {"id": "f:c", "type": "file", "file": "features/steps.ts", "name": "steps.ts"},
            {"id": "s:1", "type": "scenario", "file": "features/a.feature", "name": "s"},
            {"id": "f:d", "type": "file", "file": "features/a.feature", "name": "a.feature"},
        ]
        base = {"resolved": "syntactic", "confidence": 0.8, "pass_name": "x"}
        for edge_type, src, dst in [
            ("TESTED_BY", "f:a", "f:b"),
            ("STEP_DEFINED_BY", "s:1", "f:c"),
            ("CONTAINS", "f:a", "f:b"),
        ]:
            assert inbound_references(nodes, [{**base, "type": edge_type, "src": src, "dst": dst}]) == {}
        counted = inbound_references(
            nodes, [{**base, "type": "CALLS", "src": "f:b", "dst": "f:a"}]
        )
        assert counted == {"src/a.py": {"tests/test_a.py"}}


# --------------------------------------------------------------------------
# Re-exports
# --------------------------------------------------------------------------


class TestLastReexportWins:
    def test_the_later_import_of_a_name_in_an_init_replaces_the_earlier(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = tmp_path / "re"
        _w(repo / "src" / "pkg" / "__init__.py", "from .a import run\nfrom .b import run\n")
        _w(repo / "src" / "pkg" / "a.py", "def run():\n    return 1\n")
        _w(repo / "src" / "pkg" / "b.py", "def run():\n    return 2\n")
        _w(repo / "tests" / "test_x.py", "from pkg import run\n\n\ndef test_it():\n    run()\n")

        report = build_graph(repo, incremental=False)

        untested = {s["file"] for s in query_graph(report.store_path, "untested", "")["symbols"]}
        assert untested == {"src/pkg/a.py"}, "b.py's run is the one the package exports"


# --------------------------------------------------------------------------
# Incremental builds equal full builds
# --------------------------------------------------------------------------


def _state(report) -> dict:
    store = GraphStore.open(report.store_path, mode="read")
    try:
        rows = lambda sql: sorted(  # noqa: E731
            json.dumps(list(r), sort_keys=True, default=str)
            for r in store.connection.execute(sql).fetchall()
        )
        return {
            "nodes": rows("SELECT * FROM nodes"),
            "edges": rows("SELECT * FROM edges"),
            "results": rows("SELECT * FROM step_results"),
        }
    finally:
        store.close()


def _same_as_full(repo: Path, tmp_path: Path, incremental) -> None:
    full_repo = tmp_path / "full" / repo.name
    shutil.rmtree(full_repo.parent, ignore_errors=True)
    shutil.copytree(repo, full_repo, ignore=shutil.ignore_patterns("graph", ".apipe"))
    full = build_graph(full_repo, incremental=False)
    a, b = _state(incremental), _state(full)
    # Node ids carry the service name (the directory name), which is the same.
    assert a == b


class TestIncrementalEqualsFull:
    def test_each_edit_and_deletion_of_a_feature_a_step_file_and_called_code(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        build_graph(repo, incremental=False)
        feature = repo / "features" / "cukes.feature"
        steps = repo / "features" / "support" / "steps.ts"
        lib = repo / "src" / "lib.ts"
        edits = [
            (feature, FEATURE.replace("Then it works\n    And", "Then it works\n    And I eat 9\n    And")),
            (steps, STEPS_TS.replace("'it works'", "'it works!'")),
            (lib, LIB_TS.replace("export function plate", "export function plate2")),
            (steps, STEPS_TS.replace("  plate();", "  plate2();")),
            (feature, FEATURE),
            (steps, STEPS_TS),
            (lib, LIB_TS),
        ]
        for path, content in edits:
            _w(path, content)
            _same_as_full(repo, tmp_path, build_graph(repo))
        for path in (feature, lib, steps):
            original = path.read_bytes()
            path.unlink()
            _same_as_full(repo, tmp_path, build_graph(repo))
            path.write_bytes(original)
            _same_as_full(repo, tmp_path, build_graph(repo))

    def test_a_seeded_series_of_random_edits(self, tmp_path: Path, backend: str) -> None:
        repo = _cucumber_repo(tmp_path)
        _w(repo / "app" / "__init__.py", "")
        _w(repo / "app" / "lib.py", "def cook():\n    return 1\n\n\ndef plate():\n    return 2\n")
        _w(repo / "steps" / "test_steps.py", PY_STEPS)
        _w(repo / "features" / "py.feature", PY_FEATURE)
        sources = {
            repo / "features" / "cukes.feature": [FEATURE, FEATURE.replace("it works", "twice"), ""],
            repo / "features" / "support" / "steps.ts": [STEPS_TS, STEPS_TS.replace("twice", "double"), "export {};\n"],
            repo / "src" / "lib.ts": [LIB_TS, "", LIB_TS.replace("cook", "bake")],
            repo / "steps" / "test_steps.py": [PY_STEPS, PY_STEPS.replace("I eat one", "I eat two"), "x = 1\n"],
            repo / "features" / "py.feature": [PY_FEATURE, PY_FEATURE.replace("I eat one", "I eat two")],
            repo / "app" / "lib.py": ["def cook():\n    return 1\n", "def cook():\n    return 1\n\n\ndef plate():\n    return 2\n"],
        }
        build_graph(repo, incremental=False)
        rng = random.Random(421)
        paths = sorted(sources)
        for _ in range(12):
            for path in rng.sample(paths, rng.randint(1, 3)):
                if rng.random() < 0.2:
                    path.unlink(missing_ok=True)
                else:
                    _w(path, rng.choice(sources[path]))
            _same_as_full(repo, tmp_path, build_graph(repo))

    def test_a_store_built_before_step_definitions_were_read_reads_its_files_again(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        build_graph(repo, incremental=False)
        # Make the stored facts look like an older build's: no version.
        state = next((repo / ".apipe" / "graph").glob("*.state.json"))
        data = json.loads(state.read_text(encoding="utf-8"))
        for facts in data["files"].values():
            facts["version"] = 0
            facts["nodes"] = [n for n in facts["nodes"] if n["type"] != "step"]
        state.write_text(json.dumps(data), encoding="utf-8")

        previous, sha, _ = storage.load_state(state.with_name(state.name.replace(".state.json", "")))
        extracted = extraction.extract_repository(repo, previous_files=previous, previous_git_sha=sha)

        assert "features/support/steps.ts" in extracted.files
        assert "features/cukes.feature" in extracted.files
        assert extracted.steps.definitions == 10


# --------------------------------------------------------------------------
# The byte bound
# --------------------------------------------------------------------------


class TestBound:
    def test_a_feature_map_with_many_unmatched_steps_is_cut_on_whole_rows(
        self, tmp_path: Path, backend: str
    ) -> None:
        repo = _cucumber_repo(tmp_path)
        scenarios = "\n".join(
            f"  Scenario: s{i}\n" + "\n".join(f"    Given no match {i} {j}" for j in range(30))
            for i in range(60)
        )
        _w(repo / "features" / "big.feature", f"Feature: Big\n{scenarios}\n")
        report = build_graph(repo, incremental=False)

        result = query_graph(report.store_path, "feature-map", "Big")

        assert len(json.dumps(result, sort_keys=True).encode("utf-8")) <= 16 * 1024
        assert result["omitted"]["rows"] > 0
        by_list = result["omitted"]["by_list"]
        assert by_list.get("scenarios", 0) + by_list.get("unknown", 0) + by_list.get("unmatched", 0) > 0
        for scenario in result["features"][0]["scenarios"]:
            for row in scenario["unmatched"] + scenario["unknown"]:
                assert row["name"].startswith("no match")
