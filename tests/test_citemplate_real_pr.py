"""t_6493ed91 — the generated workflow must actually run on a real PR.

Four defects surfaced by the P6a pilot (janne022/skafferi PR #24), the first
repo where a generated `pipeline.yml` was asked to run on a real pull request.
Every fixture here mirrors the shape that reproduced its defect: a checkout with
no manifest at the root and the JS app under `web/`.

The git test near the bottom is the card's reproduction turned into a test.
"""

import subprocess
from pathlib import Path

import yaml

from agentic_pipeline.citemplate import generate_workflow
from agentic_pipeline.g0 import g0_scan
from agentic_pipeline.manifest import load_validate
from test_g0_diff import make_diff

GENERIC_JOBS = (
    "g0-laziness",
    "secrets",
    "db-guard",
    "pr-checklist",
    "supply-chain",
    "decision-citation",
)


def _manifest(root: Path, text: str):
    path = root / ".apipe" / "pipeline.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return load_validate(path)


def _skafferi_shaped(root: Path):
    """pnpm workspace under `web/`, no root manifest, both stacks declared."""
    (root / "web").mkdir(parents=True, exist_ok=True)
    (root / "web" / "package.json").write_text('{"name": "web"}\n')
    (root / "web" / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
    (root / "web" / ".nvmrc").write_text("24.21.0\n")
    return _manifest(
        root,
        "version: 1\n"
        "stacks: [python, node]\n"
        'gates:\n  unit: { cmd: "pytest -q" }\n',
    )


def _step(steps, needle):
    return next(s for s in steps if needle in str(s.get("uses", "")))


class TestGenericGateCheckoutHasFullHistory:
    """Defect 1: the job that reads the diff must be able to read it."""

    def test_every_generic_job_fetches_only_the_named_history(self, tmp_path):
        manifest = _skafferi_shaped(tmp_path)
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        for job in GENERIC_JOBS:
            checkout = _step(wf["jobs"][job]["steps"], "actions/checkout")
            assert checkout.get("with", {}).get("fetch-depth") == 1, job
            run = next(s["run"] for s in wf["jobs"][job]["steps"] if s.get("id") == "diff")
            assert "--unshallow" in run and 'origin "$refspec"' in run

    def test_declared_gate_checkout_is_left_unchanged(self, tmp_path):
        """Only the jobs that run the vendored diff reader need the history.

        `@v7` is the emitted floor here: this fixture declares no workflow of
        its own, so the generator has nothing newer to read (card t_e14ae0d5).
        """
        manifest = _skafferi_shaped(tmp_path)
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        assert wf["jobs"]["unit"]["steps"][0] == {"uses": "actions/checkout@v7"}

    def test_depth_one_clone_cannot_answer_the_generated_diff_command(self, tmp_path):
        """The card's reproduction, as a test.

        The emitted PR path is a three-dot spec, which needs the merge base;
        `actions/checkout` at its default depth leaves none, so the command the
        workflow runs fails. The targeted unshallow fetch restores the base.
        """
        origin = tmp_path / "origin"
        origin.mkdir()

        def run(*args, cwd=origin):
            subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)

        run("git", "init", "-q", "-b", "main")
        run("git", "config", "user.email", "t@example.com")
        run("git", "config", "user.name", "t")
        (origin / "a.txt").write_text("one\n")
        run("git", "add", "-A")
        run("git", "commit", "-qm", "one")
        run("git", "checkout", "-q", "-b", "feature")
        (origin / "b.txt").write_text("three\n")
        run("git", "add", "-A")
        run("git", "commit", "-qm", "three")
        run("git", "checkout", "-q", "main")

        emitted = generate_workflow(
            _manifest(tmp_path, "version: 1\n"), repo_root=tmp_path
        )
        assert (
            "refs/remotes/origin/$APIPE_BASE_REF...HEAD"
            in emitted
        )
        spec = "refs/remotes/origin/main...HEAD"

        shallow = tmp_path / "shallow"
        run(
            "git", "clone", "--quiet", "--depth=1", "--single-branch",
            "-b", "feature", f"file://{origin}", str(shallow),
        )
        run("git", "remote", "set-branches", "origin", "*", cwd=shallow)
        run("git", "fetch", "--no-tags", "--quiet", "origin", cwd=shallow)
        failed = subprocess.run(
            ["git", "diff", "--unified=0", spec],
            cwd=shallow, capture_output=True, text=True,
        )
        assert failed.returncode != 0, failed.stdout
        assert "no merge base" in failed.stderr

        # Fetch only the named base and complete the shallow history.
        run("git", "fetch", "--unshallow", "--quiet", "origin",
            "+refs/heads/main:refs/remotes/origin/main", cwd=shallow)
        ok = subprocess.run(
            ["git", "diff", "--unified=0", spec],
            cwd=shallow, capture_output=True, text=True,
        )
        assert ok.returncode == 0, ok.stderr
        assert "b.txt" in ok.stdout


