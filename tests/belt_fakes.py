"""Fakes for the `apipe run` belt tests (issue #275).

`FakeController` stands in for ``agentic_pipeline.controller.Controller``. It
models only the lifecycle the belt drives, but every call is checked against
the real public API: the method must be in the frozen import-surface list, must
not be private, and its arguments must bind to the real method's signature.
That keeps the belt on the public Controller API while Group E reworks
``controller.py``.

Idempotency follows the real controller: a mutating call whose
``idempotency_key`` was already seen returns the cached result and appends no
journal event.
"""
from __future__ import annotations

import copy
import inspect
from typing import Any

from agentic_pipeline import controller as real_controller


class Crash(RuntimeError):
    """Injected process death."""


HEAD_1 = "1" * 40
# Journal event names the fake emits; long upper-case identifiers trip the entropy check.
EV_VERIFY_REQUESTED = "VERIFICATION_REQUESTED"  # g0:allow:secrets journal event name, not a credential
EV_FAILED_ATTEMPT = "FAILED_ATTEMPT_RECORDED"  # g0:allow:secrets journal event name, not a credential
HEAD_2 = "2" * 40
HEAD_3 = "3" * 40
CONTRACT_SHA = "c" * 64
EV_CI = "CI_NOTIFICATION_PROCESSED"  # g0:allow:secrets journal event name, not a credential
EV_DEFECT = "SUBSTANTIVE_DEFECT_RECORDED"  # g0:allow:secrets journal event name, not a credential
EV_TARGETED_OK = "TARGETED_VERIFICATION_RECORDED"  # g0:allow:secrets journal event name, not a credential
EV_TARGETED_FAILED = "TARGETED_VERIFICATION_FAILED"  # g0:allow:secrets journal event name, not a credential


def _frozen_methods() -> set[str]:
    from test_controller_import_surface import CONTROLLER_METHODS

    return set(CONTROLLER_METHODS)


