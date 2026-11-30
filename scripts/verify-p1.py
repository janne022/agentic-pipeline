"""Explicit (non-default) real P1 harness/fault run; no fabricated runner results.

Run: uv run python scripts/verify-p1.py
Requires pinned pnpm install, Playwright Chromium and Docker. Outputs real local
receipts; does not certify all later-phase delivery.feature scenarios or final QA.
"""
import json
from pathlib import Path
import subprocess
import uuid
import yaml

from agentic_pipeline.acceptance_executor import execute, require_negative_control, digest, freeze, verify_frozen, verify_staged_skills
from agentic_pipeline.testing_contracts import resolve_strategy, require_boundary, admit_check, ContractError
from agentic_pipeline.testing_contracts import validate_contract

root = Path(__file__).resolve().parents[1]
out = root / '.apipe/artifacts/pipeline-v2' / f'p1-{uuid.uuid4()}'
out.mkdir(mode=0o700)
results = {}
baseline = freeze(root)
baseline_digest = digest(baseline)
contract = validate_contract('feature', yaml.safe_load((root / 'contracts/pipeline-v2-p1.yaml').read_text()))
assert contract['contract_sha256'] == digest((root / 'features/pipeline-v2/delivery.feature').read_bytes())


def run(label, **kwargs):
    receipt = execute(root, out / label, **kwargs)
    results[label] = {'exit_code': receipt['exit_code'], 'rejection': receipt['rejection'],
                      'receipt': str((out / label / 'receipt.json').relative_to(root))}
    return receipt


happy = run('happy')
assert happy['result']['passed'] == 1 and happy['rejection'] is None
assert happy.get('evidence'), 'executor must emit schema-validated source/contract/harness/fixture evidence'
security = run('frozen-db-scenario', tags='@db', name='^Real PostgreSQL authorization and persistence are exercised$')
assert security['result']['passed'] == 1 and security['rejection'] is None
for label, mutation, oracle, expected in [
    ('missing-persistence', 'missing-persistence', '', 'PERSISTENCE_ORACLE'),
    ('broken-authorization', 'broken-authorization', '', 'TENANT_READ_ORACLE'),
    ('no-op', '', 'no-op', 'MISSING_RUNTIME_ASSERTION'),
    ('preview', 'preview', '', 'SERVED_ROUTE_ORACLE'),
    ('failed-hook', 'failed-hook', '', 'INJECTED_HOOK_FAILURE'),  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public fault enum, not a credential
]:
    require_negative_control(run(label, mutation=mutation, oracle=oracle), expected)
for label, tags in [('zero-selected', '@does-not-exist'), ('excluded-security', '@p1 and not @security')]:
    receipt = run(label, tags=tags)
    assert receipt['rejection'] == 'EMPTY_SELECTION'
skipped = run('skipped', mutation='skip')
assert skipped['rejection'] == 'NONPASS'
for injected in ('undefined', 'pending', 'skipped'):
    receipt = run(f'actual-{injected}-step', injection=injected)
    assert receipt['rejection'] == 'NONPASS'
weak = run('weak-oracle-missing-persistence', mutation='missing-persistence', oracle='vacuous')
try:
    require_negative_control(weak, 'PERSISTENCE_ORACLE')
except ValueError as error:
    assert 'VACUOUS_ORACLE' in str(error)
    results['weak-oracle-missing-persistence']['quality_gate'] = 'VACUOUS_ORACLE'
else:
    raise AssertionError('weak oracle escaped negative-control quality gate')
for required, actual in [('integration', 'unit'), ('postgresql-rls', 'mock-db'), ('real-served-browser', 'frontend-preview'), ('live-oauth', 'synthetic-session')]:
    try:
        require_boundary(required, actual)
    except ContractError as error:
        results[f'{actual}-substitution'] = {'gate': error.code, 'scope': 'boundary-contract-test-not-live-evidence'}
    else:
        raise AssertionError('weaker boundary was accepted')
