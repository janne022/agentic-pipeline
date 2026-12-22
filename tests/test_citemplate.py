"""citemplate: generated workflow job names == C1 canonical list, exactly."""

import os
from pathlib import Path
import shutil
import subprocess
from pathlib import Path

import yaml
import pytest

from agentic_pipeline.citemplate import generate_workflow
from agentic_pipeline.manifest import ManifestError, load_validate

C1_GENERIC = ["g0-laziness", "secrets", "db-guard", "pr-checklist", "supply-chain",
              "decision-citation"]
C1_DECLARED = ["lint", "typecheck", "unit", "build", "contract-drift",
               "contract-orphans", "e2e"]


def manifest_with_all_gates(tmp_path):
    text = (
        "version: 1\n"
        'gates:\n'
        '  lint: { cmd: "ruff check ." }\n'
        '  typecheck: { cmd: "mypy src" }\n'
        '  unit: { cmd: "pytest -q" }\n'
        '  build: { cmd: "pnpm build" }\n'
        '  contract_drift: { spec: "o.yaml", gen_cmd: "gen", check_cmd: "git diff --exit-code src/gen" }\n'
        '  contract_orphans: {}\n'
        '  e2e: { cmd: "pnpm test:e2e" }\n'
    )
    p = tmp_path / ".apipe" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return load_validate(p)


class TestCITemplate:
    def test_checked_in_workflow_rechecks_edited_pull_requests(self):
        workflow_path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "pipeline.yml"
        workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        triggers = workflow.get("on") or workflow.get(True)
        assert "edited" in triggers["pull_request"]["types"]

    def test_job_names_exactly_canonical_list(self, tmp_path):
        m = manifest_with_all_gates(tmp_path)
        wf = yaml.safe_load(generate_workflow(m))
        jobs = list(wf["jobs"].keys())
        assert jobs == C1_GENERIC + C1_DECLARED

    def test_no_manifest_generic_jobs_only(self, tmp_path):
        m = load_validate(tmp_path / ".apipe" / "pipeline.yaml")
        wf = yaml.safe_load(generate_workflow(m))
        assert list(wf["jobs"].keys()) == C1_GENERIC

    def test_pull_request_and_push_triggers(self, tmp_path):
        m = manifest_with_all_gates(tmp_path)
        wf = yaml.safe_load(generate_workflow(m))
        # triggers parsed under on: (yaml 1.1 key mangling guard)
        trig = wf.get("on") or wf.get(True) or {}
        assert set(trig) == {"pull_request", "push"}
        assert set(trig["pull_request"]["types"]) == {"opened", "synchronize", "reopened", "edited", "ready_for_review"}
        push = trig.get("push") or {}
        assert "branches" in push

    def test_superseded_pr_runs_cancel_but_default_branch_pushes_do_not(self, tmp_path):
        m = manifest_with_all_gates(tmp_path)
        wf = yaml.safe_load(generate_workflow(m))
        concurrency = wf["concurrency"]
        # One group per PR (by number); a push's group is its own commit, so
        # landed commits never share a group and never cancel each other.
        assert concurrency["group"] == \
            "pipeline-${{ github.event.pull_request.number || github.sha }}"
        assert concurrency["cancel-in-progress"] == \
            "${{ github.event_name == 'pull_request' }}"

    def test_push_variant_omits_pr_checklist_job(self, tmp_path):
        m = manifest_with_all_gates(tmp_path)
        wf = yaml.safe_load(generate_workflow(m))
        # the push variant is expressed as a condition on the pr-checklist job
        assert wf["jobs"]["pr-checklist"]["if"] == \
            "github.event_name == 'pull_request'"

    def test_timeout_minutes_from_gatespec(self, tmp_path):
        text = (
            "version: 1\ngates:\n"
            '  unit: { cmd: "pytest -q", timeout_minutes: 23 }\n'
        )
        p = tmp_path / ".apipe" / "pipeline.yaml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        m = load_validate(p)
        generated = generate_workflow(m)
        assert "timeout-minutes: 23" in generated

    def test_job_names_no_hyphen_mangling(self, tmp_path):
        m = manifest_with_all_gates(tmp_path)
        text = generate_workflow(m)
        # job keys quoted in the emitted YAML so `g0-laziness` survives
        assert '"g0-laziness":' in text or "g0-laziness:" in text


