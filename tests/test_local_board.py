import http.client
import json
import sqlite3
import sys
import threading

import pytest

from agentic_pipeline.controller import Controller, ControllerError
from agentic_pipeline.local_board import PAGE, BoardServer, init_controller_database, is_controller_database, main


@pytest.fixture
def board(tmp_path):
    controller = Controller(tmp_path / 'controller.db', root=tmp_path)
    server = BoardServer(controller)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, controller
    server.shutdown()
    server.server_close()
    thread.join()


def call(server, method, path, data=None, **headers):
    conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
    conn.request(method, path, body=json.dumps(data) if data is not None else None, headers=headers)
    response = conn.getresponse()
    raw = response.read()
    code = response.status
    conn.close()
    return code, json.loads(raw) if response.getheader('Content-Type', '').startswith('application/json') else raw


def headers(server):
    return {'Origin': f'http://127.0.0.1:{server.server_port}', 'X-Board-Token': server.token,
            'Content-Type': 'application/json'}


def test_create_edit_and_reject_stale_revision(board, tmp_path):
    server, controller = board
    body = {'feature_id': 'card-a', 'repository': 'owner/repo', 'worktree_path': str(tmp_path),
            'branch': 'main', 'base_sha': 'a' * 40, 'idempotency_key': 'create-a'}
    assert call(server, 'POST', '/api/cards', body, **headers(server))[0] == 200
    assert call(server, 'GET', '/api/cards')[1]['cards'][0]['feature_id'] == 'card-a'
    edit = {'title': 'A title', 'description': 'Details', 'expected_revision': 1, 'idempotency_key': 'edit-a'}
    assert call(server, 'POST', '/api/cards/card-a', edit, **headers(server))[0] == 200
    edit.update(title='Old edit', idempotency_key='edit-b')
    assert call(server, 'POST', '/api/cards/card-a', edit, **headers(server))[0] == 409
    assert controller.get_feature('card-a')['card']['title'] == 'A title'
    status, details = call(server, 'GET', '/api/cards/card-a')
    assert status == 200 and len(details['events']) == 2


def test_cross_origin_missing_token_and_rebinding_host_cannot_write(board, tmp_path):
    server, controller = board
    body = {'feature_id': 'card-a', 'repository': 'owner/repo', 'worktree_path': str(tmp_path),
            'branch': 'main', 'base_sha': 'a' * 40, 'idempotency_key': 'create-a'}
    assert call(server, 'POST', '/api/cards', body, Origin='http://evil.example', **{'X-Board-Token': server.token, 'Content-Type': 'application/json'})[0] == 403
    assert call(server, 'POST', '/api/cards', body, Origin=f'http://127.0.0.1:{server.server_port}', **{'Content-Type': 'application/json'})[0] == 403
    assert call(server, 'GET', '/api/cards', Host=f'evil.example:{server.server_port}')[0] == 403
    assert controller.list_feature_cards() == []


def test_dependency_edit_is_revision_checked_and_visible(board, tmp_path):
    server, controller = board
    for name in ('card-a', 'card-b'):
        body = {'feature_id': name, 'repository': 'owner/repo', 'worktree_path': str(tmp_path),
                'branch': 'main', 'base_sha': 'a' * 40, 'idempotency_key': 'create-' + name}
        assert call(server, 'POST', '/api/cards', body, **headers(server))[0] == 200
    body = {'dependencies': ['card-b'], 'expected_revision': 1, 'idempotency_key': 'set-deps'}
    assert call(server, 'POST', '/api/cards/card-a/dependencies', body, Origin='http://evil.example',
                **{'X-Board-Token': server.token, 'Content-Type': 'application/json'})[0] == 403
    code, result = call(server, 'POST', '/api/cards/card-a/dependencies', body, **headers(server))
    assert code == 200 and result['feature']['feature_dependencies'] == ['card-b']
    assert result['feature']['next_safe_action'] == 'WAIT_FOR_DEPENDENCIES'  # g0:allow:secrets docs/portable-lifecycle-contract.md public state label
    stale = {'dependencies': [], 'expected_revision': 1, 'idempotency_key': 'stale'}
    assert call(server, 'POST', '/api/cards/card-a/dependencies', stale, **headers(server))[0] == 409
    code, detail = call(server, 'GET', '/api/cards/card-a')
    assert code == 200 and detail['feature']['feature_dependencies'] == ['card-b']
    assert controller.verify_journal_replay('card-a')


