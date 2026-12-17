"""init: apipe init — marker detection, PROPOSED manifest, vendoring, PR template."""

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from agentic_pipeline.cli import main
from agentic_pipeline.init import (
    FRONTEND_UX_CHECKLIST,
    detect_markers,
    propose_manifest_yaml,
    vendor_pipeline,
)

# The vendored runner is run with a minimal environment. A POSIX-only PATH
# finds no `git` on native Windows (WinError 2): that is the cause of the
# TestVendor failures there (#552), so on Windows the host PATH is kept.
_RUNNER_ENV = (
    {"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    if sys.platform == "win32"
    else {"PATH": "/usr/bin:/bin:/usr/local/bin"}
)

PR_BODY ="## Requirements\nx\n\n## Acceptance\ny\n"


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
        """Undeclared (no manifest, no conventions block): artifacts decide.

        qa-judge round-6 blocker 1 (card t_20ad7065): the D-V2 default (pnpm)
        is a proposal `apipe init` may state, never a fact about the repo —
        it must not override the repo's own artifacts. So a package.json repo
        with no manifest and NO npm lockfile proposes `npm test`, exactly the
        pre-conventions behaviour. An npm repo handed `pnpm test` was the
        defect.
        """
        (tmp_path / "package.json").write_text(
            '{"name": "x", "scripts": {"test": "vitest run"}}'
        )
        m = detect_markers(tmp_path)
        assert m["unit"] == "npm test"

    def test_no_block_and_npm_lockfile_yields_npm_test_with_test_script(self, tmp_path):
        """Regression (round-6 blocker 1): npm repo + package-lock.json, no
        manifest, test script present -> `npm test`, never `pnpm test`."""
        (tmp_path / "package.json").write_text(
            '{"name": "x", "scripts": {"test": "vitest run"}}'
        )
        (tmp_path / "package-lock.json").write_text("{}")
        m = detect_markers(tmp_path)
        assert m["unit"] == "npm test"

    def test_no_block_and_npm_lockfile_yields_npm_test_without_test_script(self, tmp_path):
        """Regression (round-6 blocker 1): npm repo + package-lock.json, no
        test script and no other marker -> no unit gate at all. The lockfile
        decides WHICH manager, it never invents a gate."""
        (tmp_path / "package.json").write_text('{"name": "x"}')
        (tmp_path / "package-lock.json").write_text("{}")
        m = detect_markers(tmp_path)
        assert "unit" not in m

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


class TestProposeChecks:
    def test_doc_claims_proposed_with_register(self, tmp_path):
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "decisions.md").write_text("# D1\n")
        data = yaml.safe_load(propose_manifest_yaml(tmp_path))
        assert data["doc_claims"]["citation_registers"] == ["docs/decisions.md"]

    def test_doc_claims_not_proposed_without_register(self, tmp_path):
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "guide.md").write_text("hi\n")
        assert "doc_claims" not in yaml.safe_load(propose_manifest_yaml(tmp_path))

    def test_contract_orphans_proposed_with_contract_file(self, tmp_path):
        (tmp_path / "openapi").mkdir()
        (tmp_path / "openapi" / "openapi.yaml").write_text("openapi: 3.0.0\n")
        data = yaml.safe_load(propose_manifest_yaml(tmp_path))
        assert data["gates"]["contract_orphans"] == {}

    def test_contract_orphans_not_proposed_without_contract(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "x"\ndependencies = ["pytest>=8"]\n'
        )
        data = yaml.safe_load(propose_manifest_yaml(tmp_path))
        assert "contract_orphans" not in data["gates"]

    def test_proposed_manifest_passes_real_validator(self, tmp_path):
        from agentic_pipeline.manifest import load_validate
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "decisions.md").write_text("# D1\n")
        (tmp_path / "openapi").mkdir()
        (tmp_path / "openapi" / "openapi.yaml").write_text("openapi: 3.0.0\n")
        text = propose_manifest_yaml(tmp_path)
        path = tmp_path / ".apipe" / "pipeline.yaml"
        path.parent.mkdir()
        path.write_text(text, encoding="utf-8", newline="\n")
        load_validate(path)
        data = yaml.safe_load(text)
        assert "contract_orphans" in data["gates"]
        assert "doc_claims" in data

    def test_axe_explicit_warns_reserved(self):
        from agentic_pipeline.manifest import validate_mapping
        m = validate_mapping({"version": 1, "frontend": {"axe": True}}, Path("p.yaml"))
        assert any("frontend.axe: reserved" in w for w in m.warnings)

    def test_axe_unset_no_warning(self):
        from agentic_pipeline.manifest import validate_mapping
        m = validate_mapping({"version": 1}, Path("p.yaml"))
        assert not any("axe" in w for w in m.warnings)


