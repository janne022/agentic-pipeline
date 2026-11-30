"""Tests for `apipe labels`: taxonomy, inference, sync and apply.

GitHub is never contacted: every test injects a fake ``gh`` runner that
records the REST calls it receives and answers from canned data.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from urllib.parse import unquote

from agentic_pipeline import labels as lb


# --- fake gh -----------------------------------------------------------------


class FakeGh:
    """Answers `gh api` REST calls from a dict; records every call."""

    def __init__(self, labels=None, issues=None, pr_files=None, fail_on=None):
        self.labels = {lab["name"]: dict(lab) for lab in (labels or [])}
        self.issues = issues or {}  # number -> {"title", "labels": [names], "pull_request": bool}
        self.pr_files = pr_files or {}  # number -> [paths]
        self.fail_on = fail_on
        self.calls: list[list[str]] = []

    def __call__(self, args, input=None):
        self.calls.append(list(args))
        assert args[0] == "api", args
        if self.fail_on and any(self.fail_on in a for a in args):
            raise lb.GhError(f"simulated failure on {self.fail_on}")
        method = "GET"
        if "-X" in args:
            method = args[args.index("-X") + 1]
        path = next(a for a in args[1:] if a.startswith("repos/"))
        path = path.split("?", 1)[0]
        parts = path.split("/")  # repos, owner, name, ...
        rest = parts[3:]
        if rest == ["labels"] and method == "GET":
            return json.dumps(list(self.labels.values()))
        if rest == ["labels"] and method == "POST":
            body = json.loads(input)
            self.labels[body["name"]] = body
            return json.dumps(body)
        if rest[:1] == ["labels"] and method == "PATCH":
            body = json.loads(input)
            self.labels[body.get("new_name", body.get("name"))] = body
            return json.dumps(body)
        if rest[:1] == ["labels"] and method == "DELETE":
            self.labels.pop(unquote(rest[1]), None)
            return ""
        if rest[:1] == ["issues"] and len(rest) == 2 and method == "GET":
            item = self.issues[int(rest[1])]
            out = {"number": int(rest[1]), "title": item["title"],
                   "labels": [{"name": n} for n in item.get("labels", [])]}
            if item.get("pull_request"):
                out["pull_request"] = {"url": "x"}
            return json.dumps(out)
        if rest[:1] == ["issues"] and method == "GET":
            out = []
            for num, item in sorted(self.issues.items()):
                row = {"number": num, "title": item["title"],
                       "labels": [{"name": n} for n in item.get("labels", [])]}
                if item.get("pull_request"):
                    row["pull_request"] = {"url": "x"}
                out.append(row)
            return json.dumps(out)
        if rest[:1] == ["issues"] and rest[2:] == ["labels"] and method == "POST":
            body = json.loads(input)
            self.issues[int(rest[1])].setdefault("labels", []).extend(body["labels"])
            return "[]"
        if rest[:1] == ["pulls"] and rest[2:] == ["files"]:
            return json.dumps([{"filename": p} for p in self.pr_files[int(rest[1])]])
        raise AssertionError(f"unexpected gh call: {args}")

    def writes(self):
        return [c for c in self.calls if "-X" in c and c[c.index("-X") + 1] != "GET"]


def write_cfg(repo: Path, text: str) -> None:
    (repo / ".apipe").mkdir(parents=True, exist_ok=True)
    (repo / ".apipe" / "labels.yaml").write_text(text, encoding="utf-8")


def run(repo, gh, *argv):
    return lb.labels_main([*argv, "--repo", str(repo), "--gh-repo", "o/r"], gh=gh)


# --- taxonomy ----------------------------------------------------------------


def test_default_taxonomy_without_config(tmp_path):
    tax = lb.load_taxonomy(tmp_path)
    names = [lab.name for lab in tax.labels]
    for family in ("type/", "status/", "risk/"):
        assert any(n.startswith(family) for n in names), family
    assert "type/bug" in names and "status/needs-owner" in names
    assert tax.exclusive == ("type",)
    for lab in tax.labels:
        assert len(lab.name) <= 50
        assert len(lab.color) == 6 and int(lab.color, 16) >= 0
        assert len(lab.description) <= 100


def test_repo_config_adds_replaces_and_removes(tmp_path):
    write_cfg(tmp_path, """
