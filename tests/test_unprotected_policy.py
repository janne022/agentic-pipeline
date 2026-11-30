"""Unprotected branches do not need Administration:read; unknown policy fails closed."""
import json

import pytest

from agentic_pipeline import mergeauth


@pytest.mark.parametrize('branch,allowed', [
    ({'name': 'main', 'protected': False}, True),
    ({'name': 'main', 'protected': True}, False),
    ({'name': 'main'}, False),
    ({'name': 'main', 'protected': 0}, False),
    ({'name': 'other', 'protected': False}, False),
    ([], False),
    (None, False),
])
def test_denied_legacy_policy_requires_live_unprotected_branch(monkeypatch, branch, allowed):
    calls = []
    repo = 'owner/repository'
    def read(args):
        endpoint = args[2]
        calls.append(endpoint)
        if '/rules/branches/' in endpoint:
            return json.dumps([[{'ruleset_id': 1, 'type': 'required_status_checks',
                                 'parameters': {'required_status_checks': [
                                     {'context': 'unit', 'integration_id': 42}]}}]])
        if '/protection/' in endpoint:
            raise mergeauth.SourceError('Resource not accessible by integration (HTTP 403)')
        assert endpoint == f'repos/{repo}/branches/main'
        if branch is None:
            raise mergeauth.SourceError('branch unreadable (HTTP 403)')
        return json.dumps(branch)
    monkeypatch.setattr(mergeauth, '_run_gh', read)
    if allowed:
        assert mergeauth.required_checks_for_branch(repo, 'main') == [('unit', 42)]
    else:
        with pytest.raises(mergeauth.SourceError):
            mergeauth.required_checks_for_branch(repo, 'main')
    assert calls[-1] == f'repos/{repo}/branches/main'