class TestVendor:
    def test_flat_collapses_a_parenthesized_package_import(self):
        """The formatter-wrapped form must become one valid flat import.

        `from . import (\n    a,\n    b,\n)` cannot become the invalid
        `import (...)` — the vendored runner must stay importable in a
        fresh checkout (t_721843ff: the wrap in runner.py caught this).
        """
        from agentic_pipeline.init import _flat

        text = "from . import (\n    alpha,\n    beta,\n)\n"
        assert _flat(text) == "import alpha, beta\n"

    def test_vendors_flat_modules_no_relative_imports(self, tmp_path):
        out = tmp_path / "target" / ".apipe" / "pipeline"
        files = vendor_pipeline(tmp_path / "target")
        names = {f.name for f in files}
        assert {"run_gate.py", "g0.py", "secrets.py", "dbguard.py",
                "prchecklist.py", "supplychain.py", "manifest.py"} <= names
        for f in files:
            text = f.read_text()
            assert "from ." not in text, f"{f.name} kept a relative import"
            assert "agentic_pipeline" not in text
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
        (checkout / ".apipe").mkdir()
        vendor_pipeline(checkout)
        (checkout / ".apipe" / "pipeline.yaml").write_text("version: 1\n")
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
        env = {**_RUNNER_ENV, "HOME": str(tmp_path),
               # The runner no longer guesses a base (t_2f933f3c): CI names the
               # diff. This is the shape the generated workflow uses, so the
               # vendored copy is exercised the way it will actually run.
               "APIPE_DIFF_SOURCE": "HEAD~1...HEAD"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".apipe" / "pipeline" / "run_gate.py"),
             "secrets"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        artifact = checkout / ".apipe" / "artifacts" / "last-check.json"
        assert artifact.exists(), proc.stdout + proc.stderr
        data = json.loads(artifact.read_text())
        # it ran the named gate, and its exit code matches what it recorded
        assert [g["name"] for g in data["gates"]] == ["secrets"]
        assert proc.returncode == data["exit_code"]
        # and it recorded the diff it scanned
        assert data["diff"]["declared"] == "HEAD~1...HEAD"
        assert data["diff"]["state"] == "SCANNED"

    def test_vendored_runner_declared_empty_range_is_empty_not_a_pass(
        self, tmp_path
    ):
        """A DECLARED range that names no files is EMPTY, never a SCANNED pass.

        `_read_diff` must classify from the diff BYTES on both branches. The
        declared branch used to write `"state": "SCANNED"` unconditionally, so
        an empty range (base == HEAD) ran every generic gate over an empty
        string and printed PASS lines a reader could not tell from a real scan
        (card t_f4729c55). `HEAD~1...HEAD` after an empty commit names no
        files, which is the base == HEAD case a push-to-default job hits.
        """
        checkout = tmp_path / "checkout_empty_declared"
        (checkout / ".apipe").mkdir(parents=True)
        vendor_pipeline(checkout)
        (checkout / ".apipe" / "pipeline.yaml").write_text("version: 1\n")
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=checkout,
                       check=True)
        (checkout / "a.txt").write_text("x\n")
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "add", "-A"], cwd=checkout, check=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "-m", "base"], cwd=checkout, check=True)
        # An empty commit so HEAD~1 exists and the named range is empty.
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "--allow-empty", "-m", "noop"],
                       cwd=checkout, check=True)
        env = {**_RUNNER_ENV, "HOME": str(tmp_path),
               "APIPE_DIFF_SOURCE": "HEAD~1...HEAD"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".apipe" / "pipeline" / "run_gate.py"),
             "g0-laziness", "secrets"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        combined = proc.stdout + proc.stderr
        artifact = checkout / ".apipe" / "artifacts" / "last-check.json"
        assert artifact.exists(), combined
        data = json.loads(artifact.read_text())
        assert data["diff"]["state"] == "EMPTY", combined
        assert data["diff"]["declared"] == "HEAD~1...HEAD", combined
        assert data["gates"] == [], combined
        assert "PASS" not in combined and "GATE:" not in combined, combined
        assert proc.returncode == 0, combined

    def test_this_repos_vendored_copy_matches_the_generator(self):
        """The copy that runs is the one the generator produces — checked.

        This class pinned the vendored file SET; content was unpinned, so a fix
        to `src/agentic_pipeline/secrets.py` could land while
        `.apipe/pipeline/secrets.py` — the module the generated CI workflow
        actually executes — kept the old behaviour. That is a fix in a place
        that does not run (card t_67c7f1a4 point 3).

        Refresh with the generator, never by hand:

            from agentic_pipeline.init import vendor_pipeline
            vendor_pipeline(Path("."))
        """
        from agentic_pipeline.init import VENDORED_MODULES, _flat

        repo = Path(__file__).resolve().parent.parent
        src_dir = repo / "src" / "agentic_pipeline"
        vendored_dir = repo / ".apipe" / "pipeline"
        assert vendored_dir.exists(), "this repo stopped vendoring its own gates"
        for name in VENDORED_MODULES:
            expected = _flat((src_dir / name).read_text(encoding="utf-8"))
            actual = (vendored_dir / name).read_text(encoding="utf-8")
            assert actual == expected, (
                f".apipe/pipeline/{name} has drifted from "
                f"src/agentic_pipeline/{name} — refresh it with "
                "vendor_pipeline(repo_root) and commit the result"
            )

    def test_vendored_runner_prints_the_exemption_note(self, tmp_path):
        """CI reads the VENDORED runner's stdout, so the note must be there.

        The generated workflow runs `.apipe/pipeline/run_gate.py`, not the
        `apipe` CLI, and it does not upload `.apipe/artifacts/`. A note that
        only the CLI prints is invisible in CI — which is exactly where the
        reader needs it, since that is where "the gate passed" is read.
        """
        checkout = tmp_path / "checkout_notes"
        (checkout / ".apipe").mkdir(parents=True)
        vendor_pipeline(checkout)
        (checkout / ".apipe" / "pipeline.yaml").write_text("version: 1\n")
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=checkout, check=True)
        (checkout / "a.txt").write_text("x\n")
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "add", "-A"], cwd=checkout, check=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "-m", "base"], cwd=checkout, check=True)
        # The added line is the enumerated git-ref literal: exempt, but the
        # receipt must name it on stdout.
        (checkout / "probe.py").write_text(
            'TARGET = "refs/remotes/origin/HEAD"\n'
        )
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "add", "-A"], cwd=checkout, check=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "-m", "probe"], cwd=checkout, check=True)
        env = {**_RUNNER_ENV, "HOME": str(tmp_path),
               "APIPE_DIFF_SOURCE": "HEAD~1...HEAD"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".apipe" / "pipeline" / "run_gate.py"),
             "secrets"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "refs/remotes/origin/HEAD" in proc.stdout, (
            "the vendored runner — the copy the generated CI workflow executes — "
            "printed no exemption, so a CI log cannot tell 'the gate looked and "
            "decided' from 'the rule never fired' (card t_3b542ea9 D-ENT.3)"
        )

    def test_vendored_runner_refuses_to_guess_a_base(self, tmp_path):
        """No named diff and nothing to resolve is exit 2, never an empty scan.

        The fresh-checkout shape (no remote, no origin/HEAD) is the CI case this
        card is about: silently scanning `HEAD~1...HEAD` there is what let a
        real violation report clean.
        """
        checkout = tmp_path / "no_remote"
        checkout.mkdir()
        (checkout / ".apipe").mkdir()
        vendor_pipeline(checkout)
        (checkout / ".apipe" / "pipeline.yaml").write_text("version: 1\n")
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=checkout,
                       check=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "--allow-empty", "-m", "init"],
                       cwd=checkout, check=True)
        env = {**_RUNNER_ENV, "HOME": str(tmp_path),
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".apipe" / "pipeline" / "run_gate.py"),
             "secrets"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 2, proc.stdout + proc.stderr
        assert "no HEAD~1 fallback" in proc.stdout + proc.stderr


    def test_vendored_resolver_rejects_the_branchs_own_ref(self, tmp_path):
        """Blocker 2: the vendored `_resolve_base` carried the alphabetical bug.

        The generated workflow runs the vendored runner
        (`run: python .apipe/pipeline/run_gate.py <gate>`), so the base
        resolution there is the CI path, not a thinner copy of it. While it
        answered "first ref alphabetically" with no ancestry guard, it had the
        defect the `src/` side was fixed for: in a repo whose only ancestor ref
        is the branch's own, it picks the self-ref, `git diff self...HEAD` is
        empty by construction, and the runner reports a scan that never
        happened.

        Modelled on the measured single-branch clone shape rather than on a
        synthetic repo where the bug cannot appear.
        """
        checkout = tmp_path / "selfref"
        checkout.mkdir()
        (checkout / ".apipe").mkdir()
        vendor_pipeline(checkout)
        (checkout / ".apipe" / "pipeline.yaml").write_text("version: 1\n")

        def git(*args):
            return subprocess.run(["git", *args], cwd=checkout, check=True,
                                  capture_output=True, text=True)

        git("init", "-q", "-b", "main")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
            "--allow-empty", "-m", "base")
        git("checkout", "-q", "-b", "feature")
        (checkout / "src").mkdir()
        (checkout / "src" / "x.py").write_text("def handler():\n    pass\n")
        git("add", "-A")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
            "-m", "c1")
        # The single-branch-clone shape: the only remote ref is the branch's
        # own, at distance 0, with no origin/HEAD and no other ancestor.
        git("update-ref", "refs/remotes/origin/feature", "HEAD")
        assert subprocess.run(
            ["git", "rev-list", "--count", "origin/feature...HEAD"],
            cwd=checkout, capture_output=True, text=True,
        ).stdout.strip() == "0"

        env = {**_RUNNER_ENV, "HOME": str(tmp_path),
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".apipe" / "pipeline" / "run_gate.py"),
             "g0-laziness"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        combined = proc.stdout + proc.stderr

        # There is no legitimate base in this repo, so the runner must refuse
        # loudly rather than hand back a base that scans nothing.
        assert "origin/feature" not in combined, (
            "the vendored runner resolved the branch's own remote ref as the "
            f"base; `git diff origin/feature...HEAD` is empty by construction, "
            f"so the gate scanned nothing:\n{combined}"
        )
        assert proc.returncode == 2, (
            "no base is resolvable here, so this must be a hard failure: "
            + combined
        )
        assert "no HEAD~1 fallback" in combined, (
            "the refusal must say that the fix is to NAME a diff, so a reader "
            "is not sent looking for a fallback that does not exist: "
            + combined
        )
        # And no artifact may claim a scan happened.
        assert not (checkout / ".apipe" / "artifacts" /
                    "last-check.json").exists(), (
            "a failing resolution must not leave a receipt claiming a scan: "
            + str(sorted(p.name for p in
                         (checkout / ".apipe" / "artifacts").glob("*"))
                   if (checkout / ".apipe" / "artifacts").exists() else [])
        )

    def test_vendored_resolver_ranks_ancestors_not_alphabetical_order(self, tmp_path):
        """The vendored step must consider only real ancestors, nearest first.

        A real base is present alongside the sideways refs, so a resolver that
        answers "whichever ref sorts first" picks `origin/aaa-other` and scans
        another branch's divergence. The receipt is the property under test: it
        names the base that was scanned, and the sideways file never appears.
        """
        checkout = tmp_path / "sideways"
        checkout.mkdir()
        (checkout / ".apipe").mkdir()
        vendor_pipeline(checkout)
        (checkout / ".apipe" / "pipeline.yaml").write_text("version: 1\n")

        def git(*args):
            return subprocess.run(["git", *args], cwd=checkout, check=True,
                                  capture_output=True, text=True)

        git("init", "-q", "-b", "main")
        (checkout / "a.txt").write_text("base\n")
        git("add", "-A")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
            "-m", "base")
        base = git("rev-parse", "HEAD").stdout.strip()
        # A genuinely sideways branch: off main, not in the feature's history.
        git("checkout", "-q", "-b", "sideways", "main")
        (checkout / "other.txt").write_text("someone else's work\n")
        git("add", "-A")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
            "-m", "unrelated")
        sideways = git("rev-parse", "HEAD").stdout.strip()
        git("checkout", "-q", "-f", "main")
        # `aaa-other` sorts before `main`, so alphabetical selection takes it.
        git("update-ref", "refs/remotes/origin/aaa-other", sideways)
        git("update-ref", "refs/remotes/origin/zzz-other", sideways)
        git("update-ref", "refs/remotes/origin/main", base)
        git("checkout", "-q", "-b", "feature")
        (checkout / "src").mkdir()
        (checkout / "src" / "x.py").write_text("def handler():\n    pass\n")
        git("add", "-A")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
            "-m", "c1 violation")

        env = {**_RUNNER_ENV, "HOME": str(tmp_path),
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".apipe" / "pipeline" / "run_gate.py"),
             "g0-laziness"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        artifact = checkout / ".apipe" / "artifacts" / "last-check.json"
        assert artifact.exists(), proc.stdout + proc.stderr
        data = json.loads(artifact.read_text())
        receipt = data["diff"]

        assert receipt["state"] == "SCANNED", proc.stdout + proc.stderr
        # The base COMMIT is the property, not the ref name: `main` and
        # `origin/main` are the same branch in one clone and different names in
        # another. What must hold is that it is the main base and not either
        # planted sideways ref.
        assert receipt["base"] in ("main", "origin/main"), (
            "expected the main base, got " + json.dumps(receipt)
        )
        assert receipt["resolved_via"] == "nearest ancestor of HEAD", (
            "the receipt must name the step that decided, so a reader can see "
            "the alphabetical fallback is gone: " + json.dumps(receipt)
        )
        assert "other.txt" not in json.dumps(receipt), (
            "another branch's file reached the scanned diff, so the base was "
            f"sideways: {receipt}"
        )
        # The planted violation must be caught, which is the whole point of
        # scanning a real base rather than a sideways one.
        assert [g["name"] for g in data["gates"]] == ["g0-laziness"]
        assert data["exit_code"] == 1, json.dumps(data)

    def test_committed_vendored_runner_matches_its_generator(self, tmp_path):
        """The committed `.apipe/pipeline/` must equal what vendoring emits.

        The vendored tree is not hand-maintained: `vendor_pipeline()` writes
        `run_gate.py` from `RUN_GATE_TEMPLATE` and the flat modules from
        `src/`. So there is exactly ONE source of truth for the vendored
        runner, and this test is the drift guard between it and the copy
        committed in this repo — the copy the generated CI workflow executes.

        Without it, a fix to the template and a fix to the vendored file are
        two independent edits, and a reviewer cannot tell which one CI runs.
        """
        repo = Path(__file__).resolve().parent.parent
        generated = tmp_path / "generated" / ".apipe" / "pipeline"
        generated.parent.mkdir(parents=True, exist_ok=True)
        vendor_pipeline(tmp_path / "generated")
        for produced in sorted(generated.iterdir()):
            committed = repo / ".apipe" / "pipeline" / produced.name
            assert committed.exists(), f"vendored file not committed: {produced.name}"
            assert produced.read_text(encoding="utf-8") == committed.read_text(
                encoding="utf-8"
            ), (
                f".apipe/pipeline/{produced.name} has drifted from what "
                "vendor_pipeline() emits — the generated CI workflow executes "
                "the committed copy, so a fix applied to only one of the two is "
                "a fix in a place that does not run"
            )

    @staticmethod
    def _git_in(checkout: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=checkout, check=True,
                              capture_output=True, text=True)

    def _ci_shaped_checkout(self, tmp_path: Path, name: str) -> Path:
        """A checkout whose `.apipe/pipeline/` is the COMMITTED tree, not a
        freshly vendored one.

        The tests above call `vendor_pipeline()`, so they exercise a copy
        generated from the template. That is the right shape for "does
        vendoring produce a working runner", but it cannot see a defect that
        exists only in the committed file — and the committed file is what the
        generated CI workflow actually executes. A fix that lands in the
        template but not in the committed copy would pass every other test here
        while CI keeps running the old resolver.

        So this helper copies the repository's own `.apipe/pipeline/` and
        nothing else. Content equivalence with the template is asserted
        separately by the drift guard above; this is the behavioural guard.
        """
        checkout = tmp_path / name
        checkout.mkdir()
        committed_pipeline = Path(__file__).resolve().parent.parent / ".apipe" / "pipeline"
        target = checkout / ".apipe" / "pipeline"
        target.mkdir(parents=True, exist_ok=True)
        for src in sorted(committed_pipeline.rglob("*.py")):
            # rglob("*.py"), not iterdir(): this repo's own `.apipe/pipeline/`
            # gains a `__pycache__` the moment the vendored runner is executed
            # from it — which is what CI now does on every push, and what this
            # worktree does by construction. Reading that directory as a file
            # failed both of the tests that use this helper.
            (target / src.name).write_text(src.read_text(encoding="utf-8"),
                                           encoding="utf-8")
        (checkout / ".apipe" / "pipeline.yaml").write_text("version: 1\n")
        return checkout

    def test_committed_vendored_runner_rejects_the_branchs_own_ref(self, tmp_path):
        """The COMMITTED vendored runner must not resolve the self-ref.

        Runs the committed `.apipe/pipeline/run_gate.py` — the file the
        generated workflow executes — rather than a freshly vendored copy, so
        a fix applied to only one of the two cannot pass. The repo is shaped
        like a `--single-branch` clone: the only ref under refs/remotes is the
        branch's own, at distance 0.
        """
        checkout = self._ci_shaped_checkout(tmp_path, "committed_selfref")
        git = self._git_in
        git(checkout, "init", "-q", "-b", "main")
        git(checkout, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
            "-q", "--allow-empty", "-m", "base")
        git(checkout, "checkout", "-q", "-b", "feature")
        (checkout / "src").mkdir()
        (checkout / "src" / "x.py").write_text("def handler():\n    pass\n")
        git(checkout, "add", "-A")
        git(checkout, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
            "-q", "-m", "c1")
        git(checkout, "update-ref", "refs/remotes/origin/feature", "HEAD")
        assert git(checkout, "for-each-ref", "--format=%(refname:short)",
                   "refs/remotes").stdout.split() == ["origin/feature"]

        env = {**_RUNNER_ENV, "HOME": str(tmp_path),
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".apipe" / "pipeline" / "run_gate.py"),
             "g0-laziness"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        combined = proc.stdout + proc.stderr

        assert "origin/feature" not in combined, (
            "the COMMITTED vendored runner resolved the branch's own remote "
            "ref; `git diff origin/feature...HEAD` is empty by construction, "
            f"so CI would scan nothing:\n{combined}"
        )
        assert proc.returncode == 2, (
            "no base is resolvable here, so this must be a hard failure, not a "
            "green run over an empty diff: " + combined
        )

    def test_committed_vendored_runner_ranks_ancestors_not_alphabetical_order(
        self, tmp_path
    ):
        """The COMMITTED vendored runner must not answer alphabetically.

        Same shape as the freshly-vendored sibling, but running the committed
        copy: a real base plus two planted sideways refs that sort first, so
        a resolver that picks the alphabetically-first ref scans another
        branch's divergence.
        """
        checkout = self._ci_shaped_checkout(tmp_path, "committed_sideways")
        git = self._git_in
        git(checkout, "init", "-q", "-b", "main")
        (checkout / "a.txt").write_text("base\n")
        git(checkout, "add", "-A")
        git(checkout, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
            "-q", "-m", "base")
        base = git(checkout, "rev-parse", "HEAD").stdout.strip()
        git(checkout, "checkout", "-q", "-b", "sideways", "main")
        (checkout / "other.txt").write_text("someone else's work\n")
        git(checkout, "add", "-A")
        git(checkout, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
            "-q", "-m", "unrelated")
        sideways = git(checkout, "rev-parse", "HEAD").stdout.strip()
        git(checkout, "checkout", "-q", "-f", "main")
        git(checkout, "update-ref", "refs/remotes/origin/aaa-other", sideways)
        git(checkout, "update-ref", "refs/remotes/origin/zzz-other", sideways)
        git(checkout, "update-ref", "refs/remotes/origin/main", base)
        git(checkout, "checkout", "-q", "-b", "feature")
        (checkout / "src").mkdir()
        (checkout / "src" / "x.py").write_text("def handler():\n    pass\n")
        git(checkout, "add", "-A")
        git(checkout, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
            "-q", "-m", "c1 violation")

        env = {**_RUNNER_ENV, "HOME": str(tmp_path),
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".apipe" / "pipeline" / "run_gate.py"),
             "g0-laziness"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        artifact = checkout / ".apipe" / "artifacts" / "last-check.json"
        assert artifact.exists(), proc.stdout + proc.stderr
        data = json.loads(artifact.read_text())
        receipt = data["diff"]

        assert receipt["state"] == "SCANNED", proc.stdout + proc.stderr
        assert receipt["base"] in ("main", "origin/main"), (
            "expected the main base, got " + json.dumps(receipt)
        )
        assert "other.txt" not in json.dumps(receipt), (
            "another branch's file reached the scanned diff, so the committed "
            f"runner resolved alphabetically: {receipt}"
        )

    def test_committed_vendored_runner_names_the_base_of_a_two_dot_range(
        self, tmp_path
    ):
        """A `A..B` spec names A; the receipt must say A (card t_82bbec73).

        The push-to-default workflow names `${{ github.event.before }}..HEAD`,
        two dots. Splitting the spec only on `...` recorded the whole range as
        the base, so the receipt named a diff nobody could check.
        """
        checkout = self._ci_shaped_checkout(tmp_path, "committed_two_dot")
        git = self._git_in
        git(checkout, "init", "-q", "-b", "main")
        (checkout / "a.txt").write_text("one\n")
        git(checkout, "add", "-A")
        git(checkout, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
            "-q", "-m", "base")
        before = git(checkout, "rev-parse", "HEAD").stdout.strip()
        (checkout / "pushed.txt").write_text("two\n")
        git(checkout, "add", "-A")
        git(checkout, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
            "-q", "-m", "pushed")

        env = {**_RUNNER_ENV, "HOME": str(tmp_path),
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
               "APIPE_DIFF_SOURCE": f"{before}..HEAD"}
        proc = subprocess.run(
            [sys.executable, str(checkout / ".apipe" / "pipeline" / "run_gate.py"),
             "secrets"],
            cwd=checkout, env=env, capture_output=True, text=True, timeout=120,
        )
        artifact = checkout / ".apipe" / "artifacts" / "last-check.json"
        assert artifact.exists(), proc.stdout + proc.stderr
        receipt = json.loads(artifact.read_text())["diff"]

        assert receipt["state"] == "SCANNED", proc.stdout + proc.stderr
        assert receipt["declared"] == f"{before}..HEAD"
        assert receipt["base"] == before, (
            "the receipt must name the base it scanned, not the whole range: "
            + json.dumps(receipt)
        )