def test_existing_outbox_is_reported_but_clearing_dependencies_is_allowed(board, tmp_path):
    server, controller = board
    body = {'feature_id': 'card-a', 'repository': 'owner/repo', 'worktree_path': str(tmp_path),
            'branch': 'main', 'base_sha': 'a' * 40, 'idempotency_key': 'create-a'}
    assert call(server, 'POST', '/api/cards', body, **headers(server))[0] == 200
    assert not call(server, 'GET', '/api/cards/card-a')[1]['feature']['dependency_add_blocked']
    controller.enqueue_outbox('card-a', action_type='native_review_handoff', target_id='task',
                              payload={}, idempotency_key='outbox')
    feature = call(server, 'GET', '/api/cards/card-a')[1]['feature']
    assert feature['dependency_editable'] and feature['dependency_add_blocked']
    clear = {'dependencies': [], 'expected_revision': feature['revision'], 'idempotency_key': 'clear'}
    code, result = call(server, 'POST', '/api/cards/card-a/dependencies', clear, **headers(server))
    assert code == 200 and result['feature']['dependency_add_blocked']


def test_only_documented_fields_and_actions_are_accepted(board):
    server, _ = board
    assert call(server, 'POST', '/api/review', {}, **headers(server))[0] == 404
    assert call(server, 'POST', '/api/cards', {'ci_state': 'SUCCESS'}, **headers(server))[0] == 400
    assert call(server, 'GET', '/')[0] == 200


def test_board_responses_omit_controller_lease_identifiers(board, tmp_path, monkeypatch):
    server, controller = board

    def with_lease(state):
        state['milestones']['m1'] = {'id': 'm1', 'ordinal': 0, 'state': 'ACTIVE',
                                     'depends_on': [], 'active_lease_id': 'private-lease'}
        state['active_leases'] = [{'milestone_id': 'm1', 'worker_id': 'worker',
                                   'run_id': 'run', 'lease_id': 'private-lease'}]
        return state

    for method in ('create_feature', 'get_feature', 'update_feature_card'):
        original = getattr(controller, method)
        monkeypatch.setattr(controller, method, lambda *a, _original=original, **kw: with_lease(_original(*a, **kw)))
    body = {'feature_id': 'card-a', 'repository': 'owner/repo', 'worktree_path': str(tmp_path),
            'branch': 'main', 'base_sha': 'a' * 40, 'idempotency_key': 'create-a'}
    edit = {'title': 'Title', 'description': 'Details', 'expected_revision': 1, 'idempotency_key': 'edit-a'}
    for method, path, payload in [('POST', '/api/cards', body), ('GET', '/api/cards/card-a', None),
                                  ('POST', '/api/cards/card-a', edit)]:
        code, response = call(server, method, path, payload, **(headers(server) if method == 'POST' else {}))
        assert code == 200 and 'private-lease' not in json.dumps(response)
        assert response['feature']['active_leases'] == [{'milestone_id': 'm1', 'worker_id': 'worker', 'run_id': 'run'}]
        assert response['feature']['milestones']['m1']['state'] == 'ACTIVE'


def test_foreign_database_is_refused_without_modification(tmp_path, monkeypatch):
    db = tmp_path / 'foreign.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE tasks (id TEXT PRIMARY KEY)')
    before = db.read_bytes()
    assert not is_controller_database(db)
    monkeypatch.setattr(sys, 'argv', ['local_board', '--db', str(db)])
    with pytest.raises(SystemExit):
        main()
    assert db.read_bytes() == before


