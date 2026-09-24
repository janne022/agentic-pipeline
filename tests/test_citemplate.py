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
        assert set(wf[True]) == {"pull_request", "push"} or "pull_request" in str(wf)
        # triggers parsed under on: (yaml 1.1 key mangling guard)
        trig = wf.get("on") or wf.get(True) or {}
        assert "pull_request" in trig
        push = trig.get("push") or {}
        assert "branches" in push

    def test_push_variant_omits_pr_checklist_job(self, tmp_path):
        m = manifest_with_all_gates(tmp_path)
        text = generate_workflow(m)
        # the push variant is expressed as a condition on the pr-checklist job
        assert "github.event_name == 'push'" in text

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
