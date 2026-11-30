"""Behaviour tests for the four `typescript` detectors (D3.2).

Each detector must report its deciding file or manifest field, must report
`not-detected` with a reason rather than omitting itself, and must name each
untyped dependency individually.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json

import pytest

from agentic_pipeline.advise import build_advice
from agentic_pipeline.advise.registry import PackageTypes
from agentic_pipeline.advise.toolchain import ToolchainFacts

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
    _write(repo / "src" / "agentic_pipeline" / "app.py", "def greet():\n    return 'hi'\n")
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


def _clause_for(reason: str, package: str) -> str:
    """Semi-colon/period-separated clauses of `reason` mentioning `package`."""
    import re as _re

    clauses = _re.split(r"[;.] ", reason)
    return " ".join(c for c in clauses if package in c)


def _numbers_in(text: str) -> list[int]:
    """Digit-runs in `text` read as integers (reasonable: counts not thresholds)."""
    import re as _re

    return [int(match) for match in _re.findall(r"\d+", text)]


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
        assert ".apipe/graph" in entry["evidence"]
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


class TestTheRecommendationReasonAgreesWithItsEntries:
    """The 2026-09-25 live-run defect: the summary asserted a count its own
    entries contradicted — "4 dependencies publish no declarations" while all
    four entries said `unknown`. An unknown declaration status is an unmeasured
    fact; writing it as "publishes no declarations" manufactures a blocked
    migration out of a failed lookup. The reason must be computed from what the
    entries actually say.
    """

    def _mixed_lookup(self):
        def _lookup(name: str, spec: str) -> PackageTypes:
            if name.startswith("flaky"):
                return PackageTypes(
                    name=name, version=spec, state="unknown",
                    reason=(
                        f"the registry could not be reached for {name}; the "
                        "declaration status is unknown, not untyped"
                    ),
                    evidence=f"registry lookup failed for {name}: URLError",
                    fetched_at=NOW,
                )
            return PackageTypes(
                name=name, version=spec, state="untyped",
                reason=(
                    f"no `types` field in the registry manifest for {name}@{spec} "
                    "and no .d.ts file among its published files"
                ),
                evidence=f"registry.npmjs.org/{name}/{spec} (types absent) + unpkg.com/{name}@{spec}/?meta",
                fetched_at=NOW,
            )

        return _lookup

    def _bundle(self, tmp_path):
        repo = tmp_path / "js"
        _write(repo / "src" / "a.js", "1;\n")
        _write(
            repo / "package.json",
            '{"dependencies": {'
            '"left-pad": "^1.0.0", "right-pad": "^2.0.0", '
            '"flaky-a": "^1.0.0", "flaky-b": "^2.0.0"}}\n',
        )
        return build_advice(
            repo, signal="typescript", now=NOW, offline=True,
            types_lookup=self._mixed_lookup(),
        )

    def test_reason_never_counts_unknown_entries_as_untyped(self, tmp_path):
        """The exact 2026-09-25 live-run wording, asserted as the failure mode.

        The buggy generator summarised 4 blocked entries as "N dependencies
        publish no declarations". For a package whose status is `unknown`, that
        wording is a manufactured finding, so if the reason still contains the
        "publishes no declarations" phrase at all, the summary has collapsed
        unknown into untyped again.
        """
        bundle = self._bundle(tmp_path)
        reason = bundle["recommendation"]["reason"]
        blocked = bundle["options"][0]["blocked_by"]
        unknown = [b["package"] for b in blocked if "unknown" in b["reason"]]
        assert len(blocked) == 4 and len(unknown) == 2
        phrase = "publishes no declarations"
        if phrase in reason:
            attributed = {
                package for package in unknown
                if package in _clause_for(reason, package)
            }
            assert not attributed, f"{reason!r} misstates {sorted(attributed)}"

    def test_reason_claims_no_more_untyped_than_the_entries_show(self, tmp_path):
        bundle = self._bundle(tmp_path)
        untyped_count = sum(
            1 for b in bundle["options"][0]["blocked_by"]
            if "unknown" not in b["reason"]
        )
        assert untyped_count == 2
        for number in _numbers_in(bundle["recommendation"]["reason"]):
            assert number <= untyped_count, (
                f"reason claims {number} untyped packages but the entries show "
                f"{untyped_count}"
            )


def _node(nid, lang, file):
    return (nid, nid.split("#", 1)[-1], "function", "svc", lang, file, None, None, "{}")


def _edge(src, dst, resolved, confidence):
    return (src, dst, "CALLS", resolved, confidence, "tier-a", None, None, "{}")


def _snapshot_store(repo, nodes, edges):
    """Write a readable graph snapshot with explicit node/edge rows.

    A real `build_graph` run's low-confidence counts depend on the extractor, so
    these tests construct the rows directly: that pins the SQL's *scope* (only
    edges whose source node is JavaScript/TypeScript) rather than the parser.
    """
    from agentic_pipeline.repo_graph import store as storage

    path = repo / ".apipe" / "graph" / "repo.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    store = storage.GraphStore.open(path, mode="stdlib")
    store._create_schema()
    for row in nodes:
        store.connection.execute("INSERT INTO nodes VALUES (?,?,?,?,?,?,?,?,?)", row)
    for row in edges:
        store.connection.execute("INSERT INTO edges VALUES (?,?,?,?,?,?,?,?,?)", row)
    store.connection.commit()
    store.close()
    (path.parent / "active.json").write_text(
        json.dumps({"store": str(path)}), encoding="utf-8"
    )
    return path


class TestNavigationGainCountsOnlyJavascriptEdges:
    """F1: an edge only counts as a TypeScript gain when its *source* node is
    JavaScript/TypeScript, and zero low-confidence edges is `not-detected` —
    never `detected` at confidence 1.0 feeding an unearned +0.5 into the
    recommendation."""

    def _repo(self, tmp_path):
        repo = tmp_path / "polyglot"
        _write(repo / "src" / "js0.js", "module.exports = {};\n")
        _write(repo / "src" / "js1.js", "module.exports = {};\n")
        _write(repo / "package.json", "{}\n")
        return repo

    def test_python_edges_are_not_sold_as_a_navigation_gain(self, tmp_path):
        repo = self._repo(tmp_path)
        js = [_node(f"javascript:svc/src/js{i}.js#go{i}", "javascript", f"src/js{i}.js") for i in range(2)]
        py = [_node(f"python:svc/src/py{i}.py#fn{i}", "python", f"src/py{i}.py") for i in range(8)]
        edges = [_edge(py[i % 8][0], py[(i + 1) % 8][0], "syntactic", 0.5) for i in range(16)]
        edges.append(_edge(js[0][0], js[1][0], "semantic", 1.0))
        edges.append(_edge(js[1][0], js[0][0], "syntactic", 0.5))
        _snapshot_store(repo, js + py, edges)

        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        entry = _detectors(bundle)["agent-navigation-gain"]
        assert entry["status"] == "detected"
        assert "1 of 2" in entry["fact"], entry["fact"]
        assert "16" not in entry["fact"] and "18" not in entry["fact"]
        claims = " ".join(b["claim"] for b in bundle["options"][0]["benefits"])
        assert "16" not in claims, claims

    def test_zero_low_confidence_edges_is_not_detected(self, tmp_path):
        repo = self._repo(tmp_path)
        node = _node("javascript:svc/src/js0.js#go", "javascript", "src/js0.js")
        _snapshot_store(repo, [node], [_edge(node[0], node[0], "semantic", 1.0)])
        bundle = build_advice(repo, signal="typescript", now=NOW, offline=True)
        assert _detectors(bundle)["agent-navigation-gain"]["status"] == "not-detected"
        assert bundle["recommendation"]["confidence"] <= 0.5

    def test_no_edges_at_all_is_unknown_never_a_clean_graph(self, tmp_path):
        repo = self._repo(tmp_path)
        node = _node("javascript:svc/src/js0.js#go", "javascript", "src/js0.js")
        _snapshot_store(repo, [node], [])
        entry = _detectors(
            build_advice(repo, signal="typescript", now=NOW, offline=True)
        )["agent-navigation-gain"]
        assert entry["status"] == "unknown"
        assert "empty" in entry["evidence"]
