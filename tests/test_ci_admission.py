import pytest

from agentic_pipeline import ci_admission
from agentic_pipeline.ci_admission import CIAdmissionAuthority
from agentic_pipeline.controller import Controller, ControllerError

HEAD = "a" * 40
OTHER = "c" * 40
linux_only = pytest.mark.skipif(not ci_admission.platform_supported(), reason="Linux-only credential")


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


def make(tmp_path, authority):
    ctrl = Controller(tmp_path / "controller.db", ci_admission_authority=authority)
    ctrl.create_feature("feature", repository="example/repo", worktree_path=str(tmp_path),
                        branch="feature", base_sha=HEAD, idempotency_key="create")
    return ctrl


def receipt(head=HEAD, state="passed"):
    return {"state": state, "head": head, "base": "main"}


def notify(ctrl, key="ci", **kwargs):
    return ctrl.process_ci_notification("feature", head_sha=HEAD, ci_state="SUCCESS", idempotency_key=key, **kwargs)


def code_of(ctrl, **kwargs):
    with pytest.raises(ControllerError) as exc:
        notify(ctrl, **kwargs)
    assert ctrl.get_feature("feature")["ci_state"] != "SUCCESS"
    return exc.value.code


@linux_only
def test_caller_supplied_success_without_receipt_is_refused(tmp_path):
    ctrl = make(tmp_path, CIAdmissionAuthority())
    assert code_of(ctrl) == "ci_receipt_required"


def test_controller_without_authority_refuses_success(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_admission.sys, "platform", "linux")
    ctrl = make(tmp_path, None)
    assert code_of(ctrl, ci_receipt=receipt(), ci_run_id="r", ci_credential="1.x") == "ci_admission_not_configured"


@linux_only
def test_receipt_for_a_different_head_is_refused(tmp_path):
    auth = CIAdmissionAuthority()
    ctrl = make(tmp_path, auth)
    other = auth.simulated_admission(OTHER)
    other["ci_receipt"] = receipt(OTHER)
    assert code_of(ctrl, **other) == "ci_receipt_head_mismatch"
    # Receipt for the right head but a credential minted for another head.
    mixed = {"ci_receipt": receipt(), "ci_run_id": "r", "ci_credential": auth.issue("r", OTHER)}
    assert code_of(ctrl, key="ci2", **mixed) == "ci_credential_invalid"


@linux_only
def test_non_passed_receipt_is_refused(tmp_path):
    auth = CIAdmissionAuthority()
    ctrl = make(tmp_path, auth)
    kwargs = auth.simulated_admission(HEAD)
    kwargs["ci_receipt"] = receipt(state="pending")
    assert code_of(ctrl, **kwargs) == "ci_receipt_not_passed"


@linux_only
def test_forged_wrong_run_and_other_secret_credentials_are_refused(tmp_path):
    auth = CIAdmissionAuthority()
    ctrl = make(tmp_path, auth)
    good = auth.simulated_admission(HEAD)
    forged = dict(good, ci_credential="9999999999." + "0" * 64)
    assert code_of(ctrl, key="k1", **forged) == "ci_credential_invalid"
    assert code_of(ctrl, key="k2", **dict(good, ci_run_id="another-run")) == "ci_credential_invalid"
    foreign = dict(good, ci_credential=CIAdmissionAuthority().issue("sim-run", HEAD))
    assert code_of(ctrl, key="k3", **foreign) == "ci_credential_invalid"
    assert code_of(ctrl, key="k4", **dict(good, ci_credential=None)) == "ci_credential_invalid"


@linux_only
def test_expired_credential_is_refused(tmp_path):
    clock = Clock()
    auth = CIAdmissionAuthority(clock=clock)
    ctrl = make(tmp_path, auth)
    kwargs = auth.simulated_admission(HEAD)
    clock.now += ci_admission.DEFAULT_TTL_SECONDS + 1
    assert code_of(ctrl, **kwargs) == "ci_credential_invalid"


@linux_only
def test_valid_receipt_and_credential_admit(tmp_path):
    auth = CIAdmissionAuthority()
    ctrl = make(tmp_path, auth)
    result = notify(ctrl, **auth.simulated_admission(HEAD))
    assert result["state"]["ci_state"] == "SUCCESS"


@linux_only
def test_stale_head_notification_is_still_ignored_without_receipt(tmp_path):
    ctrl = make(tmp_path, CIAdmissionAuthority())
    result = ctrl.process_ci_notification("feature", head_sha=OTHER, ci_state="SUCCESS", idempotency_key="stale")
    assert result["ignored"] is True