class TestPushEventNamesThePushedRange:
    """t_82bbec73: a push-to-default run has a base — the previous tip.

    `origin/<default>...HEAD` on a push is HEAD against itself: the workflow's
    own `Fetch the base ref` step leaves the default ref at HEAD, so every
    post-merge run scanned 0 files and reported success. The push event does
    carry a base — `github.event.before` — so the push variant names
    `before..HEAD` instead. Two dots, because a rebase-merge rewrites history:
    `before` is not an ancestor, so a three-dot spec would widen the diff to
    already-merged commits.
    """

    def test_generic_jobs_name_the_pushed_range_and_fetch_it(self, tmp_path):
        """One assertion per way this regresses: the spec, and the depth.

        `before` sits outside a depth-1 clone, so naming the pushed range is
        only honest if the checkout that runs it can resolve it.
        """
        manifest = _skafferi_shaped(tmp_path)
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        for job in GENERIC_JOBS:
            steps = wf["jobs"][job]["steps"]
            source = next(
                s for s in steps
                if s.get("name") == "Resolve and fetch the diff source"
            )
            assert '"source=refs/remotes/origin/push-base..HEAD"' in source["run"], job
            assert "origin/main...HEAD" not in source["run"], job
            checkout = _step(steps, "actions/checkout")
            assert checkout.get("with", {}).get("fetch-depth") == 1, job
            assert "--unshallow" in source["run"]

    def test_a_depth_one_clone_cannot_resolve_the_pushed_base(self, tmp_path):
        """The emitted depth is load-bearing: `before` is not in a shallow clone."""
        origin = tmp_path / "origin"
        origin.mkdir()

        def run(*args, cwd=origin):
            subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)

        run("git", "init", "-q", "-b", "main")
        run("git", "config", "user.email", "t@example.com")
        run("git", "config", "user.name", "t")
        (origin / "a.txt").write_text("one\n")
        run("git", "add", "-A")
        run("git", "commit", "-qm", "one")
        (origin / "b.txt").write_text("two\n")
        run("git", "add", "-A")
        run("git", "commit", "-qm", "two")
        before = subprocess.run(
            ["git", "rev-parse", "HEAD~1"], cwd=origin,
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        spec = f"{before}..HEAD"

        shallow = tmp_path / "shallow_push"
        run("git", "clone", "--quiet", "--depth=1", "--single-branch",
            "-b", "main", f"file://{origin}", str(shallow))
        failed = subprocess.run(
            ["git", "diff", "--unified=0", spec],
            cwd=shallow, capture_output=True, text=True,
        )
        assert failed.returncode != 0, failed.stdout

        # Fetch the exact prior commit rather than every remote branch.
        run("git", "fetch", "--unshallow", "--quiet", "origin",
            f"+{before}:refs/remotes/origin/push-base", cwd=shallow)
        ok = subprocess.run(
            ["git", "diff", "--unified=0", spec],
            cwd=shallow, capture_output=True, text=True,
        )
        assert ok.returncode == 0, ok.stderr
        assert "b.txt" in ok.stdout


class TestNodeSetupFollowsTheManifest:
    """Defect 2: the node setup must point at the repo's manifest, not the root."""

    def test_web_manifest_emits_path_qualified_node_setup(self, tmp_path):
        manifest = _skafferi_shaped(tmp_path)
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        steps = wf["jobs"]["g0-laziness"]["steps"]

        assert _step(steps, "pnpm/action-setup")["with"]["package_json_file"] == (
            "web/package.json"
        )
        node = _step(steps, "actions/setup-node")["with"]
        assert node["node-version-file"] == "web/.nvmrc"
        assert node["cache"] == "pnpm"
        assert node["cache-dependency-path"] == "web/pnpm-lock.yaml"
        assert "node-version" not in node  # no more hardcoded 22

    def test_root_manifest_keeps_the_current_shape(self, tmp_path):
        (tmp_path / "package.json").write_text('{"name": "app"}\n')
        (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
        manifest = _manifest(tmp_path, "version: 1\nstacks: [node]\n")
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        steps = wf["jobs"]["g0-laziness"]["steps"]

        # root-shaped, `with:` carries only the per-job dest (#299); the majors
        # are the floor of t_e14ae0d5, this fixture declaring no workflow of its own.
        assert _step(steps, "pnpm/action-setup") == {
            "uses": "pnpm/action-setup@v6",
            "with": {"dest": "${{ runner.temp }}/setup-pnpm"},
        }
        assert _step(steps, "actions/setup-node") == {
            "uses": "actions/setup-node@v7",
            "with": {"node-version": 22, "cache": "pnpm"},
        }

    def test_root_nvmrc_is_honoured_too(self, tmp_path):
        (tmp_path / "package.json").write_text('{"name": "app"}\n')
        (tmp_path / ".nvmrc").write_text("24.21.0\n")
        manifest = _manifest(tmp_path, "version: 1\nstacks: [node]\n")
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        node = _step(wf["jobs"]["g0-laziness"]["steps"], "actions/setup-node")
        assert node["with"]["node-version-file"] == ".nvmrc"

    def test_an_installed_copy_is_not_the_repo_manifest(self, tmp_path):
        """`node_modules/**/package.json` is a dependency, not the repo's project."""
        (tmp_path / "node_modules" / "dep").mkdir(parents=True)
        (tmp_path / "node_modules" / "dep" / "package.json").write_text(
            '{"name": "dep"}\n'
        )
        manifest = _manifest(tmp_path, "version: 1\nstacks: [node]\n")
        text = generate_workflow(manifest, repo_root=tmp_path)
        assert "package_json_file" not in text
        assert "node-version: 22" in text


class TestDeclaringNodeKeepsTheJobsRunnable:
    """Defect 3: `stacks` may pick the g0 rules; it must not break the jobs."""

    NINE_CONTROLS = (
        ["export function RecipeEditor() {", "  return <form>"]
        + [f'    <input name="f{i}" />' for i in range(9)]
        + ["  </form>;", "}"]
    )

    def test_node_rules_and_runnable_jobs_coexist(self, tmp_path):
        manifest = _skafferi_shaped(tmp_path)  # stacks: [python, node]
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        for job in GENERIC_JOBS:
            pnpm = _step(wf["jobs"][job]["steps"], "pnpm/action-setup")
            assert pnpm["with"]["package_json_file"] == "web/package.json", job

        diff = make_diff([("web/src/RecipeForm.tsx", self.NINE_CONTROLS, [])])
        res = g0_scan(diff, stacks=manifest.stacks)
        assert [v.rule for v in res.warnings] == ["ui-field-count"]

    def test_the_ui_rules_are_not_gated_by_stacks(self):
        """Re-measured, not quoted: the card records that the g0 UI rules only
        fire when `node` is declared. They in fact run for every changed JS/TS
        file, whatever `stacks` says — so the only half of the coupling that
        ever broke the generated jobs was the CI setup. Pinned so a future
        change that DOES gate them is a deliberate one, not a silent flip.
        """
        diff = make_diff([("web/src/RecipeForm.tsx", self.NINE_CONTROLS, [])])
        assert [v.rule for v in g0_scan(diff, stacks=[]).warnings] == ["ui-field-count"]
        assert [v.rule for v in g0_scan(diff, stacks=["python"]).warnings] == [
            "ui-field-count"
        ]


class TestOneCheckoutPerJob:
    """t_ae1fef92: `_setup_steps` emitted one `actions/checkout` per entry in
    `stacks:` instead of one per job.

    A second stack entry is not a second clone. On a two-stack repo every job
    paid two checkouts, and once t_6493ed91 made the generic checkouts deep
    (`fetch-depth: 0`) that was two full-history clones per job.
    """

    @staticmethod
    def _checkouts(steps):
        return [s for s in steps if "actions/checkout" in str(s.get("uses", ""))]

    def test_every_job_checks_out_exactly_once(self, tmp_path):
        manifest = _skafferi_shaped(tmp_path)  # stacks: [python, node]
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        assert len(wf["jobs"]) == 7  # 6 generic + the declared unit gate
        for job, spec in wf["jobs"].items():
            assert len(self._checkouts(spec["steps"])) == 1, job

    def test_the_generic_jobs_single_checkout_is_shallow(self, tmp_path):
        """The later explicit fetch supplies history only for the needed base."""
        manifest = _skafferi_shaped(tmp_path)
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        for job in GENERIC_JOBS:
            (checkout,) = self._checkouts(wf["jobs"][job]["steps"])
            assert checkout["with"]["fetch-depth"] == 1, job

    def test_the_declared_jobs_single_checkout_stays_bare(self, tmp_path):
        """The depth is per job, not per repo: a declared gate reads the tree."""
        manifest = _skafferi_shaped(tmp_path)
        wf = yaml.safe_load(generate_workflow(manifest, repo_root=tmp_path))
        (checkout,) = self._checkouts(wf["jobs"]["unit"]["steps"])
        assert checkout == {"uses": "actions/checkout@v7"}
