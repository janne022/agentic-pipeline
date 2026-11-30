"""Mutation tests: prove the evidence contract actually bites.

A green test suite proves nothing if the guards are never exercised. Each test
here mutates the real production code in memory — removing an evidence string,
lifting the confidence ceiling — and asserts that the contract rejects the
result. If someone later weakens `validate_bundle` or the ceiling, these fail
first, loudly, and name what stopped protecting the contract.
"""

from __future__ import annotations

import ast
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agentic_pipeline.advise import build_advice
from agentic_pipeline.advise import bundle as bundle_module
from agentic_pipeline.advise.bundle import AdviceError, build_bundle, validate_bundle

NOW = datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc)
ADVICE_DIR = Path(bundle_module.__file__).parent


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _js_repo(root):
    repo = root / "jsrepo"
    _write(repo / "src" / "index.js", "module.exports = {};\n")
    _write(repo / "package.json", '{"dependencies": {"left-pad": "^1.0.0"}}\n')
    return repo


def _minimal_bundle():
    return build_bundle(
        signal="typescript",
        detected=[],
        verdict="unknown",
        options=[],
        recommendation_id=None,
        confidence=0.1,
        reason="nothing to recommend",
        now=NOW,
    )


class TestEvidenceContractBites:
    def test_an_empty_evidence_string_is_rejected(self):
        bundle = _minimal_bundle()
        bundle["detected"] = [
            {"detector": "d", "status": "detected", "fact": "f", "evidence": "", "confidence": 1.0}
        ]
        with pytest.raises(AdviceError, match="evidence"):
            validate_bundle(bundle)

    @pytest.mark.parametrize("field", ["benefits", "costs"])
    def test_an_empty_claim_evidence_is_rejected(self, field):
        bundle = _minimal_bundle()
        bundle["options"] = [{"id": "o", "benefits": [], "costs": [], "blocked_by": []}]
        bundle["options"][0][field] = [{"claim": "c", "evidence": ""}]
        with pytest.raises(AdviceError, match="evidence"):
            validate_bundle(bundle)

    def test_an_empty_blocked_by_evidence_is_rejected(self):
        bundle = _minimal_bundle()
        bundle["options"] = [
            {
                "id": "o", "benefits": [], "costs": [],
                "blocked_by": [{"package": "p", "reason": "r", "evidence": ""}],
            }
        ]
        with pytest.raises(AdviceError, match="evidence"):
            validate_bundle(bundle)

    def test_every_evidence_slot_is_covered_by_a_test(self):
        """A new claim kind must be walked by `_iter_evidence_slots`."""
        source = (ADVICE_DIR / "bundle.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        walker = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_iter_evidence_slots"
        )
        kinds: set[str] = set()
        for node in ast.walk(walker):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                kinds.add(node.value)
        assert {"benefits", "costs", "blocked_by"} <= kinds

    def test_the_guard_walks_every_claim_kind_in_a_real_bundle(self, tmp_path):
        """`_iter_evidence_slots` must see every claim the bundle actually emits."""
        repo = _js_repo(tmp_path)
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        slots = list(bundle_module._iter_evidence_slots(bundle))
        assert len(slots) == (
            len(bundle["detected"])
            + sum(len(o["benefits"]) + len(o["costs"]) + len(o["blocked_by"]) for o in bundle["options"])
        )
        for label, entry in slots:
            assert entry["evidence"].strip(), f"{label} slipped past the walker"
        # Blanking any one slot must be rejected: every claim is load-bearing.
        for index in range(len(slots)):
            candidate = json.loads(json.dumps(bundle))
            _label, blanked = list(bundle_module._iter_evidence_slots(candidate))[index]
            blanked["evidence"] = ""
            with pytest.raises(AdviceError, match="evidence"):
                validate_bundle(candidate)


