"""Strict testing contracts reject malformed and weaker assurance, not just bad JSON."""
import copy
import pytest
from agentic_pipeline import acceptance_reports as reports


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
    from agentic_pipeline.testing_contracts import ContractError
    data = feature()
    assert reports.validate_contract('feature', data) == data
    mutation(data)
    with pytest.raises(ContractError) as failure:
        reports.validate_contract('feature', data)
    assert failure.value.field_path == path
    assert failure.value.expected_schema and failure.value.provided_type
    assert failure.value.retryable and failure.value.required_action


def test_strategy_resolves_and_loads_source_skills_for_each_required_layer():
    from agentic_pipeline import testing_contracts as contracts
    assert callable(getattr(contracts, 'resolve_strategy', None)), 'planner strategy resolver is missing'
    from pathlib import Path
    strategy, skills = contracts.resolve_strategy(Path(__file__).resolve().parents[2], 'P1', ['db', 'ui', 'bdd'], 'high', 'served-postgresql', True)
    assert {c['layer'] for c in strategy['checks']} == set(contracts.CORE_LAYERS)
    assert len(skills) == 8 and all('Forbidden shortcuts' in text for text in skills.values())
    assert all(not case.startswith('P1:') for check in strategy['checks'] for case in check['case_ids'])
    assert reports.validate_contract('strategy', strategy) == strategy


def test_evidence_cannot_substitute_weaker_layers_or_environments():
    from agentic_pipeline import testing_contracts as contracts
    assert callable(getattr(contracts, 'require_boundary', None)), 'layer/environment gate is missing'
    for required, actual in [('integration', 'unit'), ('postgresql-rls', 'mock-db'), ('real-served-browser', 'frontend-preview'), ('live-oauth', 'synthetic-session')]:
        with pytest.raises(contracts.ContractError, match='BOUNDARY_MISMATCH'):
            contracts.require_boundary(required, actual)


def test_milestone_admission_requires_selected_cases_and_measured_boundary():
    from agentic_pipeline import testing_contracts as contracts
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
    from agentic_pipeline import acceptance_executor as executor
    from pathlib import Path
    assert callable(getattr(executor, 'verify_staged_skills', None)), 'staged skill parity check is missing'
    receipt = executor.verify_staged_skills(Path(__file__).resolve().parents[2], tmp_path / 'profiles')
    assert receipt['install_exit'] == 0 and receipt['check_exit'] == 0
    assert receipt['drift_exit'] == 1 and receipt['repair_check_exit'] == 0
    assert len(receipt['testing_skills']) == 13


# --- planning outputs: schema_version, risk, invariants, failure paths (issue #147) ---

class _Attesting:
    def attests_writers_terminated(self, worktree, lease_id):
        return True

    def attests_verifier_isolation(self, feature_id, milestone_id):
        return True

    def attests_supervised_dispatch(self, feature_id):
        return True


def planned():
    return {'id': 'fixture', 'version': 1, 'schema_version': 2, 'contract_sha256': '0' * 64,
            'architecture_notes': ['single sqlite writer'],
            'invariants': [{'id': 'INV-1', 'statement': 'tenants never read each other', 'verification': 'test',
                            'milestone_ids': ['M1'], 'case_ids': ['isolated']}],
            'requirements': [{'id': 'REQ-1', 'description': 'Persist safely', 'assurance': [{'kind': 'scenario', 'reference': 'persists'}]}],
            'coverage': [{'requirement_id': 'REQ-1', 'case_ids': ['persists', 'isolated', 'rejects-bad-write'], 'layer': 'integration'},
                         # the layers risk high and the db surface demand each need a case (#676)
                         {'requirement_id': 'REQ-1', 'case_ids': ['persists'], 'layer': 'unit'},
                         {'requirement_id': 'REQ-1', 'case_ids': ['isolated'], 'layer': 'security'}],
            'milestones': [{'id': 'M1', 'depends_on': [], 'requirements': ['REQ-1'],
                            'case_ids': ['persists', 'isolated', 'rejects-bad-write'], 'failure_case_ids': ['rejects-bad-write'],
                            'surfaces': ['db'], 'risk': 'high', 'architecture': 'served-postgresql', 'visible_behavior': False}]}


