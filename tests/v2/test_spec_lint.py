"""spec lint is advice: each rule fires on a minimal bad contract, the clean example is silent."""
import json
from pathlib import Path

import pytest

from agentic_pipeline import cli, spec_lint
from agentic_pipeline.testing_contracts import validate_planning_outputs

CLEAN = Path(__file__).parent / 'fixtures' / 'spec_lint_clean.json'


def clean():
    return json.loads(CLEAN.read_text(encoding='utf-8'))


def rules(contract):
    return {f['rule'] for f in spec_lint.lint(contract)}


def test_clean_example_is_valid_and_silent():
    validate_planning_outputs(clean())
    assert spec_lint.lint(clean()) == []


def _review_only(d):
    d['requirements'][0]['assurance'] = [{'kind': 'review', 'reference': 'x'}]


def _no_negative(d):
    d['coverage'][0]['case_ids'] = ['note-is-saved-and-read-back']
    d['milestones'][0]['case_ids'] = ['note-is-saved-and-read-back']
    d['milestones'][0]['failure_case_ids'] = []
    d['milestones'][0]['surfaces'] = ['ui']
    d['requirements'][0]['description'] = 'A member sees notes.'


def _keyword_transition(d):
    _no_negative(d)
    d['requirements'][0]['description'] = 'A member can delete a note.'
    d['coverage'][0]['case_ids'] = ['delete-works']
    d['milestones'][0]['case_ids'] = ['delete-works']


def _schema_transition(d):
    d['coverage'][0]['case_ids'] = ['note-is-saved-and-read-back']
    d['milestones'][0]['failure_case_ids'] = []
    d['requirements'][0]['description'] = 'A member sees notes.'


def _vague(d):
    d['requirements'][0]['description'] = 'Reads should be fast.'


def _no_method(d):
    d['invariants'][0]['verification'] = 'vibes'


def _orphan(d):
    d['milestones'][0]['case_ids'].append('stray-case')


@pytest.mark.parametrize('mutate,rule', [
    (_review_only, 'acceptance-not-checkable'),
    (_no_negative, 'requirement-no-negative-case'),
    (_keyword_transition, 'transition-no-failure-mode'),
    (_schema_transition, 'transition-no-failure-mode'),
    (_vague, 'vague-term'),
    (_no_method, 'invariant-no-method'),
    (_orphan, 'orphan-acceptance-case'),
])
def test_each_rule_fires_on_a_minimal_bad_contract(mutate, rule):
    d = clean()
    mutate(d)
    findings = [f for f in spec_lint.lint(d) if f['rule'] == rule]
    assert findings
    assert all(f['severity'] in ('warn', 'info') and f['path'].startswith('$') and f['message'] and f['fix'] for f in findings)


def test_transition_reports_its_detection_source():
    d = clean()
    _keyword_transition(d)
    assert 'keyword' in next(f for f in spec_lint.lint(d) if f['rule'] == 'transition-no-failure-mode')['message']
    d = clean()
    _schema_transition(d)
    assert 'schema' in next(f for f in spec_lint.lint(d) if f['rule'] == 'transition-no-failure-mode')['message']


def test_vague_term_is_quiet_when_a_measure_is_present():
    d = clean()
    d['requirements'][0]['description'] = 'Reads should finish within 200 ms.'
    assert 'vague-term' not in rules(d)


def test_lint_tolerates_malformed_contract_without_raising():
    assert spec_lint.lint({'requirements': 'x', 'invariants': [1], 'milestones': [None]}) == []


def test_json_output_is_deterministic_and_exit_zero_with_findings(tmp_path, capsys):
    d = clean()
    for m in (_review_only, _vague, _orphan):
        m(d)
    p = tmp_path / 'c.json'
    p.write_text(json.dumps(d), encoding='utf-8')
    assert cli.main(['spec', 'lint', str(p), '--json']) == 0
    first = capsys.readouterr().out
    assert cli.main(['spec', 'lint', str(p), '--json']) == 0
    assert capsys.readouterr().out == first
    assert json.loads(first)['count'] >= 3


