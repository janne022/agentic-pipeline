"""doc-claims gate: cited-id + md-table, ported from the claim-integrity skill.

Every citation literal in this file is assembled at runtime. A test that spells a
citation literally is itself a citation as far as the gate is concerned, so
exempting the test file from its own scan is not an option — the fixture has to
build the probe string.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest

from hermes_pipeline import docclaims
from hermes_pipeline.cli import main as hpipe
from hermes_pipeline.manifest import LADDER_ORDER, ManifestError, load_validate, plan_gates
from hermes_pipeline.runner import run_checks

ROOT = Path(__file__).resolve().parents[1]
CLEAN_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n"
    "+def real():\n+    return 1\n"
)
PR_BODY = "## Requirements\nx\n\n## Acceptance\ny\n"

BS = chr(92)
ESCAPED_PIPE = BS + "|"       # one backslash then a pipe: NOT a cell boundary
REPAIRED_PIPE = BS + BS + "|"  # a repair that doubled the backslash: a boundary
LOOKAROUND = r"(?<![A-Za-z0-9])D[0-9]+(?![A-Za-z0-9])"


def dec_id(number: int) -> str:
    """A decision key, built at runtime — never spelled literally here."""
    return "D" + str(number)


def write(repo, rel: str, text: str) -> Path:
    path = Path(repo) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def register_text(*numbers: int) -> str:
    rows = "\n".join(f"| {dec_id(n)} | decision {n} |" for n in numbers)
    return "# Decisions\n\n| id | decision |\n| --- | --- |\n" + rows + "\n"


def manifest_text(*, registers=("docs/decisions.md",), markdown=("**/*.md",), id_pattern=None):
    """`registers=None` omits the key entirely (the table check alone)."""
    lines = ["version: 1", "doc_claims:"]
    if registers is not None:
        lines.append("  citation_registers: [" + ", ".join(f'"{r}"' for r in registers) + "]")
    lines.append("  markdown: [" + ", ".join(f'"{m}"' for m in markdown) + "]")
    if id_pattern is not None:
        lines.append(f'  id_pattern: "{id_pattern}"')
    return "\n".join(lines) + "\n"


def make_repo(tmp_path, *, registers=(1, 17), manifest=None, docs=None,
              write_manifest=True, id_pattern=None):
    if write_manifest:
        write(
            tmp_path,
            ".hermes/pipeline.yaml",
            manifest or manifest_text(id_pattern=id_pattern),
        )
    write(tmp_path, "docs/decisions.md", register_text(*registers))
    for rel, text in (docs or {}).items():
        write(tmp_path, rel, text)
    return tmp_path


def check(tmp_path, *gates):
    diff = write(tmp_path, "d.patch", CLEAN_DIFF)
    return hpipe(["check", "--repo", str(tmp_path), "--diff", str(diff), *gates])


def artifact(tmp_path):
    return json.loads(
        (Path(tmp_path) / ".hermes" / "artifacts" / "last-check.json").read_text()
    )


class TestEscapedPipe:
    """The md-table rule, on the case the procedure documents.

    The reference counts a backslash-pipe as ONE cell (a naive split on `|`
    would read the same row as 3), so the flagged row is one whose cell count
    actually disagrees with its header — which is what a repair that doubles
    the backslash produces in the file.
    """

    def test_a_row_with_a_repaired_pipe_is_flagged(self, tmp_path):
        table = (
            "| id | note |\n"
            "| --- | --- |\n"
            "| a | b |\n"
            f"| c | d {REPAIRED_PIPE} e |\n"
        )
        make_repo(tmp_path, docs={"docs/table.md": table},
                  manifest=manifest_text(registers=(), markdown=("docs/table.md",)))
        findings = docclaims.check_md_tables(tmp_path, "docs/table.md")
        assert len(findings) == 1
        assert findings[0].rule == "md-table"
        assert findings[0].line == 4
        assert findings[0].format().startswith("GATE:md-table:docs/table.md:4: ")

    def test_a_single_escaped_pipe_is_one_cell_not_a_column(self):
        # The false positive the reference exists to avoid: `\|` shifts nothing.
        assert docclaims.count_cells("| a | b |") == 2
        assert docclaims.count_cells(f"| a | b {ESCAPED_PIPE} c |") == 2
        assert docclaims.count_cells(f"| a | b {REPAIRED_PIPE} c |") == 3
        assert docclaims.count_cells("| a | b |") == 2


class TestCitedIds:
    def test_citation_to_a_defined_decision_passes(self, tmp_path):
        make_repo(
            tmp_path,
            docs={"README.md": f"# Readme\n\nSee {dec_id(17)} for the settled choice.\n"},
        )
        assert check(tmp_path, "doc-claims") == 0
        gate = artifact(tmp_path)["gates"][0]
        assert gate["name"] == "doc-claims" and gate["status"] == "PASS"
        assert gate["violations"] == []

    def test_citation_to_an_undefined_decision_fails_with_both_id_sets(self, tmp_path):
        make_repo(
            tmp_path,
            docs={"README.md": f"# Readme\n\nSee {dec_id(17)} and {dec_id(18)}.\n"},
        )
        assert check(tmp_path, "doc-claims") == 1
        violations = artifact(tmp_path)["gates"][0]["violations"]
        assert len(violations) == 1
        line = violations[0]
        assert line.startswith(f"GATE:cited-id:README.md:3: ")
        assert dec_id(18) in line  # undefined
        assert dec_id(17) in line and dec_id(1) in line  # defined

    def test_lookarounds_catch_a_citation_glued_to_an_identifier(self, tmp_path):
        # `\b` is blind to an underscore (a word character), so it skips a
        # citation glued to an identifier; lookarounds are the documented form.
        glued = [f"See prior_{dec_id(18)}.", f"See {dec_id(18)}_plan."]
        make_repo(
            tmp_path,
            id_pattern=LOOKAROUND,
            docs={"README.md": "# Readme\n\n" + "\n".join(glued) + "\n"},
        )
        assert check(tmp_path, "doc-claims") == 1
        violations = artifact(tmp_path)["gates"][0]["violations"]
        assert len(violations) == 2, violations
        assert [v.split(":")[3] for v in violations] == ["3", "4"]
        # The bug the lookarounds avoid, measured on the same lines:
        word_boundary = re.compile("\\b" + docclaims.DEFAULT_ID_PATTERN + "\\b")
        assert word_boundary.search(glued[0]) is None
        assert word_boundary.search(glued[1]) is None


class TestAntiVacuity:
    def test_a_grammar_that_matches_nothing_fails_loudly(self, tmp_path):
        """A pattern that reads nothing out of the register must not report clean."""
        make_repo(tmp_path, id_pattern="X[0-9]{1,2}")
        assert check(tmp_path, "doc-claims") == 1
        violations = artifact(tmp_path)["gates"][0]["violations"]
        assert len(violations) == 1
        assert violations[0].startswith("GATE:cited-id:docs/decisions.md:0: ")
        assert "matched no identifier" in violations[0]

    def test_extending_the_register_resolves_a_dangling_citation(self, tmp_path):
        make_repo(
            tmp_path,
            registers=(1, 17),
            docs={"README.md": f"# Readme\n\nSee {dec_id(18)}.\n"},
        )
        assert check(tmp_path, "doc-claims") == 1  # D18 undefined
        write(tmp_path, "docs/decisions.md", register_text(1, 17, 18))
        assert check(tmp_path, "doc-claims") == 0  # the same citation now resolves

    def test_the_scan_finds_a_citation_that_is_there(self, tmp_path):
        """The control for the two attacks above: a real citation is SEEN.

        If the scan found nothing, the undefined-citation test would pass for
        the wrong reason — the vacuity this class exists to rule out.
        """
        make_repo(
            tmp_path,
            docs={"README.md": f"# Readme\n\nSee {dec_id(17)} and {dec_id(18)}.\n"},
        )
        text = (tmp_path / "README.md").read_text()
        pattern = re.compile(docclaims.DEFAULT_ID_PATTERN)
        found = docclaims.ids_from(text, pattern)
        assert found == {dec_id(17), dec_id(18)}  # 2 found, not 0
        result = docclaims.run(tmp_path, _spec())
        assert [f.rule for f in result.violations] == ["cited-id"]  # only D18 dangles
        assert dec_id(18) in result.violations[0].evidence

    def test_a_repo_with_no_manifest_never_mentions_doc_claims(self, tmp_path):
        code = run_checks(tmp_path, diff=CLEAN_DIFF, pr_body=PR_BODY)
        assert code == 0
        data = artifact(tmp_path)
        names = [g["name"] for g in data["gates"]]
        assert names == [
            "g0-laziness", "secrets", "db-guard", "pr-checklist", "supply-chain",
            "decision-citation",
        ]
        assert "doc-claims" not in json.dumps(data)
        assert [g["name"] for g in plan_gates(load_validate(tmp_path / "nope"))] == names


class _Spec:
    citation_registers = ["docs/decisions.md"]
    markdown = ["**/*.md"]
    id_pattern = docclaims.DEFAULT_ID_PATTERN


def _spec():
    return _Spec()


class TestManifestSpec:
    def test_all_three_fields_default(self, tmp_path):
        write(tmp_path, ".hermes/pipeline.yaml", "version: 1\ndoc_claims: {}\n")
        spec = load_validate(tmp_path / ".hermes/pipeline.yaml").doc_claims
        assert spec.citation_registers == []
        assert spec.markdown == [docclaims.DEFAULT_MARKDOWN[0]]
        assert spec.id_pattern == docclaims.DEFAULT_ID_PATTERN

    def test_only_markdown_runs_the_table_check_alone(self, tmp_path):
        make_repo(tmp_path, manifest=manifest_text(registers=None, markdown=("docs/x.md",)))
        write(
            tmp_path,
            "docs/x.md",
            f"| a | b |\n| --- | --- |\n| c | d {REPAIRED_PIPE} e |\n",
        )
        assert check(tmp_path, "doc-claims") == 1
        line = artifact(tmp_path)["gates"][0]["violations"][0]
        assert line.startswith("GATE:md-table:docs/x.md:3: ")

    def test_empty_citation_registers_is_a_config_error(self, tmp_path):
        write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\ndoc_claims: { citation_registers: [] }\n",
        )
        with pytest.raises(ManifestError) as ei:
            load_validate(tmp_path / ".hermes" / "pipeline.yaml")
        assert any("citation_registers" in e for e in ei.value.errors)
        assert check(tmp_path, "doc-claims") == 2

    def test_the_config_error_names_the_field_on_stderr(self, tmp_path, capsys):
        write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\ndoc_claims: { citation_registers: [] }\n",
        )
        assert check(tmp_path, "doc-claims") == 2
        err = capsys.readouterr().err
        assert "config error:" in err and "citation_registers" in err

    def test_doc_claims_absent_from_the_plan_unless_declared(self, tmp_path):
        assert "doc-claims" not in [
            g["name"] for g in plan_gates(load_validate(tmp_path / "none"))
        ]
        write(tmp_path, ".hermes/pipeline.yaml", manifest_text(registers=None))
        plan = {g["name"]: g for g in plan_gates(load_validate(tmp_path / ".hermes/pipeline.yaml"))}
        assert plan["doc-claims"]["kind"] == "declared"


class TestLadderAndReadmeAgree:
    def test_doc_claims_sits_after_supply_chain_and_before_lint(self):
        names = [name for name, _ in LADDER_ORDER]
        assert names.index("supply-chain") < names.index("doc-claims")
        assert names.index("doc-claims") < names.index("lint")
        kinds = dict(LADDER_ORDER)
        assert kinds["doc-claims"] == "declared"

    def test_readme_ladder_paragraph_matches_ladder_order(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        section = readme.split("## Gate ladder (C3)", 1)[1].strip()
        paragraph = section.split("\n\n", 1)[0]
        listed = re.findall(r"`([a-z0-9-]+)`", paragraph)
        assert listed == [name for name, _ in LADDER_ORDER], paragraph


class TestVendoring:
    def test_docclaims_is_vendored_byte_identical(self, tmp_path):
        from hermes_pipeline.init import VENDORED_MODULES, vendor_pipeline

        assert "docclaims.py" in VENDORED_MODULES
        source = ROOT / "src" / "hermes_pipeline" / "docclaims.py"
        committed = ROOT / ".hermes" / "pipeline" / "docclaims.py"
        assert committed.read_bytes() == source.read_bytes()
        vendor_pipeline(tmp_path / "fresh")
        assert (tmp_path / "fresh" / ".hermes" / "pipeline" / "docclaims.py").read_bytes() \
            == source.read_bytes()

    def test_no_new_runtime_dependency(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        assert project["project"]["dependencies"] == [
            "duckdb==1.4.4",
            "pyyaml==6.0.3",
            "tree-sitter==0.25.2",
            "tree-sitter-python==0.25.0",
            "tree-sitter-typescript==0.23.2",
        ]
