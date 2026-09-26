"""Behaviour tests for the four `typescript` detectors (D3.2).

Each detector must report its deciding file or manifest field, must report
`not-detected` with a reason rather than omitting itself, and must name each
untyped dependency individually.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from hermes_pipeline.advise import build_advice
from hermes_pipeline.advise.registry import PackageTypes
from hermes_pipeline.advise.toolchain import ToolchainFacts

NOW = datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc)
DETECTORS = {"js-without-ts", "ts-version-drift", "untyped-deps", "agent-navigation-gain"}


def _detectors(bundle):
    return {d["detector"]: d for d in bundle["detected"]}


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _python_repo(root):
    """A TypeScript-free Python repo — this repository's own shape."""
    repo = root / "pyrepo"
    _write(repo / "src" / "hermes_pipeline" / "app.py", "def greet():\n    return 'hi'\n")
    _write(repo / "pyproject.toml", '[project]\nname = "pyrepo"\nversion = "0.1.0"\n')
    return repo


def _untyped_lookup(count=2, fetched_at=NOW):
    def _lookup(name: str, spec: str) -> PackageTypes:
        if name == "typed-dep":
            return PackageTypes(
                name=name, version=spec, state="typed",
                reason="registry manifest declares types=./index.d.ts",
                evidence=f"registry.npmjs.org/{name}/{spec} types=./index.d.ts",
                fetched_at=fetched_at,
            )
        return PackageTypes(
            name=name, version=spec, state="untyped",
            reason=f"no `types` field in the registry manifest for {name}@{spec} and no .d.ts file among its published files",
            evidence=f"registry.npmjs.org/{name}/{spec} (types absent) + unpkg.com/{name}@{spec}/?meta",
            fetched_at=fetched_at,
        )

    return _lookup


class TestAllFourDetectorsAlwaysReport:
    def test_four_detectors_report_on_a_typescript_free_repo(self, tmp_path):
        repo = _python_repo(tmp_path)
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        found = _detectors(bundle)
        assert set(found) == DETECTORS
        for name, entry in found.items():
            assert entry["status"] in {"detected", "not-detected", "unknown"}
            assert entry["evidence"].strip(), f"{name} reported without evidence"

    def test_a_typescript_free_repo_is_not_a_candidate(self, tmp_path):
        bundle = build_advice(
            _python_repo(tmp_path), signal="typescript", now=NOW, offline=True
        )
        assert bundle["verdict"] == "not-a-candidate"
        assert _detectors(bundle)["js-without-ts"]["status"] == "not-detected"

    def test_js_without_ts_states_why_it_did_not_fire(self, tmp_path):
        bundle = build_advice(
            _python_repo(tmp_path), signal="typescript", now=NOW, offline=True
        )
        entry = _detectors(bundle)["js-without-ts"]
        assert "JavaScript" in entry["fact"]
        assert "0" in entry["evidence"]

    def test_a_missing_graph_snapshot_is_a_reported_fact(self, tmp_path):
        bundle = build_advice(
            _python_repo(tmp_path), signal="typescript", now=NOW, offline=True
        )
        entry = _detectors(bundle)["agent-navigation-gain"]
        assert entry["status"] == "unknown"
        assert ".hermes/graph" in entry["evidence"]
        assert "never builds" in entry["evidence"]


class TestJsWithoutTs:
    def test_js_with_no_ts_is_a_candidate(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "index.js", "module.exports = {};\n")
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        assert bundle["verdict"] == "candidate"
        entry = _detectors(bundle)["js-without-ts"]
        assert entry["status"] == "detected"
        assert "src/index.js" in entry["evidence"]

    def test_a_tsconfig_alone_defeats_the_detector(self, tmp_path):
        repo = tmp_path / "js2"
        _write(repo / "src" / "index.js", "module.exports = {};\n")
        _write(repo / "tsconfig.json", "{}\n")
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        assert _detectors(bundle)["js-without-ts"]["status"] == "not-detected"

    def test_node_modules_is_not_counted_as_source(self, tmp_path):
        repo = tmp_path / "js3"
        _write(repo / "node_modules" / "left-pad" / "index.js", "module.exports={};\n")
        _write(repo / "src" / "app.js", "module.exports = {};\n")
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        entry = _detectors(bundle)["js-without-ts"]
        assert "node_modules" not in entry["evidence"]
        assert entry["status"] == "detected"


