"""execute_layer judges an invariant layer from its JUnit report; a layer that ran nothing is a refusal."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import acceptance_executor as executor
from agentic_pipeline.testing_contracts import INVARIANT_LAYERS


def _argv(layer):
    return [sys.executable, '-m', 'pytest', 'tests', '-q', '-m', layer]


@pytest.fixture(autouse=True)
def _local_pytest(monkeypatch):
    # The real trusted argv starts with `uv run`; the tiny projects here have no uv project.
    monkeypatch.setattr(executor, 'invariant_layer_argv', _argv)


def project(tmp_path, body):
    root = tmp_path / 'proj'
    (root / 'tests').mkdir(parents=True)
    markers = ''.join(f'    {layer}\n' for layer in INVARIANT_LAYERS)
    (root / 'pytest.ini').write_text(f'[pytest]\nmarkers =\n{markers}')
    (root / 'tests' / 'test_x.py').write_text('import pytest\n' + body)
    return root


def refusal(root, tmp_path, layer='concurrency', argv=None, timeout=60):
    out = tmp_path / 'out'
    with pytest.raises(ValueError) as exc:
        executor.execute_layer(root, layer, argv or _argv(layer), out, timeout=timeout)
    return str(exc.value), json.loads((out / 'layer-receipt.json').read_text())


def test_passing_layer_gives_evidence(tmp_path):
    root = project(tmp_path, '@pytest.mark.concurrency\ndef test_a():\n    assert True\n\n'
                             '@pytest.mark.concurrency\ndef test_b():\n    assert True\n\n'
                             '@pytest.mark.concurrency\ndef test_c():\n    pytest.skip("x")\n\n'
                             'def test_unmarked():\n    assert False\n')
    out = tmp_path / 'out'
    evidence = executor.execute_layer(root, 'concurrency', _argv('concurrency'), out, timeout=60)
    assert evidence['layer'] == 'concurrency' and evidence['exit_code'] == 0
    assert evidence['counts'] == {'collected': 3, 'passed': 2, 'failed': 0, 'errors': 0, 'skipped': 1}
    assert evidence['command_argv'][-3:-1] == ['-m', 'concurrency'] or '-m' in evidence['command_argv']
    assert 'concurrency' in evidence['command_argv']
    assert evidence['report_sha256'] and len(evidence['report_sha256']) == 64
    assert 'source_sha' in evidence
    assert json.loads((out / 'layer-receipt.json').read_text()) == evidence


def test_zero_collected_is_refused(tmp_path):
    root = project(tmp_path, 'def test_a():\n    assert True\n')
    code, evidence = refusal(root, tmp_path)
    assert code == 'LAYER_COLLECTED_NO_TESTS' and evidence['refusal'] == code


def test_all_skipped_is_refused(tmp_path):
    root = project(tmp_path, '@pytest.mark.concurrency\ndef test_a():\n    pytest.skip("x")\n')
    assert refusal(root, tmp_path)[0] == 'LAYER_ALL_SKIPPED'


def test_failing_test_is_refused(tmp_path):
    root = project(tmp_path, '@pytest.mark.concurrency\ndef test_a():\n    assert False\n')
    code, evidence = refusal(root, tmp_path)
    assert code == 'LAYER_FAILED' and evidence['counts']['failed'] == 1 and evidence['exit_code'] == 1


def test_timeout_is_refused(tmp_path):
    root = project(tmp_path, 'import time\n@pytest.mark.concurrency\ndef test_a():\n    time.sleep(60)\n')
    code, evidence = refusal(root, tmp_path, timeout=2)
    assert code == 'LAYER_TIMEOUT' and evidence['exit_code'] is None


def test_missing_report_is_refused(tmp_path, monkeypatch):
    root = project(tmp_path, 'def test_a():\n    assert True\n')
    monkeypatch.setattr(executor, 'invariant_layer_argv', lambda layer: [sys.executable, '-c', 'pass'])
    out = tmp_path / 'out'
    with pytest.raises(ValueError, match='LAYER_REPORT_INVALID'):  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
        executor.execute_layer(root, 'concurrency', [sys.executable, '-c', 'pass'], out, timeout=30)
    assert json.loads((out / 'layer-receipt.json').read_text())['refusal'] == 'LAYER_REPORT_INVALID'  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum


def test_untrusted_argv_and_unknown_layer_never_run(tmp_path):
    root = project(tmp_path, 'def test_a():\n    assert True\n')
    marker = tmp_path / 'ran'
    evil = [sys.executable, '-c', f'open({str(marker)!r}, "w")']
    with pytest.raises(ValueError, match='LAYER_COMMAND_UNTRUSTED'):  # g0:allow:secrets docs/pipeline-v2/p1-testing.md public refusal enum
        executor.execute_layer(root, 'concurrency', evil, tmp_path / 'o1', timeout=30)
    with pytest.raises(ValueError, match='LAYER_UNKNOWN'):
        executor.execute_layer(root, 'unit', _argv('unit'), tmp_path / 'o2', timeout=30)
    assert not marker.exists() and not (tmp_path / 'o1').exists()


def test_real_trusted_argv_is_the_marker_run(monkeypatch):
    monkeypatch.undo()
    from agentic_pipeline.testing_contracts import invariant_layer_argv
    assert invariant_layer_argv('recovery') == ['uv', 'run', 'pytest', 'tests', '-q', '-m', 'recovery']


def test_strict_markers_accept_all_five_layers():
    # tests/conftest.py registers the markers from INVARIANT_LAYERS; the sample uses all five.
    repo = Path(__file__).resolve().parents[2]
    sample = repo / 'tests' / 'v2' / 'layer_markers_sample.py'
    run = subprocess.run([sys.executable, '-m', 'pytest', '--strict-markers', '-q', '-p', 'no:cacheprovider', str(sample)],
                         cwd=repo, text=True, capture_output=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert '5 passed' in run.stdout
