"""Behaviour tests for `apipe advise --signal architecture` (D3.3).

Three behaviours, in order: classify what exists from graph structure, price the
switch into each option against that classified state, and keep the
recommendation about the target only.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from agentic_pipeline.advise import build_advice
from agentic_pipeline.advise.architecture_signal import LAYER_DIRS, FEATURE_MARKERS

NOW = datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc)


def _write(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _vertical_repo(root):
    repo = root / "vertical"
    _write(repo / "src" / "checkout" / "routes.py", "def post():\n    pass\n")
    _write(repo / "src" / "checkout" / "service.py", "def charge():\n    pass\n")
    _write(repo / "src" / "checkout" / "repository.py", "def save():\n    pass\n")
    _write(repo / "src" / "billing" / "routes.py", "def get():\n    pass\n")
    _write(repo / "src" / "billing" / "service.py", "def invoice():\n    pass\n")
    return repo


def _horizontal_repo(root):
    repo = root / "horizontal"
    for layer in LAYER_DIRS:
        _write(repo / "src" / layer / "checkout.py", "def go():\n    pass\n")
        _write(repo / "src" / layer / "billing.py", "def go():\n    pass\n")
    return repo


def _ambiguous_repo(root):
    repo = root / "ambiguous"
    # One feature-shaped dir and one layer-shaped dir, equally weighted: the
    # structural signal genuinely does not decide.
    _write(repo / "src" / "checkout" / "routes.py", "def post():\n    pass\n")
    _write(repo / "src" / "checkout" / "service.py", "def charge():\n    pass\n")
    _write(repo / "src" / "controllers" / "orders.py", "def go():\n    pass\n")
    _write(repo / "src" / "repositories" / "orders.py", "def go():\n    pass\n")
    return repo


def _opts(bundle, option_id):
    return next(o for o in bundle["options"] if o["id"] == option_id)


class TestClassification:
    def test_feature_shaped_repo_classifies_as_vertical_slice(self, tmp_path):
        repo = _vertical_repo(tmp_path)
        bundle = build_advice(repo, signal="architecture", now=NOW)
        assert bundle["verdict"] == "keep-current"
        assert bundle["classification"]["style"] == "vertical-slice"
        assert "checkout" in bundle["classification"]["evidence"]

    def test_layer_shaped_repo_classifies_as_horizontal_layers(self, tmp_path):
        repo = _horizontal_repo(tmp_path)
        bundle = build_advice(repo, signal="architecture", now=NOW)
        assert bundle["classification"]["style"] == "horizontal-layers"
        assert "controllers" in bundle["classification"]["evidence"]

    def test_ambiguous_fixture_reports_unknown_and_names_the_signal(self, tmp_path):
        repo = _ambiguous_repo(tmp_path)
        bundle = build_advice(repo, signal="architecture", now=NOW)
        assert bundle["verdict"] == "unknown"
        assert bundle["classification"]["style"] == "unknown"
        assert "directory-shape" in bundle["classification"]["inconclusive"]
        assert bundle["classification"]["evidence"]

    def test_classification_names_the_dirs_that_decided_it(self, tmp_path):
        repo = _vertical_repo(tmp_path)
        bundle = build_advice(repo, signal="architecture", now=NOW)
        decided = bundle["classification"]["decided_by"]
        assert decided
        for entry in decided:
            assert entry["evidence"]

    def test_no_layers_at_all_is_unknown_not_a_guess(self, tmp_path):
        repo = tmp_path / "flat"
        _write(repo / "src" / "thing.py", "def go():\n    pass\n")
        bundle = build_advice(repo, signal="architecture", now=NOW)
        assert bundle["verdict"] == "unknown"
        assert "directory-shape" in bundle["classification"]["inconclusive"]


class TestSwitchCostPricedAgainstCurrentState:
    def test_same_target_option_costs_differently_from_different_current_states(self, tmp_path):
        vertical = build_advice(
            _vertical_repo(tmp_path / "a"), signal="architecture", now=NOW
        )
        horizontal = build_advice(
            _horizontal_repo(tmp_path / "b"), signal="architecture", now=NOW
        )
        v_cost = _opts(vertical, "vertical-slice")["costs"][0]["claim"]
        h_cost = _opts(horizontal, "vertical-slice")["costs"][0]["claim"]
        assert v_cost != h_cost
        assert "checkout" in v_cost or "already" in v_cost
        assert "controllers" in h_cost or "repositories" in h_cost

    def test_switch_cost_counts_the_files_that_would_move(self, tmp_path):
        repo = tmp_path / "layers"
        for layer in LAYER_DIRS:
            _write(repo / "src" / layer / "checkout.py", "def go():\n    pass\n")
        bundle = build_advice(repo, signal="architecture", now=NOW)
        costs = _opts(bundle, "vertical-slice")["costs"]
        assert costs[0]["claim"].startswith(f"{len(LAYER_DIRS)} source file(s)")

    def test_every_architecture_option_carries_evidence(self, tmp_path):
        for repo in (_vertical_repo(tmp_path / "v"), _horizontal_repo(tmp_path / "h")):
            bundle = build_advice(repo, signal="architecture", now=NOW)
            for option in bundle["options"]:
                for kind in ("benefits", "costs"):
                    for claim in option[kind]:
                        assert claim["evidence"].strip()


class TestRecommendationTargetsOnly:
    def test_horizontal_repo_recommends_a_target_not_no_change(self, tmp_path):
        bundle = build_advice(
            _horizontal_repo(tmp_path), signal="architecture", now=NOW
        )
        assert bundle["recommendation"]["id"] is not None
        assert bundle["recommendation"]["id"] != "keep-current"
        assert "keep-current" in [o["id"] for o in bundle["options"]]

    def test_keep_current_is_a_verb_not_a_dressed_up_option(self, tmp_path):
        bundle = build_advice(
            _horizontal_repo(tmp_path), signal="architecture", now=NOW
        )
        assert bundle["verdict"] != "keep-current"
        keep = _opts(bundle, "keep-current")
        assert keep["benefits"] and keep["costs"]

    def test_already_vertical_repo_can_say_keep_current(self, tmp_path):
        bundle = build_advice(
            _vertical_repo(tmp_path), signal="architecture", now=NOW
        )
        assert bundle["verdict"] == "keep-current"
        assert bundle["recommendation"]["id"] == "keep-current"
        assert bundle["classification"]["evidence"]


class TestRecommendationIsMeasuredNotTargetOrder:
    """F2: the recommended target must come from a measurement, not from the
    declaration order of the module-level `TARGETS` tuple. From a layer-shaped
    repository the measurable quantity is source files that change directory."""

    def test_permuting_targets_does_not_move_the_recommendation(self, tmp_path, monkeypatch):
        import agentic_pipeline.advise.architecture_signal as arch

        repo = _horizontal_repo(tmp_path)
        baseline = build_advice(repo, signal="architecture", now=NOW)
        monkeypatch.setattr(arch, "TARGETS", tuple(reversed(arch.TARGETS)))
        permuted = build_advice(repo, signal="architecture", now=NOW)
        assert permuted["recommendation"]["id"] == baseline["recommendation"]["id"]
        assert permuted["recommendation"]["reason"] == baseline["recommendation"]["reason"]

    def test_recommendation_names_the_measured_cheapest_move(self, tmp_path):
        bundle = build_advice(_horizontal_repo(tmp_path), signal="architecture", now=NOW)
        chosen = bundle["recommendation"]["id"]
        # modular-monolith keeps the layer directories and adds boundaries in
        # place; the others relocate every layer file.
        assert chosen == "modular-monolith"
        assert "no source files" in _opts(bundle, chosen)["costs"][0]["claim"]
        assert "smallest measured move" in bundle["recommendation"]["reason"]


class TestNoNetworkInArchitecturePath:
    def test_sockets_are_never_touched(self, tmp_path, monkeypatch):
        import socket

        def explode(*args, **kwargs):
            raise AssertionError("architecture signal must not open a socket")

        monkeypatch.setattr(socket, "socket", explode)
        monkeypatch.setattr(socket, "create_connection", explode)
        monkeypatch.setattr(socket, "getaddrinfo", explode)
        bundle = build_advice(
            _horizontal_repo(tmp_path), signal="architecture", now=NOW
        )
        assert bundle["signal"] == "architecture"

    def test_architecture_module_imports_no_network_module(self):
        import ast
        from pathlib import Path

        import agentic_pipeline.advise.architecture_signal as module

        source = Path(module.__file__).read_text(encoding="utf-8")
        imported: set[str] = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".", 1)[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".", 1)[0])
        assert not imported & {"urllib", "http", "requests", "httpx", "socket", "subprocess"}


class TestReadOnly:
    def test_running_architecture_leaves_the_tree_untouched(self, tmp_path):
        import hashlib

        repo = _horizontal_repo(tmp_path)
        (repo / ".apipe" / "graph").mkdir(parents=True)
        (repo / ".apipe" / "graph" / "repo.duckdb").write_bytes(b"sentinel")
        before = {
            p: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(repo.rglob("*")) if p.is_file()
        }
        mtimes = {p: p.stat().st_mtime_ns for p in before}

        build_advice(repo, signal="architecture", now=NOW)
        build_advice(repo, signal="typescript", now=NOW)

        after = {
            p: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(repo.rglob("*")) if p.is_file()
        }
        assert after == before
        assert {p: p.stat().st_mtime_ns for p in before} == mtimes


def test_feature_markers_are_real_words_not_placeholders():
    assert FEATURE_MARKERS
    for marker in FEATURE_MARKERS:
        assert marker.islower()