class TestDiffSourceIsNamed:
    """D-DIFF.4: CI states where its diff came from, and the value is recorded.

    A CI job that cannot name its diff is asserting, not verifying.
    """

    def test_generic_jobs_name_their_diff_source(self, tmp_path):
        m = manifest_with_all_gates(tmp_path)
        text = generate_workflow(m)
        assert "APIPE_DIFF_SOURCE" in text
        assert "Resolve and fetch the diff source" in text
        # the PR path names the PR's own base ref
        assert "github.event.pull_request.base.ref" in text
        # and the push path names the SHA the push actually moved over,
        # because origin/<default>...HEAD is empty by construction
        assert "github.event.before" in text

    def test_push_path_names_the_pushed_range(self, tmp_path):
        """A push run's base is `github.event.before`, not the default branch.

        `origin/trunk...HEAD` on a push to trunk is HEAD against itself (the
        workflow's own fetch step leaves origin/trunk at HEAD), so every
        post-merge run scanned 0 files and passed (card t_82bbec73). Two dots:
        a rebase-merge rewrites history, so `before` is not an ancestor and a
        three-dot spec would widen to already-merged commits.
        """
        text = (
            "version: 1\n"
            "repo: { owner: acme, name: widgets, default_branch: trunk }\n"
        )
        p = tmp_path / ".apipe" / "pipeline.yaml"
        p.parent.mkdir(parents=True)
        p.write_text(text)
        m = load_validate(p)
        generated = generate_workflow(m)
        # the push branch fetches its own before-SHA onto a named push-base ref
        assert ("refs/remotes/origin/" + "push-base") in generated
        push_ref = "refs/remotes/" + "origin/" + "push-base"
        assert ('refspec="+$APIPE_BEFORE:'
                + push_ref + '"') in generated
        assert 'echo "spec=$refspec"' in generated
        assert 'git fetch --no-tags --quiet origin "$refspec"' in generated
        assert 'git fetch --no-tags --quiet --unshallow origin "$refspec"' in generated
        # the diff source names that ref, two dots (rebase-merge rewrites history)
        assert push_ref + "..HEAD" in generated
        # the empty-by-construction spec is gone
        assert "origin/trunk...HEAD" not in generated
        # ...and the PR path still names the PR's own base ref
        assert ("refs/remotes/origin/$APIPE_BASE_REF"
                "...HEAD") in generated

    @pytest.mark.parametrize(
        ("event", "base_ref", "before", "expected_source", "expected_refspec"),
        [
            ("pull_request", "main", "ignored",
             "refs/remotes/" + "origin/" + "main...HEAD",
             "+refs/heads/main:refs/remotes/" + "origin/main"),
            ("push", "ignored", "a" * 40,
             "refs/remotes/" + "origin/" + "push-base..HEAD",
             "+" + "a" * 40 + ":refs/remotes/" + "origin/push-base"),
        ],
    )
    def test_diff_step_executes_fetch_for_pr_and_push(
        self, tmp_path, event, base_ref, before, expected_source, expected_refspec
    ):
        manifest = _write_manifest(tmp_path, "version: 1\n")
        workflow = yaml.safe_load(generate_workflow(load_validate(manifest)))
        step = next(
            step for step in workflow["jobs"]["g0-laziness"]["steps"]
            if step.get("name") == "Resolve and fetch the diff source"
        )
        assert step["env"] == {
            "APIPE_EVENT_NAME": "${{ github.event_name }}",
            "APIPE_BASE_REF": "${{ github.event.pull_request.base.ref }}",
            "APIPE_BEFORE": "${{ github.event.before }}",
        }
        assert "${{" not in step["run"]
        run = ('git() { printf \'%s\\n\' "$*" >> "$GIT_CALLS"; '
               'if [ "$1" = rev-parse ]; then echo true; fi; }\n' + step["run"])
        output = tmp_path / "github-output"
        calls = tmp_path / "git-calls"
        env = os.environ | {
            "GITHUB_OUTPUT": output.as_posix(),
            "GIT_CALLS": calls.as_posix(),
            "APIPE_EVENT_NAME": event,
            "APIPE_BASE_REF": base_ref,
            "APIPE_BEFORE": before,
        }
        bash = "bash"
        if os.name == "nt":
            git_exe = Path(shutil.which("git"))
            bash = str(git_exe.parent.parent / "bin" / "bash.exe")
        subprocess.run([bash, "-e", "-c", run], env=env, check=True)

        values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        assert values == {"source": expected_source, "spec": expected_refspec}
        expected_calls = ([f"check-ref-format refs/heads/{base_ref}"] if event == "pull_request" else [])
        assert calls.read_text().splitlines() == expected_calls + [
            "rev-parse --is-shallow-repository",
            f"fetch --no-tags --quiet --unshallow origin {expected_refspec}",
        ]

    def test_declared_jobs_do_not_get_a_diff_step(self, tmp_path):
        """Only the generic gates read a diff; a lint job has none to name."""
        m = manifest_with_all_gates(tmp_path)
        wf = yaml.safe_load(generate_workflow(m))
        lint_steps = [s.get("name") for s in wf["jobs"]["lint"]["steps"]]
        assert "Resolve and fetch the diff source" not in lint_steps
        assert not any(
            "APIPE_DIFF_SOURCE" in str(s) for s in wf["jobs"]["lint"]["steps"]
        )

    def test_generated_workflow_is_valid_yaml(self, tmp_path):
        """The emitted YAML must still parse after the multi-line run block."""
        m = manifest_with_all_gates(tmp_path)
        wf = yaml.safe_load(generate_workflow(m))
        g0_job = wf["jobs"]["g0-laziness"]
        step_names = [s.get("name") for s in g0_job["steps"]]
        assert "Resolve and fetch the diff source" in step_names
        run_step = next(s for s in g0_job["steps"] if s.get("name") == "Run gate (vendored runner)")
        assert "APIPE_DIFF_SOURCE" in run_step["env"]


