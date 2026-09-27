"""citemplate — `hpipe ci-template`: generate .github/workflows/pipeline.yml.

One job per gate; job names EXACTLY the canonical names (C1). Triggers:
pull_request (opened/synchronize/reopened) + push to default_branch. The push
variant omits pr-checklist (expressed as a job-level `if` condition).
Per-stack setup steps; timeout-minutes from the GateSpec.
"""

from __future__ import annotations

from typing import Any

import yaml

# Pinned; flagged for janne's dep review (D9). The vendored runner imports
# yaml and nothing else outside the stdlib, so this is the whole dependency
# surface of a gate job.
PYYAML_PIN = "pyyaml==6.0.3"


def _setup_steps(stacks: list[str]) -> list[dict[str, Any]]:
    """Checkout + interpreter setup. `fetch-depth: 0` is not optional.

    A gate scans a diff, and a `base...HEAD` diff needs a merge base. The
    shallow clone actions/checkout produces by default does not contain the
    base history, so `git diff refs/remotes/origin/main...HEAD` exits 128
    ("no merge base") and the gate has nothing to scan — measured on this
    host, not assumed. Full history is the fix, so it is the default the
    generator emits.
    """
    steps: list[dict[str, Any]] = [
        {
            "uses": "actions/checkout@v4",
            "with": {"fetch-depth": "0"},
        },
    ]
    if "python" in stacks:
        # `uses` and `with` are ONE step. Splitting them into two list items
        # emits a `with`-only step, which is not a step at all: GitHub rejects
        # the whole workflow at parse time with zero jobs and a run
        # conclusion of `startup_failure` — measured on PR #38, where
        # `yaml.safe_load` was happy and Actions was not.
        steps += [
            {"uses": "actions/setup-python@v5", "with": {
                "python-version": "3.12",
                "cache": "pip",
            }},
        ]
    if "node" in stacks:
        steps += [
            {"uses": "actions/checkout@v4", "with": {"fetch-depth": "0"}},
            {"uses": "pnpm/action-setup@v4"},
            {"uses": "actions/setup-node@v4", "with": {
                "node-version": "22",
                "cache": "pnpm",
            }},
        ]
    if "dotnet" in stacks:
        steps += [
            {"uses": "actions/checkout@v4", "with": {"fetch-depth": "0"}},
            {"uses": "actions/setup-dotnet@v4", "with": {"dotnet-version": "9.0.x"}},
        ]
    return steps


def _pyyaml_install() -> list[dict[str, str]]:
    """The vendored runner is Python and pyyaml is its only dependency.

    Emitted for every generic job regardless of the declared stacks: a repo
    declaring `stacks: [node]` still runs a Python gate, and a gate job that
    cannot import yaml dies before a single gate runs — which reads as a
    failure of the code under review rather than of the job.
    """
    return [{
        "name": "Install pyyaml (pinned)",
        "run": "python -m pip install " + PYYAML_PIN,
    }]


def _uv_install() -> list[dict[str, str]]:
    """Put uv on PATH for a python-stack job.

    A repo that pins its toolchain in `uv.lock` writes its declared gate
    commands as `uv run ...`, and a job that does not provide uv fails with
    `uv: command not found` (exit 127) — measured on PR #38. `pipx` needs no
    Python of its own and is what this repo's pre-existing ci.yml already
    uses, so the two agree.
    """
    return [{
        "name": "Install uv",
        "run": "pipx install uv",
    }]


