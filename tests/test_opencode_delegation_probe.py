import importlib.util
import json
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    'opencode_probe', Path(__file__).resolve().parents[1] / 'scripts' / 'probe_opencode_delegation.py'
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def events():
    return [
        {'type': 'tool_use', 'sessionID': 'parent', 'part': {'tool': 'task', 'state': {
            'status': 'completed', 'input': {'subagent_type': 'explore'},
            'output': '<task id="child" state="completed"><task_result>HPROBE_123</task_result></task>',
            'metadata': {'parentSessionId': 'parent', 'sessionId': 'child'}}}},
        {'type': 'text', 'sessionID': 'parent', 'part': {'text': 'HPROBE_123'}},
        {'type': 'step_finish', 'sessionID': 'parent', 'part': {'reason': 'stop'}},
    ]


def encode(rows):
    return '\n'.join(json.dumps(row) for row in rows)


def test_receipt_requires_matching_completed_child_and_root():
    rows = events()
    assert probe.delegation_receipt(encode(rows), 'HPROBE_123') == 'parent'
    rows[0]['part']['state']['metadata']['parentSessionId'] = 'other'
    assert probe.delegation_receipt(encode(rows), 'HPROBE_123') is None


def test_unfinished_or_missing_child_result_is_not_success():
    rows = events()
    rows[0]['part']['state']['status'] = 'running'
    assert probe.delegation_receipt(encode(rows), 'HPROBE_123') is None
    assert probe.delegation_receipt(encode(events()[1:]), 'HPROBE_123') is None
    assert probe.delegation_receipt(encode(events()[:-1]), 'HPROBE_123') is None


def test_echoed_marker_and_out_of_order_events_do_not_count():
    rows = events()
    rows[0]['part']['state']['output'] = '<task id="child" state="completed"><error>HPROBE_123</error></task>'
    assert probe.delegation_receipt(encode(rows), 'HPROBE_123') is None
    rows = events()
    assert probe.delegation_receipt(encode([rows[1], rows[2], rows[0]]), 'HPROBE_123') is None


def test_malformed_event_shapes_fail_closed():
    for value in ('broken', [], 42):
        rows = events()
        rows[0]['part']['state']['metadata'] = value
        assert probe.delegation_receipt(encode(rows), 'HPROBE_123') is None
    assert probe.delegation_receipt(encode(events()) + '\nnot json', 'HPROBE_123') is None


def test_scratch_rejects_ancestor_repo_or_agent_configuration(tmp_path):
    scratch = tmp_path / 'project' / 'scratch'
    scratch.mkdir(parents=True)
    (scratch.parent / '.git').mkdir()
    assert not probe.safe_scratch(scratch)
    (scratch.parent / '.git').rmdir()
    (scratch.parent / 'AGENTS.md').write_text('instructions')
    assert not probe.safe_scratch(scratch)
