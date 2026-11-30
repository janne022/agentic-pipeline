"""t_e14ae0d5 — the emitted workflow pins uv and keeps up with the repo's actions.

Two template-surface gaps the four t_6493ed91 defects did not cover, both
measured on the P6a pilot's generated `pipeline.yml` (janne022/skafferi PR #24
at 03db000e):

1. v1 emitted no uv setup, so the pilot's `unit` gate bootstrapped uv itself
   with `curl -LsSf https://astral.sh/uv/install.sh | sh` — a remote script
   piped into a shell on every PR.
2. v1 emitted `actions/checkout@v4`/`actions/setup-python@v5` (`pnpm/action-setup@v4`,
   `actions/setup-node@v4`) while the pilot's own `ci-cd.yml` already ran
   `@v7`/`@v7`/`@v6`/`@v7`, so a repo with an action-staleness tripwire over
   `.github/workflows/*` goes red on its adoption PR.

The fixtures mirror the pilot: the repo's own `ci-cd.yml` sits next to the
generated `pipeline.yml`.
"""

import re

import yaml

from agentic_pipeline.citemplate import _setup_steps, generate_workflow
from agentic_pipeline.manifest import load_validate

GENERIC_JOBS = (
    "g0-laziness",
    "secrets",
    "db-guard",
    "pr-checklist",
    "supply-chain",
    "decision-citation",
)
ALL_JOBS = GENERIC_JOBS + ("unit",)

# The pilot's `.github/workflows/ci-cd.yml`, trimmed to its `uses:` lines.
CI_CD = """\
name: CI/CD
on:
  pull_request:
    branches: [main]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: astral-sh/setup-uv@v10.2.0
        with:
          version: "0.12.19"
      - uses: actions/setup-python@v7
      - uses: pnpm/action-setup@v6
        with:
          package_json_file: web/package.json
      - uses: actions/setup-node@v7
"""

# The pilot's manifest once the template owns uv setup: no curl in the cmd.
MANIFEST = (
    "version: 1\n"
    "stacks: [python, node]\n"
    "gates:\n"
    '  unit: { cmd: "uv sync --frozen && uv run pytest -q" }\n'
)


def _manifest(root, text=MANIFEST):
    path = root / ".apipe" / "pipeline.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return load_validate(path)


def _ci_cd(root, text=CI_CD):
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True, exist_ok=True)
    (workflows / "ci-cd.yml").write_text(text)


