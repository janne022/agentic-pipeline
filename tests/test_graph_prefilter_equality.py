"""The step prefilter changes no graph result on the feature fixtures (#594).

Each fixture the graph tests build is built twice, with the matcher's
prefilter off and on, and the nodes, edges and ``step_results`` are compared.
The switch is ``Matcher(prefilter=...)``; ``derive_steps`` builds the matcher,
so the test replaces ``steps.Matcher`` by one with the switch set.
"""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path

import pytest

from test_graph_feature_nodes import _feature_repo
from test_graph_steps import (
    BEHAVE_FEATURE,
    BEHAVE_STEPS,
    ONE_LINE_TS,
    _cucumber_repo,
    _many_repo,
    _py_repo,
    _state,
    _w,
)
from test_graph_tested_by import _repo as _tested_by_repo

from agentic_pipeline.repo_graph import build_graph
from agentic_pipeline.repo_graph import extract as extraction
from agentic_pipeline.repo_graph import steps as steps_module
from agentic_pipeline.repo_graph.stepmatch import Matcher, Meter, Shape


@pytest.fixture(autouse=True)
def _tree_sitter() -> None:
    if not extraction.tier_a_available():
        pytest.skip("tree-sitter is not installed")


def _behave_repo(tmp_path: Path, name: str = "bh") -> Path:
    repo = tmp_path / name
    _w(repo / "features" / "steps" / "s.py", BEHAVE_STEPS.replace(", use_step_matcher", ""))
    _w(repo / "features" / "b.feature", BEHAVE_FEATURE)
    return repo


def _one_line_repo(tmp_path: Path, name: str = "app") -> Path:
    repo = _cucumber_repo(tmp_path, name)
    _w(repo / "features" / "support" / "steps.ts", ONE_LINE_TS)
    return repo


def _unindexed_repo(tmp_path: Path, name: str = "many") -> Path:
    # Definitions with no 3-character literal: the ones the prefilter acts on.
    return _many_repo(tmp_path, name, 6, 4, "'{{int}} {{word}}'")


def _short_literal_repo(tmp_path: Path, name: str = "short") -> Path:
    return _many_repo(tmp_path, name, 6, 4, "/^(\\d+) a{i}$/")


SHAPED_JS = """\
import { Given, When, Then } from '@cucumber/cucumber';
Given('{int} {word}', () => {});
Given('{string}', () => {});
Given(/^#(\\d+) x$/, () => {});
"""

SHAPED_PYTEST_BDD = """\
import re
from pytest_bdd import given, parsers


@given(parsers.parse("{n:d}-{w}"))
def dashed(n, w):
    return 1


@given(parsers.re(r"^@(\\d+) y$"))
def at_y():
    return 1
"""

SHAPED_BEHAVE = """\
from behave import given


@given("{n:d}={w}")
def equals(context, n, w):
    return 1
"""

SHAPED_STEPS = ["3 apples", '"quoted"', "#7 x", "4-pears", "@8 y", "5=plums"]

#: Definitions of the fixture: none has 3 characters of literal text.
SHAPED_DEFINITIONS = 6


def _shaped_feature(extra: str = "") -> str:
    scenario = "".join(f"    Given {text}\n" for text in SHAPED_STEPS)
    return f"Feature: Shaped\n  Scenario: a\n{scenario}  Scenario: b\n{scenario}{extra}"


def _shaped_repo(tmp_path: Path, name: str = "shaped", extra: str = "") -> Path:
    """Steps matched only by definitions the prefilter acts on: JS, pytest-bdd, behave."""
    repo = tmp_path / name
    _w(repo / "features" / "support" / "steps.ts", SHAPED_JS)
    _w(repo / "tests" / "test_steps.py", SHAPED_PYTEST_BDD)
    _w(repo / "features" / "steps" / "s.py", SHAPED_BEHAVE)
    _w(repo / "features" / "shaped.feature", _shaped_feature(extra))
    return repo


