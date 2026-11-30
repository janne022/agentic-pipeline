"""The code graph does not index owner-listed vendored trees.

Vendored third-party code (`vendored:` in `.apipe/pipeline.yaml`) is not
this repository's code. Indexing it lets its call sites resolve by name onto
the repository's own symbols, which corrupts consumer attribution.
"""

import logging

import pytest
from pathlib import Path

from agentic_pipeline.graph_view import _indexed_py_files
from agentic_pipeline.repo_graph import extract
from agentic_pipeline.repo_graph.extract import (
    clear_vendored_cache,
    discover_files,
    vendored_dirs,
)


PROVENANCE = "source: https://example.com/lib\ncommit: " + "ab" * 20 + "\n"


@pytest.fixture(autouse=True)
def _fresh_vendored_cache():
    clear_vendored_cache()
    yield
    clear_vendored_cache()


def _write(root: Path, rel: str, text: str = "x\n") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repo(tmp_path: Path, manifest: str | None) -> Path:
    root = tmp_path / "repo"
    _write(root, "src/app.py", "def run():\n    return 1\n")
    _write(root, "vendor/lib/bundle.js", "function run() { return 2 }\n")
    _write(root, "vendor/lib/deep/more.ts", "export function run() {}\n")
    _write(root, "vendor/lib-other/keep.ts", "export function keep() {}\n")
    _write(root, "vendor/lib/VENDORED.md", PROVENANCE)
    if manifest is not None:
        _write(root, ".apipe/pipeline.yaml", manifest)
    return root


def test_listed_vendored_directories_are_not_indexed(tmp_path):
    root = _repo(tmp_path, "vendored:\n  - vendor/lib/\n")
    files = discover_files(root)
    assert "src/app.py" in files
    assert not [f for f in files if f.startswith("vendor/lib/")]
    # Matching is by path component: a sibling with the same prefix stays.
    assert "vendor/lib-other/keep.ts" in files


def test_without_a_manifest_everything_is_indexed(tmp_path):
    root = _repo(tmp_path, None)
    assert vendored_dirs(root) == ()
    assert "vendor/lib/bundle.js" in discover_files(root)


def test_an_invalid_vendored_list_excludes_nothing(tmp_path):
    root = _repo(tmp_path, "vendored:\n  - vendor/lib\n  - ../escape\n")
    assert vendored_dirs(root) == ()
    assert "vendor/lib/bundle.js" in discover_files(root)


def test_unparseable_manifest_excludes_nothing(tmp_path):
    root = _repo(tmp_path, "vendored: [unclosed\n")
    assert vendored_dirs(root) == ()
    assert "vendor/lib/deep/more.ts" in discover_files(root)


def test_manifest_entry_without_provenance_is_still_indexed(tmp_path, caplog):
    root = _repo(tmp_path, "vendored:\n  - vendor/lib\n")
    (root / "vendor/lib/VENDORED.md").unlink()
    with caplog.at_level(logging.WARNING):
        assert vendored_dirs(root) == ()
    assert "vendor/lib/bundle.js" in discover_files(root)
    assert "vendor/lib/VENDORED.md is missing" in caplog.text
    assert "none is excluded" in caplog.text


def test_provenance_without_a_commit_does_not_exclude(tmp_path):
    root = _repo(tmp_path, "vendored:\n  - vendor/lib\n")
    _write(root, "vendor/lib/VENDORED.md", "source: https://example.com/lib\n")
    assert vendored_dirs(root) == ()


def test_one_unproven_entry_does_not_unhide_the_others(tmp_path):
    root = _repo(tmp_path, "vendored:\n  - vendor/lib\n  - vendor/lib-other\n")
    assert vendored_dirs(root) == (("vendor", "lib"),)
    assert "vendor/lib-other/keep.ts" in discover_files(root)


@pytest.mark.parametrize(
    "body",
    ["vendored: [unclosed\n", "vendored:\n  - ../escape\n", "- just\n- a list\n"],
)
def test_a_manifest_that_yields_nothing_says_so(tmp_path, caplog, body):
    root = _repo(tmp_path, body)
    with caplog.at_level(logging.WARNING):
        assert vendored_dirs(root) == ()
    assert "vendored: list ignored" in caplog.text


def test_no_vendored_key_is_silent(tmp_path, caplog):
    root = _repo(tmp_path, "version: 1\n")
    with caplog.at_level(logging.WARNING):
        assert vendored_dirs(root) == ()
    assert caplog.text == ""


def test_vendored_python_is_not_a_test_or_fixture_source(tmp_path):
    root = _repo(tmp_path, "vendored:\n  - vendor/lib\n")
    _write(root, "vendor/lib/conftest.py", "def test_x(): pass\n")
    _write(root, "tests/test_app.py", "def test_run(): pass\n")
    files = _indexed_py_files(root)
    assert "tests/test_app.py" in files
    assert not [f for f in files if f.startswith("vendor/lib/")]


def _count_manifest_reads(monkeypatch) -> list[int]:
    import yaml

    real = yaml.safe_load
    calls = [0]

    def counting(*args, **kwargs):
        calls[0] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(yaml, "safe_load", counting)
    return calls


def test_repeat_calls_do_not_reread_the_manifest(tmp_path, monkeypatch):
    root = _repo(tmp_path, "vendored:\n  - vendor/lib\n")
    calls = _count_manifest_reads(monkeypatch)
    first = vendored_dirs(root)
    assert vendored_dirs(root) == first == (("vendor", "lib"),)
    assert calls[0] == 1


def test_cache_invalidates_when_the_manifest_changes(tmp_path, monkeypatch):
    root = _repo(tmp_path, "vendored:\n  - vendor/lib\n")
    calls = _count_manifest_reads(monkeypatch)
    assert vendored_dirs(root) == (("vendor", "lib"),)
    _write(root, ".apipe/pipeline.yaml", "vendored: []\n")
    assert vendored_dirs(root) == ()
    assert calls[0] == 2


def test_cache_invalidates_when_vendored_md_changes(tmp_path, monkeypatch):
    root = _repo(tmp_path, "vendored:\n  - vendor/lib\n")
    calls = _count_manifest_reads(monkeypatch)
    assert vendored_dirs(root) == (("vendor", "lib"),)
    _write(root, "vendor/lib/VENDORED.md", "source: https://example.com/lib\n")
    assert vendored_dirs(root) == ()
    assert calls[0] == 2
    _write(root, "vendor/lib/VENDORED.md", PROVENANCE)
    assert vendored_dirs(root) == (("vendor", "lib"),)


def test_unproven_entry_warns_once_per_process(tmp_path, caplog):
    root = _repo(tmp_path, "vendored:\n  - vendor/lib\n")
    (root / "vendor/lib/VENDORED.md").unlink()
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            vendored_dirs(root)
        # A re-derive (cache dropped, warn record kept) stays quiet.
        extract._VENDORED_CACHE.clear()
        vendored_dirs(root)
    assert caplog.text.count("vendor/lib/VENDORED.md is missing") == 1
    assert caplog.text.count("none is excluded") == 1


def test_invalid_manifest_warns_once(tmp_path, caplog):
    root = _repo(tmp_path, "vendored: [unclosed\n")
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            vendored_dirs(root)
    assert caplog.text.count("cannot read") == 1