def test_existing_controller_database_is_detected(board):
    _, controller = board
    assert is_controller_database(controller.db_path)


def test_create_database_never_overwrites_existing_path(tmp_path):
    db = tmp_path / 'new.db'
    controller = init_controller_database(db)
    assert controller.list_feature_cards() == [] and is_controller_database(db)
    before = db.read_bytes()
    with pytest.raises(FileExistsError):
        init_controller_database(db)
    assert db.read_bytes() == before


def test_foreign_wal_database_is_not_modified(tmp_path):
    db = tmp_path / 'foreign-wal.db'
    with sqlite3.connect(db) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('CREATE TABLE tasks (id TEXT PRIMARY KEY)')
        conn.commit()
        files_before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
        assert not is_controller_database(db)
        assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == files_before


@pytest.mark.parametrize('field,value', [
    ('worktree_path', 'relative/dir'),
    ('worktree_path', '{tmp}/../escape'),
    ('worktree_path', '{tmp}/does-not-exist'),
    ('worktree_path', '{tmp}/controller.db'),
    ('repository', 'not-a-slug'),
    ('repository', '../../etc'),
])
def test_create_rejects_unsafe_worktree_path_or_repository(board, tmp_path, field, value):
    server, controller = board
    (tmp_path / 'controller.db').touch()
    body = {'feature_id': 'card-x', 'repository': 'owner/repo', 'worktree_path': str(tmp_path),
            'branch': 'main', 'base_sha': 'a' * 40, 'idempotency_key': 'create-x'}
    body[field] = value.replace('{tmp}', str(tmp_path))
    status, result = call(server, 'POST', '/api/cards', body, **headers(server))
    assert status == 400
    assert result['error'] in {'invalid_worktree_path', 'invalid_repository'}
    assert call(server, 'GET', '/api/cards')[1]['cards'] == []


@pytest.mark.parametrize("code,status", [
    ("stale_revision", 409), ("idempotency_payload_conflict", 409), ("feature_already_exists", 409),
    ("invalid_repository", 400), ("anything_else", 400),
])
def test_board_error_table_maps_write_errors_and_hides_read_causes(code, status):
    from agentic_pipeline.controller import ControllerError
    from agentic_pipeline.local_board import board_error_reply
    exc = ControllerError(code, "$.x", "expected", "actual")
    assert board_error_reply(exc, read=False)[0] == status
    assert board_error_reply(exc, read=False)[1]["error"] == code
    assert board_error_reply(exc, read=True) == (404, {"error": "not_found"})


def test_history_endpoint_is_read_only_loopback_only_and_omits_private_fields(board, tmp_path):
    server, controller = board
    body = {'feature_id': 'card-a', 'repository': 'owner/repo', 'worktree_path': str(tmp_path),
            'branch': 'main', 'base_sha': 'a' * 40, 'idempotency_key': 'create-a'}
    assert call(server, 'POST', '/api/cards', body, **headers(server))[0] == 200
    edit = {'title': 'T', 'description': 'D', 'expected_revision': 1, 'idempotency_key': 'edit-a'}
    assert call(server, 'POST', '/api/cards/card-a', edit, **headers(server))[0] == 200
    before = controller.list_events('card-a')
    status, data = call(server, 'GET', '/api/cards/card-a/history')
    assert status == 200 and len(data['events']) == len(before) == 2
    assert [e['seq'] for e in data['events']] == sorted(e['seq'] for e in data['events'])
    allowed = {'seq', 'event_type', 'occurred_at', 'actor_role', 'milestone_id', 'run_id', 'new_revision'}
    assert all(set(e) == allowed for e in data['events'])
    # Host check applies as for the other reads.
    assert call(server, 'GET', '/api/cards/card-a/history', Host=f'evil.example:{server.server_port}')[0] == 403
    # Unknown features are indistinguishable from forbidden reads.
    unknown = '/api/cards/' + 'nope' + '/history'
    missing = call(server, 'GET', unknown)
    assert missing[0] == 404
    assert missing[1] == {'error': 'not_found'}
    # No write is possible through the history path, even with a valid token.
    forged = headers(server)
    assert call(server, 'POST', '/api/cards/card-a/history', edit, **forged)[0] == 405
    assert call(server, 'POST', '/api/cards/card-a/history', edit)[0] == 403
    assert controller.list_events('card-a') == before