strategy, skills = resolve_strategy(root, 'P1', ['db', 'ui', 'bdd'], 'high', 'served-postgresql', True)
def observed_environment(receipt, layer):
    directory = Path(receipt['command_argv'][receipt['command_argv'].index('--format') + 1].removeprefix('json:')).parent
    fixtures = [json.loads(p.read_text()) for p in directory.rglob('fixture.json')]
    assert len(fixtures) == 1 and fixtures[0]['observed_role'] == 'f|f' and fixtures[0]['observed_rls'] == 't|t'
    fixture = fixtures[0]
    assert fixture['environment'] == 'real-served-browser-postgresql-rls'
    assert fixture['auth'] == 'synthetic-session' and fixture['network'] == 'none'
    return {'integration': 'postgresql-rls', 'security': 'postgresql-rls', 'browser-e2e': 'real-served-browser',
            'bdd-acceptance': 'cucumber', 'accessibility': 'limited-label-and-geometry', 'visual-regression': 'screenshots-without-reviewed-baseline'}[layer]

for check in strategy['checks']:
    if check['layer'] == 'unit':
        continue  # Separate actual pytest/JUnit receipt, never relabel Cucumber as unit.
    receipt = security if check['layer'] in {'integration', 'security'} else happy
    observed = {'layer': check['layer'], 'environment': observed_environment(receipt, check['layer']),
                'case_ids': receipt['result']['scenario_ids'], 'exit_code': receipt['exit_code'],
                'skill_sha256': digest(skills[check['layer']].encode()),
                'measurement': 'NOT_MEASURED' if check['layer'] in {'accessibility', 'visual-regression'} else 'measured'}
    try:
        admit_check(check, observed)
    except ContractError as error:
        assert check['layer'] in {'accessibility', 'visual-regression'}
        results[f'{check["layer"]}-required-gate'] = {'gate': error.code, 'reason': 'limited measurements cannot certify the full required layer'}
    else:
        assert check['layer'] not in {'accessibility', 'visual-regression'}
        results[f'{check["layer"]}-required-gate'] = {'gate': 'measured-harness-subset', 'receipt': receipt['run_id']}
(out / 'strategy.json').write_text(json.dumps(strategy, indent=2))
(out / 'loaded-skills.json').write_text(json.dumps({key: digest(text.encode()) for key, text in skills.items()}, indent=2))
staged = verify_staged_skills(root, out / 'staged-profiles')
(out / 'staged-skills.json').write_text(json.dumps(staged, indent=2))
results['staged-skills'] = {'install_exit': staged['install_exit'], 'check_exit': staged['check_exit'],
                            'drift_exit': staged['drift_exit'], 'repair_check_exit': staged['repair_check_exit'],
                            'receipt': str((out / 'staged-skills.json').relative_to(root))}
# Future phases remain visible, never folded into P1's passing subset.
full = subprocess.run(['pnpm', 'exec', 'cucumber-js', '--config', 'cucumber.mjs', '--dry-run', '--format', f'json:{out / "full-discovery.json"}'], cwd=root, capture_output=True, text=True)
(out / 'full-discovery.log').write_text(full.stdout + full.stderr)
raw = json.loads((out / 'full-discovery.json').read_text())
statuses = {}
for feature in raw:
    for case in feature['elements']:
        for step in case['steps']:
            status = step['result']['status']
            statuses[status] = statuses.get(status, 0) + 1
summary = {'p1_harness_subset': results, 'full_suite_discovery_exit': full.returncode,
           'full_suite_step_statuses': statuses, 'full_suite_classification': 'INCOMPLETE: later phase bindings remain undefined; dry run is NOT RED behavior evidence',
           'harness_sha256': digest(freeze(root)), 'visual_regression': 'NOT_MEASURED',
           'accessibility': 'limited-role-name-and-geometry-only',
           'skill_install': 'STAGED_VERIFIED: disposable profile root install, HEAD ref check, byte-drift refusal and repair passed; live profiles untouched',
           'p1_gate_passed': True, 'program_complete': False}
(out / 'summary.json').write_text(json.dumps(summary, indent=2))
verify_frozen(root, baseline, baseline_digest)
(out / 'harness-freeze.json').write_text(json.dumps({'sha256': baseline_digest, 'files': baseline}, indent=2))
print(json.dumps({'artifact_directory': str(out), 'summary': summary}, indent=2))