class TestPRTemplate:
    def test_checklist_lines_verbatim(self, tmp_path):
        from agentic_pipeline.init import write_pr_template
        path = write_pr_template(tmp_path)
        text = path.read_text(encoding="utf-8")
        assert "## Requirements" in text and "## Acceptance" in text
        for line in FRONTEND_UX_CHECKLIST:
            assert line in text
        assert "- [ ] failed submit preserves typed input (R2)" in text


class TestArtifactsDirIsIgnored:
    """`apipe init` must leave the directory the ladder writes its artifact in
    ignored (t_444c2b5e).

    The vendored ladder writes `.apipe/artifacts/last-check.json` on every
    run and no generated workflow uploads it, so an un-ignored copy never
    reaches CI — it only dirties a local worktree, where a worker's
    `git add -A` commits a gate artifact.
    """

    def _init(self, tmp_path: Path) -> None:
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path,
                       check=True)
        assert main(["init", "--repo", str(tmp_path)]) == 0

    @staticmethod
    def _check_ignore(repo: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "check-ignore", "-v", ".apipe/artifacts/last-check.json"],
            cwd=repo, capture_output=True, text=True,
        )

    def test_init_leaves_the_gate_artifact_dir_ignored(self, tmp_path):
        self._init(tmp_path)
        proc = self._check_ignore(tmp_path)
        assert proc.returncode == 0, (
            "`apipe init` left the directory the vendored ladder writes its "
            "artifact into committable: `git check-ignore -v "
            ".apipe/artifacts/last-check.json` exited "
            f"{proc.returncode} ({proc.stdout}{proc.stderr})"
        )

    def test_init_twice_does_not_duplicate_the_entry(self, tmp_path):
        self._init(tmp_path)
        assert main(["init", "--repo", str(tmp_path)]) == 0
        lines = [line.strip() for line in
                 (tmp_path / ".gitignore").read_text().splitlines()]
        assert lines.count(".apipe/artifacts/") == 1, lines

    def test_existing_gitignore_is_kept_and_appended_to(self, tmp_path):
        """The skafferi shape: an adopter's own .gitignore, no entry.

        It ends without a newline, so a naive append also glues the entry onto
        the adopter's last line.
        """
        (tmp_path / ".gitignore").write_text(".venv/\n__pycache__/")
        self._init(tmp_path)
        text = (tmp_path / ".gitignore").read_text()
        assert text.startswith(".venv/\n__pycache__/\n"), text
        assert self._check_ignore(tmp_path).returncode == 0


