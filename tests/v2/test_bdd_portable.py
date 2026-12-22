"""#418: portable bdd-acceptance runner, .feature edits flagged, undefined/pending steps fail."""
from pathlib import Path

import pytest

from agentic_pipeline import testing_contracts as tc
from agentic_pipeline.acceptance_reports import ReportError, cucumber_results
from agentic_pipeline.protected_set import detect_weakening

ROOT = Path(__file__).resolve().parents[2]


def _check(strategy):
    return next(c for c in strategy['checks'] if c['layer'] == 'bdd-acceptance')


def test_declared_bdd_runner_gives_the_check_its_argv():
    strategy, _ = tc.resolve_strategy(ROOT, 'M1', ['api', 'bdd'], 'low', 'svc', False, bdd_runner='cucumber-js')
    argv = _check(strategy)['command_argv']
    assert argv == ['pnpm', 'exec', 'cucumber-js']
    assert 'tests/v2' not in ' '.join(argv) and 'acceptance_executor' not in ' '.join(argv)


def test_pytest_bdd_runner_argv():
    strategy, _ = tc.resolve_strategy(ROOT, 'M1', ['api', 'bdd'], 'low', 'svc', False, bdd_runner='pytest-bdd')
    assert _check(strategy)['command_argv'][:4] == ['uv', 'run', 'pytest', '-q']


@pytest.mark.parametrize('runner', [None, 'auto', 'other', 'none'])
def test_undeclared_runner_keeps_this_repos_harness(runner):
    strategy, _ = tc.resolve_strategy(ROOT, 'M1', ['api', 'bdd'], 'low', 'svc', False, bdd_runner=runner)
    assert _check(strategy)['command_argv'] == tc.default_layer_argv('bdd-acceptance')
    assert 'agentic_pipeline.acceptance_executor' in _check(strategy)['command_argv']


def test_runner_does_not_change_other_layers():
    assert tc.default_layer_argv('unit', 'cucumber-js') == tc.default_layer_argv('unit')


def test_feature_edit_is_flagged():
    diff = ('diff --git a/features/a.feature b/features/a.feature\n--- a/features/a.feature\n+++ b/features/a.feature\n'
            '@@ -1 +1 @@\n-  Given a tenant\n+  Given nothing\n')
    assert [f.mode for f in detect_weakening(diff)] == ['feature_modified']


def test_new_feature_file_is_not_flagged():
    diff = ('diff --git a/features/b.feature b/features/b.feature\nnew file mode 100644\n--- /dev/null\n'
            '+++ b/features/b.feature\n@@ -0,0 +1 @@\n+Feature: b\n')
    assert detect_weakening(diff) == []


def _case(status):
    return {'id': 'f;s', 'type': 'scenario', 'steps': [
        {'keyword': 'Given ', 'name': 'setup', 'match': {'location': 's.js:1'}, 'result': {'status': 'passed'}},
        {'keyword': 'Then ', 'name': 'outcome', 'match': {'location': 's.js:2'}, 'result': {'status': status}}]}


@pytest.mark.parametrize('status', ['undefined', 'pending'])
def test_undefined_or_pending_final_step_fails_the_gate(status):
    with pytest.raises(ReportError, match='NONPASS'):
        cucumber_results([{'elements': [_case(status)]}], {'f;s'})


def test_tag_excluded_required_scenario_fails_the_gate():
    with pytest.raises(ReportError, match='MISSING_REQUIRED'):
        other = {**_case('passed'), 'id': 'f;other'}
        cucumber_results([{'elements': [other]}], {'f;s'})