def _write_manifest(tmp_path, text: str):
    p = tmp_path / ".apipe" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


class TestWorkdirLandsOnTheRunStep:
    """A gate's `workdir` belongs to the step that runs the gate command.

    Regression (P6a pilot t_8875ea11): the attr was appended before the
    `- name: Run <gate>` line, so it attached to the PREVIOUS step — the
    pinned-pyyaml install, or the diff-source step of a generic job.
    """

    MANIFEST = (
        "version: 1\n"
        "stacks: [python]\n"
        "gates:\n"
        '  unit: { cmd: "pytest -q", workdir: "services/core" }\n'
    )

    def test_run_step_carries_the_workdir(self, tmp_path):
        m = load_validate(_write_manifest(tmp_path, self.MANIFEST))
        wf = yaml.safe_load(generate_workflow(m))
        steps = wf["jobs"]["unit"]["steps"]
        run = next(s for s in steps if s.get("name") == "Run unit")
        assert run["working-directory"] == "services/core"
        assert run["run"] == "pytest -q"

    def test_no_other_step_carries_the_workdir(self, tmp_path):
        m = load_validate(_write_manifest(tmp_path, self.MANIFEST))
        wf = yaml.safe_load(generate_workflow(m))
        steps = wf["jobs"]["unit"]["steps"]
        carriers = [s.get("name") or s.get("uses") for s in steps
                    if "working-directory" in s]
        assert carriers == ["Run unit"]

    def test_pyyaml_setup_step_never_inherits_it(self, tmp_path):
        m = load_validate(_write_manifest(tmp_path, self.MANIFEST))
        text = generate_workflow(m)
        pyyaml_block = text.split("- name: Install pyyaml (pinned)")[1].split("- name: Run unit")[0]
        assert "working-directory" not in pyyaml_block

    def test_generic_job_has_no_workdir_on_any_step(self, tmp_path):
        """Generic gates run the vendored runner; no step of that job may
        carry a workdir, and none of the emitted YAML is left dangling."""
        m = load_validate(_write_manifest(tmp_path, "version: 1\n"))
        wf = yaml.safe_load(generate_workflow(m))
        for job_name, job in wf["jobs"].items():
            for s in job["steps"]:
                assert "working-directory" not in s, (job_name, s)


