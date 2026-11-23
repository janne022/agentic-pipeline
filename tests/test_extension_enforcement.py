"""Phase 2a of user extensions: changing the line is changing the enforcement layer.

Design: docs/extending.md, decision `user-extensions` (S4 frozen harness, S7 owner
approval). Extension files and the manifest sections that shape the line are:

- digested by `acceptance_executor.freeze`, so a change mid-feature raises
  HARNESS_CHANGED;
- enforcement paths for the guard's completion rule (G-B2,
  `workflows_change_approved`) and for `mergedecide` (D-M2).

Written by the planner before the implementation. Do not weaken these tests.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from hermes_pipeline import acceptance_executor as ae
from hermes_pipeline import extensions as ext
from hermes_pipeline import mergedecide

REPO = Path(__file__).resolve().parents[1]
SECTIONS_KEY = ".hermes/pipeline.yaml#line"


def write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def guard_module():
    path = REPO / "plugins" / "pipeline-guard" / "__init__.py"
    spec = importlib.util.spec_from_file_location("pipeline_guard_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------
# One list of extension paths
# --------------------------------------------------------------------------


def test_extension_dirs_constant():
    assert ext.EXTENSION_DIRS == (".hermes/roles/", ".hermes/steps/", ".hermes/extensions/")
    assert ext.LINE_SECTIONS == ("gates", "roles", "flow", "ports", "extensions")


def test_mergedecide_and_guard_share_the_extension_dirs():
    """The guard is installed standalone and cannot import the package, so it
    keeps its own copy; this test keeps the copies equal."""
    guard = guard_module()
    assert tuple(guard._EXTENSION_DIRS) == ext.EXTENSION_DIRS
    assert tuple(mergedecide.EXTENSION_PREFIXES) == ext.EXTENSION_DIRS


# --------------------------------------------------------------------------
# Freeze (S4)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("rel", [
    ".hermes/roles/db.md",
    ".hermes/steps/perf.py",
    ".hermes/extensions/my-ci/extension.yaml",
    ".hermes/extensions/my-ci/pkg/mod.py",
])
def test_freeze_digests_extension_files(tmp_path, rel):
    path = write(tmp_path, rel, "v1")
    baseline = ae.freeze(tmp_path)
    assert rel in baseline
    digest = ae.digest(baseline)
    ae.verify_frozen(tmp_path, baseline, digest)
    path.write_text("v2 weakened", encoding="utf-8")
    with pytest.raises(ValueError, match="HARNESS_CHANGED"):
        ae.verify_frozen(tmp_path, baseline, digest)


def test_adding_an_extension_file_changes_the_harness(tmp_path):
    write(tmp_path, ".hermes/roles/a.md", "a")
    baseline = ae.freeze(tmp_path)
    digest = ae.digest(baseline)
    write(tmp_path, ".hermes/steps/new.py", "sneaky")
    with pytest.raises(ValueError, match="HARNESS_CHANGED"):
        ae.verify_frozen(tmp_path, baseline, digest)


@pytest.mark.parametrize("before, after", [
    ("gates:\n  unit: {cmd: pytest}\n", "gates:\n  unit: {cmd: 'true'}\n"),
    ("roles:\n  frontend-worker: {remove: true}\n", "roles: {}\n"),
    ("flow:\n  steps: []\n", "flow:\n  steps:\n    - {id: a, at: after_ci, run: x}\n"),
    ("ports: {}\n", "ports:\n  ci: 'a:B'\n"),
    ("extensions: []\n", "extensions:\n  - {package: a}\n"),
])
def test_line_sections_of_the_manifest_are_frozen(tmp_path, before, after):
    p = write(tmp_path, ".hermes/pipeline.yaml", "version: 1\n" + before)
    baseline = ae.freeze(tmp_path)
    assert SECTIONS_KEY in baseline
    digest = ae.digest(baseline)
    p.write_text("version: 1\n" + after, encoding="utf-8")
    with pytest.raises(ValueError, match="HARNESS_CHANGED"):
        ae.verify_frozen(tmp_path, baseline, digest)


def test_other_manifest_keys_and_formatting_do_not_change_the_harness(tmp_path):
    """Only the sections that shape the line are frozen, canonically: comments,
    key order and unrelated keys (vendored, conventions) are not."""
    p = write(tmp_path, ".hermes/pipeline.yaml",
              "version: 1\nvendored: [a]\ngates:\n  unit: {cmd: pytest, timeout_minutes: 5}\n")
    baseline = ae.freeze(tmp_path)
    digest = ae.digest(baseline)
    p.write_text("# comment\nvendored: [a, b]\nversion: 1\ngates:\n  unit:\n"
                 "    timeout_minutes: 5\n    cmd: pytest\n", encoding="utf-8")
    ae.verify_frozen(tmp_path, baseline, digest)


def test_unreadable_manifest_fails_closed(tmp_path):
    p = write(tmp_path, ".hermes/pipeline.yaml", "version: 1\ngates:\n  unit: {cmd: x}\n")
    baseline = ae.freeze(tmp_path)
    digest = ae.digest(baseline)
    p.write_text("gates: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="HARNESS_CHANGED"):
        ae.verify_frozen(tmp_path, baseline, digest)


def test_no_manifest_means_no_sections_entry(tmp_path):
    assert SECTIONS_KEY not in ae.freeze(tmp_path)


def test_freeze_does_not_follow_symlinks_out_of_extension_dirs(tmp_path):
    outside = write(tmp_path, "outside/secret.py", "x")
    (tmp_path / ".hermes/steps").mkdir(parents=True)
    (tmp_path / ".hermes/steps/link.py").symlink_to(outside)
    baseline = ae.freeze(tmp_path)
    # The link itself is recorded (by its target text), never the outside file's path.
    assert ".hermes/steps/link.py" in baseline
    assert not any(k.startswith("outside/") for k in baseline)
    digest = ae.digest(baseline)
    (tmp_path / ".hermes/steps/link.py").unlink()
    (tmp_path / ".hermes/steps/link.py").symlink_to(write(tmp_path, "outside/other.py", "y"))
    with pytest.raises(ValueError, match="HARNESS_CHANGED"):
        ae.verify_frozen(tmp_path, baseline, digest)


def test_this_repo_freeze_includes_the_line_sections():
    assert SECTIONS_KEY in ae.freeze(REPO)


# --------------------------------------------------------------------------
# Owner approval paths (S7)
# --------------------------------------------------------------------------


@pytest.mark.parametrize("path", [
    ".hermes/roles/db.md",
    ".hermes/steps/perf.py",
    ".hermes/extensions/my-ci/extension.yaml",
    "./.hermes/roles/x.md",
    ".hermes\\roles\\x.md",
])
def test_extension_paths_are_enforcement_config_for_the_guard(path):
    assert guard_module()._touches_enforcement_config([path]) is True


@pytest.mark.parametrize("path", [
    ".hermes/labels.yaml",
    ".hermes/rolesx/a.md",
    "docs/.hermes/roles/a.md",
    ".hermes/decisions.json",
])
def test_lookalike_paths_are_not_enforcement_config(path):
    assert guard_module()._touches_enforcement_config([path]) is False


def test_existing_enforcement_paths_still_count():
    guard = guard_module()
    assert guard._touches_enforcement_config([".github/workflows/pipeline.yml"]) is True
    assert guard._touches_enforcement_config([".hermes/pipeline.yaml"]) is True


@pytest.mark.parametrize("path, expected", [
    (".hermes/roles/db.md", True),
    (".hermes/steps/perf.py", True),
    (".hermes/extensions/x/extension.yaml", True),
    (".github/workflows/pipeline.yml", True),
    (".hermes/pipeline.yaml", True),
    (".hermes/labels.yaml", False),
    ("src/hermes_pipeline/extensions.py", False),
])
def test_mergedecide_enforcement_paths(path, expected):
    assert mergedecide._is_enforcement_path(path) is expected

