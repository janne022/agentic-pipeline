import json

import pytest

from agentic_pipeline import ci_snapshot
from agentic_pipeline.mergeauth import SourceError

HEAD = "a" * 40
BASE = "b" * 40


def pull():
    return {
        "id": 101, "number": 7, "state": "open", "merged_at": None,
        "head": {"ref": "feature", "sha": HEAD, "repo": {"id": 2, "full_name": "fork/project"}},
        "base": {"ref": "main", "sha": BASE, "repo": {"id": 1, "full_name": "Acme/Project"}},
    }


def run(monkeypatch, first, second, receipt=None):
    responses = iter([first, second])
    requested = []
    monkeypatch.setattr(ci_snapshot.mergeauth, "gh_api", lambda endpoint: (requested.append(endpoint), next(responses))[1])
    result = receipt or {"state": "passed", "head": HEAD, "base": "main", "checks": [], "runs": [], "failed_jobs": []}
    monkeypatch.setattr(ci_snapshot.portable_ci, "observe_ci", lambda repo, number, **kwargs: {
        "state": result.get("state"), "ci": result, "required_checks": [{"context": "unit", "app_id": None}],
    })
    result = ci_snapshot.diagnose("acme/project", 7, expected_head=HEAD, expected_base="main")
    assert requested == ["repos/acme/project/pulls/7"] * 2  # g0:allow:secrets #132 synthetic public API path, no credential
    return result


def test_stable_snapshot_wraps_ci_as_nonauthoritative_diagnostic(monkeypatch):
    result = run(monkeypatch, pull(), pull())
    assert result["authoritative"] is False
    assert result["snapshot"]["head_sha"] == HEAD
    assert result["snapshot"]["base_sha"] == BASE
    assert result["snapshot"]["head_repository"] == "fork/project"
    assert result["ci"]["state"] == "passed"


@pytest.mark.parametrize("state", ["pending", "failed", "auth_error", "transient_error"])
def test_non_success_observations_remain_nonauthoritative(monkeypatch, state):
    result = run(monkeypatch, pull(), pull(), {"state": state, "head": HEAD, "base": "main"})
    assert result["authoritative"] is False
    assert result["ci"]["state"] == state


@pytest.mark.parametrize("state", ["auth_error", "transient_error"])
def test_early_ci_failure_preserves_diagnostic_without_claiming_authority(monkeypatch, state):
    result = run(monkeypatch, pull(), pull(), {
        "state": state, "head": "", "base": "", "diagnostic": "provider unavailable",
    })
    assert result["authoritative"] is False
    assert result["ci"]["state"] == state
    assert result["ci"]["diagnostic"] == "provider unavailable"
    assert result["ci"]["head"] == HEAD and result["ci"]["base"] == "main"


def test_pending_without_receipt_echoes_verified_head_and_base(monkeypatch):
    monkeypatch.setattr(ci_snapshot.mergeauth, "gh_api", lambda endpoint: pull())
    monkeypatch.setattr(ci_snapshot.portable_ci, "observe_ci", lambda repo, number, **kwargs: {
        "state": "pending", "ci": None, "diagnostic": "waiting", "required_checks": [],
    })
    result = ci_snapshot.diagnose("acme/project", 7, expected_head=HEAD, expected_base="main")
    assert result["ci"]["state"] == "pending" and result["ci"]["diagnostic"] == "waiting"
    assert result["ci"]["head"] == HEAD and result["ci"]["base"] == "main"
    assert result["authoritative"] is False


def test_real_ci_verdict_early_auth_error_keeps_its_classification(monkeypatch):
    monkeypatch.setattr(ci_snapshot.mergeauth, "gh_api", lambda *args, **kwargs: pull())
    monkeypatch.setattr(ci_snapshot.mergeauth, "required_checks_for_branch", lambda *args: ["unit"])
    monkeypatch.setattr(ci_snapshot.ci_verdict.mergerepo, "pr_oid", lambda *args: (_ for _ in ()).throw(
        SourceError("HTTP 403 permission denied")))
    result = ci_snapshot.diagnose("acme/project", 7, expected_head=HEAD, expected_base="main")
    assert result["authoritative"] is False
    assert result["ci"]["state"] == "auth_error"
    assert result["ci"]["head"] == HEAD and result["ci"]["base"] == "main"


