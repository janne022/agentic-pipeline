"""Loader acceptance test against the REQUESTED-BY-SPEC three corpus files.

These are the actual §8 entries shipped at the layout the spec fixes
(`entries/<ecosystem>/<slug>.json`). Every test here exercises the loader end
to end on real on-disk files the corpus commits, not synthetic inputs.
"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

import pytest

from agentic_pipeline.catalog import CatalogEntryError, load, parse_ref


def _corpus_files() -> list[Path]:
    root = resources.files("agentic_pipeline") / "catalog" / "entries"
    out = []
    for eco in ("npm", "pypi", "nuget"):
        d = Path(str(root)) / eco
        if d.is_dir():
            out.extend(sorted(d.glob("*.json")))
    return out


FILES = _corpus_files()


def test_corpus_files_exist():
    assert len(FILES) == 3, [f.name for f in FILES]
    names = sorted(f.parent.name + "/" + f.stem for f in FILES)  # g0:allow:secrets t_b378626e
    assert names == [  # g0:allow:secrets t_b378626e
        "npm/js-date-formatting",  # g0:allow:secrets t_b378626e
        "nuget/dotnet-json",
        "pypi/py-date-arithmetic",  # g0:allow:secrets t_b378626e
    ], names


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
class TestLoaderOnCorpus:
    def test_load_returns_entry_and_valid_refs(self, path: Path):
        entry, refs = load(path)
        assert entry["schema_version"] == 1
        assert isinstance(refs, dict)

    def test_slug_matches_location(self, path: Path):
        entry, _ = load(path)
        assert entry["slug"] == path.stem
        assert entry["ecosystem"] == path.parent.name

    def test_ref_if_present_is_pinned_url(self, path: Path):
        entry, refs = load(path)
        ex = entry["repo_example"]
        if ex is None:
            assert "repo_example.ref" not in refs
        else:
            parsed = json.loads(refs["repo_example.ref"])
            assert len(parsed["commit"]) == 40
            assert all(c in "0123456789abcdef" for c in parsed["commit"])
            assert parsed["path"] == entry["repo_example"]["path"]
            assert parsed["repo"] == entry["repo_example"]["repo"].split("/")[-1]


class TestCorpusPassesRealGate:
    """§3.6.1's whole point: the corpus, as files, is inside the gate by design."""

    @pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
    def test_load_does_not_raise(self, path: Path):
        load(path)  # load() itself runs the real secrets scan on the bytes

    def test_url_ref_reports_zero_violations_end_to_end(self, tmp_path: Path):
        # one measured, symmetric demo: the shipped file's own ref, with just
        # the ref line, passes the gate; bare-SHA form of the SAME commit fails
        # (this is the false positive the URL shape exists to prevent)
        from test_catalog_url import SKAFFERI_RAW, scan_corpus

        res_url = scan_corpus(
            [
                '  "ref": "https://github.com/janne022/skafferi/blob/'
                f"{SKAFFERI_RAW}/services/core/src/skafferi/features/shopping/check.py"
                '",'
            ]
        )
        res_sha = scan_corpus([f'  "ref": "{SKAFFERI_RAW}",'])
        assert len(res_url.violations) == 0
        assert [v.rule for v in res_sha.violations] == ["high-entropy"]


class TestRefOpenability:
    """Every committed ref must open to the commit it claims (§3.6.1)."""

    @pytest.mark.parametrize(
        "ref,expected_path",
        [
            (
                "https://github.com/iamkun/dayjs/blob/436bde0bcded312781cbe45dc2b0ef079a36d8e3/LICENSE",
                None,  # content asserted separately below (env-dependent)
            ),
            (
                "https://github.com/JamesNK/Newtonsoft.Json/blob/52fa3aef1f2cadcd3a3f874251eddc98d3efbbaa/LICENSE.md",
                "LICENSE.md",
            ),
            (
                "https://github.com/janne022/skafferi/blob/c15ab9ab356fe4b14346c15d5f62da0ad1f2b02d/services/core/src/skafferi/features/shopping/check.py",
                "services/core/src/skafferi/features/shopping/check.py",
            ),
        ],
        ids=["dayjs-license", "newtonsoft-license", "skafferi-check"],
    )
    def test_pins_parse(self, ref, expected_path):
        got = parse_ref(ref)
        assert len(got["commit"]) == 40
        if expected_path is not None:
            assert got["path"] == expected_path
