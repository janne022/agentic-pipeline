"""guard_hook finds its checkout with the standard library alone (#605)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from agentic_pipeline import assets, guard_hook


def _fake_layout(tmp_path: Path, pyproject: str | None) -> Path:
    pkg = tmp_path / "src" / "agentic_pipeline"
    pkg.mkdir(parents=True)
    if pyproject is not None:
        (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    return pkg / "guard_hook.py"


def test_checkout_root_matches_assets():
    assert guard_hook._checkout_root() == assets.checkout_root()


def test_checkout_root_accepts_the_project(tmp_path, monkeypatch):
    fake = _fake_layout(tmp_path, '[project]\nname = "agentic-pipeline"\n')
    monkeypatch.setattr(guard_hook, "__file__", str(fake))
    assert guard_hook._checkout_root() == tmp_path.resolve()


@pytest.mark.parametrize("pyproject", [None, "not [toml", '[project]\nname = "other"\n'])
def test_checkout_root_none_when_not_this_project(tmp_path, monkeypatch, pyproject):
    fake = _fake_layout(tmp_path, pyproject)
    monkeypatch.setattr(guard_hook, "__file__", str(fake))
    assert guard_hook._checkout_root() is None
    assert guard_hook.pipeline_root() == Path(sys.prefix)


def test_checkout_root_none_outside_src_layout(tmp_path, monkeypatch):
    pkg = tmp_path / "site-packages" / "agentic_pipeline"
    pkg.mkdir(parents=True)
    monkeypatch.setattr(guard_hook, "__file__", str(pkg / "guard_hook.py"))
    assert guard_hook._checkout_root() is None