def _contract():
    return {
        "id": "board", "version": 1, "schema_version": 2, "contract_sha256": "a" * 64,
        "requirements": [{"id": "REQ-1", "description": "one", "assurance": [{"kind": "scenario", "reference": "s;one"}]}],
        "coverage": [{"requirement_id": "REQ-1", "case_ids": ["s;one", "s;fails"], "layer": "unit"}],
        "milestones": [{"id": "M1", "depends_on": [], "requirements": ["REQ-1"], "case_ids": ["s;one", "s;fails"],
                        "failure_case_ids": ["s;fails"], "surfaces": ["controller"], "risk": "low",
                        "architecture": "controller-sqlite", "visible_behavior": False}],
    }


def _leased(controller, tmp_path, fid='card-a'):
    state = controller.create_feature(fid, repository='owner/repo', worktree_path=str(tmp_path), branch='main',
                                      base_sha='a' * 40, idempotency_key='create-' + fid)
    state = controller.approve_contract(fid, contract=_contract(), expected_revision=state['revision'],
                                        approver='planner', idempotency_key='approve-' + fid)
    return controller.acquire_lease(fid, 'M1', worker_id='w', run_id='r', expected_revision=state['revision'],
                                    idempotency_key='lease-' + fid)['state']


def _action(state, key, **extra):
    return {'milestone_id': 'M1', 'expected_revision': state['revision'], 'idempotency_key': key, **extra}


@pytest.mark.parametrize('action,extra,milestone_state', [
    ('checkpoint', {}, 'CHECKPOINTED'),
    ('request-verification', {}, 'VERIFYING'),
    ('block', {'reason': 'waiting on upstream'}, 'BLOCKED_EXTERNAL'),
])
def test_board_transition_request_succeeds_through_controller(board, tmp_path, action, extra, milestone_state):
    server, controller = board
    state = _leased(controller, tmp_path)
    code, result = call(server, 'POST', f'/api/cards/card-a/actions/{action}', _action(state, 'k1', **extra),
                        **headers(server))
    assert code == 200, result
    assert result['feature']['milestones']['M1']['state'] == milestone_state
    assert result['feature']['revision'] == state['revision'] + 1
    assert 'lease_id' not in json.dumps(result)
    assert controller.verify_journal_replay('card-a')


@pytest.mark.parametrize('action', ['checkpoint', 'request-verification', 'block'])
def test_board_transition_refuses_stale_revision_and_missing_token(board, tmp_path, action):
    server, controller = board
    state = _leased(controller, tmp_path)
    extra = {'reason': 'x'} if action == 'block' else {}
    path = f'/api/cards/card-a/actions/{action}'
    stale = _action(state, 'k1', **extra)
    stale['expected_revision'] -= 1
    code, result = call(server, 'POST', path, stale, **headers(server))
    assert code == 409 and result['error'] == 'stale_revision' and result['message']
    body = _action(state, 'k2', **extra)
    assert call(server, 'POST', path, body, Origin=f'http://127.0.0.1:{server.server_port}',
                **{'Content-Type': 'application/json'})[0] == 403
    assert call(server, 'POST', path, body, Origin='http://evil.example',
                **{'X-Board-Token': server.token, 'Content-Type': 'application/json'})[0] == 403
    assert controller.get_feature('card-a')['revision'] == state['revision']