version: 1
labels:
  - name: area/guard
    color: 5319e7
    description: The guard hook
    match:
      paths: ["plugins/pipeline-guard/**"]
      title: ["^guard\\\\b"]
  - name: type/bug
    color: "000000"
    description: replaced
remove: [type/chore]
""")
    tax = lb.load_taxonomy(tmp_path)
    by = {lab.name: lab for lab in tax.labels}
    assert "area/guard" in by
    assert by["type/bug"].color == "000000"
    assert "type/chore" not in by
    # a replaced default keeps its position; new labels come after defaults
    names = [lab.name for lab in tax.labels]
    assert names.index("type/bug") < names.index("area/guard")


def test_extends_none_starts_empty(tmp_path):
    write_cfg(tmp_path, """
version: 1
extends: none
labels:
  - name: kind/x
    color: abcdef
    description: only label
""")
    tax = lb.load_taxonomy(tmp_path)
    assert [lab.name for lab in tax.labels] == ["kind/x"]


@pytest.mark.parametrize("body, needle", [
    ("version: 2\n", "version"),
    ("version: 1\nbogus: 1\n", "bogus"),
    ("version: 1\nlabels:\n  - name: a/b\n    color: zzzzzz\n    description: d\n", "color"),
    ("version: 1\nlabels:\n  - name: ''\n    color: aaaaaa\n    description: d\n", "name"),
    ("version: 1\nlabels:\n  - name: " + "x" * 51 + "\n    color: aaaaaa\n    description: d\n", "50"),
    ("version: 1\nlabels:\n  - name: a/b\n    color: aaaaaa\n    description: " + "d" * 101 + "\n", "100"),
    ("version: 1\nlabels:\n  - name: a/b\n    color: aaaaaa\n    description: d\n    match:\n      title: ['(']\n", "regex"),
    ("version: 1\nlabels:\n  - {name: a/b, color: aaaaaa, description: d}\n  - {name: a/b, color: aaaaaa, description: d}\n", "duplicate"),
    ("version: 1\nremove: [type/nope]\n", "type/nope"),
    ("version: 1\nexclusive: area\n", "exclusive"),
    ("- just a list\n", "mapping"),
])
def test_invalid_config_is_refused_with_a_named_error(tmp_path, body, needle):
    write_cfg(tmp_path, body)
    with pytest.raises(lb.LabelConfigError) as exc:
        lb.load_taxonomy(tmp_path)
    assert any(needle in e for e in exc.value.errors), exc.value.errors


def test_check_command_exit_codes(tmp_path, capsys):
    assert lb.labels_main(["check", "--repo", str(tmp_path)], gh=FakeGh()) == 0
    write_cfg(tmp_path, "version: 1\nbogus: 1\n")
    assert lb.labels_main(["check", "--repo", str(tmp_path)], gh=FakeGh()) == 2
    assert "bogus" in capsys.readouterr().err


# --- inference ---------------------------------------------------------------


AREA_CFG = """
version: 1
labels:
  - name: area/guard
    color: 5319e7
    description: guard
    match:
      paths: ["plugins/pipeline-guard/**", "src/agentic_pipeline/guard_hook.py"]
      title: ["^guard\\\\b"]
  - name: area/graph
    color: 1d76db
    description: graph
    match:
      paths: ["src/agentic_pipeline/graph*.py"]
      title: ["^graph\\\\b"]