FIXTURES = {
    "shaped-definitions": _shaped_repo,
    "cucumber": _cucumber_repo,
    "pytest-bdd": _py_repo,
    "behave": _behave_repo,
    "one-line-definitions": _one_line_repo,
    "unindexed-expressions": _unindexed_repo,
    "short-literals": _short_literal_repo,
    "feature-nodes": _feature_repo,
    "tested-by": _tested_by_repo,
}


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_the_graph_is_the_same_with_and_without_the_prefilter(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    states = {}
    for prefilter in (False, True):
        monkeypatch.setattr(steps_module, "Matcher", partial(Matcher, prefilter=prefilter))
        repo = FIXTURES[name](tmp_path / str(prefilter))
        states[prefilter] = _state(build_graph(repo, incremental=False))
    assert states[False]["nodes"], "the fixture built no graph"
    assert states[True] == states[False]


def test_readme_after_the_budget_a_step_the_prefilter_rules_out_is_unmatched() -> None:
    # README: "Once the work budget is spent, a step that the prefilter proves
    # unmatchable ... is `unmatched`, not `unknown`."
    from agentic_pipeline.repo_graph.stepmatch import CUCUMBER, Meter, StepDef

    definitions = [StepDef("a", CUCUMBER, None, "expression", "{int} {word}")]
    answers = {}
    for prefilter in (False, True):
        meter = Meter()
        matcher = Matcher(definitions, meter, prefilter=prefilter)
        meter.work = meter.limit  # the budget is spent
        answers[prefilter] = matcher.match("given", "x").status
    assert answers[True] == "unmatched"
    assert answers[False] == "unknown"


def _results(state: dict) -> list[list]:
    return [json.loads(row) for row in state["results"]]


def _build(repo_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, matcher) -> dict:
    monkeypatch.setattr(steps_module, "Matcher", matcher)
    return _state(build_graph(repo_factory(tmp_path), incremental=False))


def test_the_shaped_fixture_matches_its_steps_by_definitions_without_literals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _build(_shaped_repo, tmp_path, monkeypatch, partial(Matcher, prefilter=True))
    assert _results(state) == [], "a step of the fixture is not matched"
    edges = [json.loads(row) for row in state["edges"] if "STEP_DEFINED_BY" in row]
    assert len({e[1] for e in edges}) >= SHAPED_DEFINITIONS, edges
    assert len(edges) >= 2 * SHAPED_DEFINITIONS, edges


def test_a_prefilter_that_rejects_everything_is_caught_by_the_equality(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = _build(_shaped_repo, tmp_path / "off", monkeypatch, partial(Matcher, prefilter=False))
    real = _build(_shaped_repo, tmp_path / "real", monkeypatch, partial(Matcher, prefilter=True))
    assert real == plain
    monkeypatch.setattr(Shape, "passes", lambda self, text: False)
    broken = _build(_shaped_repo, tmp_path / "broken", monkeypatch, partial(Matcher, prefilter=True))
    assert broken != plain
    assert _results(broken), "the broken prefilter left every step matched"


#: Spent after the definitions are compiled and the first steps matched (200 to 280 give the same graph).
BUDGET = 240


def _small_budget(limit: int, prefilter: bool):
    return lambda definitions, meter=None: Matcher(definitions, Meter(limit), prefilter=prefilter)


def test_past_the_budget_a_step_the_prefilter_rules_out_is_unmatched_with_it_and_unknown_without(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ruled_out = "this step is far too long for any definition"
    extra = f"  Scenario: c\n    Given {ruled_out}\n"
    states = {
        prefilter: _build(
            lambda p: _shaped_repo(p, extra=extra),
            tmp_path / str(prefilter),
            monkeypatch,
            _small_budget(BUDGET, prefilter),
        )
        for prefilter in (False, True)
    }
    rows = {k: _results(v) for k, v in states.items()}
    status = {k: [r[4] for r in v if r[3] == ruled_out] for k, v in rows.items()}
    assert status == {False: ["unknown"], True: ["unmatched"]}
    # The detail (candidates, total) differs: the prefilter prunes the candidates.
    others = {k: [r[:5] for r in v if r[3] != ruled_out] for k, v in rows.items()}
    assert others[True] == others[False]
    assert states[True]["nodes"] == states[False]["nodes"]