def emulate_windows_text_mode(monkeypatch):
    """`Path.write_text` as on a cp1252 Windows host (#306); see test_citemplate."""

    def write_text(self, data, encoding=None, errors=None, newline=None):
        if newline is None:
            data = data.replace("\n", "\r\n")
        elif newline not in ("", "\n"):
            data = data.replace("\n", newline)
        return Path.write_bytes(self, data.encode(encoding or "cp1252", errors or "strict"))

    monkeypatch.setattr(Path, "write_text", write_text)


class TestInitWritesUtf8Lf:
    """#306: init's text writers must not depend on the host locale."""

    def test_init_files_are_utf8_and_lf_on_a_cp1252_host(self, tmp_path, monkeypatch):
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
        (tmp_path / ".gitignore").write_text(".venv/\n", encoding="utf-8")
        emulate_windows_text_mode(monkeypatch)
        assert main(["init", "--repo", str(tmp_path)]) == 0
        for rel in (".gitignore", ".github/pull_request_template.md",
                    ".apipe/pipeline.yaml.proposed"):
            data = (tmp_path / rel).read_bytes()
            assert b"\r" not in data, f"{rel} written with CRLF"
            data.decode("utf-8")


PYCACHE_ENTRY = ".apipe/pipeline/__pycache__/"
NO_BYTECODE_VAR = "PYTHONDONTWRITEBYTECODE"  # g0:allow:secrets #297 env var name, not a credential