def _approve(tmp_path, contract):
    import subprocess
    from agentic_pipeline.controller import Controller
    repo = tmp_path / 'repo'
    repo.mkdir()
    for cmd in (['init', '-q', '-b', 'main'], ['config', 'user.name', 't'], ['config', 'user.email', 't@example.invalid']):
        subprocess.run(['git', *cmd], cwd=repo, check=True)
    (repo / 'a.txt').write_text('x\n')
    subprocess.run(['git', 'add', '.'], cwd=repo, check=True)
    subprocess.run(['git', 'commit', '-q', '-m', 'i'], cwd=repo, check=True)
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip()
    ctrl = Controller(tmp_path / 'c.db', supervisor=_Attesting())
    state = ctrl.create_feature('fixture', repository='o/r', worktree_path=str(repo), branch='f', base_sha=head, idempotency_key='c')
    return ctrl.approve_contract('fixture', contract=contract, expected_revision=state['revision'], approver='planner', idempotency_key='a')


def test_valid_planned_contract_is_approved(tmp_path):
    assert _approve(tmp_path, planned())['feature_state'] == 'READY'


@pytest.mark.parametrize('mutation,code', [
    (lambda d: d.pop('schema_version'), 'missing_schema_version'),
    (lambda d: d.update(schema_version=1), 'unsupported_schema_version'),
    (lambda d: d.update(schema_version=3), 'unsupported_schema_version'),
    (lambda d: d.update(schema_version=True), 'unsupported_schema_version'),
    (lambda d: d.update(schema_version='2'), 'unsupported_schema_version'),
    (lambda d: d['invariants'][0].update(case_ids=[]), 'invariant_uncovered'),
    (lambda d: d['invariants'][0].update(case_ids=['not-assigned']), 'invariant_uncovered'),
    (lambda d: d['invariants'][0].update(milestone_ids=['M9']), 'unknown_milestone'),
    (lambda d: d['invariants'][0].update(verification='vibes'), 'invalid_field'),
    (lambda d: d.pop('invariants'), 'high_risk_no_invariant'),
    (lambda d: d['milestones'][0].pop('failure_case_ids'), 'no_failure_path_case'),
    (lambda d: d['milestones'][0].update(failure_case_ids=['elsewhere']), 'failure_case_unassigned'),
])
def test_planning_output_refusals_at_contract_approval(tmp_path, mutation, code):
    from agentic_pipeline.controller import ControllerError
    data = planned()
    mutation(data)
    with pytest.raises(ControllerError) as failure:
        _approve(tmp_path, data)
    assert failure.value.code == code.upper()
    assert failure.value.category == 'TOOL_SCHEMA_ERROR'


def test_milestone_omitting_risk_and_surfaces_is_checked_as_high_controller():
    from agentic_pipeline.testing_contracts import ContractError, validate_planning_outputs
    data = planned()
    data.pop('invariants')
    for key in ('risk', 'surfaces'):
        data['milestones'][0].pop(key)
    with pytest.raises(ContractError) as failure:
        validate_planning_outputs(data)
    assert failure.value.code == 'HIGH_RISK_NO_INVARIANT'  # g0:allow:secrets #363 public refusal code, not a credential
    # defaulted controller surface is a write surface: a failure-path case is required too
    data = planned()
    for key in ('risk', 'surfaces', 'failure_case_ids'):
        data['milestones'][0].pop(key)
    with pytest.raises(ContractError) as failure:
        validate_planning_outputs(data)
    assert failure.value.code == 'NO_FAILURE_PATH_CASE'  # g0:allow:secrets #363 public refusal code, not a credential
    # with an invariant and a failure case the defaulted milestone is valid
    data = planned()
    for key in ('risk', 'surfaces'):
        data['milestones'][0].pop(key)
    validate_planning_outputs(data)


@pytest.mark.parametrize('mutation,code', [
    (lambda d: d.pop('schema_version'), 'missing_schema_version'),
    (lambda d: d.update(schema_version=1), 'unsupported_schema_version'),
])
def test_schema_version_refusals_say_re_plan(mutation, code):
    from agentic_pipeline.testing_contracts import ContractError, validate_planning_outputs
    data = planned()
    mutation(data)
    with pytest.raises(ContractError) as failure:
        validate_planning_outputs(data)
    assert failure.value.code == code.upper()
    assert 're-plan' in failure.value.required_action
    assert 'resubmit' not in failure.value.required_action


