"""Model policy file loading, validation and narrow-only allowlists (#145)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from hermes_pipeline.controller import Controller, ControllerError, DEFAULT_CODEX_ALLOWLIST
from hermes_pipeline.model_routing import (
    ModelPolicyError,
    ModelPolicyVersionError,
    load_model_policy,
    narrow_allowlist,
    trusted_allowlist,
    validate_model_policy,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_REPO = "janne022/hermes-pipeline"  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier


def _policy() -> dict:
    return json.loads((REPO_ROOT / ".hermes/model-policy.json").read_text(encoding="utf-8"))


def _write(root: Path, data) -> None:
    (root / ".hermes").mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    (root / ".hermes/model-policy.json").write_text(text, encoding="utf-8")


def test_shipped_policy_is_valid_and_matches_default_allowlist():
    policy = load_model_policy(REPO_ROOT)
    assert policy["allowlist"] == DEFAULT_CODEX_ALLOWLIST
    assert set(policy["tiers"]) == {"strong", "standard", "cheap"}


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(extra=1),
        lambda d: d["allowlist"].update(extra=1),
        lambda d: d["tiers"].pop("cheap"),
        lambda d: d["tiers"]["strong"].update(extra="x"),
        lambda d: d["tiers"]["strong"].update(provider="unknown-provider"),
        lambda d: d["tiers"]["strong"].update(model="unknown-model"),
        lambda d: d["allowlist"].update(allowed_models=[]),
        lambda d: d["allowlist"].update(provider="unknown-provider"),
        lambda d: d["allowlist"]["tier_defaults"].update(strong="unknown-model"),
        lambda d: d.pop("allowlist"),
    ],
)
def test_invalid_schema_is_refused(mutate):
    data = _policy()
    mutate(data)
    with pytest.raises(ModelPolicyError):
        validate_model_policy(data)


@pytest.mark.parametrize("version", [0, 2, "1", True, None])
def test_schema_version_mismatch_refused(version):
    data = _policy()
    data["schema_version"] = version
    with pytest.raises(ModelPolicyVersionError):
        validate_model_policy(data)


def test_load_errors_are_typed(tmp_path):
    with pytest.raises(ModelPolicyError):
        load_model_policy(tmp_path)
    _write(tmp_path, "{not json")
    with pytest.raises(ModelPolicyError):
        load_model_policy(tmp_path)


def test_missing_or_invalid_file_falls_back_to_shipped_default_and_logs(tmp_path, caplog):
    with caplog.at_level("WARNING"):
        assert trusted_allowlist(tmp_path, DEFAULT_CODEX_ALLOWLIST) == DEFAULT_CODEX_ALLOWLIST
    assert "shipped default" in caplog.text
    _write(tmp_path, {"schema_version": 9})
    assert trusted_allowlist(tmp_path, DEFAULT_CODEX_ALLOWLIST) == DEFAULT_CODEX_ALLOWLIST


def test_narrowing_works_and_widening_is_refused():
    trusted = copy.deepcopy(DEFAULT_CODEX_ALLOWLIST)
    narrowed = narrow_allowlist(trusted, {"allowed_models": ["gpt-6", "example-model"]})
    assert narrowed["allowed_models"] == ["gpt-6"]
    assert narrowed["allowed_providers"] == trusted["allowed_providers"]
    widened = narrow_allowlist(
        trusted, {"allowed_providers": ["example-provider"], "allowed_models": ["example-model"], "provider": "example-provider"}
    )
    assert widened["allowed_providers"] == []
    assert widened["allowed_models"] == []
    assert widened["provider"] == trusted["provider"]
    assert narrow_allowlist(trusted, {"allowed_models": "gpt-6"})["allowed_models"] == []
    assert narrow_allowlist(trusted, None) == trusted


def test_caller_supplied_allowlist_cannot_widen_authorization(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".git").mkdir()
    ctrl = Controller(tmp_path / "controller.db", root=root)
    ctrl.create_feature(
        "feat-widen",
        repository=TEST_REPO,
        worktree_path=str(root),
        branch="main",
        base_sha="a" * 40,
        idempotency_key="create-feat-widen",
    )
    for policy_file in (None, "valid"):
        if policy_file:
            _write(root, _policy())
        with pytest.raises(ControllerError) as exc_info:
            ctrl.resolve_milestone_routing(
                "feat-widen",
                "M1",
                requested_provider="example-provider",
                requested_model="example-model",
                allowlist={
                    "provider": "example-provider",
                    "allowed_providers": ["example-provider"],
                    "allowed_models": ["example-model"],
                    "tier_defaults": {"standard": "example-model"},
                },
                idempotency_key=f"widen-{policy_file}",
            )
        assert exc_info.value.code == "unauthorized_provider"


def test_per_call_allowlist_can_narrow_through_controller(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".git").mkdir()
    ctrl = Controller(tmp_path / "controller.db", root=root)
    ctrl.create_feature(
        "feat-narrow",
        repository=TEST_REPO,
        worktree_path=str(root),
        branch="main",
        base_sha="a" * 40,
        idempotency_key="create-feat-narrow",
    )
    with pytest.raises(ControllerError) as exc_info:
        ctrl.resolve_milestone_routing(
            "feat-narrow",
            "M1",
            requested_model="gpt-6",
            allowlist={"allowed_models": ["gpt-6-luna"]},
            idempotency_key="narrow-1",
        )
    assert exc_info.value.code == "unauthorized_model"
