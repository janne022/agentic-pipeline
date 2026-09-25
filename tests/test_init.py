"""init: hpipe init — marker detection, PROPOSED manifest, vendoring, PR template."""

import json
import subprocess
import sys
from pathlib import Path

import yaml

from hermes_pipeline.init import (
    FRONTEND_UX_CHECKLIST,
    detect_markers,
    propose_manifest_yaml,
    vendor_pipeline,
)

PR_BODY = "## Requirements\nx\n\n## Acceptance\ny\n"


def _pyproject(extra="[project]\nname = 'x'\n"):
    return extra


class TestDetectMarkers:
    def test_pyproject_with_pytest_yields_unit_pytest_q(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "x"\ndependencies = ["pytest>=8"]\n'
        )
        m = detect_markers(tmp_path)
        assert m["unit"] == "pytest -q"

    def test_pyproject_without_pytest_yields_no_unit(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n')
        m = detect_markers(tmp_path)
        assert "unit" not in m

    def test_mypy_config_yields_typecheck(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "x"\n\n[tool.mypy]\nstrict = true\n'
        )
        (tmp_path / "src" / "pkg").mkdir(parents=True)
        (tmp_path / "src" / "pkg" / "__init__.py").write_text("")
        m = detect_markers(tmp_path)
        assert m["typecheck"] == "mypy src/pkg" or m["typecheck"].startswith("mypy ")

    def test_package_json_test_script_yields_pnpm_test(self, tmp_path):
        (tmp_path / "package.json").write_text(
            '{"name": "x", "scripts": {"test": "vitest run"}}'
        )
        (tmp_path / "pnpm-lock.yaml").write_text("")
        m = detect_markers(tmp_path)
        assert m["unit"] == "pnpm test"

    def test_package_json_without_pnpm_lock_yields_npm_test(self, tmp_path):
        (tmp_path / "package.json").write_text(
            '{"name": "x", "scripts": {"test": "vitest run"}}'
        )
        m = detect_markers(tmp_path)
        assert m["unit"] == "npm test"

    def test_tsconfig_yields_tsc_noemit(self, tmp_path):
        (tmp_path / "tsconfig.json").write_text('{"compilerOptions": {}}')
        m = detect_markers(tmp_path)
        assert m["typecheck"] == "tsc --noEmit"

    def test_no_markers_yields_no_commands(self, tmp_path):
        m = detect_markers(tmp_path)
        assert m == {}


class TestProposeManifest:
    def test_proposal_contains_unit_pytest_q(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "x"\ndependencies = ["pytest>=8"]\n'
        )
        text = propose_manifest_yaml(tmp_path)
        assert "version: 1" in text
        # schema-valid: gates.unit carries the command
        assert yaml.safe_load(text)["gates"]["unit"]["cmd"] == "pytest -q"

    def test_no_markers_no_gate_commands(self, tmp_path):
        text = propose_manifest_yaml(tmp_path)
        assert "version: 1" in text
        assert "cmd" not in text
        assert "pytest" not in text
        assert "mypy" not in text


class TestVendor:
    def test_vendors_flat_modules_no_relative_imports(self, tmp_path):
        out = tmp_path / "target" / ".hermes" / "pipeline"
        files = vendor_pipeline(tmp_path / "target")
        names = {f.name for f in files}
        assert {"run_gate.py", "g0.py", "secrets.py", "dbguard.py",
                "prchecklist.py", "supplychain.py", "manifest.py"} <= names
        for f in files:
            text = f.read_text()
            assert "from ." not in text, f"{f.name} kept a relative import"
            assert "hermes_pipeline" not in text
        assert out.exists()

    def test_vendored_runner_executes_in_fresh_checkout(self, tmp_path):
        """Acceptance: fresh temp checkout, only pyyaml installed, no repo-local imports.

        The exit code is asserted against the artifact, not pinned to 0. This
        checkout vendors the gate sources, so a full-diff scan legitimately
        finds `secrets` high-entropy hits in them (the out-of-scope false
        positive, t_2f933f3c "Out of scope"). Pinning exit 0 here would only
        re-assert the defect this card removes: a PASS that came from scanning
        nothing.
        """
        checkout = tmp_path / "checkout"
        checkout.mkdir()
        (checkout / ".hermes").mkdir()
        vendor_pipeline(checkout)
        (checkout / ".hermes" / "pipeline.yaml").write_text("version: 1\n")
        subprocess.run(["git", "init", "-q"], cwd=checkout, check=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "--allow-empty", "-m", "init"],
                       cwd=checkout, check=True)
        # A second commit, so the named range is a real one. `HEAD~1` in a
        # single-commit repo exits 128 and is correctly refused — that is the
        # behaviour under test in the sibling case below.
        (checkout / "a.txt").write_text("x\n")
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "add", "-A"], cwd=checkout, check=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "-m", "work"],
                       cwd=checkout, check=True)
        env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path),
               # The runner no longer guesses a base (t_2f933f3c): CI names the
               # diff. This is the shape the generated workflow uses, so the
               # vendored copy is exercised the way it will actually run.
               "HPIPE_DIFF_SOURCE": "HEAD~1...HEAD"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".hermes" / "pipeline" / "run_gate.py"),
             "secrets"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        artifact = checkout / ".hermes" / "artifacts" / "last-check.json"
        assert artifact.exists(), proc.stdout + proc.stderr
        data = json.loads(artifact.read_text())
        # it ran the named gate, and its exit code matches what it recorded
        assert [g["name"] for g in data["gates"]] == ["secrets"]
        assert proc.returncode == data["exit_code"]
        # and it recorded the diff it scanned
        assert data["diff"]["declared"] == "HEAD~1...HEAD"
        assert data["diff"]["state"] == "SCANNED"

    def test_vendored_runner_refuses_to_guess_a_base(self, tmp_path):
        """No named diff and nothing to resolve is exit 2, never an empty scan.

        The fresh-checkout shape (no remote, no origin/HEAD) is the CI case this
        card is about: silently scanning `HEAD~1...HEAD` there is what let a
        real violation report clean.
        """
        checkout = tmp_path / "no_remote"
        checkout.mkdir()
        (checkout / ".hermes").mkdir()
        vendor_pipeline(checkout)
        (checkout / ".hermes" / "pipeline.yaml").write_text("version: 1\n")
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=checkout,
                       check=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "--allow-empty", "-m", "init"],
                       cwd=checkout, check=True)
        env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path),
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".hermes" / "pipeline" / "run_gate.py"),
             "secrets"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert "no HEAD~1 fallback" in proc.stdout + proc.stderr


class TestPRTemplate:
    def test_checklist_lines_verbatim(self, tmp_path):
        from hermes_pipeline.init import write_pr_template
        path = write_pr_template(tmp_path)
        text = path.read_text()
        assert "## Requirements" in text and "## Acceptance" in text
        for line in FRONTEND_UX_CHECKLIST:
            assert line in text
        assert "- [ ] failed submit preserves typed input (R2)" in text