def test_other_refusals_keep_resubmit_action():
    from agentic_pipeline.testing_contracts import ContractError, validate_planning_outputs
    data = planned()
    data.pop('invariants')
    with pytest.raises(ContractError) as failure:
        validate_planning_outputs(data)
    assert 'resubmit' in failure.value.required_action


def test_low_risk_read_only_milestone_needs_neither_invariant_nor_failure_case():
    from agentic_pipeline.testing_contracts import validate_planning_outputs
    data = planned()
    data.pop('invariants')
    data['milestones'][0].update(risk='low', surfaces=['domain'])
    data['milestones'][0].pop('failure_case_ids')
    validate_planning_outputs(data)


# --- resolve_strategy consumes invariant verification methods (issue #147 part 2) ---

def _root():
    from pathlib import Path
    return Path(__file__).resolve().parents[2]


def _examples():
    import json
    from pathlib import Path
    return json.loads((Path(__file__).parent / 'fixtures' / 'invariant_examples.json').read_text(encoding='utf-8'))


def _resolve(example, invariants=None):
    from agentic_pipeline import testing_contracts as contracts
    return contracts.resolve_strategy(_root(), example['milestone'], example['surfaces'], example['risk'], 'served-postgresql', False,
                                      example['invariants'] if invariants is None else invariants)


@pytest.mark.parametrize('name', sorted(_examples()))
def test_example_contracts_produce_expected_layers_and_invariant_evidence(name):
    example = _examples()[name]
    strategy, skills = _resolve(example)
    layers = sorted(c['layer'] for c in strategy['checks'])
    assert layers == example['expected_layers'] and set(skills) == set(layers) | {'foundations'}
    linked = {c['layer']: c['invariant_ids'] for c in strategy['checks'] if 'invariant_ids' in c}
    assert linked == example['expected_invariant_ids']
    assert reports.validate_contract('strategy', strategy) == strategy
    from agentic_pipeline import testing_contracts as contracts
    for layer, ids in linked.items():
        if layer not in contracts.INVARIANT_LAYERS:
            continue
        cases = next(c['case_ids'] for c in strategy['checks'] if c['layer'] == layer)
        assert cases == sorted(c for i in example['invariants'] if i['id'] in ids for c in i['case_ids'])


def test_low_risk_contract_with_concurrency_invariant_requires_concurrency_layer():
    example = _examples()['concurrent-lease']
    without, _ = _resolve(example, invariants=[])
    with_inv, _ = _resolve(example)
    assert 'concurrency' not in {c['layer'] for c in without['checks']}
    assert 'concurrency' in {c['layer'] for c in with_inv['checks']}


def test_invariant_layers_union_with_risk_and_surface_layers_never_drop_them():
    from agentic_pipeline import testing_contracts as contracts
    inv = [{'id': 'INV-1', 'statement': 's', 'verification': 'concurrency', 'milestone_ids': ['P1'], 'case_ids': ['c']}]
    base, _ = contracts.resolve_strategy(_root(), 'P1', ['db', 'ui', 'bdd'], 'high', 'served-postgresql', True)
    both, _ = contracts.resolve_strategy(_root(), 'P1', ['db', 'ui', 'bdd'], 'high', 'served-postgresql', True, inv)
    base_layers = {c['layer'] for c in base['checks']}
    assert base_layers | {'concurrency'} == {c['layer'] for c in both['checks']}
    assert all('invariant_ids' not in c for c in base['checks'])
    for c in base['checks']:
        assert c in both['checks']


@pytest.mark.parametrize('method', ['vibes', 'Concurrency', '', None])
def test_unknown_invariant_method_is_rejected_by_strategy(method):
    from agentic_pipeline import testing_contracts as contracts
    example = _examples()['concurrent-lease']
    bad = copy.deepcopy(example['invariants'])
    bad[0]['verification'] = method
    with pytest.raises(contracts.ContractError) as failure:
        _resolve(example, invariants=bad)
    assert failure.value.code == 'INVALID_FIELD'


def test_every_method_maps_to_a_known_layer_or_none():
    from agentic_pipeline import testing_contracts as contracts
    assert set(contracts.INVARIANT_METHODS) == set(contracts.METHOD_LAYERS)
    assert all(layer is None or layer in contracts.LAYERS for layer in contracts.METHOD_LAYERS.values())
    assert set(contracts.INVARIANT_LAYERS) <= set(contracts.METHOD_LAYERS.values())