def _skafferi_shaped(root):
    """JS workspace under `web/`, both stacks declared, the pilot's own CI."""
    (root / "web").mkdir(parents=True, exist_ok=True)
    (root / "web" / "package.json").write_text('{"name": "web"}\n')
    (root / "web" / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    (root / "web" / ".nvmrc").write_text("24.21.0\n")
    _ci_cd(root)
    return _manifest(root)


class TestPinnedUvSetup:
    """Defect 1: v1 emitted no uv setup, so consumers curl|sh'd one in."""

    def test_every_python_job_installs_uv_from_a_pin(self, tmp_path):
        manifest = _skafferi_shaped(tmp_path)
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        for job in ALL_JOBS:
            steps = wf["jobs"][job]["steps"]
            uv = [s for s in steps
                  if str(s.get("uses", "")).startswith("astral-sh/setup-uv@")]
            assert uv, job
            assert uv[0]["uses"] == "astral-sh/setup-uv@v10.2.0", job
            assert uv[0]["with"]["version"] == "0.12.19", job

    def test_the_emitted_workflow_never_pipes_a_remote_script(self, tmp_path):
        """`curl -LsSf https://astral.sh/uv/install.sh | sh` is the defect."""
        manifest = _skafferi_shaped(tmp_path)
        text = generate_workflow(manifest, repo_root=tmp_path)
        assert "astral.sh/uv/install.sh" not in text
        assert "| sh" not in text

    def test_a_repo_that_pins_no_uv_gets_the_documented_pin(self, tmp_path):
        """No workflows at all: the fallback is a pin, never a bootstrap."""
        manifest = _manifest(tmp_path)
        text = generate_workflow(manifest, repo_root=tmp_path)
        assert "astral-sh/setup-uv@v10.2.0" in text
        assert 'version: "0.12.19"' in text

    def test_the_repo_own_uv_version_wins(self, tmp_path):
        _ci_cd(tmp_path, CI_CD.replace("0.12.19", "0.11.7"))
        manifest = _manifest(tmp_path)
        text = generate_workflow(manifest, repo_root=tmp_path)
        assert 'version: "0.11.7"' in text

    def test_a_repo_ahead_of_the_fallback_keeps_its_uv_ref(self, tmp_path):
        """The repo's ref wins outright; only the version falls back."""
        _ci_cd(
            tmp_path,
            CI_CD.replace(
                '      - uses: astral-sh/setup-uv@v10.2.0\n'
                '        with:\n'
                '          version: "0.12.19"\n',
                "      - uses: astral-sh/setup-uv@v11.1.0\n",
            ),
        )
        manifest = _manifest(tmp_path)
        text = generate_workflow(manifest, repo_root=tmp_path)
        assert "astral-sh/setup-uv@v11.1.0" in text
        assert 'version: "0.12.19"' in text

    def test_a_malformed_with_block_is_not_a_crash(self, tmp_path):
        """A `with:` that is not a mapping must not take the generator down."""
        _ci_cd(tmp_path, CI_CD.replace('          version: "0.12.19"\n', ""))
        manifest = _manifest(tmp_path)
        text = generate_workflow(manifest, repo_root=tmp_path)
        assert "astral-sh/setup-uv@v10.2.0" in text

    def test_a_non_python_stack_gets_no_uv_step(self, tmp_path):
        (tmp_path / "package.json").write_text('{"name": "app"}\n')
        manifest = _manifest(tmp_path, "version: 1\nstacks: [node]\n")
        text = generate_workflow(manifest, repo_root=tmp_path)
        assert "setup-uv" not in text

    def test_the_step_is_a_pinned_action_not_a_shell_bootstrap(self, tmp_path):
        """`pip install uv==x` would be acceptable too; a bare script is not."""
        steps = _setup_steps(["python"], repo_root=None)
        joined = "\n".join(str(s) for s in steps)
        assert re.search(r"astral-sh/setup-uv@v\d+\.\d+\.\d+", joined), joined
        assert re.search(r"0\.12\.19", joined), joined


class TestActionMajorsKeepUpWithTheRepo:
    """Defect 2: an adoption PR must not introduce a stale action major."""

    def test_emitted_majors_are_not_older_than_the_repo_own(self, tmp_path):
        manifest = _skafferi_shaped(tmp_path)
        text = generate_workflow(manifest, repo_root=tmp_path)
        for ref in ("actions/checkout@v7", "actions/setup-python@v7",
                    "pnpm/action-setup@v6", "actions/setup-node@v7"):
            assert ref in text, ref
        for stale in ("actions/checkout@v4", "actions/setup-python@v5",
                      "pnpm/action-setup@v4", "actions/setup-node@v4"):
            assert stale not in text, stale

    def test_a_repo_ahead_of_the_floor_wins(self, tmp_path):
        """The floor is a floor: a repo on `@v9` must not be dragged back."""
        _ci_cd(tmp_path, CI_CD.replace("@v7", "@v9").replace("@v6", "@v9"))
        manifest = _manifest(tmp_path)
        text = generate_workflow(manifest, repo_root=tmp_path)
        assert "actions/checkout@v9" in text
        assert "actions/setup-node@v9" in text
        assert "pnpm/action-setup@v9" in text
        assert "actions/setup-python@v9" in text

    def test_a_repo_with_no_workflows_gets_the_current_floor(self, tmp_path):
        manifest = _manifest(tmp_path)
        text = generate_workflow(manifest, repo_root=tmp_path)
        for ref in ("actions/checkout@v7", "actions/setup-python@v7",
                    "pnpm/action-setup@v6", "actions/setup-node@v7"):
            assert ref in text, ref
        for stale in ("actions/checkout@v4", "actions/setup-python@v5"):
            assert stale not in text, stale

    def test_a_stale_generated_workflow_does_not_lower_the_majors(self, tmp_path):
        """A v1 `pipeline.yml` still on the checkout is read, and loses to the
        floor — so regenerating an old adoption cannot emit `@v4` again."""
        workflows = tmp_path / ".github" / "workflows"
        workflows.mkdir(parents=True, exist_ok=True)
        (workflows / "pipeline.yml").write_text(
            "name: pipeline\njobs:\n  unit:\n    steps:\n"
            "      - uses: actions/checkout@v4\n"
            "      - uses: actions/setup-python@v5\n"
        )
        manifest = _manifest(tmp_path)
        text = generate_workflow(manifest, repo_root=tmp_path)
        assert "actions/checkout@v7" in text
        assert "actions/setup-python@v7" in text

    def test_no_setup_for_an_unknown_stack_is_a_checkout_at_the_floor(self):
        assert _setup_steps(["go"]) == [{"uses": "actions/checkout@v7"}]
