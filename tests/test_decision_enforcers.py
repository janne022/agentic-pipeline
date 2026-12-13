"""Decisions name their enforcer, and the compiler checks it exists (#602). Offline.

Fixtures carry their own pyproject.toml, so the tests do not depend on this
repository's lint or contract configuration.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentic_pipeline import decisions as dec
from agentic_pipeline import enforcers
from agentic_pipeline.cli import main

ROOT = Path(__file__).resolve().parents[1]

PYPROJECT = """
[tool.ruff.lint]
select = ["F", "S604"]
ignore = ["F401"]

[tool.mypy]
strict = true
files = ["src/pkg/core.py"]

[[tool.mypy.overrides]]
module = ["pkg.edge"]
disallow_any_explicit = true

[[tool.apipe.architecture.contracts]]
name = "no-shell"
kind = "banned-call"
"""

RECORD = """---
key: {key}
status: {status}
decided_by: janne
decided_at: 2026-12-01
scope: src/*
supersedes: none
{enforced}---

## Decision

Do the thing.
"""


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("def test_one():\n    pass\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_text("def helper():\n    pass\n", encoding="utf-8")
    (tmp_path / ".apipe").mkdir()
    (tmp_path / ".apipe" / "pipeline.yaml").write_text("gates:\n  secrets: {}\n", encoding="utf-8")
    return tmp_path


def write_record(repo, forms, status="accepted", key="rec"):
    enforced = ""
    if forms is not None:
        enforced = "enforced_by:\n" + "".join(f"  - {f}\n" for f in forms)
    d = repo / "docs" / "decisions"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{key}.md").write_text(RECORD.format(key=key, status=status, enforced=enforced), encoding="utf-8")


def errors_of(repo):
    return enforcers.load_checked(repo)[1]


VALID = [
    "gate:secrets",
    "test:tests/test_x.py::test_one",
    "code:src/m.py::helper",
    "lint:ruff:S604",
    "lint:ruff:F811",  # selected through the prefix F
    "lint:mypy:strict",
    "lint:mypy:pkg.edge",
    "lint:mypy:pkg.core",
    "contract:no-shell",
    "none:#602",
]


@pytest.mark.parametrize("form", VALID)
def test_each_valid_form_is_accepted(repo, form):
    write_record(repo, [form])
    assert errors_of(repo) == []


@pytest.mark.parametrize(
    ("form", "why"),
    [
        ("magic:thing", "unknown enforcer form"),
        ("test:tests/test_x.py::test_missing", "not defined"),
        ("test:tests/test_gone.py::test_one", "no such file"),
        ("gate:nope", "no such gate"),
        ("lint:ruff:S101", "not selected"),
        ("lint:ruff:F401", "not selected"),  # ignored
        ("lint:ruff:nope", "not a ruff rule code"),
        ("lint:pylint:C0114", "lint:ruff"),
        ("lint:mypy:warn_unreachable", "not configured"),
        ("lint:mypy:other.module", "not configured"),
        ("contract:missing", "no such contract"),
        ("none:602", "none needs an issue"),
    ],
)
def test_bad_forms_are_rejected_naming_record_entry_and_reason(repo, form, why):
    write_record(repo, [form])
    problems = errors_of(repo)
    assert len(problems) == 1, problems
    assert "rec" in problems[0] and form in problems[0] and why in problems[0]


def test_accepted_record_without_the_field_is_rejected(repo):
    write_record(repo, None)
    assert any("no enforced_by" in p and "rec" in p for p in errors_of(repo))


def test_accepted_record_with_empty_list_is_rejected(repo):
    write_record(repo, [])
    assert any("no enforced_by" in p for p in errors_of(repo))


def test_other_statuses_may_omit_it_but_are_validated_if_present(repo):
    write_record(repo, None, status="proposed", key="a")
    write_record(repo, ["gate:nope"], status="rejected", key="b")
    problems = errors_of(repo)
    assert len(problems) == 1 and "b.md" in problems[0]


def test_none_cannot_be_mixed(repo):
    write_record(repo, ["none:#1", "gate:secrets"])
    assert any("cannot be mixed" in p for p in errors_of(repo))


def test_index_carries_the_field_and_refuses_to_write_on_errors(repo, capsys):
    write_record(repo, ["gate:secrets"])
    assert main(["decisions", "index", "--write", "--repo", str(repo)]) == 0
    index = json.loads((repo / ".apipe" / "decisions.json").read_text(encoding="utf-8"))
    assert index["decisions"]["rec"]["enforced_by"] == ["gate:secrets"]
    write_record(repo, ["gate:nope"], key="bad")
    assert main(["decisions", "index", "--write", "--repo", str(repo)]) == 1
    assert "bad" in capsys.readouterr().err


def test_list_and_get_show_the_field(repo, capsys):
    write_record(repo, ["gate:secrets"])
    assert main(["decisions", "list", "--repo", str(repo)]) == 0
    assert "gate:secrets" in capsys.readouterr().out
    assert main(["decisions", "get", "rec", "--repo", str(repo)]) == 0
    assert "enforced_by: gate:secrets" in capsys.readouterr().out
    assert main(["decisions", "get", "rec", "--json", "--repo", str(repo)]) == 0
    assert json.loads(capsys.readouterr().out)["enforced_by"] == ["gate:secrets"]


def test_set_writes_enforced_by(repo):
    code = main([
        "decisions", "set", "new-one", "--status", "accepted", "--scope", "src/*",
        "--decided-by", "janne", "--decision", "x", "--enforced-by", "gate:secrets",
        "--repo", str(repo),
    ])
    assert code == 0
    assert errors_of(repo) == []


def test_doctor_reports_accepted_decision_without_the_field(tmp_path):
    from agentic_pipeline.install_claude import _decision_enforcer_findings

    (tmp_path / ".apipe").mkdir()
    index = {"decisions": {
        "old": {"status": "accepted"},
        "ok": {"status": "accepted", "enforced_by": ["gate:secrets"]},
        "idea": {"status": "proposed"},
    }}
    (tmp_path / ".apipe" / "decisions.json").write_text(json.dumps(index), encoding="utf-8")
    findings = _decision_enforcer_findings(tmp_path)
    assert len(findings) == 1 and "'old'" in findings[0]


def test_repo_records_all_name_a_real_enforcer_and_the_index_is_fresh():
    records, errors = enforcers.load_checked(ROOT)
    assert errors == []
    assert all(r.enforced_by for r in records if r.status == "accepted")
    assert (ROOT / dec.INDEX_REL).read_text(encoding="utf-8") == dec.index_text(ROOT)


def test_this_repo_has_the_lint_and_contract_forms_available():
    known = enforcers.load_known(ROOT)
    assert enforcers.check_enforcer("lint:ruff:S604", known) is None
    assert enforcers.check_enforcer("contract:no-shell-true", known) is None


def test_real_tree_copy_with_an_accepted_record_missing_the_field_fails(tmp_path):
    import re
    import shutil

    shutil.copytree(ROOT / "docs" / "decisions", tmp_path / "docs" / "decisions")
    for name in ("pyproject.toml",):
        shutil.copy(ROOT / name, tmp_path / name)
    shutil.copytree(ROOT / ".apipe", tmp_path / ".apipe", ignore=shutil.ignore_patterns("artifacts", "scratch", "tickets"))
    shutil.copytree(ROOT / "tests", tmp_path / "tests", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "src", tmp_path / "src", ignore=shutil.ignore_patterns("__pycache__"))
    assert enforcers.load_checked(tmp_path)[1] == []
    victim = tmp_path / "docs" / "decisions" / "deterministic-ci-waits.md"
    text = victim.read_text(encoding="utf-8")
    stripped = re.sub(r"(?m)^enforced_by:\n(?:[ \t]+-.*\n)+", "", text)
    assert stripped != text
    victim.write_text(stripped, encoding="utf-8")
    errors = enforcers.load_checked(tmp_path)[1]
    assert any("deterministic-ci-waits" in p and "no enforced_by" in p for p in errors), errors