"""


def test_infer_area_from_title_and_paths(tmp_path):
    write_cfg(tmp_path, AREA_CFG)
    tax = lb.load_taxonomy(tmp_path)
    got = lb.infer_labels(tax, "guard G-B3: cut comments", None)
    assert "area/guard" in got
    got = lb.infer_labels(tax, "Something", ["plugins/pipeline-guard/__init__.py",
                                             "src/agentic_pipeline/graph_view.py"])
    assert "area/guard" in got and "area/graph" in got


def test_double_star_matches_nested_and_single_star_stays_in_segment(tmp_path):
    write_cfg(tmp_path, AREA_CFG)
    tax = lb.load_taxonomy(tmp_path)
    assert "area/guard" in lb.infer_labels(tax, "x", ["plugins/pipeline-guard/a/b/c.py"])
    assert "area/graph" not in lb.infer_labels(tax, "x", ["src/agentic_pipeline/graph/sub.py"])


def test_exclusive_family_gets_at_most_one_label(tmp_path):
    tax = lb.load_taxonomy(tmp_path)
    # matches both a bug pattern and a docs pattern
    got = lb.infer_labels(tax, "Docs: fix the broken install guide", None)
    assert len([g for g in got if g.startswith("type/")]) <= 1


@pytest.mark.parametrize("title, expected", [
    ("guard hook fails open on Windows backslash paths", "type/bug"),
    ("Move QA methods into _ReleaseMixin (#278 PR 5b)", "type/refactor"),
    ("Split controller.py by stage with no behaviour change", "type/refactor"),
    ("Review follow-ups from the andaluz fix batch", "type/follow-up"),
    ("Docs: describe the label taxonomy", "type/docs"),
])
def test_default_type_inference_from_title(tmp_path, title, expected):
    tax = lb.load_taxonomy(tmp_path)
    assert expected in lb.infer_labels(tax, title, None)


def test_status_labels_are_never_inferred(tmp_path):
    tax = lb.load_taxonomy(tmp_path)
    got = lb.infer_labels(tax, "blocked: needs owner review", ["a.py"])
    assert not [g for g in got if g.startswith("status/")]


def test_docs_only_pr_is_type_docs(tmp_path):
    tax = lb.load_taxonomy(tmp_path)
    got = lb.infer_labels(tax, "Something neutral", ["docs/a.md", "README.md"])
    assert "type/docs" in got


# --- sync --------------------------------------------------------------------


def test_sync_is_a_dry_run_by_default(tmp_path, capsys):
    gh = FakeGh()
    assert run(tmp_path, gh, "sync") == 0
    assert gh.writes() == []
    out = capsys.readouterr().out
    assert "create type/bug" in out


def test_sync_apply_creates_updates_and_leaves_unmanaged_alone(tmp_path, capsys):
    tax = lb.load_taxonomy(tmp_path)
    bug = next(lab for lab in tax.labels if lab.name == "type/bug")
    gh = FakeGh(labels=[
        {"name": "bug", "color": "d73a4a", "description": "GitHub default"},
        {"name": "type/bug", "color": "000000", "description": bug.description},
    ])
    assert run(tmp_path, gh, "sync", "--apply") == 0
    assert gh.labels["type/bug"]["color"] == bug.color
    assert "bug" in gh.labels  # unmanaged label untouched
    assert all(lab.name in gh.labels for lab in tax.labels)
    assert not any("DELETE" in c for c in gh.calls)
    # second run is a no-op
    gh.calls.clear()
    assert run(tmp_path, gh, "sync", "--apply") == 0
    assert gh.writes() == []


def test_sync_prune_deletes_only_managed_family_strays(tmp_path):
    gh = FakeGh(labels=[
        {"name": "type/obsolete", "color": "000000", "description": ""},
        {"name": "bug", "color": "d73a4a", "description": ""},
    ])
    assert run(tmp_path, gh, "sync", "--apply", "--prune") == 0
    assert "type/obsolete" not in gh.labels
    assert "bug" in gh.labels


def test_label_names_with_slash_and_space_are_url_encoded(tmp_path):
    write_cfg(tmp_path, "version: 1\nextends: none\nlabels:\n"
                        "  - {name: 'area/a b', color: aaaaaa, description: d}\n")
    gh = FakeGh(labels=[{"name": "area/a b", "color": "000000", "description": "d"}])
    assert run(tmp_path, gh, "sync", "--apply") == 0
    patch = next(c for c in gh.calls if "PATCH" in c)
    assert any("labels/area%2Fa%20b" in a for a in patch), patch


# --- suggest / apply ---------------------------------------------------------


def test_suggest_pr_uses_title_and_changed_files(tmp_path, capsys):
    write_cfg(tmp_path, AREA_CFG)
    gh = FakeGh(issues={7: {"title": "Add a thing", "pull_request": True}},
                pr_files={7: ["plugins/pipeline-guard/__init__.py"]})
    assert run(tmp_path, gh, "suggest", "--pr", "7", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["number"] == 7
    assert "area/guard" in data["add"]
    assert gh.writes() == []


def test_apply_adds_missing_labels_and_never_removes(tmp_path):
    write_cfg(tmp_path, AREA_CFG)
    gh = FakeGh(labels=[{"name": n, "color": "000000", "description": ""}
                        for n in ("area/guard", "type/bug")],
                issues={9: {"title": "guard: hook fails open", "labels": ["help wanted"]}})
    assert run(tmp_path, gh, "apply", "--issue", "9", "--apply") == 0
    labels = gh.issues[9]["labels"]
    assert "help wanted" in labels
    assert "area/guard" in labels and "type/bug" in labels
    assert not any("DELETE" in c for c in gh.calls)


def test_apply_respects_an_existing_type_label(tmp_path):
    gh = FakeGh(issues={3: {"title": "guard hook fails open", "labels": ["type/feature"]}})
    assert run(tmp_path, gh, "apply", "--issue", "3", "--apply") == 0
    assert [n for n in gh.issues[3]["labels"] if n.startswith("type/")] == ["type/feature"]


def test_apply_all_open_dry_run_writes_nothing(tmp_path, capsys):
    write_cfg(tmp_path, AREA_CFG)
    gh = FakeGh(issues={1: {"title": "guard: a"}, 2: {"title": "graph: b", "pull_request": True}},
                pr_files={2: ["src/agentic_pipeline/graph_view.py"]})
    assert run(tmp_path, gh, "apply", "--all-open") == 0
    assert gh.writes() == []
    out = capsys.readouterr().out
    assert "#1" in out and "#2" in out and "area/graph" in out


def test_apply_skips_labels_missing_from_the_repo_unless_synced(tmp_path, capsys):
    """Adding a label GitHub does not have would silently create it uncoloured."""
    write_cfg(tmp_path, AREA_CFG)
    gh = FakeGh(labels=[], issues={9: {"title": "guard: x"}})
    assert run(tmp_path, gh, "apply", "--issue", "9", "--apply") == 2
    assert "apipe labels sync" in capsys.readouterr().err
    assert gh.issues[9].get("labels", []) == []


def test_gh_failure_is_exit_2_with_message(tmp_path, capsys):
    gh = FakeGh(fail_on="labels")
    assert run(tmp_path, gh, "sync") == 2
    assert "simulated failure" in capsys.readouterr().err


def test_gh_repo_defaults_to_origin_remote(tmp_path, monkeypatch):
    monkeypatch.setattr(lb, "_origin_slug", lambda repo: "acme/widgets")
    gh = FakeGh()
    assert lb.labels_main(["sync", "--repo", str(tmp_path)], gh=gh) == 0
    assert any("repos/acme/widgets/labels" in a for c in gh.calls for a in c)  # g0:allow:secrets labels-tests synthetic API path


@pytest.mark.parametrize("url, slug", [
    ("https://github.com/janne022/agentic-pipeline", "janne022/agentic-pipeline"),  # g0:allow:secrets labels-tests public repo URL
    ("https://github.com/janne022/agentic-pipeline.git", "janne022/agentic-pipeline"),  # g0:allow:secrets labels-tests public repo URL
    ("git@github.com:acme/widgets.git", "acme/widgets"),
    ("http://127.0.0.1:1234/git/acme/widgets", "acme/widgets"),
])
def test_parse_remote_slug(url, slug):
    assert lb.parse_remote_slug(url) == slug


def test_cli_dispatches_labels(tmp_path):
    from agentic_pipeline.cli import main as apipe_main
    assert apipe_main(["labels", "check", "--repo", str(tmp_path)]) == 0


def test_this_repo_config_is_valid_and_labels_known_titles():
    repo = Path(__file__).resolve().parents[1]
    tax = lb.load_taxonomy(repo)
    names = {lab.name for lab in tax.labels}
    assert any(n.startswith("area/") for n in names)
    assert "area/guard" in lb.infer_labels(tax, "guard telemetry: record refusals", None)
    assert "area/controller" in lb.infer_labels(
        tax, "x", ["src/agentic_pipeline/_controller_release.py"])


# --- noisy diffs ---------------------------------------------------------------


def test_a_title_match_wins_over_path_matches_in_the_same_family(tmp_path):
    write_cfg(tmp_path, AREA_CFG)
    tax = lb.load_taxonomy(tmp_path)
    got = lb.infer_labels(tax, "graph: shadowing", ["plugins/pipeline-guard/__init__.py",
                                                    "src/agentic_pipeline/graph_view.py"])
    assert "area/graph" in got and "area/guard" not in got


def test_a_diff_spanning_too_many_areas_gets_no_path_areas(tmp_path):
    areas = "".join(
        f"  - {{name: area/a{i}, color: aaaaaa, description: d, match: {{paths: ['a{i}/**']}}}}\n"
        for i in range(5))
    write_cfg(tmp_path, "version: 1\nlabels:\n" + areas)
    tax = lb.load_taxonomy(tmp_path)
    assert lb.infer_labels(tax, "x", ["a0/f", "a1/f", "a2/f"]) == ["area/a0", "area/a1", "area/a2"]
    assert not [g for g in lb.infer_labels(tax, "x", [f"a{i}/f" for i in range(4)])
                if g.startswith("area/")]


def test_max_path_labels_is_configurable_and_validated(tmp_path):
    write_cfg(tmp_path, "version: 1\nmax_path_labels: 1\nlabels:\n"
                        "  - {name: area/a, color: aaaaaa, description: d, match: {paths: ['a/**']}}\n"
                        "  - {name: area/b, color: aaaaaa, description: d, match: {paths: ['b/**']}}\n")
    tax = lb.load_taxonomy(tmp_path)
    assert tax.max_path_labels == 1
    assert lb.infer_labels(tax, "x", ["a/f", "b/f"]) == []
    write_cfg(tmp_path, "version: 1\nmax_path_labels: 0\n")
    with pytest.raises(lb.LabelConfigError) as exc:
        lb.load_taxonomy(tmp_path)
    assert any("max_path_labels" in e for e in exc.value.errors)


def test_a_broad_diff_drops_path_matches_in_every_family(tmp_path):
    areas = "".join(
        f"  - {{name: area/a{i}, color: aaaaaa, description: d, match: {{paths: ['a{i}/**']}}}}\n"
        for i in range(5))
    write_cfg(tmp_path, "version: 1\nlabels:\n" + areas
              + "  - {name: risk/x, color: aaaaaa, description: d, match: {paths: ['a0/**']}}\n")
    tax = lb.load_taxonomy(tmp_path)
    assert "risk/x" in lb.infer_labels(tax, "x", ["a0/f"])
    assert lb.infer_labels(tax, "x", [f"a{i}/f" for i in range(5)]) == []
