"""Behaviour tests for the one registry lookup `advise` needs.

`package_types` must answer the question a `package.json` actually poses: this
dependency is a *range* (`^4.21.2`), not a version, and the registry indexes
versions. A range passed verbatim to the registry returns 404 for every real
package, which would report every dependency as "unknown" forever.

The negative path matters more than the positive one: a package that does not
exist and a query that failed must stay distinguishable from a package with no
declarations.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from agentic_pipeline.advise.registry import PackageTypes, package_types, resolve_version

NOW = datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc)


def _fake_registry(
    monkeypatch,
    documents: dict[str, dict],
    *,
    unpkg: dict[str, dict] | None = None,
    fail: set[str] | frozenset[str] = frozenset(),
):
    """Serve a fixed packument per package and a fixed unpkg `?meta` per package.

    `_get_json` returns None for anything it cannot read in production, so the
    fake does the same: a failed query must look like a miss, not an exception.
    A package present in `documents` but absent from `unpkg` has *no readable
    file listing* — the "we could not look" case, never a fabricated zero.
    """
    from agentic_pipeline.advise import registry

    calls: list[str] = []
    listings = unpkg or {}

    def fake_get(url: str):
        calls.append(url)
        if url.startswith(registry.UNPKG):
            tail = url[len(registry.UNPKG) + 1:]
            for name, listing in listings.items():
                if tail.startswith(f"{name}@"):
                    return listing
            return None
        if not url.startswith(registry.REGISTRY):
            return None
        tail = url[len(registry.REGISTRY) + 1:]
        for name, document in documents.items():
            if tail == name or tail.startswith(f"{name}/"):
                return None if name in fail else document
        return None

    monkeypatch.setattr(registry, "_get_json", fake_get)
    return calls


def _listing(*paths: str) -> dict:
    """An unpkg `?meta` payload naming the published file paths."""
    return {"files": [{"path": path} for path in paths]}


def _packument(name: str, versions: dict[str, dict]) -> dict:
    return {"name": name, "dist-tags": {"latest": max(versions)}, "versions": versions}


class TestResolveVersion:
    def test_a_caret_range_resolves_to_the_highest_matching_release(self):
        document = {
            "dist-tags": {"latest": "4.21.2"},
            "versions": {
                "4.21.0": {"version": "4.21.0"},
                "4.21.2": {"version": "4.21.2"},
                "4.9.9": {"version": "4.9.9"},
                "5.0.0": {"version": "5.0.0"},
            },
        }
        assert resolve_version("^4.21.2", document) == "4.21.2"

    def test_a_tilde_range_stays_in_the_minor(self):
        document = {
            "dist-tags": {"latest": "3.2.9"},
            "versions": {"3.2.0": {}, "3.2.9": {}, "3.3.0": {}},
        }
        assert resolve_version("~3.2.0", document) == "3.2.9"

    def test_an_exact_pin_resolves_to_itself(self):
        document = {"dist-tags": {"latest": "4.21.2"}, "versions": {"4.21.2": {}}}
        assert resolve_version("4.21.2", document) == "4.21.2"

    def test_a_star_range_takes_the_latest(self):
        document = {
            "dist-tags": {"latest": "1.2.0"},
            "versions": {"1.0.0": {}, "1.2.0": {}},
        }
        assert resolve_version("*", document) == "1.2.0"

    def test_a_prerelease_pin_resolves_to_itself(self):
        document = {
            "dist-tags": {"latest": "1.0.0"},
            "versions": {"1.0.0-beta.1": {}, "1.0.0": {}},
        }
        assert resolve_version("1.0.0-beta.1", document) == "1.0.0-beta.1"

    def test_an_unsatisfiable_range_is_none_not_a_guess(self):
        document = {"dist-tags": {"latest": "4.0.0"}, "versions": {"4.0.0": {}}}
        assert resolve_version("^9.0.0", document) is None

    def test_a_malformed_document_is_none(self):
        assert resolve_version("^4.0.0", {}) is None
        assert resolve_version("^4.0.0", {"versions": None}) is None


class TestPackageTypes:
    def test_an_exact_pinned_package_is_resolved(self, monkeypatch):
        calls = _fake_registry(
            monkeypatch,
            {"express": {"dist-tags": {"latest": "4.21.2"}, "versions": {"4.21.2": {}}}},
            unpkg={"express": _listing("index.js", "package.json")},
        )
        result = package_types("express", "4.21.2", now=NOW)
        assert result.version == "4.21.2"
        assert result.state == "untyped"  # the version manifest carries no `types`
        assert any(url.endswith("/express/4.21.2") for url in calls)

    def test_a_range_is_resolved_before_the_version_lookup(self, monkeypatch):
        calls = _fake_registry(
            monkeypatch,
            {
                "express": {
                    "dist-tags": {"latest": "4.21.2"},
                    "versions": {"4.21.0": {}, "4.21.2": {}},
                }
            },
        )
        package_types("express", "^4.21.2", now=NOW)
        assert any(url.endswith("/express") for url in calls), (
            "the packument must be fetched to resolve the range"
        )

    def test_a_typed_package_reports_the_types_field(self, monkeypatch):
        _fake_registry(
            monkeypatch,
            {
                "zod": {
                    "dist-tags": {"latest": "3.23.8"},
                    "versions": {
                        "3.23.8": {"version": "3.23.8", "types": "./index.d.ts"}
                    },
                }
            },
        )
        result = package_types("zod", "^3.23.8", now=NOW)
        assert result.state == "typed"
        assert "./index.d.ts" in result.reason
        assert "zod" in result.evidence

    def test_a_package_with_no_types_is_untyped_not_unknown(self, monkeypatch):
        _fake_registry(
            monkeypatch,
            {
                "express": {
                    "dist-tags": {"latest": "4.21.2"},
                    "versions": {"4.21.2": {"version": "4.21.2"}},
                }
            },
            unpkg={"express": _listing("index.js", "lib/router.js", "package.json")},
        )
        result = package_types("express", "^4.21.2", now=NOW)
        assert result.state == "untyped"
        assert "no `types` field" in result.reason
        assert "express" in result.reason

    def test_a_shipped_dts_file_counts_as_typed_without_a_types_field(self, monkeypatch):
        _fake_registry(
            monkeypatch,
            {
                "weird": {
                    "dist-tags": {"latest": "1.0.0"},
                    "versions": {"1.0.0": {"version": "1.0.0"}},
                }
            },
            unpkg={"weird": _listing("index.js", "index.d.ts", "sub/mod.d.ts")},
        )
        result = package_types("weird", "^1.0.0", now=NOW)
        assert result.state == "typed"
        assert "2" in result.reason  # the count of .d.ts files found
        assert result.evidence.count("unpkg.com") == 1

    def test_the_reason_names_the_published_file_count_not_the_dts_count(self, monkeypatch):
        _fake_registry(
            monkeypatch,
            {
                "big": {
                    "dist-tags": {"latest": "1.0.0"},
                    "versions": {"1.0.0": {"version": "1.0.0"}},
                }
            },
            unpkg={"big": _listing(*[f"lib/f{i}.js" for i in range(16)])},
        )
        result = package_types("big", "^1.0.0", now=NOW)
        assert result.state == "untyped"
        assert "16 published files" in result.reason
        assert "0 published files" not in result.reason

    def test_an_unreadable_listing_is_unknown_not_untyped(self, monkeypatch):
        _fake_registry(
            monkeypatch,
            {
                "mystery": {
                    "dist-tags": {"latest": "1.0.0"},
                    "versions": {"1.0.0": {"version": "1.0.0"}},
                }
            },
            # no unpkg entry: the file listing cannot be read
        )
        result = package_types("mystery", "^1.0.0", now=NOW)
        assert result.state == "unknown"
        assert "not untyped" in result.reason
        assert "untyped" not in result.reason.replace("not untyped", "")
        assert "published files" not in result.reason

    def test_a_nonexistent_package_is_unknown_not_untyped(self, monkeypatch):
        _fake_registry(monkeypatch, {})
        result = package_types("zzz-not-a-real-pkg-xyz", "^1.0.0", now=NOW)
        assert result.state == "unknown"
        assert "not found" in result.reason or "query failed" in result.reason
        assert "not untyped" in result.reason

    def test_a_network_failure_is_unknown_never_untyped(self, monkeypatch):
        _fake_registry(monkeypatch, {"express": {}}, fail={"express"})
        result = package_types("express", "^4.21.2", now=NOW)
        assert result.state == "unknown"
        assert "not untyped" in result.reason

    def test_offline_never_reaches_the_registry(self, monkeypatch):
        def explode(url):  # pragma: no cover - the assertion is the point
            raise AssertionError("offline must not perform a lookup")

        monkeypatch.setattr("agentic_pipeline.advise.registry._get_json", explode)
        result = package_types("express", "^4.21.2", offline=True, now=NOW)
        assert result.state == "unknown"
        assert "offline" in result.reason

    def test_a_types_substitute_is_named_when_present(self, monkeypatch):
        _fake_registry(
            monkeypatch,
            {
                "lodash": {
                    "dist-tags": {"latest": "4.17.21"},
                    "versions": {"4.17.21": {"version": "4.17.21"}},
                }
            },
            unpkg={"lodash": _listing("lodash.js", "package.json")},
        )
        result = package_types("lodash", "^4.17.21", now=NOW)
        assert result.state == "untyped"
        if result.types_package:
            assert result.types_package.startswith("@types/lodash@")
            assert result.types_package in result.reason


class TestThreeStatesNeverCollapse:
    @pytest.mark.parametrize("state", ["typed", "untyped", "unknown"])
    def test_state_is_carried_on_the_result(self, state):
        result = PackageTypes(
            name="p", version="1.0.0", state=state, reason="r", evidence="e",
            fetched_at=NOW,
        )
        assert result.as_dict()["state"] == state

    def test_unknown_is_never_rendered_as_zero(self):
        result = PackageTypes(
            name="p", version="1.0.0", state="unknown", reason="not found",
            evidence="registry 404", fetched_at=NOW,
        )
        assert "0" not in result.reason
        assert "none" not in result.reason.lower()