def test_text_output_names_rule_and_fix(tmp_path, capsys):
    p = tmp_path / 'c.json'
    d = clean()
    _vague(d)
    p.write_text(json.dumps(d), encoding='utf-8')
    assert cli.main(['spec', 'lint', str(p)]) == 0
    out = capsys.readouterr().out
    assert 'vague-term' in out and 'fix:' in out


@pytest.mark.parametrize('content', ['not json', '[]', None])
def test_unreadable_or_invalid_input_exits_two(tmp_path, content, capsys):
    p = tmp_path / 'c.json'
    if content is not None:
        p.write_text(content, encoding='utf-8')
    assert cli.main(['spec', 'lint', str(p)]) == 2
    assert 'apipe spec lint' in capsys.readouterr().err


def _unhashable(d):
    d['coverage'][0]['requirement_id'] = ['x']


def _kind_list(d):
    d['requirements'][0]['assurance'][0]['kind'] = ['scenario']


def _milestone_ids_list(d):
    d['invariants'][0]['milestone_ids'] = [['M1']]
    d['milestones'][0]['id'] = ['M1']
    d['milestones'][0]['requirements'] = [['REQ-1']]


def _dict_for_list(d):
    d['coverage'] = {'a': 1}
    d['milestones'][0]['case_ids'] = {'a': 1}
    d['invariants'] = {'a': 1}


@pytest.mark.parametrize('mutate', [_unhashable, _kind_list, _milestone_ids_list, _dict_for_list])
def test_unhashable_or_wrong_shaped_values_do_not_traceback(mutate, tmp_path, capsys):
    d = clean()
    mutate(d)
    p = tmp_path / 'c.json'
    p.write_text(json.dumps(d), encoding='utf-8')
    assert cli.main(['spec', 'lint', str(p), '--json']) == 0
    assert 'Traceback' not in capsys.readouterr().err


def test_run_backstop_maps_unexpected_type_errors_to_exit_two(tmp_path, monkeypatch, capsys):
    p = tmp_path / 'c.json'
    p.write_text('{}', encoding='utf-8')
    monkeypatch.setattr(spec_lint, 'lint', lambda c: {}[[]])
    assert cli.main(['spec', 'lint', str(p)]) == 2
    assert 'apipe spec lint' in capsys.readouterr().err


def test_keyword_path_fires_without_a_write_surface_and_not_with_a_failure_case():
    d = clean()
    d['milestones'][0]['surfaces'] = ['ui']
    d['requirements'][0]['description'] = 'A member can delete a note.'
    assert 'transition-no-failure-mode' not in rules(d)  # failure cases still linked
    d['coverage'][0]['case_ids'] = ['note-is-saved-and-read-back']
    d['milestones'][0]['case_ids'] = ['note-is-saved-and-read-back']
    d['milestones'][0]['failure_case_ids'] = []
    d['invariants'][0]['case_ids'] = ['note-is-saved-and-read-back']
    found = [f for f in spec_lint.lint(d) if f['rule'] == 'transition-no-failure-mode']
    assert found and all('keyword' in f['message'] for f in found)


def test_stated_hash_that_differs_from_the_computed_one_is_reported():
    from agentic_pipeline.testing_contracts import contract_hash
    doc = clean()
    doc['contract_sha256'] = 'b' * 64
    found = [f for f in spec_lint.lint(doc) if f['rule'] == 'contract-hash-mismatch']
    assert len(found) == 1 and contract_hash(doc) in found[0]['message']
    doc['contract_sha256'] = contract_hash(doc)
    assert 'contract-hash-mismatch' not in rules(doc)


def test_zero_or_absent_hash_is_not_a_finding():
    doc = clean()
    assert doc['contract_sha256'] == '0' * 64 and 'contract-hash-mismatch' not in rules(doc)
    del doc['contract_sha256']
    assert 'contract-hash-mismatch' not in rules(doc)
