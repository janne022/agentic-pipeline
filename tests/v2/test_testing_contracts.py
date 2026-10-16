"""Strict testing contracts reject malformed and weaker assurance, not just bad JSON."""
import copy
import pytest
from hermes_pipeline import acceptance_reports as reports


def test_report_errors_expose_field_level_recovery_contract():
    error = reports.ReportError('EMPTY_SELECTION', 'no cases')
    assert error.expected_schema == 'nonempty passing runner report'
    assert error.provided_type == 'invalid report'
    assert error.required_action


def test_contract_validation_is_available_at_the_acceptance_boundary():
    assert callable(getattr(reports, 'validate_contract', None)), 'strict acceptance contract validation is missing'


def feature():
    return {'id': 'fixture', 'version': 1, 'contract_sha256': 'a' * 64,
            'requirements': [{'id': 'REQ-1', 'description': 'Persist safely', 'assurance': [{'kind': 'scenario', 'reference': 'persists'}]}],
            'coverage': [{'requirement_id': 'REQ-1', 'case_ids': ['persists'], 'layer': 'integration'}],
            'milestones': [{'id': 'P1', 'requirements': ['REQ-1'], 'case_ids': ['persists']}]}


@pytest.mark.parametrize('mutation,path', [
    (lambda d: d.update(verified=True), '$.verified'),
    (lambda d: d.pop('coverage'), '$.coverage'),
    (lambda d: d.update(version=True), '$.version'),
    (lambda d: d.update(contract_sha256='fake'), '$.contract_sha256'),
    (lambda d: d['requirements'][0].update(id='../unsafe'), '$.requirements[0].id'),
    (lambda d: d['coverage'][0].update(layer='mock-db'), '$.coverage[0].layer'),
    (lambda d: d['coverage'][0].update(requirement_id='REQ-2'), '$.coverage'),
    (lambda d: d['requirements'][0]['assurance'][0].update(reference='not-selected'), '$.coverage'),
    (lambda d: d.update(version=0), '$.version'),
])
def test_feature_schema_rejects_bad_fields_and_coverage(mutation, path):
    from hermes_pipeline.testing_contracts import ContractError
    data = feature()
    assert reports.validate_contract('feature', data) == data
    mutation(data)
    with pytest.raises(ContractError) as failure:
        reports.validate_contract('feature', data)
    assert failure.value.field_path == path
    assert failure.value.expected_schema and failure.value.provided_type
    assert failure.value.retryable and failure.value.required_action


def test_strategy_resolves_and_loads_source_skills_for_each_required_layer():
    from hermes_pipeline import testing_contracts as contracts
    assert callable(getattr(contracts, 'resolve_strategy', None)), 'planner strategy resolver is missing'
    from pathlib import Path
    strategy, skills = contracts.resolve_strategy(Path(__file__).resolve().parents[2], 'P1', ['db', 'ui', 'bdd'], 'high', 'served-postgresql', True)
    assert {c['layer'] for c in strategy['checks']} == set(contracts.LAYERS)
    assert len(skills) == 8 and all('Forbidden shortcuts' in text for text in skills.values())
    assert all(not case.startswith('P1:') for check in strategy['checks'] for case in check['case_ids'])
    assert reports.validate_contract('strategy', strategy) == strategy


def test_evidence_cannot_substitute_weaker_layers_or_environments():
    from hermes_pipeline import testing_contracts as contracts
    assert callable(getattr(contracts, 'require_boundary', None)), 'layer/environment gate is missing'
    for required, actual in [('integration', 'unit'), ('postgresql-rls', 'mock-db'), ('real-served-browser', 'frontend-preview'), ('live-oauth', 'synthetic-session')]:
        with pytest.raises(contracts.ContractError, match='BOUNDARY_MISMATCH'):
            contracts.require_boundary(required, actual)


def test_milestone_admission_requires_selected_cases_and_measured_boundary():
    from hermes_pipeline import testing_contracts as contracts
    assert callable(getattr(contracts, 'admit_check', None)), 'strategy-to-evidence admission is missing'
    check = {'layer': 'integration', 'environment': 'postgresql-rls', 'case_ids': ['persist', 'deny'], 'skill_sha256': 'a' * 64}
    observed = {'layer': 'integration', 'environment': 'postgresql-rls', 'case_ids': ['persist', 'deny'], 'skill_sha256': 'a' * 64, 'exit_code': 0, 'measurement': 'measured'}
    contracts.admit_check(check, observed)
    for field, wrong in [('layer', 'unit'), ('environment', 'mock-db'), ('case_ids', ['persist']), ('skill_sha256', 'b' * 64), ('measurement', 'NOT_MEASURED'), ('exit_code', 1)]:
        bad = copy.deepcopy(observed)
        bad[field] = wrong
        with pytest.raises(contracts.ContractError):
            contracts.admit_check(check, bad)


def test_staged_testing_skills_install_and_detect_drift(tmp_path):
    from hermes_pipeline import acceptance_executor as executor
    from pathlib import Path
    assert callable(getattr(executor, 'verify_staged_skills', None)), 'staged skill parity check is missing'
    receipt = executor.verify_staged_skills(Path(__file__).resolve().parents[2], tmp_path / 'profiles')
    assert receipt['install_exit'] == 0 and receipt['check_exit'] == 0
    assert receipt['drift_exit'] == 1 and receipt['repair_check_exit'] == 0
    assert len(receipt['testing_skills']) == 8