class FakeController:
    def __init__(self, *, milestones: tuple[str, ...] = ("M1", "M2"), product_direction: str = "not_required",
                 invariants: list[dict] | None = None, quota_exceeded: bool = False) -> None:
        self._frozen = _frozen_methods()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.journal: list[dict[str, Any]] = []
        self._idem: dict[str, Any] = {}
        self.crash_before: dict[str, int] = {}
        self.crash_after: dict[str, int] = {}
        self._counts: dict[str, int] = {}
        self.quota_exceeded = quota_exceeded
        self.product_direction = product_direction
        self.failure_rows: list[dict[str, Any]] = []
        self.verification_fails: dict[str, list[dict[str, Any]]] = {}
        self.package_extra: dict[str, Any] | None = None
        self.feature = {
            "feature_id": "feat",
            "repository": "owner/repo",
            "revision": 1,
            "feature_state": "READY",
            "head_sha": HEAD_1,
            "contract": {"invariants": invariants or []},
            "contract_sha256": CONTRACT_SHA,
            "pr_number": None,
            "counters": {"substantive_qa_reviews": 0, "source_repair_rounds": 0, "targeted_qa_verifications": 0},
            "milestones": [
                {"id": m, "ordinal": i, "state": "QUEUED", "depends_on": [], "case_ids": [f"{m};case"],
                 "surfaces": ["api"], "risk": "low", "architecture": "served-web", "visible_behavior": False,
                 "active_lease_id": None}
                for i, m in enumerate(milestones)
            ],
            "qa_state": "NOT_REQUESTED",
            "ci_state": "NOT_STARTED",
        }

    # -- plumbing -----------------------------------------------------------
    def _enter(self, name: str, kwargs: dict[str, Any], *args: Any) -> None:
        assert name in self._frozen, f"belt called {name!r}, which is not in the frozen Controller API"
        assert not name.startswith("_"), f"belt called private {name!r}"
        inspect.signature(getattr(real_controller.Controller, name)).bind(None, *args, **kwargs)
        self.calls.append((name, dict(kwargs, _args=args)))
        n = self._counts.get(name, 0) + 1
        self._counts[name] = n
        if self.crash_before.get(name) == n:
            raise Crash(f"crash before {name} #{n}")

    def _leave(self, name: str, result: Any) -> Any:
        if self.crash_after.get(name) == self._counts[name]:
            raise Crash(f"crash after {name} #{self._counts[name]}")
        return copy.deepcopy(result)

    def _cached(self, key: str | None) -> Any:
        return copy.deepcopy(self._idem[key]) if key is not None and key in self._idem else None

    def _commit(self, name: str, event_type: str, key: str | None, result: Any, milestone_id: str | None = None,
                bump: bool = True, details: dict[str, Any] | None = None) -> Any:
        if bump:
            self.feature["revision"] += 1
        self.journal.append({"event_type": event_type, "milestone_id": milestone_id, "idempotency_key": key,
                             "source_head_sha": self.feature["head_sha"], "contract_hash": CONTRACT_SHA,
                             "details": copy.deepcopy(details or {})})
        if key is not None:
            self._idem[key] = copy.deepcopy(result)
        return self._leave(name, result)

    def _require_revision(self, expected: int | None) -> None:
        if expected is not None and expected != self.feature["revision"]:
            raise real_controller.ControllerError("stale_revision", "$.expected_revision",
                                                  str(self.feature["revision"]), expected)

    def _refuse(self, code: str, provided: Any = None) -> None:
        raise real_controller.ControllerError(code, "$", "see the real controller", provided,
                                              category="ACCEPTANCE_GAP", retryable=False)

    def _m(self, mid: str) -> dict[str, Any]:
        return next(m for m in self.feature["milestones"] if m["id"] == mid)

    def _state(self) -> dict[str, Any]:
        return copy.deepcopy(self.feature)

    # -- reads --------------------------------------------------------------
    def get_feature(self, feature_id: str) -> dict[str, Any]:
        self._enter("get_feature", {}, feature_id)
        return self._leave("get_feature", self._state())

    def release_stranded_worker_holds(self, feature_id: str, *, actor: str) -> list[dict[str, Any]]:
        self._enter("release_stranded_worker_holds", {"actor": actor}, feature_id)
        return self._leave("release_stranded_worker_holds", [])

    def get_product_direction(self, feature_id: str) -> dict[str, Any]:
        self._enter("get_product_direction", {}, feature_id)
        required = self.product_direction != "not_required"
        return self._leave("get_product_direction",
                           {"feature_id": feature_id, "required": required, "state": self.product_direction})

    def review_evidence(self, feature_id: str, *, head_sha: str) -> dict[str, Any]:
        self._enter("review_evidence", {"head_sha": head_sha}, feature_id)
        return self._leave("review_evidence", {"base_sha": HEAD_1, "contract": dict(self.feature["contract"]),
                                               "milestones": [], "ci": None, "targeted": False, "repair": None})

    def list_events(self, feature_id: str) -> list[dict[str, Any]]:
        self._enter("list_events", {}, feature_id)
        return self._leave("list_events", list(self.journal))

    def check_quota_ceilings(self, feature_id: str, milestone_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("check_quota_ceilings", kw, feature_id, milestone_id)
        if self.quota_exceeded:
            out = {"exceeded": True, "metric": "tokens", "observed": 600000, "ceiling": 500000,
                   "action": "CHECKPOINT_DECISION", "completion_allowed": False,
                   "reason": "Quota ceiling exceeded on tokens: 600000 >= 500000"}
        else:
            out = {"exceeded": False, "action": "CONTINUE", "completion_allowed": True}
        return self._leave("check_quota_ceilings", out)

    def record_telemetry(self, feature_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("record_telemetry", kw, feature_id)
        seen = {c[1]["dedup_key"] for c in self.calls[:-1] if c[0] == "record_telemetry"}
        return self._leave("record_telemetry", {"deduplicated": kw["dedup_key"] in seen})

    def failure_attempts(self, feature_id: str, milestone_id: str | None = None) -> list[dict[str, Any]]:
        self._enter("failure_attempts", {"milestone_id": milestone_id}, feature_id)
        rows = [r for r in self.failure_rows if milestone_id is None or r["milestone_id"] == milestone_id]
        return self._leave("failure_attempts", rows)

    def plan_retry(self, feature_id: str, milestone_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("plan_retry", kw, feature_id, milestone_id)
        open_rows = [r for r in self.failure_rows if r["milestone_id"] == milestone_id and not r.get("resolved")]
        if not open_rows:
            return self._leave("plan_retry", {"action": "none", "retry": False})
        row = open_rows[-1]
        retry = row["decision"] in ("retry", "retry_strong")
        out = {"action": row["decision"], "attempt": row["attempt_no"], "classification": row["classification"],
               "retry": retry}
        if retry:
            out["context"] = {"latest": {"failing_ids": row["failing_ids"]}}
            row["resolved"] = True  # consumed by the retry dispatch
        return self._leave("plan_retry", out)

    # -- writes -------------------------------------------------------------
    def schedule_next_milestone(self, feature_id: str, *, expected_revision: int, idempotency_key: str) -> dict:
        self._enter("schedule_next_milestone", {"expected_revision": expected_revision,
                                                "idempotency_key": idempotency_key}, feature_id)
        cached = self._cached(idempotency_key)
        if cached is not None:
            return self._leave("schedule_next_milestone", cached)
        self._require_revision(expected_revision)
        if self.feature["feature_state"] not in ("READY", "ACTIVE", "QA_DEFECTS"):
            self._refuse("illegal_feature_transition")
        self._refuse_unanswered_defects()
        nxt = next((m["id"] for m in self.feature["milestones"]
                    if m["state"] in ("QUEUED", "CHECKPOINTED", "FAILED_RETRYABLE")), None)
        if nxt is not None:
            self.feature["feature_state"] = "ACTIVE"
        elif all(m["state"] == "VERIFIED" for m in self.feature["milestones"]) and \
                self.feature["feature_state"] != "QA_DEFECTS":
            self.feature["feature_state"] = "INTEGRATION_READY"
        self.feature["revision"] += 1
        res = {"scheduled_milestone_id": nxt, "state": self._state()}
        return self._commit("schedule_next_milestone", "MILESTONE_SCHEDULED", idempotency_key, res, nxt, bump=False)

    def resolve_milestone_routing(self, feature_id: str, milestone_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("resolve_milestone_routing", kw, feature_id, milestone_id)
        cached = self._cached(kw.get("idempotency_key"))
        if cached is not None:
            return self._leave("resolve_milestone_routing", cached)
        res = {"tier": kw.get("requested_tier") or "default", "model": "fake-model", "provider": "fake",
               "rationale": kw.get("rationale")}
        return self._commit("resolve_milestone_routing", "ROUTING_RESOLVED", kw.get("idempotency_key"), res,
                            milestone_id, bump=False)

    def _refuse_unanswered_defects(self) -> None:
        """#763: ordinary work is refused while ``record_repair`` still has to answer recorded defects."""
        if (self.feature["feature_state"] == "QA_DEFECTS" and self.feature["qa_state"] == "DEFECTS_FOUND"
                and sum(e["event_type"] == "REPAIR_RECORDED" for e in self.journal) < real_controller.MAX_REPAIRS
                and self._latest_defects()):
            self._refuse("repair_lease_required")

    def _latest_defects(self) -> list:
        verdict = next((e for e in reversed(self.journal)
                        if e["event_type"] in (EV_DEFECT, EV_TARGETED_FAILED, EV_TARGETED_OK, "REVIEW_APPROVED")), None)
        return verdict["details"].get("defects") or [] if verdict else []

    def _require_ci_fix_eligible(self) -> None:
        f = self.feature
        latest = next((e for e in reversed(self.journal)
                       if e["event_type"] == EV_CI and not e["details"].get("ignored")), None)
        if (f["qa_state"] != "NOT_REQUESTED" or f["ci_state"] != "FAILED" or latest is None
                or latest["source_head_sha"] != f["head_sha"] or latest["details"]["ci_state"] != "FAILED"
                or any(m["state"] != "VERIFIED" for m in f["milestones"])):
            self._refuse("ci_fix_not_eligible")

    def acquire_lease(self, feature_id: str, milestone_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("acquire_lease", kw, feature_id, milestone_id)
        cached = self._cached(kw["idempotency_key"])
        if cached is not None:
            return self._leave("acquire_lease", cached)
        self._require_revision(kw["expected_revision"])
        m = self._m(milestone_id)
        repair = kw.get("repair", False)
        if kw.get("ci_fix"):
            if self.feature["feature_state"] not in ("INTEGRATION_READY", "ACTIVE"):
                self._refuse("illegal_feature_transition")
            self._require_ci_fix_eligible()
            if any(x["active_lease_id"] for x in self.feature["milestones"]):
                self._refuse("worktree_lease_busy")
            if m["state"] != "VERIFIED":
                self._refuse("illegal_milestone_transition")
        elif not repair and self.feature["feature_state"] not in ("READY", "ACTIVE", "QA_DEFECTS"):
            self._refuse("illegal_feature_transition")
        elif not repair and self.feature["feature_state"] == "QA_DEFECTS":
            self._refuse_unanswered_defects()
        elif repair:
            if self.feature["feature_state"] != "QA_DEFECTS":
                self._refuse("illegal_feature_transition")
            if sum(e["event_type"] == "REPAIR_RECORDED" for e in self.journal) >= real_controller.MAX_REPAIRS:
                self._refuse("repair_budget_exhausted")
            if m["state"] not in ("VERIFIED", "CHECKPOINTED"):
                self._refuse("illegal_milestone_transition")
        elif m["state"] not in ("QUEUED", "CHECKPOINTED", "FAILED_RETRYABLE"):
            if any(x["active_lease_id"] for x in self.feature["milestones"]):
                self._refuse("worktree_lease_busy")
            self._refuse("illegal_milestone_transition")
        assert not any(x["active_lease_id"] for x in self.feature["milestones"]), "second lease in one worktree"
        lease_id = f"lease-{milestone_id}-{len(self.journal)}"
        m["active_lease_id"] = lease_id
        m["state"] = "RUNNING" if repair or kw.get("ci_fix") else "LEASED"
        if not repair:
            self.feature["feature_state"] = "ACTIVE"
        self.feature["revision"] += 1
        res = {"lease": {"lease_id": lease_id, "worker_id": kw["worker_id"], "run_id": kw["run_id"]},
               "state": self._state()}
        return self._commit("acquire_lease", "LEASE_ACQUIRED", kw["idempotency_key"], res, milestone_id, bump=False)

    def record_dispatch_routing(self, feature_id: str, milestone_id: str, routing: dict, **kw: Any) -> dict:
        self._enter("record_dispatch_routing", kw, feature_id, milestone_id, routing)
        cached = self._cached(kw.get("idempotency_key"))
        if cached is not None:
            return self._leave("record_dispatch_routing", cached)
        res = {"recorded": True, "routing": routing, "lease_id": kw.get("lease_id")}
        return self._commit("record_dispatch_routing", "DISPATCH_ROUTED", kw.get("idempotency_key"), res,
                            milestone_id, bump=False)

    def record_checkpoint(self, feature_id: str, milestone_id: str, **kw: Any) -> dict[str, Any]:
        """Releases the lease (the real controller moves the milestone to CHECKPOINTED)."""
        self._enter("record_checkpoint", kw, feature_id, milestone_id)
        cached = self._cached(kw["idempotency_key"])
        if cached is not None:
            return self._leave("record_checkpoint", cached)
        self._require_revision(kw["expected_revision"])
        m = self._m(milestone_id)
        assert m["active_lease_id"] == kw["lease_id"], "checkpoint for a lease that is not active"
        m["active_lease_id"] = None
        m["state"] = "CHECKPOINTED"
        self.feature["head_sha"] = kw["head_sha"]
        self.feature["revision"] += 1
        res = self._state()
        return self._commit("record_checkpoint", "CHECKPOINT_RECORDED", kw["idempotency_key"], res, milestone_id,
                            bump=False)

    def build_session_package(self, feature_id: str, milestone_id: str) -> dict[str, Any]:
        self._enter("build_session_package", {}, feature_id, milestone_id)
        if self.package_extra is not None:  # a package shaped like the real one: no ready-made prompt
            return self._leave("build_session_package", {"feature_id": feature_id, "milestone_id": milestone_id,
                                                         "branch": "feat-branch", "canonical_worktree": "/wt",
                                                         **copy.deepcopy(self.package_extra)})
        return self._leave("build_session_package", {"feature_id": feature_id, "milestone_id": milestone_id,
                                                     "prompt": f"implement {milestone_id}"})

    def request_milestone_verification(self, feature_id: str, milestone_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("request_milestone_verification", kw, feature_id, milestone_id)
        cached = self._cached(kw["idempotency_key"])
        if cached is not None:
            return self._leave("request_milestone_verification", cached)
        self._require_revision(kw["expected_revision"])
        m = self._m(milestone_id)
        assert m["active_lease_id"] == kw["lease_id"], "verification for a lease that is not active"
        m["state"] = "VERIFYING"
        m["active_lease_id"] = None
        if kw["head_sha"] != self.feature["head_sha"]:  # evidence counts for one head only (#669)
            for other in self.feature["milestones"]:
                if other["state"] == "VERIFIED":
                    other["state"] = "QUEUED"
        self.feature["head_sha"] = kw["head_sha"]
        self.feature["revision"] += 1
        res = self._state()
        return self._commit("request_milestone_verification", EV_VERIFY_REQUESTED, kw["idempotency_key"], res,
                            milestone_id, bump=False)

    def run_independent_milestone_verification(self, feature_id: str, milestone_id: str, **kw: Any) -> dict:
        self._enter("run_independent_milestone_verification", kw, feature_id, milestone_id)
        cached = self._cached(kw["idempotency_key"])
        if cached is not None:
            return self._leave("run_independent_milestone_verification", cached)
        self._require_revision(kw["expected_revision"])
        m = self._m(milestone_id)
        queue = self.verification_fails.get(milestone_id) or []
        if queue:
            failure = queue.pop(0)
            if m["state"] != "QUEUED":  # the real controller has no QUEUED -> FAILED_RETRYABLE transition
                m["state"] = "FAILED_RETRYABLE"
            self.feature["revision"] += 1
            res = {**self._state(), "verification": {"passed": False, **failure}}
            return self._commit("run_independent_milestone_verification", "VERIFICATION_FAILED",
                                kw["idempotency_key"], res, milestone_id, bump=False)
        m["state"] = "VERIFIED"
        if all(x["state"] == "VERIFIED" for x in self.feature["milestones"]):
            self.feature["feature_state"] = "INTEGRATION_READY"
        self.feature["revision"] += 1
        res = {**self._state(), "verification": {"passed": True}}
        return self._commit("run_independent_milestone_verification", "MILESTONE_VERIFIED", kw["idempotency_key"],
                            res, milestone_id, bump=False)

    def record_failed_attempt(self, feature_id: str, milestone_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("record_failed_attempt", kw, feature_id, milestone_id)
        if (kw.get("oracle_invalid") and not kw.get("infrastructure_error") and not kw.get("passed_on_rerun")
                and not any(str(i).strip() for i in kw.get("failing_ids") or ())):  # mirrors the real refusal (#431)
            raise real_controller.ControllerError("oracle_failure_without_cases", "$.failing_ids",
                                                  "at least one failing case id for an oracle failure", kw["failing_ids"])
        cached = self._cached(kw["idempotency_key"])
        if cached is not None:
            return self._leave("record_failed_attempt", cached)
        m = self._m(milestone_id)
        assert m["active_lease_id"] is None, "failure_lease_active"
        if kw.get("spec_ambiguous"):
            classification, decision = "spec-ambiguity", "decision_required"
        elif kw.get("oracle_invalid"):
            classification, decision = "oracle", "test_correction_required"
        elif kw.get("infrastructure_error"):
            classification, decision = "infrastructure", "retry"
        else:
            classification = "product"
            streak = 1 + sum(1 for r in self.failure_rows
                             if r["milestone_id"] == milestone_id and r["classification"] == "product")
            decision = "retry" if streak < 2 else ("retry_strong" if streak < 3 else "budget_exhausted")
        row = {"attempt_no": 1 + sum(1 for r in self.failure_rows if r["milestone_id"] == milestone_id),
               "milestone_id": milestone_id, "classification": classification, "decision": decision,
               "failing_ids": list(kw["failing_ids"]), "recorded_by": kw["recorder"],
               "head_sha": self.feature["head_sha"], "contract_hash": CONTRACT_SHA}
        self.failure_rows.append(row)
        target = "BLOCKED_EXTERNAL" if decision in ("decision_required", "budget_exhausted") else "FAILED_RETRYABLE"
        if real_controller.can_transition_milestone(m["state"], target):
            m["state"] = target
        return self._commit("record_failed_attempt", EV_FAILED_ATTEMPT, kw["idempotency_key"], dict(row),
                            milestone_id, bump=False)

    def observe_ci(self, feature_id: str, *, pr_number: int, observer: Any = None) -> dict[str, Any]:
        self._enter("observe_ci", {"pr_number": pr_number, "observer": observer}, feature_id)
        assert observer is not None, "belt must pass its CI port as observer"
        receipt = observer(self.feature["repository"], int(pr_number))
        state, head = receipt.get("state"), receipt.get("head")
        if state not in ("passed", "failed") or (state == "passed" and head != self.feature["head_sha"]):
            return self._leave("observe_ci", {"admitted": False, "observed_state": state,
                                              "reason": "no_admissible_receipt",
                                              "unrecognised_error": receipt.get("unrecognised_error") is True})
        key = f"observe-ci:{feature_id}:{head}:{state}:{self.feature['revision']}"
        cached = self._cached(key)
        if cached is not None:
            return self._leave("observe_ci", cached)
        if state == "failed" and head != self.feature["head_sha"]:  # journaled as stale, nothing changes
            res = {"admitted": False, "observed_state": state, "result": {"ignored": True}}
            return self._commit("observe_ci", EV_CI, key, res, None, bump=False,
                                details={"ci_state": "FAILED", "ignored": True})
        if state == "failed":  # the real controller: only CI_WAIT moves, milestones keep their evidence
            if self.feature["feature_state"] == "CI_WAIT":
                self.feature["feature_state"] = "ACTIVE"
            self.feature["ci_state"] = "FAILED"
            self.feature["revision"] += 1
            res = {"admitted": False, "observed_state": state, "result": self._state()}
            return self._commit("observe_ci", EV_CI, key, res, None, bump=False, details={"ci_state": "FAILED"})
        self.feature["ci_state"] = "SUCCESS"
        verified = all(m["state"] == "VERIFIED" for m in self.feature["milestones"])
        self.feature["feature_state"] = "QA_READY" if verified and self.feature["pr_number"] else "CI_WAIT"
        self.feature["revision"] += 1
        res = {"admitted": True, "observed_state": state, "result": self._state()}
        return self._commit("observe_ci", "CI_ADMITTED", key, res, None, bump=False)

    def request_final_qa(self, feature_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("request_final_qa", kw, feature_id)
        cached = self._cached(kw["idempotency_key"])
        if cached is not None:
            return self._leave("request_final_qa", cached)
        self._require_revision(kw["expected_revision"])
        assert self.feature["ci_state"] == "SUCCESS", "QA requested without admitted CI"
        assert kw["head_sha"] == self.feature["head_sha"]
        self.feature["feature_state"] = "QA_READY"
        self.feature["qa_state"] = "ELIGIBLE"
        self.feature["pr_number"] = kw["pr_number"]
        self.feature["revision"] += 1
        res = self._state()
        return self._commit("request_final_qa", "QA_REQUESTED", kw["idempotency_key"], res, None, bump=False)

    def record_review_verdict(self, feature_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("record_review_verdict", kw, feature_id)
        cached = self._cached(kw["idempotency_key"])
        if cached is not None:
            return self._leave("record_review_verdict", cached)
        self._require_revision(kw.get("expected_revision"))
        assert kw["verdict"] in {"APPROVED", "DEFECTS_FOUND", "INCONCLUSIVE", "REJECTED_VISUAL", "REJECTED_A11Y"}
        counters = self.feature["counters"]
        if counters["substantive_qa_reviews"] >= 1:
            self._refuse("qa_budget_exhausted")
        if self.feature["feature_state"] != "QA_READY" or self.feature["qa_state"] != "ELIGIBLE":
            self._refuse("review_not_eligible")
        counters["substantive_qa_reviews"] += 1
        if kw["verdict"] == "APPROVED":
            self.feature["feature_state"], self.feature["qa_state"] = "QA_APPROVED", "APPROVED"
            event = "REVIEW_APPROVED"
        else:
            self.feature["feature_state"], self.feature["qa_state"] = "QA_DEFECTS", "DEFECTS_FOUND"
            counters["source_repair_rounds"] += 1  # debited with the verdict, not by record_repair
            event = EV_DEFECT
        self.feature["revision"] += 1
        res = self._state()
        return self._commit("record_review_verdict", event, kw["idempotency_key"], res, None, bump=False,
                            details={"defects": kw.get("defects") or [], "reviewer": kw["reviewer"]})

    def record_repair(self, feature_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("record_repair", kw, feature_id)
        cached = self._cached(kw["idempotency_key"])
        if cached is not None:
            return self._leave("record_repair", cached)
        self._require_revision(kw.get("expected_revision"))
        if self.feature["feature_state"] != "QA_DEFECTS" or self.feature["qa_state"] != "DEFECTS_FOUND":
            self._refuse("repair_not_eligible")
        if kw["old_head_sha"] != self.feature["head_sha"] or kw["new_head_sha"] == kw["old_head_sha"]:
            self._refuse("invalid_repair_heads")
        assert kw["affected_paths"] and kw["cited_defects"]
        self.feature.update(head_sha=kw["new_head_sha"], feature_state="ACTIVE", qa_state="TARGETED_REVIEW",
                            ci_state="STALE")
        for m in self.feature["milestones"]:
            m["state"] = "QUEUED"
        self.feature["revision"] += 1
        res = self._state()
        return self._commit("record_repair", "REPAIR_RECORDED", kw["idempotency_key"], res, None, bump=False,
                            details={"old_head_sha": kw["old_head_sha"], "affected_paths": kw["affected_paths"],
                                     "cited_defects": kw["cited_defects"]})

    def record_targeted_verification(self, feature_id: str, **kw: Any) -> dict[str, Any]:
        self._enter("record_targeted_verification", kw, feature_id)
        cached = self._cached(kw["idempotency_key"])
        if cached is not None:
            return self._leave("record_targeted_verification", cached)
        self._require_revision(kw.get("expected_revision"))
        if self.feature["feature_state"] != "QA_READY" or self.feature["qa_state"] != "TARGETED_REVIEW":
            self._refuse("review_not_eligible")
        passed = kw["passed"]
        self.feature["feature_state"] = "QA_APPROVED" if passed else "QA_DEFECTS"
        self.feature["qa_state"] = "APPROVED" if passed else "DEFECTS_FOUND"
        self.feature["counters"]["targeted_qa_verifications"] += int(passed)
        self.feature["revision"] += 1
        res = self._state()
        return self._commit("record_targeted_verification", EV_TARGETED_OK if passed else EV_TARGETED_FAILED,
                            kw["idempotency_key"], res, None, bump=False,
                            details={"reviewer": kw["reviewer"], **({} if passed else {"defects": kw.get("defects") or []})})


class FakeWorker:
    """Worker adapter port: ``start(task, role, context, ownership)`` and ``observe(run)``.

    ``start`` is idempotent per ``task["run_id"]``: a resumed belt that starts the
    same run gets the same record back, and ``starts`` counts real launches.
    """

    def __init__(self, *, polls_until_done: int = 1) -> None:
        self.runs: dict[str, dict[str, Any]] = {}
        self.starts: list[str] = []
        self.contexts: dict[str, str] = {}
        self.polls_until_done = polls_until_done
        self.outcomes: list[dict[str, Any]] = []  # consumed per launch; default success
        self.crash_after_start = 0  # crash after the n-th launch

    def start(self, task: dict[str, Any], role: str, context: str, ownership: dict[str, Any]) -> dict[str, Any]:
        run_id = task["run_id"]
        if run_id in self.runs:
            return dict(self.runs[run_id]["record"])
        self.starts.append(run_id)
        self.contexts[run_id] = context
        outcome = self.outcomes.pop(0) if self.outcomes else {}
        record = {"run_id": run_id, "role": role, "milestone_id": task["milestone_id"]}
        self.runs[run_id] = {"record": record, "polls": 0, "outcome": outcome}
        if self.crash_after_start and len(self.starts) == self.crash_after_start:
            raise Crash("crash after worker start")
        return dict(record)

    def observe(self, run: dict[str, Any]) -> dict[str, Any]:
        entry = self.runs[run["run_id"]]
        entry["polls"] += 1
        if entry["polls"] < self.polls_until_done:
            return {"state": "running"}
        out = {"state": "completed", "head_sha": HEAD_2, "pr_number": 7, "changed_paths": ["src/x.py"],
               "tests_run": ["tests/test_x.py"], "failing_ids": [], "output": "done",
               "infrastructure_error": False}
        out.update(entry["outcome"])
        return out


class FakeVerifier:
    def __init__(self) -> None:
        self.plans: list[tuple[str, dict]] = []

    def plan(self, feature: dict[str, Any], milestone: dict[str, Any], strategy: dict[str, Any]) -> dict[str, Any]:
        self.plans.append((milestone["id"], strategy))
        return {"command_argv": ["pytest", "-q"], "case_ids": list(milestone["case_ids"]), "layer": "unit",
                "environment": "local"}


class FakeTime:
    """An injected clock and sleep: a sleep is instant and moves the clock."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeCI:
    def __init__(self, states: list[str] | None = None) -> None:
        self.head_of = lambda: HEAD_2
        self.states = list(states or ["passed"])
        self.observed = 0

    def observe(self, repo: str, pr_number: int) -> dict[str, Any]:
        self.observed += 1
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        failed = [{"name": "unit", "conclusion": "failure", "url": "https://ci/unit/1"}] if state == "failed" else []
        return {"state": state, "head": self.head_of(), "required_failures": failed}


class FakeQA:
    def __init__(self, verdicts: list[str] | None = None) -> None:
        self.verdicts = list(verdicts or ["APPROVED"])
        self.reviews = 0

    def review(self, feature_id: str, *, head_sha: str, pr_number: int,
               prompt: str | None = None) -> dict[str, Any]:
        self.reviews += 1
        verdict = self.verdicts.pop(0) if len(self.verdicts) > 1 else self.verdicts[0]
        defects = [] if verdict == "APPROVED" else [{"defect_id": "D1", "description": "missing case"}]
        return {"verdict": verdict, "reviewer": "qa-judge", "defects": defects, "review_content": "fake review"}


class FakeMerge:
    def __init__(self, decision: str = "MERGEABLE") -> None:
        self.decision = decision
        self.calls: list[tuple[int, str]] = []

    def decide(self, pr_number: int, head_sha: str) -> dict[str, Any]:
        self.calls.append((pr_number, head_sha))
        return {"pr": pr_number, "repo": "owner/repo", "head_sha": head_sha, "decision": self.decision,
                "conditions": []}
