"""The step prefilter changes no graph result on the feature fixtures (#594).

Each fixture the graph tests build is built twice, with the matcher's
prefilter off and on, and the nodes, edges and ``step_results`` are compared.
The switch is ``Matcher(prefilter=...)``; ``derive_steps`` builds the matcher,
so the test replaces ``steps.Matcher`` by one with the switch set.
"""

from __future__ import annotations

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
from agentic_pipeline.repo_graph.stepmatch import Matcher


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


FIXTURES = {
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
