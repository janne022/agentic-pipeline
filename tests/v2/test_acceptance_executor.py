"""Executor provenance is checked independently of caller-supplied claims."""
import hashlib
import importlib.util
from pathlib import Path
import pytest


def executor():
    assert importlib.util.find_spec('hermes_pipeline.acceptance_executor'), 'independent acceptance executor is missing'
    from hermes_pipeline import acceptance_executor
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