def test_board_transition_refuses_bad_bodies_and_runless_milestones(board, tmp_path):
    server, controller = board
    state = _leased(controller, tmp_path)
    path = '/api/cards/card-a/actions/checkpoint'  # g0:allow:secrets #133 public API path, not a credential
    assert call(server, 'POST', path, _action(state, 'k', lease_id='forged'), **headers(server))[0] == 400
    assert call(server, 'POST', path, _action(state, 'k', ) | {'expected_revision': '1'}, **headers(server))[0] == 400
    assert call(server, 'POST', '/api/cards/card-a/actions/block', _action(state, 'k'), **headers(server))[0] == 400  # g0:allow:secrets #133 public API path, not a credential
    assert call(server, 'POST', '/api/cards/card-a/actions/block', _action(state, 'k', reason=' '), **headers(server))[0] == 400  # g0:allow:secrets #133 public API path, not a credential
    assert call(server, 'POST', path, _action(state, 'k') | {'milestone_id': 'M9'}, **headers(server))[1]['error'] == 'no_active_lease'
    assert controller.get_feature('card-a')['revision'] == state['revision']
    # After a checkpoint the milestone has no active run, so a repeat request is refused by the controller.
    assert call(server, 'POST', path, _action(state, 'k1'), **headers(server))[0] == 200
    code, result = call(server, 'POST', path, _action(controller.get_feature('card-a'), 'k2'), **headers(server))
    assert code == 400 and result['error'] == 'no_active_lease' and result['message']


@pytest.mark.parametrize('action', ['approve', 'merge', 'release', 'cancel', 'approve-contract', 'land', ''])
def test_board_has_no_approve_merge_release_or_cancel_endpoint(board, tmp_path, action):
    server, controller = board
    state = _leased(controller, tmp_path)
    for path in (f'/api/cards/card-a/actions/{action}', f'/api/cards/card-a/{action}', f'/api/{action}'):
        code, _ = call(server, 'POST', path, _action(state, 'k'), **headers(server))
        assert code in (400, 404)
    assert controller.get_feature('card-a')['revision'] == state['revision']


def test_board_page_offers_only_the_three_permitted_requests():
    from agentic_pipeline.local_board import BOARD_ACTIONS, PAGE
    assert BOARD_ACTIONS == ('checkpoint', 'block', 'request-verification')
    import re
    page = PAGE.read_text(encoding='utf-8').lower()
    labels = set(re.findall(r"\['([a-z-]+)','([^']+)'\]", page))
    assert {a for a, _ in labels if a in BOARD_ACTIONS} == set(BOARD_ACTIONS)
    assert not [t for _, t in labels if re.search(r'approve|merge|release|cancel', t)]
    for banned in ('approve contract', 'cancel feature', 'merge feature', 'release lease'):
        assert banned not in page


def _worker_kwargs(state, key):
    return dict(lease_id=state['active_leases'][0]['lease_id'], head_sha=state['head_sha'],
                expected_revision=state['revision'], idempotency_key=key)


@pytest.mark.parametrize('action,extra', [('checkpoint', {}), ('request-verification', {}),
                                          ('block', {'reason': 'waiting on upstream'})])
def test_board_request_is_journaled_and_shown_as_human_board(board, tmp_path, action, extra):
    server, controller = board
    state = _leased(controller, tmp_path)
    code, _ = call(server, 'POST', f'/api/cards/card-a/actions/{action}', _action(state, 'k1', **extra),
                   **headers(server))
    assert code == 200
    assert controller.list_events('card-a')[-1]['actor_role'] == 'human-board'
    code, history = call(server, 'GET', '/api/cards/card-a/history')
    assert code == 200 and history['events'][-1]['actor_role'] == 'human-board'
    assert controller.verify_journal_replay('card-a')


