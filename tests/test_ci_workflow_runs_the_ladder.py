"""The generated workflow must actually be able to FAIL (card t_9e963c3f).

`.github/workflows/ci.yml` ran only `pytest`, so a gate failure on a line a PR
added was invisible to the authority meant to check it. These tests pin the
properties that make the ladder real in CI, each measured on this host:

- the diff resolves at all (a shallow clone cannot compute a merge base);
- the runner's only dependency is installed, or the gate never runs;
- the run NAMES the base and the command, on the path CI uses;
- a SKIP is reported as a SKIP, not as green;
- every job name is the canonical C1 string.

Each behavioural test runs the real committed vendored runner, not a string
match on a file, so what CI executes is what is asserted. The job-name tests
compare against the toolkit's own list, so a rename upstream fails here.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agentic_pipeline.citemplate import generate_workflow
from agentic_pipeline.manifest import (
    CANONICAL_GENERIC, GATE_KEYS, LADDER_ORDER, load_validate,
)

REPO = Path(__file__).resolve().parent.parent

# Assembled, not pasted: a literal secret-shaped string in this file is a real
# `secrets` violation, so the commit that proves the gate fails is a commit
# the gate rejects. The pragma records why; see tests/test_ci_run_receipts.py
# for the fixture itself.
_SECRET_HEAD, _SECRET_TAIL = "zXq83Kd9", "1LpQw7ZrTb4MnVc6Yh"
# g0:allow:secrets t_9e963c3f
_SECRET_LINE = f'TOKEN = "{_SECRET_HEAD + _SECRET_TAIL}"'  # g0:allow:secrets t_9e963c3f

# The canonical ladder, read from the toolkit — not restated here. A rename in
# manifest.py must fail this file; a copy of the list would drift silently.
CANONICAL = list(CANONICAL_GENERIC) + [k.replace("_", "-") for k in GATE_KEYS]


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False
    )


def _manifest(tmp_path: Path) -> object:
    p = tmp_path / ".apipe" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        "version: 1\nrepo: { owner: acme, name: widgets, default_branch: main }\n"
        'gates:\n  unit: { cmd: "pytest -q" }\n',
        encoding="utf-8",
    )
    return load_validate(p)


def _steps(wf: dict, gate: str) -> list[dict]:
    return wf["jobs"][gate]["steps"]


def _run_of(wf: dict, gate: str, step_name: str) -> str:
    step = next(s for s in _steps(wf, gate) if s.get("name") == step_name)
    return step.get("run", "")


def _ci_checkout(tmp_path: Path, name: str) -> Path:
    """A checkout carrying the COMMITTED vendored tree — the files CI runs."""
    checkout = tmp_path / name
    checkout.mkdir()
    target = checkout / ".apipe" / "pipeline"
    target.mkdir(parents=True, exist_ok=True)
    for src in sorted((REPO / ".apipe" / "pipeline").rglob("*.py")):
        # rglob, not iterdir: running the runner from this directory leaves a
        # `__pycache__` behind, and a directory is not a file to copy.
        (target / src.name).write_text(src.read_text(encoding="utf-8"),
                                       encoding="utf-8")
    (checkout / ".apipe" / "pipeline.yaml").write_text(
        'version: 1\ngates:\n  unit: { cmd: "pytest -q" }\n', encoding="utf-8"
    )
    _git(checkout, "init", "-q", "-b", "main")
    _git(checkout, "config", "user.name", "t")
    _git(checkout, "config", "user.email", "t@example.com")
    (checkout / "app.py").write_text("VALUE = 1\n")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-q", "-m", "base")
    _git(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(checkout, "checkout", "-q", "-b", "feature")
    (checkout / "app.py").write_text(f"VALUE = 1\n{_SECRET_LINE}\n")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-q", "-m", "add a token")
    return checkout


def _run_vendored(checkout: Path, gate: str, **env_extra) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(checkout.parent),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        **env_extra,
    }
    return subprocess.run(
        [sys.executable, str(checkout / ".apipe" / "pipeline" / "run_gate.py"), gate],
        cwd=checkout, env=env, capture_output=True, text=True, timeout=180,
    )


class TestTheDiffResolvesInACIClone:
    """AC1 (mechanism): the workflow's checkout must be able to diff.

    Measured here: in the shallow clone actions/checkout produces by default,
    `git diff refs/remotes/origin/main...HEAD` exits 128 ("no merge base")
    because the base history is not in the object store — the gate would have
    no diff to scan. With full history it exits 0 and sees the real hit.
    """

    def test_checkout_fetches_enough_history_for_a_three_dot_diff(self, tmp_path):
        """Every diff-reading job unshallows its explicit base ref.

        `git diff <base>...HEAD` needs the merge base; at checkout's default
        depth it exits 128 ("no merge base") and the gate has no diff to scan.
        Measured: shallow -> git diff exits 128; targeted unshallow -> rc 0.
        The declared gates read the working tree only, so they stay shallow.
        """
        wf = yaml.safe_load(generate_workflow(_manifest(tmp_path)))
        for gate, job in wf["jobs"].items():
            checkout = next(
                (s for s in job["steps"]
                 if str(s.get("uses", "")).startswith("actions/checkout")), None
            )
            assert checkout is not None, f"job '{gate}' does not check out"
            if gate in CANONICAL_GENERIC:
                assert checkout.get("with", {}).get("fetch-depth") == 1
                assert "--unshallow" in _run_of(wf, gate, "Resolve and fetch the diff source")
            else:
                # a declared gate runs the repo's own command in the tree;
                # history would be dead weight, so the generator omits it
                assert "with" not in checkout, gate

    def test_the_fetch_names_the_base_ref_it_needs(self, tmp_path):
        """A fetch that cannot name the base leaves the diff unresolvable.

        Measured: in the narrow-refspec clone actions/checkout configures for a
        pull_request event, a bare `git fetch origin` does NOT create
        `origin/<base>`, so the diff names a ref that does not exist.
        """
        wf = yaml.safe_load(generate_workflow(_manifest(tmp_path)))
        run = _run_of(wf, "secrets", "Resolve and fetch the diff source")
        assert "git fetch" in run
        assert "+refs/heads/" in run and "refs/remotes/origin/" in run, (
            "the fetch does not name the base ref explicitly, so it cannot "
            "create the remote-tracking ref the diff names:\n" + run
        )

    def test_the_push_variant_scans_what_it_pushed(self, tmp_path):
        """A push to the default branch must not diff against itself.

        Measured: `origin/<default>...HEAD` on a push to that branch is empty
        by construction, so every push run reported EMPTY and the ladder read
        as green having scanned nothing. The event's own `before` SHA is the
        base that was actually pushed over.
        """
        wf = yaml.safe_load(generate_workflow(_manifest(tmp_path)))
        step = next(s for s in wf["jobs"]["secrets"]["steps"]
                    if s.get("name") == "Resolve and fetch the diff source")
        assert step["env"]["APIPE_BEFORE"] == "${{ github.event.before }}", (
            "the push variant diffs the default branch against itself, which "
            "is empty by construction; the push event carries the base SHA it "
            "really moved over as `before`"
        )


class TestTheRunnerCanStart:
    """AC1 (mechanism): the gate job must be able to run the gate at all."""

    def test_every_generic_job_installs_the_runners_only_dependency(self, tmp_path):
        """The vendored runner needs pyyaml and nothing else.

        Measured: running it in a bare checkout dies with
        `ModuleNotFoundError: No module named 'yaml'` before a single gate
        runs — a job that cannot start cannot fail, so it reports green.
        """
        wf = yaml.safe_load(generate_workflow(_manifest(tmp_path)))
        for gate in CANONICAL_GENERIC:
            installs = " ".join(
                s.get("run", "") for s in _steps(wf, gate)
            )
            assert "pyyaml" in installs.lower(), (
                f"job '{gate}' never installs pyyaml, the vendored runner's "
                "only dependency; it exits 1 on import before any gate runs"
            )


class TestTheRunNamesWhatItScanned:
    """AC4 / D-CI.2: the CI path prints the resolved base and the command.

    The resolved path already did this (t_2f933f3c). The path CI actually
    uses — `APIPE_DIFF_SOURCE`, set by the generated workflow — did not: it
    printed only the gate report, so a CI log could not say what was scanned.
    """

    def test_named_diff_source_is_echoed_into_the_log(self, tmp_path):
        checkout = _ci_checkout(tmp_path, "named")
        proc = _run_vendored(checkout, "secrets",
                             APIPE_DIFF_SOURCE="origin/main...HEAD")
        combined = proc.stdout + proc.stderr
        assert "origin/main" in combined, (
            "the CI path (APIPE_DIFF_SOURCE) did not print the base it "
            f"scanned against. Output was:\n{combined}"
        )
        assert "git diff --unified=0" in combined, (
            f"the CI path did not print the exact diff command:\n{combined}"
        )
        assert proc.returncode == 1, (
            f"a real secrets hit must exit non-zero; got {proc.returncode}\n"
            f"{combined}"
        )

    def test_a_bad_line_cannot_pass(self, tmp_path):
        """The card's premise, end to end: a secrets hit FAILS the CI path."""
        checkout = _ci_checkout(tmp_path, "bad")
        proc = _run_vendored(checkout, "secrets",
                             APIPE_DIFF_SOURCE="origin/main...HEAD")
        assert proc.returncode != 0
        assert "FAIL: secrets" in proc.stdout + proc.stderr
        assert "GATE:secrets:api-key" in proc.stdout + proc.stderr


