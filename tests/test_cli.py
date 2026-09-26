"""cli: hpipe entrypoint — check / ci-template / init, exit codes 0/1/2."""

from hermes_pipeline.cli import main

CLEAN_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n"
    "+def real():\n+    return 1\n"
)
TODO_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n"
    "+# TODO finish this\n+return 1\n"
)
PR_BODY = "## Requirements\nmust pass\n\n## Acceptance\nproven\n"
# A new file whose only content is the enumerated git-ref literal. Card
# t_3b542ea9: exempt, with a note a reader must be able to see.
EXEMPTED_REF_DIFF = (
    "diff --git a/src/probe.py b/src/probe.py\n"
    "--- a/src/probe.py\n+++ b/src/probe.py\n@@ -0,0 +1 @@\n"
    '+TARGET = "refs/remotes/origin/HEAD"\n'
)
# A pragma-allowed hit, carrying the reference the gate requires.
PRAGMA_DIFF = (
    "diff --git a/src/probe.py b/src/probe.py\n"
    "--- a/src/probe.py\n+++ b/src/probe.py\n@@ -0,0 +1 @@\n"
    "+token = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaa'  # g0:allow:secrets t_123\n"
)


def _write(repo, name, text):
    p = repo / name
    p.write_text(text)
    return p


class TestCheck:
    def test_check_pass_exit_0(self, tmp_path):
        diff = _write(tmp_path, "d.patch", CLEAN_DIFF)
        body = _write(tmp_path, "body.md", PR_BODY)
        code = main(["check", "--repo", str(tmp_path), "--diff", str(diff),
                     "--pr-body", str(body)])
        assert code == 0
        assert (tmp_path / ".hermes" / "artifacts" / "last-check.json").exists()

    def test_check_violation_exit_1(self, tmp_path):
        diff = _write(tmp_path, "d.patch", TODO_DIFF)
        assert main(["check", "--repo", str(tmp_path), "--diff", str(diff)]) == 1

    def test_check_bad_manifest_exit_2(self, tmp_path):
        d = tmp_path / ".hermes"
        d.mkdir()
        (d / "pipeline.yaml").write_text("version: 9\n")
        diff = _write(tmp_path, "d.patch", CLEAN_DIFF)
        assert main(["check", "--repo", str(tmp_path), "--diff", str(diff)]) == 2

    def test_check_gate_subset_runs_only_named(self, tmp_path, capsys):
        diff = _write(tmp_path, "d.patch", TODO_DIFF)  # g0 would fail
        body = _write(tmp_path, "body.md", PR_BODY)
        code = main(["check", "--repo", str(tmp_path), "--diff", str(diff),
                     "--pr-body", str(body), "pr-checklist"])
        assert code == 0  # g0-laziness never ran, so TODO not fatal
        out = capsys.readouterr().out
        assert "g0-laziness" not in out
        assert "pr-checklist" in out


class TestNotesReachTheUser:
    """D-ENT.3: an exemption a reader cannot see is the failure mode.

    The notes were recorded in the artifact only. `.hermes/artifacts/` is
    gitignored, the generated workflow never uploads it, and the vendored
    runner CI actually executes printed nothing at all — so on a CI log the
    exemption was indistinguishable from the rule never having fired. These
    assert the STDOUT a reader or CI actually gets, not the in-memory list.
    """

    def test_exemption_note_is_printed_on_stdout(self, tmp_path, capsys):
        diff = _write(tmp_path, "d.patch", EXEMPTED_REF_DIFF)
        assert main(["check", "--repo", str(tmp_path), "--diff", str(diff)]) == 0
        out = capsys.readouterr().out
        assert "PASS: secrets" in out
        assert "refs/remotes/origin/HEAD" in out, (
            "the exemption reached the artifact but not stdout, so a CI log "
            "cannot distinguish 'the gate looked and decided' from 'the rule "
            "never fired' (card t_3b542ea9 D-ENT.3)"
        )

    def test_pragma_note_is_printed_on_stdout(self, tmp_path, capsys):
        """The pre-existing `g0:allow:secrets` note has the same invisibility."""
        diff = _write(tmp_path, "d.patch", PRAGMA_DIFF)
        assert main(["check", "--repo", str(tmp_path), "--diff", str(diff)]) == 0
        out = capsys.readouterr().out
        assert "allowed" in out and "secrets" in out


class TestCITemplate:
    def test_ci_template_writes_workflow_and_prints_path(self, tmp_path, capsys):
        d = tmp_path / ".hermes"
        d.mkdir()
        (d / "pipeline.yaml").write_text("version: 1\nstacks: [python]\n")
        code = main(["ci-template", "--repo", str(tmp_path)])
        assert code == 0
        wf = tmp_path / ".github" / "workflows" / "pipeline.yml"
        assert wf.exists()
        assert "jobs:" in wf.read_text()
        assert "pipeline.yml" in capsys.readouterr().out


class TestInit:
    def test_init_emits_proposed_manifest_and_template(self, tmp_path, capsys):
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "x"\ndependencies = ["pytest>=8"]\n'
        )
        code = main(["init", "--repo", str(tmp_path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "unit: pytest -q" in out
        assert (tmp_path / ".hermes" / "pipeline.yaml.proposed").exists()
        assert (tmp_path / ".github" / "pull_request_template.md").exists()
        # PROPOSES for a human to commit — never writes the real manifest
        assert not (tmp_path / ".hermes" / "pipeline.yaml").exists()