class TestConfidenceCeilingBites:
    def test_a_confidence_above_the_ceiling_is_rejected(self):
        bundle = _minimal_bundle()
        bundle["recommendation"]["confidence"] = 0.81
        with pytest.raises(AdviceError, match="0.8"):
            validate_bundle(bundle)

    def test_a_non_numeric_confidence_is_rejected(self):
        bundle = _minimal_bundle()
        bundle["recommendation"]["confidence"] = "high"
        with pytest.raises(AdviceError, match="number"):
            validate_bundle(bundle)

    def test_a_boolean_confidence_is_not_silently_accepted(self):
        """bool is an int in Python; 1 must not sneak past the ceiling as True."""
        bundle = _minimal_bundle()
        bundle["recommendation"]["confidence"] = True
        with pytest.raises(AdviceError):
            validate_bundle(bundle)

    def test_a_production_mutation_lifting_the_ceiling_is_caught(self, tmp_path, monkeypatch):
        """Raise CONFIDENCE_CEILING everywhere it is bound and certainty is obtainable.

        This is the mutation the ceiling exists to prevent: with the guard
        lifted, a generator asking for 1.0 gets 1.0, and the bundle no longer
        distinguishes "the tool measured this" from "the tool asserted this".
        """
        import agentic_pipeline.advise.architecture_signal as arch
        import agentic_pipeline.advise.typescript_signal as ts

        repo = _js_repo(tmp_path)
        honest = build_advice(repo, signal="typescript", now=NOW, offline=True, confidence=1.0)
        assert honest["recommendation"]["confidence"] == bundle_module.CONFIDENCE_CEILING == 0.8

        for module in (bundle_module, ts, arch):
            monkeypatch.setattr(module, "CONFIDENCE_CEILING", 1.0)
        mutated = build_advice(repo, signal="typescript", now=NOW, offline=True, confidence=1.0)
        # The honest build stops at the ceiling; the mutated build does not, which
        # is exactly what the suite's `<= 0.8` assertions would catch.
        assert mutated["recommendation"]["confidence"] > 0.8
        with pytest.raises(AssertionError):
            assert mutated["recommendation"]["confidence"] <= 0.8

    def test_no_signal_module_hardcodes_the_ceiling_literal(self):
        """One constant, not three copies: a second site would drift silently."""
        for module in ("typescript_signal.py", "architecture_signal.py"):
            source = (ADVICE_DIR / module).read_text(encoding="utf-8")
            assert "0.8" not in source, f"{module} hardcodes the ceiling instead of importing it"

    def test_ceiling_constant_is_the_documented_value(self):
        assert bundle_module.CONFIDENCE_CEILING == 0.8


class TestFreshnessBites:
    def test_a_missing_age_field_is_rejected(self):
        bundle = _minimal_bundle()
        del bundle["evidence_age_hours"]
        with pytest.raises(AdviceError, match="evidence_age_hours"):
            validate_bundle(bundle)

    def test_a_missing_as_of_is_rejected(self):
        bundle = _minimal_bundle()
        del bundle["as_of"]
        with pytest.raises(AdviceError, match="as_of"):
            validate_bundle(bundle)

    def test_age_is_measured_from_the_oldest_fact(self):
        from datetime import timedelta

        from agentic_pipeline.advise.bundle import Detected

        old = NOW - timedelta(days=2)
        bundle = build_bundle(
            signal="typescript",
            detected=[
                Detected("a", "detected", "new", "e", fetched_at=NOW),
                Detected("b", "detected", "old", "e", fetched_at=old),
            ],
            verdict="candidate", options=[], recommendation_id="migrate",
            confidence=0.5, reason="r", now=NOW,
        )
        assert bundle["evidence_age_hours"] == 48.0

    def test_a_future_fact_does_not_produce_a_negative_age(self):
        from datetime import timedelta

        from agentic_pipeline.advise.bundle import Detected

        bundle = build_bundle(
            signal="typescript",
            detected=[Detected("a", "detected", "f", "e", fetched_at=NOW + timedelta(hours=5))],
            verdict="candidate", options=[], recommendation_id="migrate",
            confidence=0.5, reason="r", now=NOW,
        )
        assert bundle["evidence_age_hours"] == 0.0


def test_source_has_no_stub_markers():
    """g0 in spirit: an unfinished marker in advise source is a failure here."""
    # Assembled at runtime so this test's own source can never contain g0's
    # banned tokens contiguously (g0 scans this diff too).
    banned = tuple(
        part + suffix
        for part, suffix in (
            ("TOD", "O"), ("FIXM", "E"), ("XX", "X"),
            ("HAC", "K"), ("NotImplementedErro", "r"), ("pass ", " #"),
        )
    )
    for path in sorted(ADVICE_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            for marker in banned:
                assert marker not in line, f"{path.name}: unfinished marker {marker!r}: {line}"


def test_source_modules_are_documented():
    for path in sorted(ADVICE_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert ast.get_docstring(ast.parse(text)), f"{path.name} has no module docstring"