def test_worker_calls_stay_worker_and_invalid_or_mismatched_actor_is_refused(board, tmp_path):
    _, controller = board
    state = _leased(controller, tmp_path)
    kw = _worker_kwargs(state, 'w1')
    for bad in ('controller', '', 'Worker', None):
        with pytest.raises(ControllerError) as err:
            controller.record_checkpoint('card-a', 'M1', changed_paths=[], tests_run=[], open_criteria=[],
                                         owned_resources=[], next_command=[], actor_role=bad, **kw)
        assert err.value.code == 'invalid_actor_role'
    with pytest.raises(ControllerError):
        controller.request_milestone_verification('card-a', 'M1', summary='s', actor_role='x', **kw)
    with pytest.raises(ControllerError):
        controller.handle_native_compatibility_request('card-a', 'M1', native_action='kanban_block',
                                                        reason='r', external_prerequisite='r', actor_role='x', **kw)
    assert controller.get_feature('card-a')['revision'] == state['revision']
    controller.record_checkpoint('card-a', 'M1', changed_paths=[], tests_run=[], open_criteria=[],
                                 owned_resources=[], next_command=[], **kw)
    assert controller.list_events('card-a')[-1]['actor_role'] == 'worker'
    # A replay of the same key under another actor is a payload conflict, not the other actor's receipt.
    with pytest.raises(ControllerError) as err:
        controller.record_checkpoint('card-a', 'M1', changed_paths=[], tests_run=[], open_criteria=[],
                                     owned_resources=[], next_command=[], actor_role='human-board', **kw)
    assert err.value.code == 'idempotency_payload_conflict'


@pytest.mark.parametrize('raw', [json.dumps([1, 2]), json.dumps('x'), '3', 'not json'])
def test_card_get_survives_non_object_contract_json(board, tmp_path, raw):
    server, controller = board
    controller.create_feature('card-n', repository='owner/repo', worktree_path=str(tmp_path), branch='main',
                              base_sha='a' * 40, idempotency_key='create-n')
    db = sqlite3.connect(tmp_path / 'controller.db')
    db.execute("UPDATE features SET contract_json = ? WHERE feature_id = 'card-n'", (raw,))
    db.commit()
    db.close()
    code, data = call(server, 'GET', '/api/cards/card-n')
    assert code == 200
    assert data['feature']['product_direction']['state'] == 'not_required'


def test_board_shows_product_direction_state_and_approver(board, tmp_path):
    from agentic_pipeline.controller import product_direction_hash
    server, controller = board
    (tmp_path / 'design').mkdir()
    for name in ('PRODUCT.md', 'DESIGN.md', 'design/APPROVED.md'):
        (tmp_path / name).write_text(name + '\n')
    state = controller.create_feature('card-a', repository='owner/repo', worktree_path=str(tmp_path), branch='main',
                                      base_sha='a' * 40, idempotency_key='create-a')
    contract = dict(_contract(), requires_product_direction=True)
    controller.approve_contract('card-a', contract=contract, expected_revision=state['revision'],
                                approver='planner', idempotency_key='approve-a')

    def shown():
        code, data = call(server, 'GET', '/api/cards/card-a')
        assert code == 200
        return data['feature']['product_direction']

    assert shown()['state'] == 'pending' and shown()['approver'] is None
    old = product_direction_hash(tmp_path)
    controller.approve_product_direction('card-a', approver='owner-jane', requester='designer', artifact_hash=old)
    pd = shown()
    assert pd['state'] == 'approved' and pd['approver'] == 'owner-jane' and pd['approved_artifact_hash'] == old
    assert set(pd) == {'required', 'state', 'current_artifact_hash', 'approved_artifact_hash', 'approver', 'approved_at',
                  'approved_for_feature'}
    (tmp_path / 'DESIGN.md').write_text('changed\n')
    pd = shown()
    assert pd['state'] == 'stale' and pd['approved_artifact_hash'] == old
    assert pd['current_artifact_hash'] != old
    page = call(server, 'GET', '/')[1].decode()
    assert 'Product direction' in page and 'not authenticated' in page and 're-approval' in page