class TestTsVersionDrift:
    def test_pinned_older_line_against_a_known_current_line(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(repo / "package.json", '{"devDependencies": {"typescript": "^4.9.5"}}\n')
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            toolchain=ToolchainFacts(
                latest_version="7.0.2", latest_major=7,
                evidence="registry dist-tags.latest=7.0.2", fetched_at=NOW,
            ),
        )
        entry = _detectors(bundle)["ts-version-drift"]
        assert entry["status"] == "detected"
        assert "4" in entry["fact"] and "7" in entry["fact"]
        assert "package.json typescript=^4.9.5" in entry["evidence"]

    def test_drift_costs_a_major_jump_not_a_syntax_change(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(repo / "package.json", '{"devDependencies": {"typescript": "^4.9.5"}}\n')
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            toolchain=ToolchainFacts(
                latest_version="7.0.2", latest_major=7,
                evidence="registry dist-tags.latest=7.0.2", fetched_at=NOW,
            ),
        )
        costs = [c["claim"] for c in bundle["options"][0]["costs"]]
        assert any("major version jump" in c for c in costs)

    def test_no_typescript_entry_is_not_detected(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(repo / "package.json", '{"dependencies": {"express": "^4.0.0"}}\n')
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        entry = _detectors(bundle)["ts-version-drift"]
        assert entry["status"] == "not-detected"
        assert "typescript" in entry["evidence"]

    def test_unmeasured_toolchain_is_unknown_not_absent(self, tmp_path):
        """A failed lookup must never read as 'no drift'."""
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(repo / "package.json", '{"devDependencies": {"typescript": "^4.9.5"}}\n')
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        entry = _detectors(bundle)["ts-version-drift"]
        assert entry["status"] == "unknown"
        assert "unmeasured, not absent" in entry["evidence"]

    def test_pinned_current_line_is_not_detected(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(repo / "package.json", '{"devDependencies": {"typescript": "^7.0.0"}}\n')
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            toolchain=ToolchainFacts(
                latest_version="7.0.2", latest_major=7,
                evidence="registry dist-tags.latest=7.0.2", fetched_at=NOW,
            ),
        )
        assert _detectors(bundle)["ts-version-drift"]["status"] == "not-detected"


class TestUntypedDepsNamesEachPackage:
    def test_two_untyped_deps_produce_two_distinct_blocked_by_entries(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(
            repo / "package.json",
            '{"dependencies": {"left-pad": "^1.0.0", "right-pad": "^2.0.0", "typed-dep": "^3.0.0"}}\n',
        )
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=_untyped_lookup(),
        )
        blocked = bundle["options"][0]["blocked_by"]
        names = [b["package"] for b in blocked]
        assert names == ["left-pad", "right-pad"]
        assert "typed-dep" not in names

    def test_each_blocked_by_entry_carries_its_own_reason(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(
            repo / "package.json",
            '{"dependencies": {"left-pad": "^1.0.0", "right-pad": "^2.0.0"}}\n',
        )
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=_untyped_lookup(),
        )
        blocked = bundle["options"][0]["blocked_by"]
        for entry in blocked:
            assert entry["package"] in entry["reason"]
            assert entry["evidence"].strip()
        assert blocked[0]["reason"] != blocked[1]["reason"]

    def test_the_detector_names_the_count_from_the_manifest(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(
            repo / "package.json",
            '{"dependencies": {"left-pad": "^1.0.0", "right-pad": "^2.0.0"}}\n',
        )
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=_untyped_lookup(),
        )
        entry = _detectors(bundle)["untyped-deps"]
        assert "2" in entry["fact"]
        assert "left-pad=untyped" in entry["evidence"]
        assert "right-pad=untyped" in entry["evidence"]

    def test_untyped_deps_never_collapses_to_a_summary(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(
            repo / "package.json",
            '{"dependencies": {"left-pad": "^1.0.0", "right-pad": "^2.0.0"}}\n',
        )
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=_untyped_lookup(),
        )
        text = str(bundle)
        assert "some deps lack types" not in text
        assert "some dependencies" not in text

    def test_offline_lookup_is_unknown_never_untyped(self, tmp_path):
        """Offline, we cannot say a package is untyped — only that we did not check."""
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(repo / "package.json", '{"dependencies": {"left-pad": "^1.0.0"}}\n')
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        blocked = bundle["options"][0]["blocked_by"]
        assert blocked[0]["package"] == "left-pad"
        assert "unknown" in blocked[0]["reason"]

    def test_typescript_itself_is_not_treated_as_a_dependency_to_convert(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(
            repo / "package.json",
            '{"dependencies": {"left-pad": "^1.0.0"}, "devDependencies": {"typescript": "^4.9.5"}}\n',
        )
        bundle = build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=_untyped_lookup(),
        )
        names = [b["package"] for b in bundle["options"][0]["blocked_by"]]
        assert "typescript" not in names


class TestMigrationCostsRequiredByTheCard:
    def _candidate_bundle(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(repo / "src" / "b.js", "2;\n")
        _write(repo / "package.json", '{"dependencies": {"left-pad": "^1.0.0"}}\n')
        return build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=_untyped_lookup(),
        )

    def test_file_conversion_count_is_a_cost(self, tmp_path):
        bundle = self._candidate_bundle(tmp_path)
        claims = [c["claim"] for c in bundle["options"][0]["costs"]]
        assert any("2 source file(s) would need conversion" in c for c in claims)

    def test_reindex_after_migration_is_a_cost(self, tmp_path):
        bundle = self._candidate_bundle(tmp_path)
        costs = bundle["options"][0]["costs"]
        assert any("graph" in c["claim"] for c in costs)

    def test_toolchain_support_window_cost_states_it_is_unverified_offline(self, tmp_path):
        bundle = self._candidate_bundle(tmp_path)
        costs = bundle["options"][0]["costs"]
        assert any("support window is unverified" in c["claim"] for c in costs)

    def test_every_untyped_dep_also_appears_as_a_cost(self, tmp_path):
        bundle = self._candidate_bundle(tmp_path)
        blocked = [b["package"] for b in bundle["options"][0]["blocked_by"]]
        costs = " ".join(c["claim"] for c in bundle["options"][0]["costs"])
        for package in blocked:
            assert package in costs