class TestSkipsAreVisible:
    """AC5 / D-CI.3: the workflow publishes a summary that shows SKIP as SKIP.

    The summary's CONTENT is asserted in tests/test_ci_run_receipts.py against
    the real runner; what is asserted here is that the generated workflow
    gives the runner a summary to write to at all.
    """

    def test_workflow_publishes_the_summary(self, tmp_path):
        wf = yaml.safe_load(generate_workflow(_manifest(tmp_path)))
        for gate in CANONICAL_GENERIC:
            run_step = next(
                (s for s in _steps(wf, gate) if s.get("name") ==
                 "Run gate (vendored runner)"), None
            )
            assert run_step is not None, f"job '{gate}' never runs the runner"
            # GITHUB_STEP_SUMMARY is set by Actions itself; a workflow cannot
            # set it. What it must do is NOT strip it, and must not put the
            # summary behind a conditional that skips it on the push event.
            assert "GITHUB_STEP_SUMMARY" not in str(run_step.get("env", {}))


class TestJobNamesAreCanonical:
    """AC2: job names == the toolkit's canonical list, exactly.

    A rename upstream must fail here rather than silently desynchronising
    CI's check names from the names a ruleset requires.
    """

    def test_the_ladder_the_runner_executes_is_the_ladder_ci_names_jobs_after(
        self, tmp_path
    ):
        """CANONICAL_GENERIC (what CI calls) and LADDER_ORDER (what runs) agree.

        `apipe ci-template` names one job per `CANONICAL_GENERIC` entry, and
        `run_checks` builds its plan from `LADDER_ORDER`. Two lists, one
        ladder: a gate added to only one of them produces a CI job that
        cannot pass (the name is not in the plan — see
        `test_a_gate_name_that_is_not_in_the_plan_is_a_config_error`) or a
        gate that runs and is never reported. Because both feeds are the same
        ladder, this is asserted rather than left to review.

        The review that prompted this named `runner.GENERIC_ORDER` as the
        second list; that constant is dead code — nothing reads it, and
        `LADDER_ORDER` is what `plan_gates` iterates.
        """
        generic_in_plan = [name for name, kind in LADDER_ORDER if kind == "generic"]
        assert generic_in_plan == list(CANONICAL_GENERIC), (
            f"the generic gates CI names jobs after ({list(CANONICAL_GENERIC)}) "
            f"are not the generic gates the runner executes ({generic_in_plan}); "
            "a job for a gate the runner cannot plan exits 2, and a gate the "
            "runner plans with no job is one no reviewer sees in the checks list"
        )

    def test_generated_job_names_equal_the_toolkit_list(self, tmp_path):
        wf = yaml.safe_load(generate_workflow(_manifest(tmp_path)))
        # generics always; declared only what the manifest declares.
        assert list(wf["jobs"].keys()) == list(CANONICAL_GENERIC) + ["unit"]
        for key, job in wf["jobs"].items():
            assert job["name"] == key, (
                f"job key '{key}' has display name '{job['name']}'; a ruleset "
                "keys required contexts on the display name, so the two must "
                "be one string"
            )

    def test_this_repositorys_committed_workflow_matches_the_generator(self):
        """The committed workflow is what CI runs, so it is the thing pinned.

        Without this, a hand-edited `.github/workflows/` drifts from
        `apipe ci-template` and no other test in the suite can see it.
        """
        committed = REPO / ".github" / "workflows" / "pipeline.yml"
        assert committed.exists(), (
            "no generated pipeline.yml is committed, so the gate ladder the "
            "card wires in is not what CI runs"
        )
        text = committed.read_text(encoding="utf-8")
        assert "# Generated by apipe ci-template" in text, (
            "the committed pipeline.yml was hand-edited; regenerate it with "
            "`apipe ci-template` so there is one source of truth"
        )
        wf = yaml.safe_load(text)
        assert list(wf["jobs"].keys()) == list(CANONICAL_GENERIC) + [
            "lint", "unit", "unit-graph", "e2e",
        ], (
            "the committed .github/workflows/pipeline.yml no longer matches "
            "the canonical ladder; regenerate it with `apipe ci-template`"
        )

    def test_committed_workflow_is_exactly_what_the_generator_emits(self, tmp_path):
        """Byte equality, not just shape: a partial hand-edit must fail."""
        committed = REPO / ".github" / "workflows" / "pipeline.yml"
        if not committed.exists():
            pytest.skip("no generated pipeline.yml committed")
        repo_manifest = REPO / ".apipe" / "pipeline.yaml"
        if not repo_manifest.exists():
            pytest.skip("this repository declares no manifest")
        # `apipe ci-template --repo .` passes the checkout; the e2e job's
        # `setup: node` reads package.json / pnpm-lock.yaml from it.
        emitted = generate_workflow(load_validate(repo_manifest), REPO)
        assert committed.read_text(encoding="utf-8") == emitted, (
            ".github/workflows/pipeline.yml has drifted from "
            "`apipe ci-template`; CI runs the committed file, so a change "
            "made only in the generator is a change in a place that does not run"
        )

    def test_every_step_is_a_step(self, tmp_path):
        """A step runs an action or a command — never neither.

        GitHub rejects a workflow containing a step with no `uses` and no
        `run` at PARSE time: the whole file fails, zero jobs are created, and
        the run reports `startup_failure` with no failing job to point at.
        This is not hypothetical — PR #38 shipped exactly that, because
        `yaml.safe_load` accepts a `with`-only mapping happily and the
        structural assertions above cannot tell the difference.
        """
        for stacks in ([], ["python"], ["node"], ["dotnet"],
                       ["python", "node", "dotnet"]):
            p = tmp_path / ".apipe" / "pipeline.yaml"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(
                "version: 1\n"
                f"stacks: {stacks}\n"
                'gates:\n  unit: { cmd: "pytest -q" }\n',
                encoding="utf-8",
            )
            wf = yaml.safe_load(generate_workflow(load_validate(p)))
            for gate, job in wf["jobs"].items():
                for i, step in enumerate(job["steps"]):
                    assert "uses" in step or "run" in step, (
                        f"stacks={stacks} job '{gate}' step {i} is neither a "
                        f"`uses` nor a `run` step: {step}"
                    )


