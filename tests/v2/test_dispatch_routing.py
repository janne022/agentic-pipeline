"""Dispatch routing: availability, receipts, ceilings, refusals (#145 part 2). Offline only."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tests" / "conformance"))

from codex_fake import FakeAppServer  # noqa: E402
from agentic_pipeline import codex_adapter as cx  # noqa: E402
from agentic_pipeline import model_routing as mr  # noqa: E402
from agentic_pipeline.agent_roles import OPTIONAL_ROLES, REQUIRED_ROLES, load_manifest  # noqa: E402
from agentic_pipeline.controller import Controller  # noqa: E402

HEAD = "a" * 40
OWNERSHIP = {"run_id": "run-1", "lease_id": "lease-1", "head_sha": HEAD, "generation": 1}
TASK = {"feature_id": "feat-r", "milestone_id": "M1"}
STRONG = ("openai-codex", "gpt-6.1-sol")
STANDARD = ("openai-codex", "gpt-6-luna")


def _policy(**extra) -> dict:
    data = json.loads((REPO_ROOT / ".apipe/model-policy.json").read_text(encoding="utf-8"))
    data["tiers"]["strong"] = {"provider": STRONG[0], "model": STRONG[1]}
    data["tiers"]["standard"] = {"provider": STANDARD[0], "model": STANDARD[1]}
    data["tiers"]["cheap"] = {"provider": STANDARD[0], "model": STANDARD[1]}
    data.update(extra)
    return mr.validate_model_policy(data)


ALL = mr.StaticAvailability({"openai-codex": ["gpt-6.1-sol", "gpt-6-luna"]})


def _adapter(router):
    server = FakeAppServer()
    adapter = cx.CodexAdapter(project_dir=Path.cwd(), transport=server, version=cx.TESTED_VERSION,
                              clock=lambda: 1000.0, router=router)
    return server, adapter


def test_strong_tier_unavailable_is_refused_not_downgraded():
    only_standard = mr.StaticAvailability({"openai-codex": ["gpt-6-luna"]})
    with pytest.raises(mr.ModelUnavailableError) as exc:
        mr.route_dispatch(_policy(), "review", "qa-judge", availability=only_standard)
    assert exc.value.code == "model_unavailable"
    assert "no fallback" in str(exc.value)


def test_availability_failure_and_non_true_are_unavailable():
    def boom(provider, model):
        raise RuntimeError("registry down")

    for check in (boom, lambda p, m: None, lambda p, m: "yes"):
        with pytest.raises(mr.ModelUnavailableError):
            mr.route_dispatch(_policy(), "plan", None, availability=check)


def test_record_has_requested_resolved_layer_and_rationale():
    rec = mr.route_dispatch(_policy(), "review", "qa-judge", availability=ALL, harness="codex")
    assert rec["requested_tier"] == "strong" and rec["requested_model"] == STRONG[1]
    assert (rec["resolved_provider"], rec["resolved_model"]) == STRONG
    assert rec["policy_layer"] == "global" and rec["binding_layer"] == "project"
    assert "tier strong" in rec["rationale"] and rec["actual_model_observed"] is False
    over = mr.route_dispatch(_policy(), "review", None, availability=ALL, run_override={"tier": "standard"})
    assert over["policy_layer"] == "run" and over["resolved_model"] == STANDARD[1]


def test_unknown_model_and_provider_refused():
    bad_model = _policy()
    bad_model["tiers"]["strong"]["model"] = "gpt-6"
    with pytest.raises(mr.UnknownModelError):
        mr.route_dispatch(bad_model, "plan", None, availability=ALL,
                          run_override={"allowlist": {"allowed_models": ["gpt-6-luna"]}})
    with pytest.raises(mr.ProviderNotAllowedError):
        mr.route_dispatch(_policy(), "plan", None, availability=ALL,
                          run_override={"allowlist": {"allowed_providers": ["codex"]}})


def test_ceiling_hit_is_checkpoint_not_completion():
    policy = _policy(ceilings={"max_tokens": 1000, "max_runs": 3})
    ok = mr.route_dispatch(policy, "implement", None, availability=ALL, usage={"tokens": 10, "runs": 1})
    assert ok["ceilings"] == {"max_tokens": 1000, "max_runs": 3}
    with pytest.raises(mr.RoutingCeilingReached) as exc:
        mr.route_dispatch(policy, "implement", None, availability=ALL, usage={"tokens": 1000, "runs": 1})
    assert exc.value.code == "routing_ceiling_reached"
    assert exc.value.checkpoint() == {
        "state": "checkpoint", "code": "routing_ceiling_reached", "ceiling": "max_tokens",
        "limit": 1000, "used": 1000, "completed": False, "downgraded": False}


def test_ceiling_with_missing_usage_fails_closed_and_override_only_lowers():
    policy = _policy(ceilings={"max_runs": 3})
    with pytest.raises(mr.RoutingError):
        mr.route_dispatch(policy, "implement", None, availability=ALL, usage={})
    rec = mr.route_dispatch(policy, "implement", None, availability=ALL, usage={"runs": 1},
                            run_override={"ceilings": {"max_runs": 99}})
    assert rec["ceilings"]["max_runs"] == 3
    with pytest.raises(mr.RoutingCeilingReached):
        mr.route_dispatch(policy, "implement", None, availability=ALL, usage={"runs": 1},
                          run_override={"ceilings": {"max_runs": 1}})


@pytest.mark.parametrize("bad", [{"max_tokens": 0}, {"max_tokens": True}, {"bogus": 1}, [1]])
def test_policy_rejects_bad_ceilings(bad):
    data = json.loads((REPO_ROOT / ".apipe/model-policy.json").read_text(encoding="utf-8"))
    data["ceilings"] = bad
    with pytest.raises(mr.ModelPolicyError):
        mr.validate_model_policy(data)


@pytest.mark.parametrize("override", [{"tier": None}, {"tier": "ultra"}])
def test_run_override_with_invalid_tier_refused(override):
    with pytest.raises(mr.UnknownTierError):
        mr.resolve_route(_policy(), "plan", None, run_override=override)


def test_unknown_harness_refused_and_policy_harness_accepted():
    with pytest.raises(mr.UnknownHarnessError):
        mr.resolve_route(_policy(), "plan", None, harness="typo-harness")
    custom = copy.deepcopy(_policy())
    custom["harnesses"]["custom"] = {"routes": {}, "tiers": {}}
    assert mr.resolve_route(custom, "plan", None, harness="custom").tier == "strong"


def test_roles_and_stage_keys_match_role_manifest():
    # Routing covers the controller-dispatched (required) roles. Optional roles
    # (designer: interactive, phases 1-3 of design-workflow) are not dispatched.
    assert set(mr.ROLES) == set(REQUIRED_ROLES)
    manifest = load_manifest()
    assert set(manifest) == set(REQUIRED_ROLES) | set(OPTIONAL_ROLES)
    assert all(manifest[r]["model_binding"] == "" for r in OPTIONAL_ROLES)  # not routed
    for role in manifest.values():
        binding = role["model_binding"]
        if binding:
            stage, _, name = binding.partition(":")
            assert stage in mr.STAGES and (not name or name in mr.ROLES)


def test_adapter_routes_before_any_native_request_and_receipt_carries_it():
    server, adapter = _adapter(mr.DispatchRouter(_policy(), ALL, harness="codex"))
    run = adapter.start({**TASK, "agent_role": "backend-worker"}, cx.ROLE_IMPLEMENTER, "go", OWNERSHIP)
    assert run["routing"]["stage"] == "implement" and run["routing"]["resolved_model"] == STANDARD[1]
    receipt = adapter.build_receipt(run, outcome="completed")
    assert receipt["routing"] == run["routing"]
    reviewer = adapter.start({**TASK, "agent_role": "qa-judge"}, cx.ROLE_REVIEWER, "go",
                             {**OWNERSHIP, "run_id": "run-2"})
    assert reviewer["routing"]["resolved_model"] == STRONG[1]


def test_adapter_refuses_unavailable_model_with_no_native_request():
    only_standard = mr.StaticAvailability({"openai-codex": ["gpt-6-luna"]})
    server, adapter = _adapter(mr.DispatchRouter(_policy(), only_standard))
    with pytest.raises(cx.CodexAdapterError) as exc:
        adapter.start(TASK, cx.ROLE_REVIEWER, "go", OWNERSHIP)
    assert exc.value.code == "model_unavailable"
    assert server.log == []


def test_adapter_ceiling_is_checkpoint_category_with_no_native_request():
    policy = _policy(ceilings={"max_runs": 1})
    server, adapter = _adapter(mr.DispatchRouter(policy, ALL, usage=lambda: {"runs": 1}))
    with pytest.raises(cx.CodexAdapterError) as exc:
        adapter.start(TASK, cx.ROLE_IMPLEMENTER, "go", OWNERSHIP)
    assert (exc.value.code, exc.value.category) == ("routing_ceiling_reached", "CHECKPOINT")
    assert server.log == []


def test_adapter_router_exception_becomes_routing_failed_without_message():
    class Boom:
        def route(self, *args):
            raise RuntimeError("secret text")

    server, adapter = _adapter(Boom())
    with pytest.raises(cx.CodexAdapterError) as exc:
        adapter.start(TASK, cx.ROLE_IMPLEMENTER, "go", OWNERSHIP)
    assert (exc.value.code, exc.value.category) == ("routing_failed", "CONFIG_ERROR")
    assert "secret text" not in str(exc.value) and isinstance(exc.value.__cause__, RuntimeError)
    assert server.log == []


def test_adapter_without_router_is_unchanged():
    server, adapter = _adapter(None)
    run = adapter.start(TASK, cx.ROLE_IMPLEMENTER, "go", OWNERSHIP)
    assert "routing" not in run
    assert "routing" not in adapter.build_receipt(run, outcome="completed")


def test_controller_journals_dispatch_routing(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    ctrl = Controller(tmp_path / "c.db", root=root)
    ctrl.create_feature("feat-r", repository="janne022/agentic-pipeline", worktree_path=str(root),  # g0:allow:secrets public repository identifier
                        branch="main", base_sha="a" * 40, idempotency_key="create-feat-r")
    rec = mr.route_dispatch(_policy(), "review", "qa-judge", availability=ALL)
    ctrl.record_dispatch_routing("feat-r", "M1", rec, run_id="run-1")
    with ctrl._connect() as conn:
        row = conn.execute(
            "SELECT details_json FROM journal_events "
            "WHERE event_type = 'MODEL_DISPATCH_ROUTED'"  # g0:allow:secrets journal event name, not a credential
        ).fetchone()
    assert json.loads(row[0])["routing"]["resolved_model"] == STRONG[1]