@linux_only
def test_final_qa_success_argument_needs_credentialed_receipt(tmp_path):
    auth = CIAdmissionAuthority()
    ctrl = make(tmp_path, auth)
    rev = ctrl.get_feature("feature")["revision"]
    refused = ctrl.request_final_qa("feature", head_sha=HEAD, pr_number=1, ci_state="SUCCESS",
                                    expected_revision=rev, idempotency_key="qa1")
    assert not refused["admitted"]
    assert "CI_ADMISSION_REFUSED:ci_receipt_required" in refused["reasons"]
    kwargs = auth.simulated_admission(HEAD)
    kwargs["ci_receipt"] = receipt(OTHER)
    rev = ctrl.get_feature("feature")["revision"]
    refused = ctrl.request_final_qa("feature", head_sha=HEAD, pr_number=1, ci_state="SUCCESS",
                                    expected_revision=rev, idempotency_key="qa2", **kwargs)
    assert "CI_ADMISSION_REFUSED:ci_receipt_head_mismatch" in refused["reasons"]


def test_windows_refuses_with_unsupported_code(tmp_path, monkeypatch):
    auth = CIAdmissionAuthority()
    ctrl = make(tmp_path, auth)
    monkeypatch.setattr(ci_admission.sys, "platform", "win32")
    assert not ci_admission.platform_supported()
    assert code_of(ctrl, **auth.simulated_admission(HEAD)) == "ci_admission_unsupported_platform"
    rev = ctrl.get_feature("feature")["revision"]
    refused = ctrl.request_final_qa("feature", head_sha=HEAD, pr_number=1, ci_state="SUCCESS",
                                    expected_revision=rev, idempotency_key="qa-win",
                                    **auth.simulated_admission(HEAD))
    assert "CI_ADMISSION_REFUSED:ci_admission_unsupported_platform" in refused["reasons"]


def test_mac_encoding_does_not_alias_separator_in_run_id():
    auth = CIAdmissionAuthority()
    credential = auth.issue("run", HEAD)
    assert auth.verify("run", HEAD, credential)
    assert not auth.verify("run|" + HEAD, HEAD, credential)
    assert not auth.verify("run", "not-a-sha", credential)
    with pytest.raises(ValueError):
        auth.issue("run", "short")


def test_non_ascii_digit_expiry_is_invalid_not_an_error():
    auth = CIAdmissionAuthority()
    assert auth.verify("run", HEAD, "\u0661\u0662." + "a" * 64) is False
    assert auth.verify("run", HEAD, "12.\u00e9") is False


@linux_only
def test_observe_ci_admits_passed_receipt_for_exact_head(tmp_path):
    ctrl = make(tmp_path, None)
    seen = []

    def observer(repo, number):
        seen.append((repo, number))
        return receipt(HEAD)

    out = ctrl.observe_ci("feature", pr_number=1, observer=observer)
    assert out["admitted"] is True and seen == [("example/repo", 1)]
    assert ctrl.get_feature("feature")["ci_state"] == "SUCCESS"
    assert "ci_credential" not in str(out)


@linux_only
def test_observe_ci_refuses_other_head_failure_and_observer_error(tmp_path):
    ctrl = make(tmp_path, None)
    other = ctrl.observe_ci("feature", pr_number=1, observer=lambda r, n: receipt(OTHER))
    assert other["admitted"] is False and other["result"]["ignored"] is True
    failed = ctrl.observe_ci("feature", pr_number=1, observer=lambda r, n: receipt(HEAD, state="failed"))
    assert failed["admitted"] is False
    assert ctrl.get_feature("feature")["ci_state"] == "FAILED"
    for bad in ({"state": "auth_error", "head": ""}, {"state": "transient_error", "head": HEAD}, {}):
        out = ctrl.observe_ci("feature", pr_number=1, observer=lambda r, n, bad=bad: bad)
        assert out["admitted"] is False
    assert ctrl.get_feature("feature")["ci_state"] == "FAILED"


def test_observe_ci_windows_refuses(tmp_path, monkeypatch):
    ctrl = make(tmp_path, None)
    monkeypatch.setattr(ci_admission.sys, "platform", "win32")
    with pytest.raises(ControllerError) as exc:
        ctrl.observe_ci("feature", pr_number=1, observer=lambda r, n: receipt(HEAD))
    assert exc.value.code == "ci_admission_unsupported_platform"
