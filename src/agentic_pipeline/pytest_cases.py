"""pytest plugin: run the tests that prove named contract cases (#659).

Load it with ``-p agentic_pipeline.pytest_cases``. A test proves a case when it carries
``@pytest.mark.case("a-case-slug")``. ``--case <slug>`` (repeatable) keeps only the tests tagged
with a requested slug; a value of the form ``path/to/test_x.py::test_name`` keeps that test
(parametrized variants included), so a dotted ``pkg.mod::test`` case id can share the run.

A requested case that matches no collected test ends the run with ``EXIT_UNMATCHED_CASE``
and a message naming it: a case with no test is never a pass.
"""
from __future__ import annotations

import pytest

#: distinct from every pytest exit status (0-5) and from verify_sequence's usage/failure codes
EXIT_UNMATCHED_CASE = 40


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--case", action="append", default=[], dest="contract_cases", metavar="SLUG",
                     help="run only the tests marked @pytest.mark.case(SLUG); repeatable")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "case(slug): the test proves the contract case with this slug")


def _tags(item: pytest.Item) -> set[str]:
    return {arg for mark in item.iter_markers("case") for arg in mark.args if isinstance(arg, str)}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    wanted = list(dict.fromkeys(config.getoption("contract_cases") or []))
    if not wanted:
        return
    matched: set[str] = set()
    keep, drop = [], []
    for item in items:
        hits = ({c for c in wanted if c in _tags(item)}
                | {c for c in wanted if "::" in c and item.nodeid.split("[", 1)[0] == c})
        (keep if hits else drop).append(item)
        matched |= hits
    missing = [c for c in wanted if c not in matched]
    if missing:
        pytest.exit("contract case(s) matched no test: " + ", ".join(repr(c) for c in missing)
                    + ' (tag a test with @pytest.mark.case("<slug>"))', returncode=EXIT_UNMATCHED_CASE)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep
