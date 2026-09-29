"""D1.5 enforcement: a change under an accepted record's scope must cite its key.

Driven through the real ladder (`hpipe check`), the way CI runs it. The gate
passes on a repo with zero records, fails on an uncited change under an
accepted scope, passes once the key is cited, and never accepts a `proposed`
record as the citation.
"""

from __future__ import annotations

import json

import pytest

from hermes_pipeline.cli import main

PR_BODY = "## Requirements\nr\n\n## Acceptance\na\n\n## Decisions\n\n{decisions}\n"


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / ".hermes").mkdir(parents=True)
    (r / "src").mkdir()
    (r / "src/app.py").write_text("x = 1\n")
    return r


def set_record(repo, key, **kwargs):
    args = [
        "decisions", "set", key,
        "--status", kwargs.pop("status", "accepted"),
        "--scope", kwargs.pop("scope", "src"),
        "--decided-by", "janne",
        "--decision", kwargs.pop("decision", "One directory per use-case."),
        "--why", "w", "--rejected-because", "r", "--revisit-when", "Never",
        "--repo", str(repo),
    ]
    for flag, value in kwargs.items():
        args += [f"--{flag.replace('_', '-')}", value]
    return main(args)


def diff_for(path, added):
    body = "".join(f"+{line}\n" for line in added)
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n+++ b/{path}\n@@ -0,0 +1,{len(added)} @@\n{body}"
    )


def write_inputs(repo, diff_text, pr_body):
    (repo / "d.patch").write_text(diff_text, encoding="utf-8")
    (repo / "body.md").write_text(pr_body, encoding="utf-8")


def gate_status(repo):
    artifact = json.loads(
        (repo / ".hermes" / "artifacts" / "last-check.json").read_text()
    )
    return {g["name"]: g for g in artifact["gates"]}


def run_check(repo, diff_text, pr_body):
    write_inputs(repo, diff_text, pr_body)
    code = main([
        "check", "--repo", str(repo), "--diff", str(repo / "d.patch"),
        "--pr-body", str(repo / "body.md"), "decision-citation",
    ])
    return code, gate_status(repo)["decision-citation"]


CLEAN = diff_for("src/app.py", ["def parse():", "    return 1"])


class TestZeroRecords:
    def test_gate_passes_on_a_repo_with_zero_decision_records(self, repo, capsys):
        code, gate = run_check(repo, CLEAN, PR_BODY.format(decisions="none"))
        assert code == 0, gate
        assert gate["status"] == "PASS"
        assert gate["violations"] == []

    def test_gate_passes_on_a_repo_with_no_decisions_index_at_all(self, tmp_path, capsys):
        bare = tmp_path / "bare"
        bare.mkdir()
        code, gate = run_check(bare, CLEAN, PR_BODY.format(decisions="none"))
        assert code == 0, gate
        assert gate["status"] == "PASS"