class TestVendoredBytecodeIsIgnored:
    """#297: a local vendored gate run must not leave committable bytecode."""

    @staticmethod
    def _git(repo, *args):
        return subprocess.run(
            ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
            cwd=repo, check=True, capture_output=True, text=True,
        ).stdout

    def test_vendored_gate_run_leaves_no_untracked_pycache(self, tmp_path):
        import os

        self._git(tmp_path, "init", "-q", "-b", "main")
        self._git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")
        assert main(["init", "--repo", str(tmp_path)]) == 0
        self._git(tmp_path, "add", "-A")
        self._git(tmp_path, "commit", "-q", "-m", "init")
        run_env = dict(os.environ, APIPE_DIFF_SOURCE="HEAD~1...HEAD")
        run_env.pop(NO_BYTECODE_VAR, None)
        # Run without -B on purpose: the ignore entry is the backstop for a
        # hand-typed command that omits it.
        subprocess.run([sys.executable, ".apipe/pipeline/run_gate.py", "secrets"],
                       cwd=tmp_path, env=run_env, capture_output=True, check=False)
        assert (tmp_path / ".apipe" / "pipeline" / "__pycache__").is_dir(), (
            "precondition: the gate run should have written bytecode")
        porcelain = self._git(tmp_path, "status", "--porcelain", "-uall")
        assert "__pycache__" not in porcelain, porcelain

    def test_init_twice_adds_the_pycache_entry_once(self, tmp_path):
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
        assert main(["init", "--repo", str(tmp_path)]) == 0
        assert main(["init", "--repo", str(tmp_path)]) == 0
        lines = [l.strip() for l in
                 (tmp_path / ".gitignore").read_text(encoding="utf-8").splitlines()]
        assert lines.count(PYCACHE_ENTRY) == 1, lines
        assert lines.count(".apipe/artifacts/") == 1, lines


