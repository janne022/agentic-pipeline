"""The asset resolver: checkout first, packaged data second (step 2, B2)."""

from __future__ import annotations

from pathlib import Path

from agentic_pipeline import asvs, assets, capabilities

REPO = Path(__file__).resolve().parents[1]


def test_checkout_wins_when_running_from_source():
    assert assets.checkout_root() == REPO
    assert assets.path("docs/portable-lifecycle-contract.md") == (
        REPO / "docs" / "portable-lifecycle-contract.md")


def test_falls_back_to_package_data_outside_a_checkout(tmp_path, monkeypatch):
    data = tmp_path / "pkg" / "assets" / "third_party" / "owasp-asvs-5.0"
    data.mkdir(parents=True)
    monkeypatch.setattr(assets, "checkout_root", lambda: None)
    monkeypatch.setattr(assets, "package_data_dir", lambda: tmp_path / "pkg" / "assets")
    assert assets.path("third_party/owasp-asvs-5.0") == data


def test_missing_asset_still_resolves_to_a_path_that_does_not_exist(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "checkout_root", lambda: None)
    monkeypatch.setattr(assets, "package_data_dir", lambda: tmp_path / "none")
    assert not assets.path("docs/nope.md").exists()


def test_rejects_paths_that_climb_out():
    for bad in ("../x", "/etc/passwd", "a/../../b"):
        try:
            assets.path(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} was accepted")


def test_asvs_and_capabilities_use_the_resolver():
    assert asvs.ASVS_DIR == assets.path("third_party/owasp-asvs-5.0")
    assert capabilities.DOC == assets.path("docs/portable-lifecycle-contract.md")
    assert asvs.load()["requirements"]
