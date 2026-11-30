"""Model policy file loading, validation and narrow-only allowlists (#145)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from agentic_pipeline.controller import Controller, ControllerError, DEFAULT_CODEX_ALLOWLIST
from agentic_pipeline.model_routing import (
    ModelPolicyError,
    ModelPolicyVersionError,
    load_model_policy,
    narrow_allowlist,
    trusted_allowlist,
    validate_model_policy,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_REPO = "janne022/agentic-pipeline"  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier


def _policy() -> dict:
    return json.loads((REPO_ROOT / ".apipe/model-policy.json").read_text(encoding="utf-8"))


def _write(root: Path, data) -> None:
    (root / ".apipe").mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    (root / ".apipe/model-policy.json").write_text(text, encoding="utf-8")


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


def _git(cwd: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(cwd), *args],
        check=True, capture_output=True,
    )


def _wide_policy() -> dict:
    data = _policy()
    data["allowlist"]["allowed_models"] = data["allowlist"]["allowed_models"] + ["wide-model"]
    return data


def test_policy_in_linked_worktree_is_ignored_and_main_root_policy_used(tmp_path, caplog):
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q")
    _git(main, "commit", "-q", "--allow-empty", "-m", "init")
    wt = main / ".worktrees" / "w1"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "w1")
    _write(wt, _wide_policy())
    with caplog.at_level("WARNING"):
        got = trusted_allowlist(wt, DEFAULT_CODEX_ALLOWLIST)
    assert "wide-model" not in got["allowed_models"]
    assert got == DEFAULT_CODEX_ALLOWLIST
    # A policy at the main root is honoured, also when asked from the worktree.
    _write(main, _wide_policy())
    assert "wide-model" in trusted_allowlist(wt, DEFAULT_CODEX_ALLOWLIST)["allowed_models"]
    assert "wide-model" in trusted_allowlist(main, DEFAULT_CODEX_ALLOWLIST)["allowed_models"]


def test_policy_root_refuses_worktrees_checkout_without_git(tmp_path):
    from agentic_pipeline.model_routing import policy_root

    inside = tmp_path / ".worktrees" / "x"
    inside.mkdir(parents=True)
    _write(inside, _wide_policy())
    assert policy_root(inside) is None
    assert trusted_allowlist(inside, DEFAULT_CODEX_ALLOWLIST) == DEFAULT_CODEX_ALLOWLIST


@pytest.mark.parametrize("key,value", [("provider", "x"), ("tier_defaults", {"standard": "gpt-6"})])
def test_per_call_provider_and_tier_defaults_warn(key, value):
    with pytest.warns(DeprecationWarning):
        out = narrow_allowlist(copy.deepcopy(DEFAULT_CODEX_ALLOWLIST), {key: value})
    assert out[key] == DEFAULT_CODEX_ALLOWLIST[key]


# --- resolver (#145 PR C) ---------------------------------------------------

from agentic_pipeline import model_routing as mr  # noqa: E402


def _bound_policy() -> dict:
    data = _policy()
    data["tiers"] = {
        "strong": {"provider": "openai-codex", "model": "gpt-6.1-sol"},
        "standard": {"provider": "openai-codex", "model": "gpt-6-luna"},
        "cheap": {"provider": "codex", "model": "gpt-6-mini"},
    }
    return validate_model_policy(data)


def test_global_default_route_and_layer_recorded():
    res = mr.resolve_route(_bound_policy(), "plan")
    assert (res.tier, res.model, res.route_layer, res.binding_layer) == ("strong", "gpt-6.1-sol", "global", "project")


def test_precedence_run_over_harness_over_project_over_global():
    policy = _bound_policy()
    assert mr.resolve_route(policy, "implement").route_layer == "global"
    policy["routes"] = {"implement": "cheap"}
    res = mr.resolve_route(policy, "implement")
    assert (res.tier, res.route_layer) == ("cheap", "project")
    policy["harnesses"] = {"claude": {"routes": {"implement:backend-worker": "strong"}, "tiers": {}}}
    res = mr.resolve_route(policy, "implement", "backend-worker", "claude")
    assert (res.tier, res.route_layer) == ("strong", "harness")
    assert mr.resolve_route(policy, "implement", "backend-worker", "native").route_layer == "project"
    res = mr.resolve_route(policy, "implement", "backend-worker", "claude", {"tier": "standard"})
    assert (res.tier, res.route_layer) == ("standard", "run")


def test_harness_tier_binding_recorded():
    policy = _bound_policy()
    policy["harnesses"] = {"claude": {"routes": {}, "tiers": {"strong": {"provider": "codex", "model": "gpt-6"}}}}
    res = mr.resolve_route(policy, "plan", harness="claude")
    assert (res.model, res.binding_layer) == ("gpt-6", "harness")


def test_unknown_stage_role_and_tier_are_typed_errors():
    policy = _bound_policy()
    with pytest.raises(mr.UnknownStageError):
        mr.resolve_route(policy, "deploy")
    with pytest.raises(mr.UnknownRoleError):
        mr.resolve_route(policy, "plan", "janitor")
    with pytest.raises(mr.UnknownTierError):
        mr.resolve_route(policy, "plan", run_override={"tier": "ultra"})


def test_unconfigured_tier_is_refused_without_fallback():
    policy = _bound_policy()
    policy["tiers"]["strong"] = {"provider": "", "model": ""}
    with pytest.raises(mr.ModelUnconfiguredError) as exc:
        mr.resolve_route(policy, "plan")
    assert exc.value.code == "model_unconfigured"
    with pytest.raises(mr.ModelUnconfiguredError):
        mr.resolve_route(load_model_policy(REPO_ROOT), "implement")


def test_empty_harness_binding_does_not_fall_back_to_project():
    policy = _bound_policy()
    policy["harnesses"] = {"h": {"routes": {}, "tiers": {"strong": {"provider": "", "model": ""}}}}
    with pytest.raises(mr.ModelUnconfiguredError):
        mr.resolve_route(policy, "plan", harness="h")


def test_allowlist_refusal_and_run_narrowing_only():
    policy = _bound_policy()
    with pytest.raises(mr.ModelRefusedError) as exc:
        mr.resolve_route(policy, "plan", run_override={"allowlist": {"allowed_models": ["gpt-6-luna"]}})
    assert exc.value.code == "unknown_model"  # a ModelRefusedError subclass since dispatch routing
    wide = {"allowed_models": ["gpt-6.1-sol", "wide"], "allowed_providers": ["openai-codex", "wide"]}
    assert mr.resolve_route(policy, "plan", run_override={"allowlist": wide}).model == "gpt-6.1-sol"
    policy["allowlist"]["allowed_models"] = ["gpt-6-luna"]
    with pytest.raises(mr.ModelRefusedError):
        mr.resolve_route(policy, "plan", run_override={"allowlist": wide})


def test_resolver_policy_schema_version_mismatch_and_bad_routes():
    data = _policy()
    data["schema_version"] = 2
    with pytest.raises(ModelPolicyVersionError):
        validate_model_policy(data)
    for mutate in (
        lambda d: d.update(routes={"deploy": "strong"}),
        lambda d: d.update(routes={"plan": "ultra"}),
        lambda d: d.update(harnesses={"h": {"extra": {}}}),
        lambda d: d.update(harnesses={"h": {"tiers": {"strong": {"provider": "x", "model": "y"}}}}),
    ):
        data = _policy()
        mutate(data)
        with pytest.raises(ModelPolicyError):
            validate_model_policy(data)


def test_policy_root_scrubs_git_env_and_uses_dash_c(tmp_path, monkeypatch):
    import subprocess

    seen = {}
    real = subprocess.run

    def spy(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw.get("env")
        return real(cmd, **kw)

    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q")
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    for var in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE"):
        monkeypatch.setenv(var, str(other / ".git"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setattr(mr.subprocess, "run", spy)
    assert mr.policy_root(main) == main.resolve()
    assert seen["cmd"][:3] == ["git", "-C", str(main.resolve())]
    assert not any(k.startswith("GIT_") for k in seen["env"])


def test_policy_root_fails_closed_when_git_fails(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("no git")

    monkeypatch.setattr(mr.subprocess, "run", boom)
    plain = tmp_path / "plain"
    plain.mkdir()
    assert mr.policy_root(plain) is None
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    assert mr.policy_root(checkout) == checkout.resolve()
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
    assert mr.policy_root(linked) is None