def test_diagnostic_refuses_policy_change_in_portable_observer(monkeypatch):
    monkeypatch.setattr(ci_snapshot.mergeauth, "gh_api", lambda *args, **kwargs: pull())
    policies = iter([["unit"], ["unit", "build"]])
    monkeypatch.setattr(ci_snapshot.mergeauth, "required_checks_for_branch", lambda *args: next(policies))
    monkeypatch.setattr(ci_snapshot.ci_verdict, "verdict", lambda *args: {
        "state": "passed", "head": HEAD, "base": "main",
    })
    with pytest.raises(SourceError, match="unavailable or stale"):
        ci_snapshot.diagnose("acme/project", 7, expected_head=HEAD, expected_base="main")


@pytest.mark.parametrize("change", [
    lambda p: p.update(state="closed"),
    lambda p: p.update(merged_at="2026-01-01T00:00:00Z"),
    lambda p: p.update(number=8),
    lambda p: p["base"].update(ref="different"),
    lambda p: p["base"]["repo"].update(full_name="other/project"),
    lambda p: p["head"].update(sha="c" * 40),
    lambda p: p["head"].update(repo=None),
    lambda p: p["base"].update(sha="invalid"),
])
def test_unexpected_or_unreadable_pr_is_refused_before_or_after_ci(monkeypatch, change):
    changed = pull()
    change(changed)
    for first, second in [(changed, pull()), (pull(), changed)]:
        with pytest.raises(SourceError):
            run(monkeypatch, first, second)


@pytest.mark.parametrize("change", [
    lambda p: p.update(id=102),
    lambda p: p["base"].update(sha="d" * 40),
    lambda p: p["base"]["repo"].update(id=3),
    lambda p: p["head"].update(ref="different"),
    lambda p: p["head"]["repo"].update(id=9),
])
def test_identity_or_base_tip_change_during_ci_is_refused(monkeypatch, change):
    changed = pull()
    change(changed)
    with pytest.raises(SourceError, match="changed during CI"):
        run(monkeypatch, pull(), changed)


@pytest.mark.parametrize("receipt", [
    {"state": "passed", "head": "c" * 40, "base": "main"},
    {"state": "passed", "head": HEAD, "base": "other"},
    {"state": "unknown", "head": HEAD, "base": "main"},
    {"state": "passed", "base": "main"},
    {"state": "auth_error", "head": "c" * 40, "base": ""},
    {"state": "transient_error", "head": "", "base": "other"},
    {"state": "pending", "head": "", "base": ""},
])
def test_ci_receipt_must_match_snapshot(monkeypatch, receipt):
    with pytest.raises(SourceError, match="does not match"):
        run(monkeypatch, pull(), pull(), receipt)


@pytest.mark.parametrize("args", [
    ("../other", 7, HEAD, "main"), ("acme/project", True, HEAD, "main"),
    ("acme/project", 0, HEAD, "main"), ("acme/project", 7, "invalid", "main"),
    ("acme/project", 7, HEAD, " "),
])
def test_invalid_arguments_do_not_call_provider(monkeypatch, args):
    monkeypatch.setattr(ci_snapshot.mergeauth, "gh_api", lambda _: pytest.fail("must not query provider"))
    repo, number, head, base = args
    with pytest.raises(ValueError):
        ci_snapshot.diagnose(repo, number, expected_head=head, expected_base=base)


def test_provider_errors_propagate_and_do_not_produce_green(monkeypatch):
    monkeypatch.setattr(ci_snapshot.mergeauth, "gh_api", lambda _: (_ for _ in ()).throw(SourceError("unavailable")))
    with pytest.raises(SourceError, match="unavailable"):
        ci_snapshot.diagnose("acme/project", 7, expected_head=HEAD, expected_base="main")


def test_cli_prints_diagnostic_json(monkeypatch, capsys):
    monkeypatch.setattr(ci_snapshot, "diagnose", lambda repo, number, **kwargs: {
        "authoritative": False, "ci": {"state": "pending"}, "snapshot": {"number": number},
    })
    rc = ci_snapshot.main(["--repo", "acme/project", "--pr", "7", "--expected-head", HEAD, "--expected-base", "main"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out) == {
        "authoritative": False, "ci": {"state": "pending"}, "snapshot": {"number": 7},
    }


def test_cli_reports_provider_error_without_leaking_credentials(monkeypatch, capsys):
    monkeypatch.setattr(ci_snapshot, "diagnose", lambda *args, **kwargs: (_ for _ in ()).throw(
        SourceError("HTTP 403 permission denied; token=abc123")))
    rc = ci_snapshot.main(["--repo", "acme/project", "--pr", "7", "--expected-head", HEAD, "--expected-base", "main"])
    captured = capsys.readouterr()
    error = json.loads(captured.err)
    assert rc == 1 and captured.out == ""
    assert error["authoritative"] is False
    assert "abc123" not in error["error"] and "[redacted]" in error["error"]
