"""Adversarial report checks for the v2 acceptance evidence boundary."""
from pathlib import Path

import pytest


def parser():
    # An assertion, not an import error, is the initial missing-behavior RED.
    import agentic_pipeline
    import importlib.util
    assert importlib.util.find_spec('agentic_pipeline.acceptance_reports'), 'strict acceptance report parser is missing'
    from agentic_pipeline.acceptance_reports import cucumber_results, junit_results, ReportError
    return cucumber_results, junit_results, ReportError


def scenario(status='passed', sid='feature;persists', then=True):
    return {'id': sid, 'type': 'scenario', 'steps': [
        {'keyword': 'Given ', 'name': 'an isolated tenant', 'match': {'location': 'steps.js:1'}, 'result': {'status': status}},
        {'keyword': 'Then ' if then else 'When ', 'name': 'the stored value is correct', 'match': {'location': 'steps.js:8'}, 'result': {'status': status}},
    ]}


def test_cucumber_requires_exact_mandatory_selection():
    cucumber, _, error = parser()
    with pytest.raises(error, match='MISSING_REQUIRED'):
        cucumber([{'elements': [scenario()]}], {'feature;persists', 'feature;tenant-denied'})
    result = cucumber([{'elements': [scenario()]}], {'feature;persists'})
    assert result['selected'] == result['passed'] == 1
    assert result['scenario_ids'] == ['feature;persists']


@pytest.mark.parametrize('status', ['undefined', 'pending', 'skipped', 'failed', 'ambiguous', 'unknown'])
def test_cucumber_required_nonpasses_fail_closed(status):
    cucumber, _, error = parser()
    with pytest.raises(error, match='NONPASS'):
        cucumber([{'elements': [scenario(status)]}], {'feature;persists'})


@pytest.mark.parametrize('report', [[], [{'elements': []}], [{'elements': [{'type': 'background', 'steps': []}]}]])
def test_cucumber_zero_selection_is_not_success(report):
    cucumber, _, error = parser()
    with pytest.raises(error, match='EMPTY_SELECTION'):
        cucumber(report, {'feature;persists'})


def test_cucumber_duplicate_ids_cannot_hide_missing_scenario():
    cucumber, _, error = parser()
    with pytest.raises(error, match='DUPLICATE'):
        cucumber([{'elements': [scenario(), scenario()]}], {'feature;persists'})


@pytest.mark.parametrize('change', ['no-steps', 'no-result', 'no-match', 'no-then', 'hook-failed'])
def test_cucumber_missing_oracle_and_failed_hooks_are_rejected(change):
    cucumber, _, error = parser()
    case = scenario(then=change != 'no-then')
    if change == 'no-steps':
        case['steps'] = []
    elif change == 'no-result':
        case['steps'][1].pop('result')
    elif change == 'no-match':
        case['steps'][1].pop('match')
    elif change == 'hook-failed':
        case['after'] = [{'result': {'status': 'failed'}}]
    with pytest.raises(error):
        cucumber([{'elements': [case]}], {'feature;persists'})


def test_background_failure_is_not_ignored():
    cucumber, _, error = parser()
    background = {'type': 'background', 'steps': [{'result': {'status': 'failed'}}]}
    with pytest.raises(error, match='NONPASS'):
        cucumber([{'elements': [background, scenario()]}], {'feature;persists'})


def test_junit_uses_testcases_not_declared_suite_totals():
    _, junit, error = parser()
    xml = '<testsuite tests="900" failures="0"><testcase classname="db" name="persists"/></testsuite>'
    assert junit(xml, {'db::persists'})['selected'] == 1
    with pytest.raises(error, match='MISSING_REQUIRED'):
        junit(xml, {'db::persists', 'db::tenant-denied'})


@pytest.mark.parametrize('child', ['skipped', 'error', 'failure'])
def test_junit_nonpasses_cannot_satisfy_layer(child):
    _, junit, error = parser()
    with pytest.raises(error, match='NONPASS'):
        junit(f'<testsuite><testcase classname="db" name="persists"><{child}/></testcase></testsuite>', {'db::persists'})


def test_junit_rejects_duplicate_cases_and_empty_reports():
    _, junit, error = parser()
    with pytest.raises(error, match='DUPLICATE'):
        junit('<testsuite><testcase classname="db" name="persists"/><testcase classname="db" name="persists"/></testsuite>', {'db::persists'})
    with pytest.raises(error, match='EMPTY_SELECTION'):
        junit('<testsuite tests="1"/>', {'db::persists'})


def test_reports_are_normalization_not_semantic_oracle_certification():
    cucumber, _, _ = parser()
    result = cucumber([{'elements': [scenario()]}], {'feature;persists'})
    # No report parser can infer that a matched Then really asserts. Independent
    # negative controls and immutable harness validation are separate required gates.
    assert result['assurance'] == 'runner-results-only'
    assert result['oracle_verified'] is False


def test_cucumber_12_embedded_hidden_hooks_need_results_not_step_bindings():
    cucumber, _, error = parser()
    case = scenario()
    case['steps'].insert(0, {'keyword': 'Before', 'hidden': True, 'result': {'status': 'passed'}})
    assert cucumber([{'elements': [case]}], {'feature;persists'})['passed'] == 1
    case['steps'][0]['result']['status'] = 'failed'
    with pytest.raises(error, match='NONPASS'):
        cucumber([{'elements': [case]}], {'feature;persists'})
