"""runner: apipe check — ladder order, statuses, artifact, exit codes."""

import json
import os
import subprocess
import sys

import pytest

from agentic_pipeline.runner import run_checks


def make_repo(tmp_path, manifest_text=None, pr_body=None):
    if manifest_text is not None:
        d = tmp_path / ".apipe"
        d.mkdir(exist_ok=True)
        (d / "pipeline.yaml").write_text(manifest_text)
    return tmp_path


CLEAN_DIFF = "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n+def real():\n+    return 1\n"


class TestRunChecks:
    def test_no_manifest_all_generic_pass_exit_0(self, tmp_path):
        repo = make_repo(tmp_path)
        code = run_checks(repo, diff=CLEAN_DIFF, pr_body="## Requirements\nx\n\n## Acceptance\ny\n")
        assert code == 0
        artifact = repo / ".apipe" / "artifacts" / "last-check.json"
        assert artifact.exists()
        data = json.loads(artifact.read_text())
        assert data["exit_code"] == 0
        names = [g["name"] for g in data["gates"]]
        assert names == ["g0-laziness", "secrets", "db-guard", "pr-checklist",
                         "supply-chain", "decision-citation"]
        assert all(g["status"] in ("PASS", "SKIP", "WARN") for g in data["gates"])

    def test_g0_violation_fails_and_stops_before_secrets(self, tmp_path):
        repo = make_repo(tmp_path)
        bad_diff = (
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n"
            "+# TODO finish\n+return 1\n"
        )
        code = run_checks(repo, diff=bad_diff)
        assert code == 1
        data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["g0-laziness"]["status"] == "FAIL"
        assert by_name["secrets"]["status"] == "SKIP"  # stopped at first FAIL
        assert "GATE:g0:" in "\n".join(by_name["g0-laziness"]["violations"])

    def test_all_flag_continues_after_failure(self, tmp_path):
        repo = make_repo(tmp_path)
        bad_diff = (
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n"
            "+# TODO finish\n+return 1\n"
        )
        code = run_checks(repo, diff=bad_diff, all_gates=True)
        assert code == 1
        data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["secrets"]["status"] != "SKIP"

    def test_declared_gate_runs_command(self, tmp_path):
        repo = make_repo(
            tmp_path, 'version: 1\ngates:\n  unit: { cmd: "true" }\n'
        )
        code = run_checks(repo, diff=CLEAN_DIFF)
        assert code == 0
        data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["unit"]["status"] == "PASS"

    def test_declared_gate_failure_exit_1(self, tmp_path):
        repo = make_repo(
            tmp_path, 'version: 1\ngates:\n  unit: { cmd: "false" }\n'
        )
        code = run_checks(repo, diff=CLEAN_DIFF)
        assert code == 1
        data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["unit"]["status"] == "FAIL"

    def test_config_error_exit_2(self, tmp_path):
        repo = make_repo(tmp_path, "version: 1\ngates:\n  lints: { cmd: x }\n")
        code = run_checks(repo, diff=CLEAN_DIFF)
        assert code == 2

    def test_select_gates_subset(self, tmp_path):
        repo = make_repo(tmp_path)
        code = run_checks(repo, diff=CLEAN_DIFF, only=["secrets"])
        assert code == 0
        data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
        assert [g["name"] for g in data["gates"]] == ["secrets"]

    def test_a_gate_name_that_is_not_in_the_plan_is_a_config_error(self, tmp_path):
        """An `only=` name that matches nothing is exit 2, never exit 0.

        Measured before this test existed: `only=["secret-scan"]` (a typo, or
        a name that exists nowhere) filtered the plan to empty, and an empty
        plan is indistinguishable from a clean run — `gates: []`, exit 0, on a
        diff that contained a real `secrets` hit. A CI job whose name is not
        in the ladder therefore reported green having run nothing.

        Exit 2 is the config-error code the runner already uses for a manifest
        it cannot trust; a caller naming a gate that does not exist is that
        class of mistake, and it must not read as a pass.
        """
        repo = make_repo(tmp_path, 'version: 1\ngates:\n  unit: { cmd: "true" }\n')
        code = run_checks(repo, diff=CLEAN_DIFF, only=["secret-scan"])
        assert code == 2, (
            f"an unknown gate name exited {code}: an empty plan is a config "
            "error, not a clean run"
        )
        data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
        assert data["gates"] == []

    def test_a_known_gate_this_repo_did_not_declare_is_also_exit_2(self, tmp_path):
        """A name in the toolkit but absent from this manifest is the same error.

        `lint` is a real gate name that this manifest does not declare, so the
        plan has no `lint` entry to filter to. Reporting that as a pass would
        mean a CI job for `lint` went green on a repo that never configured it.
        """
        repo = make_repo(tmp_path, 'version: 1\ngates:\n  unit: { cmd: "true" }\n')
        code = run_checks(repo, diff=CLEAN_DIFF, only=["lint"])
        assert code == 2, (
            f"a known-but-undeclared gate name exited {code}: no gate ran, so "
            "it cannot be reported as a pass"
        )

    def test_a_subset_that_does_run_still_exits_its_own_verdict(self, tmp_path):
        """The guard must not turn a real selection into an error.

        Regression guard for the test above: `only=` filtering is how every
        generated CI job invokes the ladder, so a fix that rejected all
        subsets would break the workflow this card exists to wire up.
        """
        repo = make_repo(tmp_path, 'version: 1\ngates:\n  unit: { cmd: "true" }\n')
        assert run_checks(repo, diff=CLEAN_DIFF, only=["secrets"]) == 0
        assert run_checks(repo, diff=CLEAN_DIFF, only=["secrets", "unit"]) == 0
        assert run_checks(repo, diff=CLEAN_DIFF) == 0, "the full ladder still runs"

    def test_declared_gate_inherits_parent_env(self, tmp_path):
        """A tool on the parent PATH must be visible to declared-gate
        subprocesses: env={**os.environ, **gate.env} — the environment is
        inherited, never stripped (review finding 6)."""
        marker = "HBW_PARENT_ENV_PROBE_7f3a"
        script = tmp_path / "probe.sh"
        script.write_text('test "$HBW_PROBE" = "HBW_PARENT_ENV_PROBE_7f3a"\n')
        script.chmod(0o755)
        repo = make_repo(
            tmp_path,
            f'version: 1\ngates:\n  unit: {{ cmd: "{script}" }}\n',
        )
        code = run_checks(repo, diff=CLEAN_DIFF, env={"HBW_PROBE": marker})
        data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["unit"]["status"] == "PASS", by_name["unit"]
        assert code == 0

    def test_declared_gate_env_layering_replaces_value(self, tmp_path):
        """Manifest env wins over the inherited parent value for the same key."""
        script = tmp_path / "probe2.sh"
        script.write_text('test "$HBW_PROBE" = "from-manifest"\n')
        script.chmod(0o755)
        repo = make_repo(
            tmp_path,
            f'version: 1\ngates:\n  unit: {{ cmd: "{script}", env: {{HBW_PROBE: "from-manifest"}} }}\n',
        )
        code = run_checks(
            repo, diff=CLEAN_DIFF, env={"HBW_PROBE": "from-parent"}
        )
        assert code == 0

    def test_supply_chain_skips_without_lockfile(self, tmp_path):
        repo = make_repo(tmp_path)
        code = run_checks(repo, diff=CLEAN_DIFF)
        data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["supply-chain"]["status"] == "SKIP"

    def test_pr_checklist_skips_outside_pr(self, tmp_path):
        repo = make_repo(tmp_path)
        code = run_checks(repo, diff=CLEAN_DIFF, pr_body=None)
        data = json.loads((repo / ".apipe/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["pr-checklist"]["status"] == "SKIP"


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="0xE5 is a valid cp1252 byte only where the locale code page is cp1252; "
    "on Linux the runner decodes strictly as UTF-8 and raises UnicodeDecodeError",
)
def test_gate_command_printing_a_code_page_byte_gives_a_normal_result(tmp_path):
    """A gate tool may print 0xE5 (a lone byte in cp1252, invalid UTF-8) (#558).

    The runner must keep decoding with the locale code page: adding
    ``encoding="utf-8"`` to ``_run_gate`` makes this fail.
    """
    from agentic_pipeline.runner import _run_gate

    script = tmp_path / "emit_e5.py"
    script.write_text(
        "import sys\n"
        "sys.stdout.buffer.write(b'before ' + bytes([0xE5]) + b' after\\n')\n"
        "sys.stdout.buffer.flush()\n"
        "sys.exit(3)\n",
        encoding="ascii",
    )
    gate = {"name": "unit", "kind": "declared",
            "cmd": subprocess.list2cmdline([sys.executable, str(script)])}
    entry = _run_gate(gate, tmp_path, None, "", None)
    assert entry["status"] == "FAIL"
    detail = " ".join(str(v) for v in entry["violations"])
    # the detail is the tool's own output, so the script ran and its text came through
    assert "before" in detail and "after" in detail
