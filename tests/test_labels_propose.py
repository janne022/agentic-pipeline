"""Tests for `hpipe labels propose` and the label proposal written by `hpipe init`.

The proposal is a starting point the init agent assesses and tailors: areas
come from the target repo's structure, and labels the repo already uses on
GitHub are carried over so a later `sync --prune` never deletes them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from hermes_pipeline import labels as lb


def touch(root: Path, *rels: str) -> None:
    for rel in rels:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")


def as_taxonomy(tmp_path: Path, text: str) -> lb.Taxonomy:
    """The proposal must load as a valid labels.yaml."""
    target = tmp_path / "check"
    (target / ".hermes").mkdir(parents=True)
    (target / ".hermes" / "labels.yaml").write_text(text, encoding="utf-8")
    return lb.load_taxonomy(target)


class FakeGh:
    def __init__(self, labels):
        self.labels = labels
        self.calls = []

    def __call__(self, args, input=None):
        self.calls.append(list(args))
        assert "-X" not in args or args[args.index("-X") + 1] == "GET", args
        return json.dumps(self.labels)


def area_names(tax):
    return [lab.name for lab in tax.labels if lab.family == "area"]


def test_python_src_subpackages_and_top_dirs_become_areas(tmp_path):
    repo = tmp_path / "r"
    touch(repo, "src/shop/__init__.py", "src/shop/billing/__init__.py",
          "src/shop/billing/invoice.py", "src/shop/catalog/__init__.py",
          "tools/deploy.sh", "docs/a.md", "tests/test_a.py", "node_modules/x/i.js",
          ".github/workflows/ci.yml")
    tax = as_taxonomy(tmp_path, lb.propose_labels(repo))
    names = area_names(tax)
    assert "area/billing" in names and "area/catalog" in names and "area/tools" in names
    for skipped in ("area/docs", "area/tests", "area/node_modules", "area/.github"):
        assert skipped not in names
    assert "area/billing" in lb.infer_labels(tax, "x", ["src/shop/billing/invoice.py"])
    assert "area/billing" in lb.infer_labels(tax, "billing: round totals", None)


def test_monorepo_packages_become_areas(tmp_path):
    repo = tmp_path / "r"
    touch(repo, "packages/web/package.json", "packages/api/package.json",
          "apps/admin/package.json")
    tax = as_taxonomy(tmp_path, lb.propose_labels(repo))
    names = area_names(tax)
    assert {"area/web", "area/api", "area/admin"} <= set(names)
    assert "area/packages" not in names and "area/apps" not in names
    assert "area/api" in lb.infer_labels(tax, "x", ["packages/api/src/x.ts"])


def test_area_names_are_sanitised_and_capped(tmp_path):
    repo = tmp_path / "r"
    touch(repo, "My Module/a.py", *[f"d{i:02d}/a.py" for i in range(30)])
    tax = as_taxonomy(tmp_path, lb.propose_labels(repo))
    names = area_names(tax)
    assert "area/my-module" in names
    assert len(names) <= lb.MAX_PROPOSED_AREAS
    for n in names:
        assert len(n) <= 50 and n == n.lower()


def test_proposal_header_tells_the_agent_to_assess_it(tmp_path):
    repo = tmp_path / "r"
    touch(repo, "lib/a.py")
    text = lb.propose_labels(repo)
    assert text.startswith("#")
    header = text.split("version:", 1)[0].lower()
    assert "review" in header and "labels.yaml" in header and "sync" in header


def test_existing_github_labels_are_carried_over(tmp_path):
    repo = tmp_path / "r"
    touch(repo, "lib/a.py")
    existing = [
        {"name": "bug", "color": "d73a4a", "description": "GitHub default"},
        {"name": "area/legacy", "color": "123456", "description": "kept"},
        {"name": "P1", "color": "ff0000", "description": "priority"},
    ]
    tax = as_taxonomy(tmp_path, lb.propose_labels(repo, existing=existing))
    by = {lab.name: lab for lab in tax.labels}
    assert "area/legacy" in by and by["area/legacy"].color == "123456"
    assert "P1" in by
    assert "bug" not in by  # GitHub's built-ins stay unmanaged
    assert by["area/legacy"].paths == () and by["area/legacy"].title == ()


def test_an_existing_label_wins_over_a_detected_area_of_the_same_name(tmp_path):
    repo = tmp_path / "r"
    touch(repo, "lib/a.py")
    existing = [{"name": "area/lib", "color": "abcdef", "description": "theirs"}]
    tax = as_taxonomy(tmp_path, lb.propose_labels(repo, existing=existing))
    lib = [lab for lab in tax.labels if lab.name == "area/lib"]
    assert len(lib) == 1 and lib[0].color == "abcdef"


def test_propose_command_prints_and_writes_only_the_proposed_file(tmp_path, capsys):
    repo = tmp_path / "r"
    touch(repo, "lib/a.py")
    assert lb.labels_main(["propose", "--repo", str(repo)], gh=FakeGh([])) == 0
    assert "area/lib" in capsys.readouterr().out
    assert not (repo / ".hermes").exists()
    assert lb.labels_main(["propose", "--repo", str(repo), "--write"], gh=FakeGh([])) == 0
    assert (repo / ".hermes" / "labels.yaml.proposed").is_file()
    assert not (repo / ".hermes" / "labels.yaml").exists()


def test_propose_reads_github_only_when_asked(tmp_path, capsys):
    repo = tmp_path / "r"
    touch(repo, "lib/a.py")
    gh = FakeGh([{"name": "P1", "color": "ff0000", "description": ""}])
    assert lb.labels_main(["propose", "--repo", str(repo)], gh=gh) == 0
    assert gh.calls == []
    assert lb.labels_main(["propose", "--repo", str(repo), "--github",
                           "--gh-repo", "o/r"], gh=gh) == 0
    assert gh.calls and "P1" in capsys.readouterr().out


def test_proposal_is_deterministic(tmp_path):
    repo = tmp_path / "r"
    touch(repo, "b/a.py", "a/a.py", "src/p/__init__.py", "src/p/z/__init__.py")
    assert lb.propose_labels(repo) == lb.propose_labels(repo)
    assert yaml.safe_load(lb.propose_labels(repo))["version"] == 1


# --- hpipe init ----------------------------------------------------------------


def test_init_writes_a_label_proposal_and_never_labels_yaml(tmp_path, capsys):
    from hermes_pipeline.init import init_repo

    repo = tmp_path / "r"
    touch(repo, "lib/a.py")
    assert init_repo(repo) == 0
    proposed = repo / ".hermes" / "labels.yaml.proposed"
    assert proposed.is_file()
    assert not (repo / ".hermes" / "labels.yaml").exists()
    as_taxonomy(tmp_path, proposed.read_text(encoding="utf-8"))
    out = capsys.readouterr().out
    assert "labels.yaml.proposed" in out and "hpipe labels sync" in out


def test_init_leaves_an_existing_labels_yaml_alone(tmp_path, capsys):
    from hermes_pipeline.init import init_repo

    repo = tmp_path / "r"
    touch(repo, "lib/a.py")
    (repo / ".hermes").mkdir(parents=True)
    (repo / ".hermes" / "labels.yaml").write_text("version: 1\n", encoding="utf-8")
    assert init_repo(repo) == 0
    assert not (repo / ".hermes" / "labels.yaml.proposed").exists()
    assert (repo / ".hermes" / "labels.yaml").read_text(encoding="utf-8") == "version: 1\n"