class TestDocClaimsOnANonEmptyDiff:
    """Issue #202: `doc-claims` exited 2 with no result line on a real diff.

    The gate is declared only by a `doc_claims:` block in the manifest. A repo
    without one has no such gate in its plan, so the runner exits 2 (config
    error). It recorded the reason only in the artifact, so the caller saw an
    exit code and nothing else.
    """

    def test_undeclared_gate_exits_2_and_says_why(self, tmp_path):
        checkout = _ci_checkout(tmp_path, "undeclared")
        proc = _run_vendored(checkout, "doc-claims",
                             APIPE_DIFF_SOURCE="origin/main...HEAD")
        assert proc.returncode == 2
        assert "config error" in proc.stderr
        assert "doc-claims" in proc.stderr

    def test_declared_gate_prints_a_result_line(self, tmp_path):
        checkout = _ci_checkout(tmp_path, "declared")
        (checkout / ".apipe" / "pipeline.yaml").write_text(
            'version: 1\ngates:\n  unit: { cmd: "pytest -q" }\n'
            'doc_claims:\n  markdown: ["**/*.md"]\n',
            encoding="utf-8",
        )
        proc = _run_vendored(checkout, "doc-claims",
                             APIPE_DIFF_SOURCE="origin/main...HEAD")
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "PASS: doc-claims" in proc.stdout