class TestDotnetPathsAndYaml:
    """#550: forward slashes, shell quoting, YAML round-trip, test target."""

    @staticmethod
    def _proj(root, rel):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("<Project />\n", encoding="utf-8")

    def test_windows_path_form_uses_forward_slashes(self):
        from pathlib import PureWindowsPath

        from agentic_pipeline.init import _dotnet_arg

        assert _dotnet_arg(PureWindowsPath(r"src\App\App.csproj")) == "src/App/App.csproj"

    def test_windows_path_with_space_is_quoted(self):
        from pathlib import PureWindowsPath

        from agentic_pipeline.init import _dotnet_arg

        got = _dotnet_arg(PureWindowsPath(r"src\My App\App.csproj"))
        assert got == '"src/My App/App.csproj"'

    def test_plain_path_unchanged(self):
        from pathlib import PurePosixPath

        from agentic_pipeline.init import _dotnet_arg

        assert _dotnet_arg(PurePosixPath("src/App/App.csproj")) == "src/App/App.csproj"

    def test_yaml_round_trip_for_awkward_paths(self, tmp_path):
        names = ["My App", "Äpp Ünï", "plain"]
        for i, name in enumerate(names):
            root = tmp_path / f"r{i}"
            self._proj(root, f"{name}/App.csproj")
            got = detect_markers(root)
            assert got["build"].startswith("dotnet build ")
            assert "\\" not in got["build"]
            parsed = yaml.safe_load(propose_manifest_yaml(root))
            for gate, cmd in got.items():
                assert parsed["gates"][gate]["cmd"] == cmd

    def test_yaml_round_trip_backslash_and_control_in_command(self, monkeypatch, tmp_path):
        import agentic_pipeline.init as init

        cmds = {"unit": 'run C:\\x\\y "q" \u00e9 \t end', "build": "a\\"}
        monkeypatch.setattr(init, "detect_gates", lambda _root: (cmds, {}))
        parsed = yaml.safe_load(init.propose_manifest_yaml(tmp_path))
        assert parsed["gates"]["unit"]["cmd"] == cmds["unit"]
        assert parsed["gates"]["build"]["cmd"] == cmds["build"]

    def test_one_test_project_no_solution_targets_it(self, tmp_path):
        self._proj(tmp_path, "src/App/App.csproj")
        self._proj(tmp_path, "tests/App.Tests/App.Tests.csproj")
        m = detect_markers(tmp_path)
        assert m["build"] == "dotnet build src/App/App.csproj"
        assert m["unit"] == "dotnet test tests/App.Tests/App.Tests.csproj"

    def test_several_test_projects_keep_shallowest(self, tmp_path):
        self._proj(tmp_path, "src/App/App.csproj")
        self._proj(tmp_path, "tests/A.Tests/A.Tests.csproj")
        self._proj(tmp_path, "tests/B.Tests/B.Tests.csproj")
        m = detect_markers(tmp_path)
        assert m["unit"] == "dotnet test src/App/App.csproj"

    def test_no_test_project_no_unit(self, tmp_path):
        self._proj(tmp_path, "src/App/App.csproj")
        assert "unit" not in detect_markers(tmp_path)

    def test_root_solution_wins_for_both(self, tmp_path):
        (tmp_path / "App.sln").write_text("x\n", encoding="utf-8")
        self._proj(tmp_path, "src/App/App.csproj")
        self._proj(tmp_path, "tests/App.Tests/App.Tests.csproj")
        m = detect_markers(tmp_path)
        assert m["build"] == "dotnet build App.sln"
        assert m["unit"] == "dotnet test App.sln"


