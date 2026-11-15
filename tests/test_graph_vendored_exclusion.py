"""The code graph does not index owner-listed vendored trees.

Vendored third-party code (`vendored:` in `.hermes/pipeline.yaml`) is not
this repository's code. Indexing it lets its call sites resolve by name onto
the repository's own symbols, which corrupts consumer attribution.
"""

from pathlib import Path

from hermes_pipeline.repo_graph.extract import discover_files, vendored_dirs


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
    if manifest is not None:
        _write(root, ".hermes/pipeline.yaml", manifest)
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