class TestMultilineCmdIsRefused:
    """`run: <cmd>` is emitted verbatim, so a block-scalar cmd leaves its
    continuation lines at column 0 and the workflow no longer parses."""

    def test_multiline_cmd_is_rejected_at_validation(self, tmp_path):
        p = _write_manifest(
            tmp_path,
            "version: 1\n"
            "gates:\n"
            "  unit:\n"
            "    cmd: |\n"
            "      uv sync --frozen\n"
            "      uv run pytest -q\n",
        )
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        msg = str(ei.value)
        assert "gates.unit.cmd" in msg
        # names every line that would be pushed to column 0
        assert "uv run pytest -q" in msg
        assert "single line" in msg

    def test_multiline_e2e_cmd_is_rejected_too(self, tmp_path):
        p = _write_manifest(
            tmp_path,
            "version: 1\n"
            "gates:\n"
            "  e2e:\n"
            "    cmd: |\n"
            "      pnpm build\n"
            "      pnpm test:e2e\n",
        )
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert "gates.e2e.cmd" in str(ei.value)

    def test_single_line_cmd_still_accepted_and_emitted(self, tmp_path):
        m = load_validate(
            _write_manifest(tmp_path, 'version: 1\ngates:\n  unit: { cmd: "pytest -q" }\n')
        )
        assert yaml.safe_load(generate_workflow(m))["jobs"]["unit"]["steps"][-1]["run"] == "pytest -q"


REPO_ROOT = Path(__file__).resolve().parents[1]
VENDORED_RUN = ".apipe/pipeline/run_gate.py"


def emulate_windows_text_mode(monkeypatch):
    """Make `Path.write_text` behave as on a cp1252 Windows host (#306).

    With no `encoding`, text is encoded with the locale codec (cp1252); with
    no `newline`, "\\n" is translated to os.linesep ("\\r\\n"). A writer that
    passes `encoding="utf-8", newline="\\n"`, or writes bytes itself, is
    unaffected, which is the property under test.
    """

    def write_text(self, data, encoding=None, errors=None, newline=None):
        if newline is None:
            data = data.replace("\n", "\r\n")
        elif newline not in ("", "\n"):
            data = data.replace("\n", newline)
        return Path.write_bytes(self, data.encode(encoding or "cp1252", errors or "strict"))

    monkeypatch.setattr(Path, "write_text", write_text)


class TestWorkflowWriteEncoding:
    """#306: `apipe ci-template` output must not depend on the host locale."""

    def test_ci_template_writes_utf8_and_lf_on_a_cp1252_host(self, tmp_path, monkeypatch):
        from agentic_pipeline.cli import main

        manifest = _write_manifest(tmp_path, "version: 1\nstacks: [python]\n")
        expected = generate_workflow(load_validate(manifest), tmp_path)
        assert "—" in expected  # the header's em dash is the observed casualty
        emulate_windows_text_mode(monkeypatch)
        assert main(["ci-template", "--repo", str(tmp_path)]) == 0
        data = (tmp_path / ".github" / "workflows" / "pipeline.yml").read_bytes()
        assert b"\r" not in data, "workflow written with CRLF line endings"
        assert "—".encode("utf-8") in data, "em dash not written as UTF-8"
        assert data.decode("utf-8") == expected


def _vendored_gate_runs(workflow_text):
    runs = []
    for job in yaml.safe_load(workflow_text)["jobs"].values():
        for step in job["steps"]:
            if VENDORED_RUN in step.get("run", ""):
                runs.append(step["run"])
    return runs


class TestVendoredGateWritesNoBytecode:
    """#297: every vendored gate step runs Python with -B."""

    @pytest.mark.parametrize("ci", ["", "ci:\n  runs_on: [self-hosted, Linux]\n"])
    def test_every_vendored_gate_step_uses_dash_b(self, tmp_path, ci):
        manifest = _write_manifest(tmp_path, "version: 1\nstacks: [python]\n" + ci)
        runs = _vendored_gate_runs(generate_workflow(load_validate(manifest), tmp_path))
        assert runs, "no vendored gate steps rendered"
        for run in runs:
            assert f"python -B {VENDORED_RUN} " in run, run

    def test_checked_in_workflow_uses_dash_b(self):
        text = (REPO_ROOT / ".github" / "workflows" / "pipeline.yml").read_text(encoding="utf-8")
        runs = _vendored_gate_runs(text)
        assert runs
        assert all(f"python -B {VENDORED_RUN} " in run for run in runs), runs

    def test_documented_gate_command_uses_dash_b(self):
        text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        assert f"python -B {VENDORED_RUN} <gate>" in text
        assert f"python {VENDORED_RUN}" not in text