def test_card_payload_carries_read_only_traceability_summary(board, tmp_path):
    server, controller = board
    body = {'feature_id': 'card-t', 'repository': 'owner/repo', 'worktree_path': str(tmp_path),
            'branch': 'b', 'base_sha': '0' * 40, 'idempotency_key': 'create-t'}
    assert call(server, 'POST', '/api/cards', body, **headers(server))[0] == 200
    feature = call(server, 'GET', '/api/cards/card-t')[1]['feature']
    assert feature['traceability'] == {'verified': 0, 'missing': 0, 'stale': 0, 'unsupported': 0}
    contract = {'requirements': [{'id': 'R1'}, {'id': 'R2'}], 'coverage': [{'requirement_id': 'R1', 'case_ids': ['c1']}],
                'milestones': []}
    with sqlite3.connect(controller.db_path) as conn:
        conn.execute('UPDATE features SET contract_json = ? WHERE feature_id = ?', (json.dumps(contract), 'card-t'))
    summary = call(server, 'GET', '/api/cards/card-t')[1]['feature']['traceability']
    assert summary == {'verified': 0, 'missing': 2, 'stale': 0, 'unsupported': 0}
    assert 'Traceability' in PAGE.read_text(encoding='utf-8')


@pytest.mark.parametrize('bad', [{'requirements': 'R1'}, {'requirements': [1]}])
def test_card_read_survives_a_malformed_contract(board, tmp_path, bad):
    server, controller = board
    body = {'feature_id': 'card-m', 'repository': 'owner/repo', 'worktree_path': str(tmp_path),
            'branch': 'b', 'base_sha': '0' * 40, 'idempotency_key': 'create-m'}
    assert call(server, 'POST', '/api/cards', body, **headers(server))[0] == 200
    with sqlite3.connect(controller.db_path) as conn:
        conn.execute('UPDATE features SET contract_json = ? WHERE feature_id = ?', (json.dumps(bad), 'card-m'))
    status, payload = call(server, 'GET', '/api/cards/card-m')[:2]
    assert status == 200
    assert payload['feature']['traceability'] is None


def _many_events(board, tmp_path, edits):
    server, controller = board
    body = {'feature_id': 'card-a', 'repository': 'owner/repo', 'worktree_path': str(tmp_path),
            'branch': 'main', 'base_sha': 'a' * 40, 'idempotency_key': 'create-a'}
    assert call(server, 'POST', '/api/cards', body, **headers(server))[0] == 200
    for i in range(edits):
        edit = {'title': f'T{i}', 'description': 'D', 'expected_revision': i + 1, 'idempotency_key': f'edit-{i}'}
        assert call(server, 'POST', '/api/cards/card-a', edit, **headers(server))[0] == 200
    return server, controller


def test_history_default_limit_is_200_and_reports_older_events(board, tmp_path):
    server, controller = _many_events(board, tmp_path, 204)  # 205 events with create
    all_seqs = [e['seq'] for e in controller.list_events('card-a')]
    assert len(all_seqs) == 205
    code, data = call(server, 'GET', '/api/cards/card-a/history')
    assert code == 200
    assert [e['seq'] for e in data['events']] == all_seqs[-200:]
    assert data['next_before_seq'] == all_seqs[-200]


def test_history_small_feature_has_no_next_cursor(board, tmp_path):
    server, _ = _many_events(board, tmp_path, 2)
    code, data = call(server, 'GET', '/api/cards/card-a/history')
    assert code == 200 and len(data['events']) == 3 and data['next_before_seq'] is None
    code, data = call(server, 'GET', '/api/cards/card-a/history?limit=3')
    assert code == 200 and len(data['events']) == 3 and data['next_before_seq'] is None


def test_history_limit_and_before_seq_page_back_to_the_start(board, tmp_path):
    server, controller = _many_events(board, tmp_path, 6)  # 7 events
    all_seqs = [e['seq'] for e in controller.list_events('card-a')]
    code, page1 = call(server, 'GET', '/api/cards/card-a/history?limit=3')
    assert code == 200 and [e['seq'] for e in page1['events']] == all_seqs[-3:]
    assert page1['next_before_seq'] == all_seqs[-3]
    code, page2 = call(server, 'GET', f"/api/cards/card-a/history?limit=3&before_seq={page1['next_before_seq']}")
    assert [e['seq'] for e in page2['events']] == all_seqs[-6:-3]
    assert page2['next_before_seq'] == all_seqs[-6]
    code, page3 = call(server, 'GET', f"/api/cards/card-a/history?limit=3&before_seq={page2['next_before_seq']}")
    assert [e['seq'] for e in page3['events']] == all_seqs[:1]
    assert page3['next_before_seq'] is None
    code, empty = call(server, 'GET', f'/api/cards/card-a/history?before_seq={all_seqs[0]}')
    assert code == 200 and empty == {'events': [], 'next_before_seq': None}