class TestUncitedChange:
    def test_change_under_an_accepted_scope_without_a_citation_fails(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src")
        capsys.readouterr()
        code, gate = run_check(repo, CLEAN, PR_BODY.format(decisions="none"))
        assert code == 1
        assert gate["status"] == "FAIL"
        joined = "\n".join(gate["violations"])
        assert "architecture-style" in joined
        assert "GATE:decision-citation:" in joined

    def test_the_same_change_with_the_key_cited_passes(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src")
        capsys.readouterr()
        body = PR_BODY.format(decisions="- `architecture-style` — cited")
        code, gate = run_check(repo, CLEAN, body)
        assert code == 0, gate
        assert gate["status"] == "PASS"

    def test_citing_a_different_key_does_not_satisfy_it(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src")
        set_record(repo, "other-decision", scope="docs")
        capsys.readouterr()
        body = PR_BODY.format(decisions="- `other-decision`")
        code, gate = run_check(repo, CLEAN, body)
        assert code == 1
        assert "architecture-style" in "\n".join(gate["violations"])

    def test_a_change_outside_every_scope_needs_no_citation(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src")
        capsys.readouterr()
        outside = diff_for("tools/lint.py", ["def lint():", "    return 1"])
        code, gate = run_check(repo, outside, PR_BODY.format(decisions="none"))
        assert code == 0, gate

    def test_a_proposed_record_does_not_satisfy_the_gate(self, repo, capsys):
        """Card scenario: an accepted record governs the scope and the PR cites
        the PROPOSED one instead. That must still fail."""
        set_record(repo, "architecture-style", scope="src", status="accepted")
        set_record(repo, "web-rewrite", scope="src", status="proposed")
        capsys.readouterr()
        body = PR_BODY.format(decisions="- `web-rewrite`")
        code, gate = run_check(repo, CLEAN, body)
        assert code == 1
        joined = "\n".join(gate["violations"])
        assert "architecture-style" in joined
        assert "web-rewrite" not in joined

    def test_a_rejected_record_does_not_satisfy_the_gate(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src", status="accepted")
        set_record(repo, "discarded-idea", scope="src", status="rejected")
        capsys.readouterr()
        body = PR_BODY.format(decisions="- `discarded-idea`")
        code, gate = run_check(repo, CLEAN, body)
        assert code == 1
        assert "architecture-style" in "\n".join(gate["violations"])

    def test_a_lone_proposed_record_governs_nothing(self, repo, capsys):
        """A repo whose only record is `proposed` has nothing to cite, so the
        gate is a pass — the same day-one state as a repo with no records."""
        set_record(repo, "web-rewrite", scope="src", status="proposed")
        capsys.readouterr()
        code, gate = run_check(repo, CLEAN, PR_BODY.format(decisions="none"))
        assert code == 0, gate
        assert gate["status"] == "PASS"

    def test_a_superseded_record_does_not_satisfy_the_gate(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src", status="accepted")
        set_record(repo, "architecture-style-v2", scope="src", status="accepted",
                   supersedes="architecture-style")
        capsys.readouterr()
        body = PR_BODY.format(decisions="- `architecture-style`")
        code, gate = run_check(repo, CLEAN, body)
        assert code == 1
        assert "architecture-style-v2" in "\n".join(gate["violations"])

    def test_citing_the_current_key_satisfies_a_superseded_record(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src", status="accepted")
        set_record(repo, "architecture-style-v2", scope="src", status="accepted",
                   supersedes="architecture-style")
        capsys.readouterr()
        body = PR_BODY.format(decisions="- `architecture-style-v2`")
        code, gate = run_check(repo, CLEAN, body)
        assert code == 0, gate

    def test_the_gate_ignores_a_malformed_record_rather_than_failing_closed(
        self, repo, capsys
    ):
        """A broken record is `decisions check`'s job; the ladder must not
        double-report it as a citation failure."""
        broken = repo / "docs/decisions/broken.md"
        broken.parent.mkdir(parents=True)
        broken.write_text("---\nstatus: accepted\n---\n\n## Decision\nx\n")
        code, gate = run_check(repo, CLEAN, PR_BODY.format(decisions="none"))
        assert code == 0, gate
        assert gate["status"] == "PASS"

    def test_repo_wide_scope_covers_any_path(self, repo, capsys):
        set_record(repo, "architecture-style", scope="*")
        capsys.readouterr()
        outside = diff_for("tools/lint.py", ["def lint():", "    return 1"])
        code, gate = run_check(repo, outside, PR_BODY.format(decisions="none"))
        assert code == 1
        assert "architecture-style" in "\n".join(gate["violations"])

    def test_a_glob_scope_matches_by_prefix(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src/*")
        capsys.readouterr()
        code, gate = run_check(repo, CLEAN, PR_BODY.format(decisions="none"))
        assert code == 1
        assert "architecture-style" in "\n".join(gate["violations"])

    def test_a_glob_scope_that_does_not_match_leaves_the_file_alone(self, repo, capsys):
        set_record(repo, "web-decision", scope="services/web/*")
        capsys.readouterr()
        code, gate = run_check(repo, CLEAN, PR_BODY.format(decisions="none"))
        assert code == 0, gate

    def test_no_pr_body_leaves_the_gate_a_skip_not_a_failure(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src")
        capsys.readouterr()
        (repo / "d.patch").write_text(CLEAN, encoding="utf-8")
        code = main([
            "check", "--repo", str(repo), "--diff", str(repo / "d.patch"),
            "decision-citation",
        ])
        assert code == 0
        assert gate_status(repo)["decision-citation"]["status"] == "SKIP"


class TestOnlyABacktickedKeyIsACitation:
    """The documented form is a backticked key (`- `use-uv` — ...`, one per
    line). Anything less — the shipped template's own comment, a bare key
    name, or ordinary English that happens to contain a key's word — is not a
    citation, or the gate passes for an author who never cited anything."""

    def test_the_untouched_pr_template_does_not_satisfy_the_gate(self, repo, capsys):
        from hermes_pipeline.init import write_pr_template

        set_record(repo, "record", scope="src")
        capsys.readouterr()
        template = write_pr_template(repo).read_text()
        code, gate = run_check(repo, CLEAN, template)
        assert code == 1, gate
        assert "record" in "\n".join(gate["violations"])

    def test_prose_in_the_decisions_block_does_not_satisfy_the_gate(self, repo, capsys):
        set_record(repo, "record", scope="src")
        set_record(repo, "scope", scope="src")
        capsys.readouterr()
        prose = (
            "No key cited here. This change is not a decision record, and the "
            "scope of the gate is unchanged; I checked the accepted decisions "
            "list and none apply."
        )
        code, gate = run_check(repo, CLEAN, PR_BODY.format(decisions=prose))
        assert code == 1, gate
        joined = "\n".join(gate["violations"])
        assert "record" in joined
        assert "scope" in joined

    def test_a_bare_key_name_without_backticks_is_not_a_citation(self, repo, capsys):
        set_record(repo, "architecture-style", scope="src")
        capsys.readouterr()
        code, gate = run_check(
            repo, CLEAN, PR_BODY.format(decisions="architecture-style")
        )
        assert code == 1, gate
        assert "architecture-style" in "\n".join(gate["violations"])
