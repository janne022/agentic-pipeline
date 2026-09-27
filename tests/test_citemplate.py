"""citemplate: generated workflow job names == C1 canonical list, exactly."""

import yaml

from hermes_pipeline.citemplate import generate_workflow
from hermes_pipeline.manifest import load_validate

C1_GENERIC = ["g0-laziness", "secrets", "db-guard", "pr-checklist", "supply-chain"]
C1_DECLARED = ["lint", "typecheck", "unit", "build", "contract-drift", "e2e"]


def manifest_with_all_gates(tmp_path):
    text = (
        "version: 1\n"
        'gates:\n'
        '  lint: { cmd: "ruff check ." }\n'
        '  typecheck: { cmd: "mypy src" }\n'
        '  unit: { cmd: "pytest -q" }\n'
        '  build: { cmd: "pnpm build" }\n'
        '  contract_drift: { spec: "o.yaml", gen_cmd: "gen", check_cmd: "git diff --exit-code src/gen" }\n'
        '  e2e: { cmd: "pnpm test:e2e" }\n'
    )
    p = tmp_path / ".hermes" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return load_validate(p)


class TestCITemplate:
    def test_job_names_exactly_canonical_list(self, tmp_path):
        m = manifest_with_all_gates(tmp_path)
        wf = yaml.safe_load(generate_workflow(m))
        jobs = list(wf["jobs"].keys())
        assert jobs == C1_GENERIC + C1_DECLARED

    def test_no_manifest_generic_jobs_only(self, tmp_path):
        m = load_validate(tmp_path / ".hermes" / "pipeline.yaml")
        wf = yaml.safe_load(generate_workflow(m))
        assert list(wf["jobs"].keys()) == C1_GENERIC

    def test_pull_request_and_push_triggers(self, tmp_path):
        m = manifest_with_all_gates(tmp_path)
        wf = yaml.safe_load(generate_workflow(m))
        # triggers parsed under on: (yaml 1.1 key mangling guard)
        trig = wf.get("on") or wf.get(True) or {}
        assert set(trig) == {"pull_request", "push"}
        push = trig.get("push") or {}
        assert "branches" in push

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
        p = tmp_path / ".hermes" / "pipeline.yaml"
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
        assert "HPIPE_DIFF_SOURCE" in text
        assert "Resolve and fetch the diff source" in text
        # the PR path names the PR's own base ref
        assert "github.event.pull_request.base.ref" in text
        # and the push path names the SHA the push actually moved over,
        # because origin/<default>...HEAD is empty by construction
        assert "github.event.before" in text

    def test_push_path_names_the_push_base(self, tmp_path):
        text = (
            "version: 1\n"
            "repo: { owner: acme, name: widgets, default_branch: trunk }\n"
        )
        p = tmp_path / ".hermes" / "pipeline.yaml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        m = load_validate(p)
        generated = generate_workflow(m)
        # the default branch still selects WHICH pushes run; it is not the diff
        assert "trunk" in generated
        assert "refs/remotes/origin/push-base...HEAD" in generated

    def test_declared_jobs_do_not_get_a_diff_step(self, tmp_path):
        """Only the generic gates read a diff; a lint job has none to name."""
        m = manifest_with_all_gates(tmp_path)
        wf = yaml.safe_load(generate_workflow(m))
        lint_steps = [s.get("name") for s in wf["jobs"]["lint"]["steps"]]
        assert "Resolve and fetch the diff source" not in lint_steps
        assert not any(
            "HPIPE_DIFF_SOURCE" in str(s) for s in wf["jobs"]["lint"]["steps"]
        )

    def test_generated_workflow_is_valid_yaml(self, tmp_path):
        """The emitted YAML must still parse after the multi-line run block."""
        m = manifest_with_all_gates(tmp_path)
        wf = yaml.safe_load(generate_workflow(m))
        g0_job = wf["jobs"]["g0-laziness"]
        step_names = [s.get("name") for s in g0_job["steps"]]
        assert "Resolve and fetch the diff source" in step_names
        run_step = next(s for s in g0_job["steps"] if s.get("name") == "Run gate (vendored runner)")
        assert "HPIPE_DIFF_SOURCE" in run_step["env"]
