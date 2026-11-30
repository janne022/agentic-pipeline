"""Behaviour tests for the `apipe advise` evidence bundle contract (D3.1)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agentic_pipeline.advise import AdviceError, build_advice
from agentic_pipeline.advise.bundle import validate_bundle

NOW = datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc)


def _walk_claims(bundle):
    """Yield every (label, entry) pair that must carry a non-empty evidence string."""
    for fact in bundle["detected"]:
        yield f"detected:{fact['fact']}", fact
    for option in bundle["options"]:
        for kind in ("benefits", "costs"):
            for claim in option[kind]:
                yield f"{option['id']}.{kind}:{claim['claim']}", claim
        for blocked in option["blocked_by"]:
            yield f"{option['id']}.blocked_by:{blocked['package']}", blocked


class TestEvidenceIsMandatory:
    def test_every_claim_in_a_real_bundle_carries_evidence(self, tmp_path):
        repo = _js_repo(tmp_path)
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        claims = list(_walk_claims(bundle))
        assert claims, "the bundle must contain claims to check"
        for label, entry in claims:
            assert entry.get("evidence", "").strip(), f"{label} has no evidence"

    def test_validate_rejects_an_empty_evidence_string(self, tmp_path):
        repo = _js_repo(tmp_path)
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        bundle["options"][0]["benefits"][0]["evidence"] = ""
        with pytest.raises(AdviceError) as excinfo:
            validate_bundle(bundle)
        assert "evidence" in str(excinfo.value)

    def test_validate_rejects_a_blank_detected_evidence_string(self, tmp_path):
        repo = _js_repo(tmp_path)
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        bundle["detected"][0]["evidence"] = "   "
        with pytest.raises(AdviceError):
            validate_bundle(bundle)

    def test_validate_rejects_a_blocked_by_entry_without_evidence(self, tmp_path):
        repo = _js_repo(tmp_path)
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=_typed_and_untyped(),
        )
        bundle["options"][0]["blocked_by"][0]["evidence"] = ""
        with pytest.raises(AdviceError):
            validate_bundle(bundle)


class TestRecommendationConfidenceCeiling:
    def test_offline_bundle_confidence_is_at_most_the_ceiling(self, tmp_path):
        repo = _js_repo(tmp_path)
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        assert 0.0 < bundle["recommendation"]["confidence"] <= 0.8

    def test_validate_rejects_a_confidence_above_the_ceiling(self, tmp_path):
        repo = _js_repo(tmp_path)
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        bundle["recommendation"]["confidence"] = 0.9
        with pytest.raises(AdviceError) as excinfo:
            validate_bundle(bundle)
        assert "0.8" in str(excinfo.value)

    def test_a_generator_asking_for_one_point_zero_is_still_capped(self, tmp_path):
        repo = _js_repo(tmp_path)
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            confidence=1.0,
        )
        assert bundle["recommendation"]["confidence"] <= 0.8

    def test_every_built_bundle_respects_the_ceiling(self, tmp_path):
        js = _js_repo(tmp_path / "js")
        python = _python_repo(tmp_path / "py")
        for repo in (js, python):
            for signal in ("typescript", "architecture"):
                bundle = build_advice(repo, signal=signal, now=NOW, offline=True)
                assert bundle["recommendation"]["confidence"] <= 0.8


class TestFreshness:
    def test_fresh_facts_report_zero_evidence_age(self, tmp_path):
        repo = _js_repo(tmp_path)
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        assert bundle["as_of"] == "2026-09-25"
        assert bundle["evidence_age_hours"] == 0.0

    def test_stale_registry_facts_make_the_age_climb(self, tmp_path):
        """A fact fetched last week makes today's bundle report a week-old age."""
        repo = _js_repo(tmp_path)
        stale_at = NOW - timedelta(days=7)
        fresh = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=_typed_and_untyped(),
        )
        aged = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=_typed_and_untyped(fetched_at=stale_at),
        )
        assert aged["evidence_age_hours"] > fresh["evidence_age_hours"]
        assert aged["evidence_age_hours"] == 168.0
        assert aged["as_of"] == "2026-09-18"
        assert fresh["as_of"] == "2026-09-25"
        assert fresh["evidence_age_hours"] == 0.0

    def test_a_stale_toolchain_fact_ages_the_whole_bundle(self, tmp_path):
        """The oldest fact wins: one week-old toolchain data, all of it shows."""
        from agentic_pipeline.advise.toolchain import ToolchainFacts

        repo = _js_repo(tmp_path)
        stale_at = NOW - timedelta(days=3)
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            toolchain=ToolchainFacts(
                latest_version="7.0.2", latest_major=7,
                evidence="registry dist-tags.latest=7.0.2",
                fetched_at=stale_at,
            ),
        )
        assert bundle["as_of"] == "2026-09-22"
        assert bundle["evidence_age_hours"] == 72.0

    def test_as_of_tracks_the_oldest_fact_not_the_wall_clock(self, tmp_path):
        repo = _js_repo(tmp_path)
        stale_at = NOW - timedelta(days=9)
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=_typed_and_untyped(fetched_at=stale_at),
        )
        assert bundle["as_of"] == "2026-09-16"
        assert bundle["evidence_age_hours"] == 216.0