@pytest.mark.parametrize('query', ['limit=0', 'limit=1001', 'limit=-1', 'limit=abc', 'limit=', 'limit=1.5',
                                   'limit=%201', 'limit=1&limit=2'])
def test_history_rejects_invalid_limit(board, tmp_path, query):
    server, _ = _many_events(board, tmp_path, 1)
    assert call(server, 'GET', '/api/cards/card-a/history?' + query) == (400, {'error': 'invalid_limit'})


@pytest.mark.parametrize('query', ['before_seq=abc', 'before_seq=', 'before_seq=1.5', 'before_seq=-1',
                                   'before_seq=1&before_seq=2'])
def test_history_rejects_invalid_before_seq(board, tmp_path, query):
    server, _ = _many_events(board, tmp_path, 1)
    assert call(server, 'GET', '/api/cards/card-a/history?' + query) == (400, {'error': 'invalid_before_seq'})


def test_history_limit_bounds_are_accepted(board, tmp_path):
    server, _ = _many_events(board, tmp_path, 1)
    assert call(server, 'GET', '/api/cards/card-a/history?limit=1')[0] == 200
    assert call(server, 'GET', '/api/cards/card-a/history?limit=1000')[0] == 200
    # Unknown features stay indistinguishable even with a valid query.
    assert call(server, 'GET', '/api/cards/nope/history?limit=3') == (404, {'error': 'not_found'})


def test_list_events_default_is_unbounded_and_bound_is_applied_in_sql(board, tmp_path):
    _, controller = _many_events(board, tmp_path, 4)
    everything = controller.list_events('card-a')
    assert len(everything) == 5
    assert [e['seq'] for e in controller.list_events('card-a', limit=2)] == [e['seq'] for e in everything[-2:]]
    cut = everything[3]['seq']
    assert [e['seq'] for e in controller.list_events('card-a', before_seq=cut)] == [e['seq'] for e in everything[:3]]


def test_native_block_without_prerequisite_journals_the_given_actor_role(board, tmp_path):
    _, controller = board
    state = _leased(controller, tmp_path)
    controller.handle_native_compatibility_request(
        'card-a', 'M1', native_action='kanban_block', reason='unfinished', actor_role='human-board',
        **_worker_kwargs(state, 'b1'))
    last = controller.list_events('card-a')[-1]
    assert last['event_type'].lower().startswith('milestone_checkpoint')
    assert last['actor_role'] == 'human-board'
    assert controller.verify_journal_replay('card-a')


def test_native_block_without_prerequisite_defaults_to_worker(board, tmp_path):
    _, controller = board
    state = _leased(controller, tmp_path)
    controller.handle_native_compatibility_request(
        'card-a', 'M1', native_action='kanban_block', reason='unfinished', **_worker_kwargs(state, 'b1'))
    assert controller.list_events('card-a')[-1]['actor_role'] == 'worker'


def test_native_request_review_journals_the_given_actor_role(board, tmp_path):
    _, controller = board
    state = _leased(controller, tmp_path)
    controller.handle_native_compatibility_request(
        'card-a', 'M1', native_action='kanban_request_review', actor_role='human-board',
        **_worker_kwargs(state, 'r1'))
    last = controller.list_events('card-a')[-1]
    assert last['event_type'].startswith('FINAL_QA_')
    assert last['actor_role'] == 'human-board'
    with pytest.raises(ControllerError) as err:
        controller.handle_native_compatibility_request(
            'card-a', 'M1', native_action='kanban_request_review', actor_role='x', **_worker_kwargs(state, 'r2'))
    assert err.value.code == 'invalid_actor_role'
