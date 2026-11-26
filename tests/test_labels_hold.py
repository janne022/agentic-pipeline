"""Tests for hold labels (`hold:` in labels.yaml), e.g. the owner's `triage` drafts.

A hold label is the owner's: `apply` never adds or removes it, `sync` keeps its
colour and description as configured, and `hpipe labels work` leaves items
carrying it out of the work list until the owner removes the label.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_pipeline import labels as lb

TRIAGE_CFG = """
version: 1
hold: [triage]
labels:
  - name: triage
    color: "681679"
    description: Owner draft; shape it, do not implement until the label is removed
  - name: area/guard
    color: 5319e7
    description: guard
    match:
      title: ["^guard\\\\b"]
"""


def write_cfg(repo: Path, text: str) -> None:
    (repo / ".hermes").mkdir(parents=True, exist_ok=True)
    (repo / ".hermes" / "labels.yaml").write_text(text, encoding="utf-8")


class FakeGh:
    def __init__(self, labels, issues):
        self.labels = {lab["name"]: dict(lab) for lab in labels}
        self.issues = issues
        self.calls = []

    def __call__(self, args, input=None):
        self.calls.append(list(args))
        method = args[args.index("-X") + 1] if "-X" in args else "GET"
        path = next(a for a in args[1:] if a.startswith("repos/")).split("?", 1)[0]
        rest = path.split("/")[3:]
        if rest == ["labels"] and method == "GET":
            return json.dumps(list(self.labels.values()))
        if rest[:1] == ["labels"] and method in ("POST", "PATCH"):
            body = json.loads(input)
            self.labels[body["name"]] = body
            return json.dumps(body)
        if rest == ["issues"] and method == "GET":
            out = []
            for num, item in sorted(self.issues.items()):
                row = {"number": num, "title": item["title"],
                       "labels": [{"name": n} for n in item.get("labels", [])]}
                if item.get("pull_request"):
                    row["pull_request"] = {"url": "x"}
                out.append(row)
            return json.dumps(out)
        if rest[:1] == ["issues"] and len(rest) == 2 and method == "GET":
            item = self.issues[int(rest[1])]
            return json.dumps({"number": int(rest[1]), "title": item["title"],
                               "labels": [{"name": n} for n in item.get("labels", [])]})
        if rest[:1] == ["issues"] and rest[2:] == ["labels"] and method == "POST":
            self.issues[int(rest[1])].setdefault("labels", []).extend(json.loads(input)["labels"])
            return "[]"
        if method == "DELETE":
            raise AssertionError(f"no DELETE expected: {args}")
        raise AssertionError(f"unexpected gh call: {args}")


def all_labels(tax):
    return [{"name": lab.name, "color": lab.color, "description": lab.description}
            for lab in tax.labels]


def test_hold_is_loaded_and_defaults_empty(tmp_path):
    assert lb.load_taxonomy(tmp_path).hold == ()
    write_cfg(tmp_path, TRIAGE_CFG)
    assert lb.load_taxonomy(tmp_path).hold == ("triage",)


@pytest.mark.parametrize("body, needle", [
    ("version: 1\nhold: triage\n", "hold"),
    ("version: 1\nhold: [nope]\n", "nope"),
    ("version: 1\nhold: [triage]\nlabels:\n  - {name: triage, color: aaaaaa, description: d,"
     " match: {title: ['^draft']}}\n", "match"),
])
def test_bad_hold_config_is_refused(tmp_path, body, needle):
    write_cfg(tmp_path, body)
    with pytest.raises(lb.LabelConfigError) as exc:
        lb.load_taxonomy(tmp_path)
    assert any(needle in e for e in exc.value.errors), exc.value.errors


def test_is_held(tmp_path):
    write_cfg(tmp_path, TRIAGE_CFG)
    tax = lb.load_taxonomy(tmp_path)
    assert lb.is_held(tax, ["triage", "type/bug"])
    assert not lb.is_held(tax, ["type/bug"])


def test_apply_never_adds_or_removes_a_hold_label(tmp_path):
    write_cfg(tmp_path, TRIAGE_CFG)
    tax = lb.load_taxonomy(tmp_path)
    gh = FakeGh(all_labels(tax), {1: {"title": "guard: triage the backlog draft", "labels": ["triage"]},
                                  2: {"title": "guard: x"}})
    assert lb.labels_main(["apply", "--all-open", "--apply", "--repo", str(tmp_path),
                           "--gh-repo", "o/r"], gh=gh) == 0
    assert "triage" in gh.issues[1]["labels"] and "area/guard" in gh.issues[1]["labels"]
    assert "triage" not in gh.issues[2]["labels"]


def test_sync_keeps_the_configured_hold_label_and_never_deletes_it(tmp_path):
    write_cfg(tmp_path, TRIAGE_CFG)
    tax = lb.load_taxonomy(tmp_path)
    existing = all_labels(tax)
    gh = FakeGh(existing, {})
    assert lb.labels_main(["sync", "--apply", "--prune", "--repo", str(tmp_path),
                           "--gh-repo", "o/r"], gh=gh) == 0
    assert gh.labels["triage"]["color"] == "681679"
    assert not [c for c in gh.calls if "-X" in c and c[c.index("-X") + 1] != "GET"]


def test_work_lists_open_issues_without_hold_labels(tmp_path, capsys):
    write_cfg(tmp_path, TRIAGE_CFG)
    gh = FakeGh([], {1: {"title": "draft idea", "labels": ["triage"]},
                     2: {"title": "real issue"},
                     3: {"title": "a PR", "pull_request": True}})
    assert lb.labels_main(["work", "--json", "--repo", str(tmp_path),
                           "--gh-repo", "o/r"], gh=gh) == 0
    data = json.loads(capsys.readouterr().out)
    assert [row["number"] for row in data["work"]] == [2]
    assert [row["number"] for row in data["held"]] == [1]
    assert data["held"][0]["hold"] == ["triage"]


def test_this_repo_holds_triage_with_the_owners_colour():
    repo = Path(__file__).resolve().parents[1]
    tax = lb.load_taxonomy(repo)
    assert "triage" in tax.hold
    triage = next(lab for lab in tax.labels if lab.name == "triage")
    assert triage.color.lower() == "681679"
    assert triage.paths == () and triage.title == ()
