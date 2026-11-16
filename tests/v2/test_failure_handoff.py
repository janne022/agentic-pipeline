import json
import pytest

from hermes_pipeline.failure_handoff import (
    CLASSIFICATIONS, FailureEvidence, HandoffConfig, build_handoff, redact,
)


def ev(**kw):
    base = dict(head_sha="a" * 40, contract_version="v1", attempt=1, prior_source_repair_attempts=0, failing_ids=("t::a",))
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


def test_size_bound_whole_artifact_adversarial():
    cfg = HandoffConfig(max_excerpt_bytes=2048)
    cases = [
        dict(output="x" * 10_000_000),
        dict(output="é€😀\n" * 200_000),
        dict(output="é" * 10_000),
        dict(output="\x01\"\\n" * 50_000),
        dict(output="o", failing_ids=tuple("i%d" % n + "z" * 200 for n in range(100))),
        dict(output="é" * 5000, failing_ids=tuple("é" * 500 + str(n) for n in range(300))),
        dict(output="o" * 9999, head_sha="h" * 5000, contract_version="\x02" * 5000),
    ]
    for kw in cases:
        h = build_handoff(ev(**kw), cfg)
        assert len(h.to_json().encode()) <= 2048, list(kw)
    h = build_handoff(ev(output="x" * 9999, failing_ids=tuple("i%d" % n + "z" * 200 for n in range(100))), cfg)
    assert h.failing_ids_omitted > 0 and h.excerpt_truncated


def test_small_output_not_truncated_and_configurable_cap():
    h = build_handoff(ev(output="boom"))
    assert h.excerpt == "boom" and not h.excerpt_truncated
    assert len(build_handoff(ev(output="y" * 5000), HandoffConfig(max_excerpt_bytes=100)).excerpt) <= 100


def test_budget_exhausted_escalates():
    assert build_handoff(ev(attempt=2, prior_source_repair_attempts=1)).action == "repair"
    h = build_handoff(ev(attempt=3, prior_source_repair_attempts=2))
    assert h.action == "escalate" and h.source_repair_attempts_used == 3
    assert build_handoff(ev(attempt=3, prior_source_repair_attempts=2), HandoffConfig(max_source_repair_attempts=5)).action == "repair"


def test_infra_failure_does_not_consume_budget():
    h = build_handoff(ev(attempt=3, infrastructure_error=True, prior_source_repair_attempts=2))
    assert h.attempt == 3  # attempt number counts infra attempts; the budget does not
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


TOKENS = ["ghp_" + "A" * 36, "github_pat_" + "B" * 30, "sk-" + "C" * 30, "AKIA" + "D" * 16, "gho_" + "E" * 25]


def test_tokens_redacted_at_every_offset_around_line_limit():
    for tok in TOKENS:
        for pad in range(960, 1040):
            for out in (" " * pad + tok, " " * pad + "x " + tok + " tail", "x" * pad + tok):
                r = redact(out)
                assert tok[8:] not in r and tok not in r, (tok, pad)


def test_keyword_value_at_line_limit_redacted():
    for pad in range(960, 1040):
        r = redact("y" * pad + " password=hunter2zz")
        assert "hunter2zz" not in r


TOKENS = ["ghp_" + "A" * 36, "github_pat_" + "B" * 30, "sk-" + "C" * 30, "AKIA" + "D" * 16, "gho_" + "E" * 25]


def test_tokens_redacted_at_every_offset_around_line_limit():
    for tok in TOKENS:
        for pad in range(960, 1040):
            for out in (" " * pad + tok, " " * pad + "x " + tok + " tail", "x" * pad + tok):
                r = redact(out)
                assert tok[8:] not in r, (tok, pad)


def test_keyword_value_at_line_limit_redacted():
    for pad in range(960, 1040):
        assert "hunter2zz" not in redact("y" * pad + " password=hunter2zz")


def test_default_prior_not_inferred_from_attempt_number():
    h = build_handoff(ev(attempt=5, prior_source_repair_attempts=0))
    assert h.source_repair_attempts_used == 1 and h.action == "repair"