class TestDotnetUnsafePaths:
    """#552: a path double quotes do not make safe gives no gate, and says why."""

    @staticmethod
    def _proj(root, rel):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("<Project />\n", encoding="utf-8")

    # char -> the class the reason names
    UNSAFE = {
        "$": "`$`", "`": "backtick", '"': "double quote", "%": "`%`",
        "!": "`!`", "\\": "backslash", "\n": "control character",
        "\x01": "control character", "\x7f": "control character",
        "\x85": "control character", " ": "control character",
        "\udcff": "not valid UTF-8",
        # #556: format characters (category Cf) are invisible in a command
        "‮": "invisible format character", "⁦": "invisible format character",
        "​": "invisible format character", "‍": "invisible format character",
        "﻿": "invisible format character",
    }

    def test_format_characters_are_refused_and_shown_escaped(self, tmp_path, capsys):
        for i, ch in enumerate("‮⁦​‍﻿"):
            root = tmp_path / f"r{i}"
            try:
                self._proj(root, f"src/a{ch}b/App.csproj")
            except OSError:
                continue
            code = f"\\u{ord(ch):04x}"
            assert main(["init", "--repo", str(root)]) == 0
            out = capsys.readouterr().out
            assert "build:" not in out and "invisible format character" in out, out
            assert code in out and ch not in out, out
            text = (root / ".apipe" / "pipeline.yaml.proposed").read_text(encoding="utf-8")
            assert yaml.safe_load(text)["gates"] == {}
            comment = [ln for ln in text.splitlines() if "gate not proposed" in ln]
            assert len(comment) == 1 and code in comment[0] and ch not in comment[0]
            assert main(["init", "--json", "--repo", str(root)]) == 0
            raw = capsys.readouterr().out
            doc = json.loads(raw)
            assert "build" not in doc["gates"]
            assert code in doc["gates_refused"]["build"]
            assert "invisible format character" in doc["gates_refused"]["build"]

    def test_json_reason_equals_printed_and_manifest_reason(self, tmp_path, capsys):
        names = ["a$é", "a\x01b" if sys.platform != "win32" else "a$éb",
                 "a‮b", "a$\\b"]
        if sys.platform != "win32":
            names.append("a\\b")
        for i, name in enumerate(names):
            root = tmp_path / f"r{i}"
            try:
                self._proj(root, f"src/{name}/App.csproj")
            except OSError:
                continue
            self._check_reason_everywhere(root, capsys)

    def test_json_reason_for_undecodable_name_on_linux(self, tmp_path, capsys):
        import pytest

        if sys.platform == "win32":
            pytest.skip("Windows file names are UTF-16: no invalid-UTF-8 name exists")
        root = tmp_path / "r"
        bad = os.fsencode(root) + b"/src/bad\xffdir"
        try:
            os.makedirs(bad)
            with open(bad + b"/App.csproj", "wb") as fh:
                fh.write(b"<Project />\n")
        except OSError:
            pytest.skip("this file system refuses non-UTF-8 names")
        self._check_reason_everywhere(root, capsys)

    @staticmethod
    def _check_reason_everywhere(root, capsys):
        assert main(["init", "--repo", str(root)]) == 0
        out = capsys.readouterr().out
        text = (root / ".apipe" / "pipeline.yaml.proposed").read_text(encoding="utf-8")
        comment = [ln for ln in text.splitlines() if "gate not proposed" in ln]
        assert len(comment) == 1
        assert main(["init", "--json", "--repo", str(root)]) == 0
        doc = json.loads(capsys.readouterr().out)
        reason = doc["gates_refused"]["build"]
        assert reason in out, (reason, out)
        assert reason in comment[0], (reason, comment[0])

    def test_helper_refuses_every_unsafe_class(self):
        from pathlib import PurePosixPath

        import pytest

        from agentic_pipeline.init import UnsafePath, _dotnet_arg

        for ch, label in self.UNSAFE.items():
            with pytest.raises(UnsafePath) as err:
                _dotnet_arg(PurePosixPath(f"src/a{ch}b/App.csproj"))
            reason = str(err.value)
            assert label in reason, (ch, reason)
            # printable ASCII only: the reason cannot put a control character out
            assert all(0x20 <= ord(c) <= 0x7E for c in reason), reason

    def test_leading_dash_never_becomes_an_option(self):
        from pathlib import PurePosixPath

        from agentic_pipeline.init import _dotnet_arg

        assert _dotnet_arg(PurePosixPath("-x/App.csproj")) == "./-x/App.csproj"
        assert _dotnet_arg(PurePosixPath("-my app/App.csproj")) == '"./-my app/App.csproj"'

    def test_other_awkward_paths_are_unchanged(self):
        from pathlib import PurePosixPath

        from agentic_pipeline.init import _dotnet_arg

        assert _dotnet_arg(PurePosixPath("My App/App.csproj")) == '"My App/App.csproj"'
        assert _dotnet_arg(PurePosixPath("a (1)/App.csproj")) == '"a (1)/App.csproj"'
        assert _dotnet_arg(PurePosixPath("a&b/App.csproj")) == '"a&b/App.csproj"'
        assert _dotnet_arg(PurePosixPath("it's/App.csproj")) == '"it\'s/App.csproj"'
        assert _dotnet_arg(PurePosixPath("Äpp/App.csproj")) == "Äpp/App.csproj"

    @staticmethod
    def _fs_names():
        """The unsafe characters this file system lets us create in a name."""
        names = ["$", "`", "%", "!"]
        if sys.platform != "win32":
            names += ['"', "\\", "\n", "\x01"]
        return names

    def test_each_class_gives_no_gate_and_a_reason_everywhere(self, tmp_path, capsys):
        for i, ch in enumerate(self._fs_names()):
            root = tmp_path / f"r{i}"
            self._proj(root, f"src/a{ch}b/App.csproj")
            label = self.UNSAFE[ch]
            # init: no gate line, a printed reason, no control character out
            assert main(["init", "--repo", str(root)]) == 0
            out = capsys.readouterr().out
            assert "build:" not in out, (ch, out)
            assert "dotnet build gate not proposed" in out and label in out, (ch, out)
            assert not any(ord(c) < 0x20 and c != "\n" for c in out), (ch, out)
            # the proposed manifest: valid YAML, no gate, the reason as one comment
            text = (root / ".apipe" / "pipeline.yaml.proposed").read_text(encoding="utf-8")
            assert yaml.safe_load(text)["gates"] == {}, (ch, text)
            comment = [ln for ln in text.splitlines() if "gate not proposed" in ln]
            assert len(comment) == 1 and comment[0].startswith("# "), (ch, text)
            assert label in comment[0]
            # init --json: valid JSON, no gate, the reason in gates_refused
            assert main(["init", "--json", "--repo", str(root)]) == 0
            doc = json.loads(capsys.readouterr().out)
            assert "build" not in doc["gates"]
            assert label in doc["gates_refused"]["build"]

    def test_detect_gates_returns_gates_and_reasons(self, tmp_path):
        import agentic_pipeline.init as init

        root = tmp_path / "r"
        self._proj(root, "src/a$b/App.csproj")
        gates, refused = init.detect_gates(root)
        assert gates == {} and set(refused) == {"build"}
        assert init.detect_markers(root) == {}

    def test_only_the_gate_whose_path_is_unsafe_is_withheld(self, tmp_path):
        import agentic_pipeline.init as init

        root = tmp_path / "r"
        self._proj(root, "src/App/App.csproj")
        self._proj(root, "tests/a$b.Tests/a$b.Tests.csproj")
        gates, refused = init.detect_gates(root)
        assert gates == {"build": "dotnet build src/App/App.csproj"}
        assert set(refused) == {"unit"}

        root2 = tmp_path / "r2"
        self._proj(root2, "src/a$b/App.csproj")
        self._proj(root2, "tests/App.Tests/App.Tests.csproj")
        gates, refused = init.detect_gates(root2)
        # the shallowest project is unsafe: `build` is not moved to another one
        assert set(refused) == {"build"}
        assert gates == {"unit": "dotnet test tests/App.Tests/App.Tests.csproj"}

    def test_unsafe_choice_is_not_swapped_for_a_safe_equal(self, tmp_path):
        import agentic_pipeline.init as init

        root = tmp_path / "r"
        root.mkdir()
        (root / "A$.sln").write_text("x\n", encoding="utf-8")
        (root / "B.sln").write_text("x\n", encoding="utf-8")
        gates, refused = init.detect_gates(root)
        assert gates == {} and set(refused) == {"build"}

    def test_surrogate_name_is_shown_escaped(self):
        from pathlib import PurePosixPath

        import pytest

        from agentic_pipeline.init import UnsafePath, _dotnet_arg

        with pytest.raises(UnsafePath) as err:
            _dotnet_arg(PurePosixPath("src/bad\udcffdir/App.csproj"))
        assert "bad\\udcffdir" in str(err.value)

    def test_non_utf8_directory_name_on_linux(self, tmp_path, capsys):
        import pytest

        if sys.platform == "win32":
            pytest.skip("Windows file names are UTF-16: no invalid-UTF-8 name exists")
        root = tmp_path / "r"
        bad = os.fsencode(root) + b"/src/bad\xffdir"
        try:
            os.makedirs(bad)
            with open(bad + b"/App.csproj", "wb") as fh:
                fh.write(b"<Project />\n")
        except OSError:
            pytest.skip("this file system refuses non-UTF-8 names")
        assert main(["init", "--repo", str(root)]) == 0
        out = capsys.readouterr().out
        assert "gate not proposed" in out and "not valid UTF-8" in out
        text = (root / ".apipe" / "pipeline.yaml.proposed").read_text(encoding="utf-8")
        assert yaml.safe_load(text)["gates"] == {}
        assert main(["init", "--json", "--repo", str(root)]) == 0
        raw = capsys.readouterr().out
        raw.encode("ascii")
        doc = json.loads(raw)
        assert "build" not in doc["gates"] and "build" in doc["gates_refused"]

    def test_safe_quoted_argument_survives_bash_unexpanded(self, tmp_path):
        import shutil

        import pytest

        if sys.platform == "win32" or shutil.which("bash") is None:
            pytest.skip("needs a POSIX bash")
        for i, name in enumerate(["My App (1)&x", "it's", "a;touch pwned;b", "Äpp Ünï"]):
            root = tmp_path / f"r{i}"
            self._proj(root, f"{name}/App.csproj")
            arg = detect_markers(root)["build"][len("dotnet build "):]
            got = subprocess.run(
                ["bash", "-c", "printf '%s' " + arg], cwd=root,
                capture_output=True, text=True, encoding="utf-8", check=True,
            ).stdout
            assert got == f"{name}/App.csproj"
            assert not (root / "pwned").exists()