def _diff_source_steps() -> list[dict]:
    """Name the diff for the CI run and fetch the ref it names.

    One step, because the refspec and the diff that consumes it must be
    computed from the same variable — splitting them across two steps means
    threading one through `$GITHUB_OUTPUT` and hoping the two halves stay in
    step. Both were separately wrong (card t_9e963c3f, measured):

    - the diff base. On a push to the default branch, `origin/<default>...HEAD`
      is empty BY CONSTRUCTION, so the run reported EMPTY and the ladder read
      as green having scanned nothing. The push event carries the base it
      really moved over as `before`. A branch-creation push has an all-zero
      `before`; the fetch then fails loudly, which is the correct outcome
      because there is no base to scan against.
    - the fetch. A bare `git fetch origin` does not create `origin/<base>` in
      the narrow-refspec clone actions/checkout configures for a pull_request
      event, so the diff named a ref that did not exist. The refspec is named
      explicitly, and it always populates a remote-tracking ref so both events
      diff the same shape: `refs/remotes/origin/<name>...HEAD`.
    """
    return [{
        "name": "Resolve and fetch the diff source",
        "id": "diff",
        "run": (
            'if [ "${{ github.event_name }}" = "pull_request" ]; then\n'
            '  base="${{ github.event.pull_request.base.ref }}"\n'
            "  spec=+refs/heads/${base}:refs/remotes/origin/${base}\n"
            "  source=refs/remotes/origin/${base}...HEAD\n"
            "else\n"
            '  base="${{ github.event.before }}"\n'
            "  spec=+${base}:refs/remotes/origin/push-base\n"
            "  source=refs/remotes/origin/push-base...HEAD\n"
            "fi\n"
            'git fetch --no-tags --quiet origin "$spec"\n'
            'echo "source=${source}" >> "$GITHUB_OUTPUT"\n'
            'echo "base=${base}" >> "$GITHUB_OUTPUT"'
        ),
    }]


class _WorkflowDumper(yaml.SafeDumper):
    """Keeps a multi-line `run:` shell block readable as a literal block.

    Only strings that actually contain a newline are styled: registering this
    for `str` wholesale quotes every mapping KEY too, which turns a workflow
    a human reads while debugging a red run into noise.
    """


def _literal_when_multiline(dumper, data: str):
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


# Registered on the SUBCLASS, not on yaml.SafeDumper: add_representer mutates
# the class it is called on, and doing that to the global SafeDumper would
# change how every other yaml.dump in this process formats a string.
_WorkflowDumper.add_representer(str, _literal_when_multiline)


def generate_workflow(manifest, repo: dict[str, str] | None = None) -> str:
    """Emit pipeline.yml from the manifest's gate plan.

    One job per gate, job names exactly the canonical names. The document is
    built as data and serialised by pyyaml rather than assembled from
    indented strings: the previous hand-rolled emitter had to be told not to
    emit a blank line after `jobs:` because one would re-root every job key
    at the top level of the parsed document, which is a class of bug a
    serializer does not have.
    """
    from .manifest import plan_gates

    plan = plan_gates(manifest)
    stacks = manifest.stacks or []
    default_branch = manifest.default_branch or "main"

    jobs: dict[str, Any] = {}
    for gate in plan:
        name = gate["name"]
        job: dict[str, Any] = {
            "name": name,
            "runs-on": "ubuntu-latest",
            "timeout-minutes": gate.get("timeout_minutes", 15),
        }
        if name == "pr-checklist":
            # Push variant omits pr-checklist: run only on pull_request.
            job["if"] = "github.event_name == 'pull_request'"
        steps: list[dict] = list(_setup_steps(stacks))
        if gate["kind"] == "generic":
            # The vendored runner reads the diff itself; name it so the run
            # is a receipt rather than an assertion (D-DIFF.4).
            steps += _diff_source_steps()
            steps += _pyyaml_install()
            steps.append({
                "name": "Run gate (vendored runner)",
                "env": {"HPIPE_DIFF_SOURCE": "${{ steps.diff.outputs.source }}"},
                "run": f"python .hermes/pipeline/run_gate.py {name}",
            })
        else:
            workdir = gate.get("workdir", ".")
            # A declared gate runs the repo's own command, which for a uv
            # project is `uv run ...`; the job has to provide uv first.
            if "python" in stacks and "uv" in gate["cmd"]:
                steps += _uv_install()
            run_step: dict[str, Any] = {
                "name": f"Run {name}",
                "run": gate["cmd"],
            }
            if workdir not in (".", ""):
                run_step["working-directory"] = workdir
            steps.append(run_step)
            if name == "e2e" and gate.get("services"):
                steps.append({
                    "name": "Compose up/down handled by the runner",
                    "run": "true",
                })
        job["steps"] = steps
        jobs[name] = job

    document = {
        "name": "pipeline",
        "on": {
            "pull_request": {"types": ["opened", "synchronize", "reopened"]},
            "push": {"branches": [default_branch]},
        },
        "permissions": {"contents": "read"},
        "jobs": jobs,
    }

    body = yaml.dump(
        document,
        Dumper=_WorkflowDumper,
        sort_keys=False,
        default_flow_style=False,
        width=1000,
    )
    return (
        "# Generated by hpipe ci-template — do not edit by hand.\n" + body
    )
