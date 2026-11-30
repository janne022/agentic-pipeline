import copy

import pytest

from agentic_pipeline import ci_verdict, mergeauth, portable_ci

HEAD = "a" * 40
BASE = "b" * 40
REPO = "example/project"


def pr():
    return {"number": 7, "state": "open", "head": {"sha": HEAD},
            "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}}}


def observe():
    return portable_ci.observe_ci(REPO, 7, head=HEAD, base_branch="main", base_sha=BASE)


@pytest.fixture
def sources(monkeypatch):
    pulls = [pr(), pr()]
    monkeypatch.setattr(mergeauth, "gh_api", lambda endpoint, **kw: pulls.pop(0))
    monkeypatch.setattr(mergeauth, "required_checks_for_branch", lambda *args: [("unit", 42)])
    monkeypatch.setattr(ci_verdict, "verdict", lambda repo, number: {
        "state": "passed", "head": HEAD, "base": "main", "checks": [{"name": "unit"}]})
    return pulls


def test_green_is_an_observation_of_exact_open_pr(sources):
    receipt = observe()
    assert receipt["state"] == "passed"
    assert (receipt["repository"], receipt["number"], receipt["head"], receipt["base_branch"], receipt["base_sha"]) == (
        REPO, 7, HEAD, "main", BASE)
    assert receipt["ci"]["checks"] == [{"name": "unit"}]
    assert receipt["required_checks"] == [{"context": "unit", "app_id": 42}]
    assert sources == []


@pytest.mark.parametrize("change", [
    lambda p: p.update(state="closed"),
    lambda p: p["head"].update(sha="c" * 40),
    lambda p: p["base"].update(sha="d" * 40),
    lambda p: p["base"].update(ref="other"),
])
def test_changed_or_closed_pr_never_returns_green(sources, change):
    change(sources[1])
    assert observe()["state"] == "stale"


def test_wrong_pr_or_malformed_snapshot_fails_closed(sources):
    sources[0]["base"]["repo"]["full_name"] = "example/other"
    assert observe()["state"] == "unavailable"


@pytest.mark.parametrize("state", ["pending", "failed", "auth_error", "transient_error"])
def test_non_green_ci_states_propagate_without_success(sources, monkeypatch, state):
    monkeypatch.setattr(ci_verdict, "verdict", lambda *args: {"state": state, "head": HEAD, "base": "main"})
    assert observe()["state"] == state


def test_stale_or_malformed_ci_receipt_cannot_pass(sources, monkeypatch):
    monkeypatch.setattr(ci_verdict, "verdict", lambda *args: {"state": "passed", "head": "f" * 40, "base": "main"})
    assert observe()["state"] == "stale"
    sources[:] = [pr(), pr()]
    monkeypatch.setattr(ci_verdict, "verdict", lambda *args: {"state": "mystery", "head": HEAD, "base": "main"})
    assert observe()["state"] == "unavailable"


@pytest.mark.parametrize("after", [[("unit", None)], [("unit", 42), ("security", None)], []])
def test_changed_required_policy_cannot_pass(sources, monkeypatch, after):
    checks = iter([[("unit", 42)], after])
    monkeypatch.setattr(mergeauth, "required_checks_for_branch", lambda *args: next(checks))
    result = observe()
    assert result["state"] == "stale"
    assert "policy" in result["diagnostic"]


def test_policy_order_does_not_change_semantics(sources, monkeypatch):
    checks = iter([["unit", ("security", 42)], [("security", 42), ("unit", None)]])
    monkeypatch.setattr(mergeauth, "required_checks_for_branch", lambda *args: next(checks))
    assert observe()["state"] == "passed"


def test_empty_required_policy_does_not_authorize_green(sources, monkeypatch):
    monkeypatch.setattr(mergeauth, "required_checks_for_branch", lambda *args: [])
    monkeypatch.setattr(ci_verdict, "verdict", lambda *args: pytest.fail("empty policy must not use fallback green"))
    result = observe()
    assert result["state"] == "pending"
    assert "empty" in result["diagnostic"]
    assert (result["repository"], result["number"], result["head"], result["base_branch"], result["base_sha"]) == (
        REPO, 7, HEAD, "main", BASE)
    assert result["required_checks"] == []


@pytest.mark.parametrize("bad_policy", [None, "unit", [("unit", True)], [("unit", 0)], [("", 42)], [{}]])
def test_malformed_policy_never_passes(sources, monkeypatch, bad_policy):
    monkeypatch.setattr(mergeauth, "required_checks_for_branch", lambda *args: bad_policy)
    assert observe()["state"] == "unavailable"


def test_policy_read_failure_never_returns_green(sources, monkeypatch):
    checks = iter([[("unit", 42)], mergeauth.SourceError("HTTP 403 permission denied")])
    def policy(*args):
        result = next(checks)
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(mergeauth, "required_checks_for_branch", policy)
    assert observe()["state"] == "auth_error"


def test_ci_auth_error_without_a_readable_head_remains_actionable(sources, monkeypatch):
    monkeypatch.setattr(ci_verdict, "verdict", lambda *args: {"state": "auth_error", "head": "", "base": ""})
    assert observe()["state"] == "auth_error"


def test_errors_never_expose_provider_diagnostics(sources, monkeypatch):
    secret = "sensitive-bearer-token"  # g0:allow:secrets #132 synthetic redaction fixture
    monkeypatch.setattr(ci_verdict, "verdict", lambda *args: {
        "state": "auth_error", "head": "", "base": "",
        "diagnostic": f"Authorization: Bearer {secret}",
        "checks": [{"name": "unit", "diagnostic": secret}],
    })
    result = observe()
    assert result["state"] == "auth_error"
    assert secret not in str(result)
    sources[:] = [pr(), pr()]
    def fail(*args, **kwargs):
        raise mergeauth.SourceError(f"HTTP 403 Authorization: Bearer {secret}")
    monkeypatch.setattr(mergeauth, "gh_api", fail)
    result = observe()
    assert result["state"] == "auth_error"
    assert secret not in str(result)


@pytest.mark.parametrize("message,expected", [
    ("HTTP 403 permission denied", "auth_error"),
    ("HTTP 503 temporarily unavailable", "transient_error"),
    ("invalid JSON", "unavailable"),
])
def test_transport_errors_fail_closed(monkeypatch, message, expected):
    def fail(*args, **kwargs):
        raise mergeauth.SourceError(message)
    monkeypatch.setattr(mergeauth, "gh_api", fail)
    assert observe()["state"] == expected


def test_invalid_expected_identity_is_never_queried(monkeypatch):
    monkeypatch.setattr(mergeauth, "gh_api", lambda *args, **kw: pytest.fail("unexpected network read"))
    for repo, number, head, branch, base in [("../bad", 7, HEAD, "main", BASE),
                                             (REPO, True, HEAD, "main", BASE),
                                             (REPO, 7, "main", "main", BASE),
                                             (REPO, 7, HEAD, "", BASE)]:
        assert portable_ci.observe_ci(repo, number, head=head, base_branch=branch, base_sha=base)["state"] == "invalid"


def test_reads_pr_on_both_sides_of_existing_verdict(monkeypatch):
    calls = []
    def read(endpoint, **kwargs):
        calls.append(("pull", endpoint, kwargs))
        return copy.deepcopy(pr())
    def verdict(repo, number):
        calls.append(("ci", repo, number))
        return {"state": "passed", "head": HEAD, "base": "main"}
    def policy(repo, branch):
        calls.append(("policy", repo, branch))
        return [("unit", None)]
    monkeypatch.setattr(mergeauth, "gh_api", read)
    monkeypatch.setattr(ci_verdict, "verdict", verdict)
    monkeypatch.setattr(mergeauth, "required_checks_for_branch", policy)
    assert observe()["state"] == "passed"
    assert [call[0] for call in calls] == ["pull", "policy", "ci", "policy", "pull"]
