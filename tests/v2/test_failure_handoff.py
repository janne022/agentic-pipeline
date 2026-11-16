import json
import pytest

from hermes_pipeline.failure_handoff import (
    CLASSIFICATIONS, FailureEvidence, HandoffConfig, build_handoff,
)


def ev(**kw):
    base = dict(head_sha="a" * 40, contract_version="v1", attempt=1, failing_ids=("t::a",))
    base.update(kw)
    return FailureEvidence(**base)


@pytest.mark.parametrize("kw,expected", [
    ({}, "product"),
    ({"oracle_invalid": True}, "oracle"),
    ({"infrastructure_error": True}, "infrastructure"),
    ({"passed_on_rerun": True}, "flaky"),
    ({"spec_ambiguous": True}, "spec-ambiguity"),
])
def test_classification(kw, expected):
    assert expected in CLASSIFICATIONS
    assert build_handoff(ev(**kw)).classification == expected


def test_size_bound_ascii_and_multibyte():
    cfg = HandoffConfig(max_excerpt_bytes=2048)
    for blob in ("x" * 10_000_000, "é€😀\n" * 200_000):
        h = build_handoff(ev(output=blob), cfg)
        assert h.excerpt_truncated
        assert len(h.to_json().encode()) <= 2048 + 1024  # metadata overhead
        assert len(h.excerpt.encode()) + len(json.dumps(h.failing_ids).encode()) <= 2048
        h.excerpt.encode("utf-8")


def test_small_output_not_truncated_and_configurable_cap():
    h = build_handoff(ev(output="boom"))
    assert h.excerpt == "boom" and not h.excerpt_truncated
    assert len(build_handoff(ev(output="y" * 5000), HandoffConfig(max_excerpt_bytes=100)).excerpt) <= 100


def test_budget_exhausted_escalates():
    assert build_handoff(ev(attempt=2)).action == "repair"
    h = build_handoff(ev(attempt=3))
    assert h.action == "escalate" and h.source_repair_attempts_used == 3
    assert build_handoff(ev(attempt=3), HandoffConfig(max_source_repair_attempts=5)).action == "repair"


def test_infra_failure_does_not_consume_budget():
    h = build_handoff(ev(attempt=3, infrastructure_error=True, prior_source_repair_attempts=2))
    assert h.classification == "infrastructure"
    assert h.source_repair_attempts_used == 2 and h.action == "repair"


def test_secrets_redacted():
    out = "Authorization: Bearer abc123secret\nGITHUB_TOKEN=hunter2\nuse ghp_" + "A" * 30 + " ok\n" + "pad " * 600 + " password=zzz"
    h = build_handoff(ev(output=out))
    for leak in ("abc123secret", "hunter2", "ghp_AAAA", "password=zzz"):
        assert leak not in h.excerpt
    assert "[redacted]" in h.excerpt


def test_deterministic_and_ids_sorted():
    a = build_handoff(ev(failing_ids=("b", "a", "a"), output="o"))
    assert a == build_handoff(ev(failing_ids=("a", "b"), output="o"))
    assert a.failing_ids == ("a", "b")
