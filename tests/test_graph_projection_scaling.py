"""Projection cost must not multiply per-row work by the number of files.

``_contracts`` classifies every row against every file's evidence, and the
per-file facts it needs - the file's module, and the lines each name is
referenced on - are the same for every row. Recomputing them inside the row
loop made one whole-repository projection of this repository take 26s, and the
``unit`` job miss its 30-minute cap at 56%.

The assertion is an operation count, not a duration: the invariant is computed
once per file, however many rows there are.
"""

from __future__ import annotations

from pathlib import Path

from hermes_pipeline import graph_view
from hermes_pipeline.repo_graph import build_graph


def _wide_repo(tmp_path: Path, files: int = 40) -> Path:
    repo = tmp_path / "wide"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    for i in range(files):
        lines = [f"def helper_{i}():\n", f"    return {i}\n", "\n"]
        lines.append(f"def caller_{i}():\n")
        # One bare call per sibling, so every row is judged against every file.
        lines.extend(f"    helper_{j}()\n" for j in range(files) if j != i)
        lines.append(f"    return helper_{(i + 1) % files}\n")
        (repo / "pkg" / f"mod_{i:02d}.py").write_text("".join(lines), encoding="utf-8")
    build_graph(repo)
    return repo


def test_a_files_module_is_computed_once_however_many_rows_judge_it(
    tmp_path: Path, monkeypatch
) -> None:
    repo = _wide_repo(tmp_path)
    calls = 0
    real = graph_view._module_of

    def counting(relative: str) -> str:
        nonlocal calls
        calls += 1
        return real(relative)

    monkeypatch.setattr(graph_view, "_module_of", counting)
    graph_view.project_graph(repo, build=False)

    # A handful per file: one for the evidence pass, a few for the tree spine.
    # A per-row recomputation is rows x files - 3443 calls on this fixture -
    # and grows with every row added.
    assert calls <= 8 * 41, calls