class TestSignalsAndShape:
    @pytest.mark.parametrize("signal", ["typescript", "architecture"])
    def test_bundle_has_the_contract_keys(self, tmp_path, signal):
        repo = _js_repo(tmp_path)
        bundle = build_advice(repo, signal=signal, now=NOW, offline=True)
        assert set(bundle) >= {
            "signal", "detected", "verdict", "options",
            "recommendation", "as_of", "evidence_age_hours",
        }
        assert bundle["signal"] == signal
        validate_bundle(bundle)

    def test_unknown_signal_is_a_typed_error(self, tmp_path):
        repo = _js_repo(tmp_path)
        with pytest.raises(AdviceError) as excinfo:
            build_advice(repo, signal="rust", now=NOW, offline=True)
        assert "rust" in str(excinfo.value)


# --- fixtures ---------------------------------------------------------------


def _typed_and_untyped(fetched_at=None):
    from agentic_pipeline.advise.registry import PackageTypes

    at = fetched_at or NOW
    table = {
        ("express", "^4.21.2"): PackageTypes(
            name="express", version="4.21.2", state="untyped",
            reason=(
                "no `types` field in the registry manifest for express@4.21.2 and "
                "no .d.ts file among its 16 published files; no @types/express "
                "substitute offered"
            ),
            evidence="registry.npmjs.org/express/4.21.2 + unpkg.com/express@4.21.2/?meta",
            fetched_at=at,
        ),
        ("lodash", "^4.17.21"): PackageTypes(
            name="lodash", version="4.17.21", state="untyped",
            reason=(
                "no bundled declarations; declarations live in the separate "
                "@types/lodash@4.17.25 package, so every consumer needs that dep"
            ),
            evidence="registry.npmjs.org/lodash/4.17.21 (types absent) + @types/lodash 4.17.25",
            types_package="@types/lodash@4.17.25",
            fetched_at=at,
        ),
        ("zod", "^3.23.8"): PackageTypes(
            name="zod", version="3.23.8", state="typed",
            reason="registry manifest declares types=./index.d.ts",
            evidence="registry.npmjs.org/zod/3.23.8 types=./index.d.ts",
            fetched_at=at,
        ),
    }

    def _lookup(name: str, spec: str) -> PackageTypes:
        return table.get(
            (name, spec),
            PackageTypes(
                name=name, version=spec, state="untyped",
                reason="fixture: package not in the lookup table",
                evidence="tests fixture lookup table (no registry call)",
                fetched_at=at,
            ),
        )

    return _lookup


def _js_repo(root):
    repo = root / "jsrepo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "server.js").write_text("const express = require('express');\n")
    (repo / "package.json").write_text(
        '{\n'
        '  "name": "jsrepo",\n'
        '  "dependencies": {"express": "^4.21.2", "lodash": "^4.17.21", "zod": "^3.23.8"},\n'
        '  "devDependencies": {"typescript": "^4.9.5"}\n'
        '}\n'
    )
    return repo


def _python_repo(root):
    repo = root / "pyrepo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("def greet():\n    return 'hi'\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "pyrepo"\n')
    return repo
