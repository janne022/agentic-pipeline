"""runner: hpipe check — ladder order, statuses, artifact, exit codes."""

import json
import os

from hermes_pipeline.runner import run_checks


def make_repo(tmp_path, manifest_text=None, pr_body=None):
    if manifest_text is not None:
        d = tmp_path / ".hermes"
        d.mkdir(exist_ok=True)
        (d / "pipeline.yaml").write_text(manifest_text)
    return tmp_path


CLEAN_DIFF = "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n+def real():\n+    return 1\n"


class TestRunChecks:
    def test_no_manifest_all_generic_pass_exit_0(self, tmp_path):
        repo = make_repo(tmp_path)
        code = run_checks(repo, diff=CLEAN_DIFF, pr_body="## Requirements\nx\n\n## Acceptance\ny\n")
        assert code == 0
        artifact = repo / ".hermes" / "artifacts" / "last-check.json"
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
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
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
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["secrets"]["status"] != "SKIP"

    def test_declared_gate_runs_command(self, tmp_path):
        repo = make_repo(
            tmp_path, 'version: 1\ngates:\n  unit: { cmd: "true" }\n'
        )
        code = run_checks(repo, diff=CLEAN_DIFF)
        assert code == 0
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["unit"]["status"] == "PASS"

    def test_declared_gate_failure_exit_1(self, tmp_path):
        repo = make_repo(
            tmp_path, 'version: 1\ngates:\n  unit: { cmd: "false" }\n'
        )
        code = run_checks(repo, diff=CLEAN_DIFF)
        assert code == 1
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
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
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        assert [g["name"] for g in data["gates"]] == ["secrets"]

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
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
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
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["supply-chain"]["status"] == "SKIP"

    def test_pr_checklist_skips_outside_pr(self, tmp_path):
        repo = make_repo(tmp_path)
        code = run_checks(repo, diff=CLEAN_DIFF, pr_body=None)
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        by_name = {g["name"]: g for g in data["gates"]}
        assert by_name["pr-checklist"]["status"] == "SKIP"
