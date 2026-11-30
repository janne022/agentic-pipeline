"""Executor provenance is checked independently of caller-supplied claims."""
import hashlib
import importlib.util
from pathlib import Path
import pytest


def executor():
    assert importlib.util.find_spec('agentic_pipeline.acceptance_executor'), 'independent acceptance executor is missing'
    from agentic_pipeline import acceptance_executor
    return acceptance_executor


def test_harness_freeze_rejects_source_mutation_and_forged_baseline(tmp_path):
    module = executor()
    (tmp_path / 'features').mkdir()
    path = tmp_path / 'features' / 'x.feature'
    path.write_text('frozen contract')
    baseline = module.freeze(tmp_path)
    digest = module.digest(baseline)
    module.verify_frozen(tmp_path, baseline, digest)
    path.write_text('weakened contract')
    with pytest.raises(ValueError, match='HARNESS_CHANGED'):
        module.verify_frozen(tmp_path, baseline, digest)
    with pytest.raises(ValueError, match='UNTRUSTED_BASELINE'):
        module.verify_frozen(tmp_path, module.freeze(tmp_path), digest)


def test_harness_freeze_covers_split_controller_modules(tmp_path):
    module = executor()
    pkg = tmp_path / 'src' / 'agentic_pipeline'
    pkg.mkdir(parents=True)
    (pkg / 'controller.py').write_text('facade')
    core = pkg / '_controller_core.py'
    core.write_text('journal')
    baseline = module.freeze(tmp_path)
    assert 'src/agentic_pipeline/_controller_core.py' in baseline
    assert 'src/agentic_pipeline/controller.py' in baseline
    digest = module.digest(baseline)
    module.verify_frozen(tmp_path, baseline, digest)
    core.write_text('journal weakened')
    with pytest.raises(ValueError, match='HARNESS_CHANGED'):
        module.verify_frozen(tmp_path, baseline, digest)


def test_harness_freeze_covers_every_real_controller_module():
    module = executor()
    repo_root = Path(__file__).resolve().parents[2]
    existing = {str(p.relative_to(repo_root)) for p in (repo_root / 'src' / 'agentic_pipeline').glob('_controller_*.py') if p.is_file()}
    assert existing, 'expected at least one _controller_*.py module'
    assert existing <= set(module.freeze(repo_root))


def test_rebaseline_records_reviewed_change_and_invalidates_prior_evidence(tmp_path):
    module = executor()
    assert callable(getattr(module, 'rebaseline', None)), 'reviewed rebaseline event helper is missing'
    (tmp_path / 'features').mkdir()
    path = tmp_path / 'features' / 'x.feature'
    path.write_text('v1')
    old_map = module.freeze(tmp_path)
    old_digest = module.digest(old_map)
    path.write_text('v2')
    with pytest.raises(ValueError, match='REBASELINE_APPROVAL_REQUIRED'):  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
        module.rebaseline(tmp_path, old_map, old_digest, approver='', reason='updated step')
    event = module.rebaseline(tmp_path, old_map, old_digest, approver='planner', reason='clarified step')
    assert event['old_sha256'] == old_digest and event['new_sha256'] != old_digest
    assert event['changed_paths'] == ['features/x.feature']
    assert event['evidence_invalidated'] is True
    module.verify_frozen(tmp_path, event['baseline'], event['new_sha256'])


def test_artifact_admission_reads_bytes_and_refuses_escape_or_corruption(tmp_path):
    module = executor()
    path = tmp_path / 'trace.zip'
    path.write_bytes(b'actual artifact')
    row = {'path': 'trace.zip', 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    module.verify_artifacts(tmp_path, [row])
    path.write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='ARTIFACT_MISMATCH'):
        module.verify_artifacts(tmp_path, [row])
    row['path'] = '../escape'
    with pytest.raises(ValueError, match='ARTIFACT_PATH'):
        module.verify_artifacts(tmp_path, [row])
    link = tmp_path / 'alias.zip'
    link.symlink_to(path)
    with pytest.raises(ValueError, match='ARTIFACT_PATH'):
        module.verify_artifacts(tmp_path, [{'path': 'alias.zip', 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}])


def test_negative_control_rejects_green_or_unrelated_runner_failure():
    module = executor()
    assert callable(getattr(module, 'require_negative_control', None)), 'negative-control quality gate is missing'
    with pytest.raises(ValueError, match='VACUOUS_ORACLE'):
        module.require_negative_control({'exit_code': 0, 'result': {'passed': 1}, 'failures': []}, 'PERSISTENCE_ORACLE')
    with pytest.raises(ValueError, match='INVALID_RED'):
        module.require_negative_control({'exit_code': 1, 'result': None, 'failures': ['undefined step']}, 'PERSISTENCE_ORACLE')
    module.require_negative_control({'exit_code': 1, 'result': None, 'failures': ['AssertionError: PERSISTENCE_ORACLE']}, 'PERSISTENCE_ORACLE')
