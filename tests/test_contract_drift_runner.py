"""contract-drift runner: spec existence, gen failure, drift detection (spec §4).

Acceptance: "contract_drift drift detection on a fixture".
"""

import json
from pathlib import Path

from hermes_pipeline.runner import run_checks

CLEAN_DIFF = "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,2 @@\n+def real():\n+    return 1\n"


def make_repo(tmp_path, manifest_text, files=None):
    d = tmp_path / ".hermes"
    d.mkdir(exist_ok=True)
    (d / "pipeline.yaml").write_text(manifest_text)
    for rel, content in (files or {}).items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return tmp_path


CD_MANIFEST = (
    "version: 1\n"
    "gates:\n"
    "  contract_drift:\n"
    '    spec: "openapi/openapi.yaml"\n'
    '    gen_cmd: "cp openapi/openapi.yaml src/generated_client.py"\n'
    '    check_cmd: "git diff --exit-code -- src/generated_client.py"\n'
)


def _git_init(repo):
    import subprocess

    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "t@example.com"], cwd=repo, check=True
    )
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "init", "--no-verify"], cwd=repo, check=True
    )


class TestContractDriftRunner:
    def test_no_drift_passes(self, tmp_path):
        repo = make_repo(
            tmp_path,
            CD_MANIFEST,
            {"openapi/openapi.yaml": "openapi: 3\n", "src/generated_client.py": "openapi: 3\n"},
        )
        _git_init(repo)
        code = run_checks(repo, diff=CLEAN_DIFF, only=["contract-drift"])
        assert code == 0
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        gate = data["gates"][0]
        assert gate["status"] == "PASS", gate

    def test_drift_detected_on_fixture(self, tmp_path):
        """gen_cmd regenerates a client that differs from the committed one."""
        repo = make_repo(
            tmp_path,
            CD_MANIFEST,
            {"openapi/openapi.yaml": "openapi: 3\n", "src/generated_client.py": "STALE\n"},
        )
        _git_init(repo)
        code = run_checks(repo, diff=CLEAN_DIFF, only=["contract-drift"])
        assert code == 1
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        gate = data["gates"][0]
        assert gate["status"] == "FAIL"
        assert any("contract drift" in v for v in gate["violations"])

    def test_missing_spec_fails_gate(self, tmp_path):
        """Spec §4 step 1: assert the committed spec exists BEFORE generating."""
        repo = make_repo(tmp_path, CD_MANIFEST, {"src/generated_client.py": "x\n"})
        _git_init(repo)
        code = run_checks(repo, diff=CLEAN_DIFF, only=["contract-drift"])
        assert code == 1
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        gate = data["gates"][0]
        assert gate["status"] == "FAIL"
        assert any("spec" in v.lower() for v in gate["violations"])

    def test_gen_cmd_failure_fails_gate(self, tmp_path):
        """Spec §4 step 2: a failed gen_cmd must fail the gate, not silently
        pass check_cmd on an unchanged tree."""
        repo = make_repo(
            tmp_path,
            CD_MANIFEST.replace(
                'gen_cmd: "cp openapi/openapi.yaml src/generated_client.py"',
                'gen_cmd: "exit 3"',
            ),
            {"openapi/openapi.yaml": "openapi: 3\n", "src/generated_client.py": "openapi: 3\n"},
        )
        _git_init(repo)
        code = run_checks(repo, diff=CLEAN_DIFF, only=["contract-drift"])
        assert code == 1
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        gate = data["gates"][0]
        assert gate["status"] == "FAIL"
        assert any("gen_cmd" in v or "generation" in v for v in gate["violations"])

    def test_fail_hint_embedded_in_drift_message(self, tmp_path):
        repo = make_repo(
            tmp_path,
            CD_MANIFEST.replace(
                "check_cmd",
                'fail_hint: "run the generator and commit"\n    check_cmd',
            ).replace(
                'gen_cmd: "cp openapi/openapi.yaml src/generated_client.py"',
                'gen_cmd: "sed s/3/4/ openapi/openapi.yaml > src/generated_client.py"',
            ),
            {"openapi/openapi.yaml": "openapi: 3\n", "src/generated_client.py": "openapi: 3\n"},
        )
        _git_init(repo)
        run_checks(repo, diff=CLEAN_DIFF, only=["contract-drift"])
        data = json.loads((repo / ".hermes/artifacts/last-check.json").read_text())
        gate = data["gates"][0]
        assert any("run the generator and commit" in v for v in gate["violations"])
