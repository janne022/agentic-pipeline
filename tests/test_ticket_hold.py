"""`apipe ticket new` refuses an issue with a hold label such as `triage` (#475).

`gh` and `git remote` are faked; nothing reaches the network.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import gh_run, labels, tickets

DRAFT = "## Goal\ng\n\n## Requirements\nr\n\n## Acceptance\na\n"
LABELS_YAML = """\
version: 1
extends: default
hold: [triage]
labels:
  - name: triage
    color: "681679"
"""


class FakeGh:
    def __init__(self, names=(), *, returncode=0, stderr="", stdout=None, raises=None):
        self.calls: list[tuple[list[str], str]] = []
        self.stdout = json.dumps({"labels": [{"name": n} for n in names]}) if stdout is None else stdout
        self.returncode, self.stderr, self.raises = returncode, stderr, raises

    def __call__(self, argv, *, cwd=None, errors="strict"):
        self.calls.append((list(argv), str(cwd)))
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, self.stderr)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / ".apipe").mkdir()
    (tmp_path / ".apipe" / "labels.yaml").write_text(LABELS_YAML, encoding="utf-8")
    (tmp_path / "draft.md").write_text(DRAFT, encoding="utf-8")
    monkeypatch.setattr(labels, "_origin_slug", lambda _repo: "o/n")
    return tmp_path


def use(monkeypatch, fake: FakeGh) -> FakeGh:
    monkeypatch.setattr(gh_run, "run", fake)
    return fake


def new(repo: Path, tid: str, *extra: str) -> int:
    return tickets.ticket_main(
        ["new", tid, "--title", "T", "--from", str(repo / "draft.md"), "--repo", str(repo), *extra])


def written(repo: Path) -> list[str]:
    d = repo / ".apipe" / "tickets"
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


@pytest.mark.parametrize("tid,extra", [
    ("widget", ["--issue", "475"]),
    ("widget", ["--issue", "#475"]),
    ("475-triage-refusal", []),
    ("475", []),
    ("475-triage-refusal", ["--force"]),
])
def test_hold_label_is_refused_and_leaves_no_file(repo, monkeypatch, capsys, tid, extra):
    fake = use(monkeypatch, FakeGh(["type/bug", "triage"]))
    assert new(repo, tid, *extra) != 0
    assert not (repo / ".apipe" / "tickets").exists()
    out = capsys.readouterr()
    assert out.out == ""
    for part in ("#475", "'triage'", "owner removes"):
        assert part in out.err, out.err
    assert fake.calls == [(["gh", "api", "repos/o/n/issues/475"], str(repo))]


def test_force_keeps_an_existing_ticket_of_a_held_issue(repo, monkeypatch):
    path = repo / ".apipe" / "tickets" / "475-x.md"
    path.parent.mkdir()
    path.write_bytes(b"old\n")
    use(monkeypatch, FakeGh(["triage"]))
    assert new(repo, "475-x", "--force") != 0
    assert path.read_bytes() == b"old\n"


def test_label_names_compare_without_case(repo, monkeypatch):
    use(monkeypatch, FakeGh(["Triage"]))
    assert new(repo, "475-x") != 0
    assert written(repo) == []


def test_issue_option_wins_over_the_number_in_the_id(repo, monkeypatch):
    fake = use(monkeypatch, FakeGh())
    assert new(repo, "475-x", "--issue", "12") == 0
    assert [c[0][-1] for c in fake.calls] == ["repos/o/n/issues/12"]


def test_without_a_hold_label_the_ticket_is_written_silently(repo, monkeypatch, capsys):
    use(monkeypatch, FakeGh(["type/bug"]))
    assert new(repo, "475-x") == 0
    assert written(repo) == ["475-x.md"]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("tid", ["widget", "v2-475", "3d-view"])
def test_no_issue_number_means_no_lookup(repo, monkeypatch, capsys, tid):
    fake = use(monkeypatch, FakeGh(["triage"]))
    assert new(repo, tid) == 0
    assert written(repo) == [f"{tid}.md"]
    assert fake.calls == [] and capsys.readouterr().err == ""


def assert_one_warning(repo, capsys, why: str):
    assert written(repo) == ["475-x.md"]
    err = capsys.readouterr().err
    assert err.count("\n") == 1, err
    assert "warning" in err and "#475" in err and "did not run" in err and why in err, err


@pytest.mark.parametrize("fake,why", [
    (FakeGh(raises=FileNotFoundError("no such file: gh")), "no such file: gh"),
    (FakeGh(raises=subprocess.TimeoutExpired(["gh"], 60)), "timed out after 60 s"),
    (FakeGh(returncode=1, stderr="error connecting to api.github.com\ncheck your connection\n"),
     "error connecting"),
    (FakeGh(returncode=1, stderr="gh: Not Found (HTTP 404)\n"), "Not Found"),
    (FakeGh(returncode=4), "gh exited 4"),
    (FakeGh(stdout="<html>"), "unreadable"),
    (FakeGh(stdout="[]"), "unreadable"),
    (FakeGh(stdout="{}"), "unreadable"),
    (FakeGh(stdout='{"labels": [1]}'), "unreadable"),
])
def test_unreadable_labels_write_with_one_warning(repo, monkeypatch, capsys, fake, why):
    use(monkeypatch, fake)
    assert new(repo, "475-x") == 0
    assert_one_warning(repo, capsys, why)


def test_no_remote_writes_with_one_warning(repo, monkeypatch, capsys):
    def no_origin(_repo):
        raise labels.GhError("no origin remote")

    monkeypatch.setattr(labels, "_origin_slug", no_origin)
    fake = use(monkeypatch, FakeGh(["triage"]))
    assert new(repo, "475-x") == 0
    assert_one_warning(repo, capsys, "no origin remote")
    assert fake.calls == []


@pytest.mark.parametrize("content,why", [(None, "no .apipe/labels.yaml"), ("version: 9\n", "version must be 1")])
def test_missing_or_invalid_labels_file_writes_with_one_warning(repo, monkeypatch, capsys, content, why):
    path = repo / ".apipe" / "labels.yaml"
    path.unlink() if content is None else path.write_text(content, encoding="utf-8")
    fake = use(monkeypatch, FakeGh(["triage"]))
    assert new(repo, "475-x") == 0
    assert_one_warning(repo, capsys, why)
    assert fake.calls == []


def test_empty_hold_list_needs_no_lookup(repo, monkeypatch, capsys):
    (repo / ".apipe" / "labels.yaml").write_text("version: 1\n", encoding="utf-8")
    fake = use(monkeypatch, FakeGh(["triage"]))
    assert new(repo, "475-x") == 0
    assert fake.calls == [] and capsys.readouterr().err == ""


def test_new_ticket_itself_refuses(repo, monkeypatch):
    use(monkeypatch, FakeGh(["triage"]))
    with pytest.raises(tickets.TicketError, match="triage"):
        tickets.new_ticket(repo, "475-x", title="T", draft_text=DRAFT)
    assert written(repo) == []
