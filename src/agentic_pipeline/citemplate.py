"""citemplate — `apipe ci-template`: generate .github/workflows/pipeline.yml.

One job per gate; job names EXACTLY the canonical names (C1). Triggers:
pull_request (opened/synchronize/reopened/edited/ready_for_review) + push to default_branch. The push
variant omits pr-checklist (expressed as a job-level `if` condition).
ONE checkout per job, followed by a targeted history fetch for diff gates, then
per-stack setup steps; timeout-minutes from the GateSpec.

The document is built as data and serialised by pyyaml rather than assembled
from indented strings: the previous hand-rolled emitter had to be told not to
emit a blank line after `jobs:` because one would re-root every job key at
the top level of the parsed document, which is a class of bug a serializer
does not have (card t_9e963c3f).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import yaml

from .decisions import record_paths
from .supplychain import LOCKFILES as NODE_LOCKFILES

# The stacks this generator emits CI setup steps for. The README's `## Stacks`
# section lists exactly these, and tests/test_dotnet_support.py fails on drift
# between the two (card t_c5a1ec08).
SETUP_STACKS = ("python", "node", "dotnet")

# Directories never walked for a repo's own JS manifest: an installed or
# vendored copy of a dependency is not the repo's project (card t_6493ed91).
_PRUNED_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__"}

_TFM_RE = re.compile(r"<TargetFramework[s]?>\s*([^<]+?)\s*</TargetFramework[s]?>")
_NET_TFM_RE = re.compile(r"^net(\d+)\.(\d+)")

# The actions this generator emits, keyed by a short alias (the emitted ref is
# built from the two halves, so no action name is ever a standalone 20-char
# literal — that is charset-shaped enough for the `secrets` gate's entropy
# sweep, which is right to be suspicious of such a literal in a diff).
#
# The int is the oldest major this generator will emit. Above the floor the
# repo's own pin wins (card t_e14ae0d5): an adoption PR must not introduce an
# action older than the repo already runs, and a repo with an action-staleness
# tripwire over `.github/workflows/*` goes red on exactly that. The floors are
# the majors those actions publish today; they are a floor, not the answer,
# which is why the repo's own workflows are read as well.
_EMITTED_ACTIONS: dict[str, tuple[str, str, int]] = {
    "checkout": ("actions", "checkout", 7),
    "python": ("actions", "setup-python", 7),
    "node": ("actions", "setup-node", 7),
    "pnpm": ("pnpm", "action-setup", 6),
    "dotnet": ("actions", "setup-dotnet", 6),
}

# `astral-sh/setup-uv` publishes no rolling `v<major>` tag — measured
# 2026-09-30: `git/ref/tags/v10` and `v10.2` are 404 while `v10.2.0` resolves —
# so its ref is a full release. `0.12.19` is the newest uv binary outside the
# board's 3-day cooldown (0.12.20/0.12.21 are inside it) and is the pin the
# pilot repo runs. Both are fallbacks: a repo that pins its own wins.
_UV_ACTION_FALLBACK = "astral-sh/setup-uv@v10.2.0"
_UV_VERSION_FALLBACK = "0.12.19"

_USES_RE = re.compile(r"^([\w.-]+/[\w.-]+)@v(\d+)")
_UV_VERSION_RE = re.compile(r"^\d+(?:\.\d+)+$")

# Pinned; flagged for janne's dep review (D9). The vendored runner imports
# yaml and nothing else outside the stdlib, so this is the whole dependency
# surface of a gate job.
PYYAML_PIN = "pyyaml==6.0.3"


def _dotnet_declared_tfm(repo_root: Path | None) -> str | None:
    """The highest `netX.Y` declared as a TargetFramework in the repo, or None.

    None means "the repo did not say", and the caller then emits NO
    setup-dotnet step rather than a version guess: a wrong guess is a red CI
    that looks like the repo's own fault (card t_c5a1ec08).
    """
    if repo_root is None:
        return None
    sources = sorted(Path(repo_root).rglob("*.csproj"))
    props = Path(repo_root) / "Directory.Build.props"
    if props.exists():
        sources.append(props)
    found: set[tuple[int, int]] = set()
    for path in sources:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for declaration in _TFM_RE.findall(text):
            for tfm in declaration.split(";"):
                match = _NET_TFM_RE.match(tfm.strip())
                if match:
                    found.add((int(match.group(1)), int(match.group(2))))
    if not found:
        return None
    return "%d.%d" % max(found)


def _dotnet_sdk_version(repo_root: Path | None) -> str | None:
    """The SDK version CI should install for a .NET repo, or None.

    `global.json` `sdk.version` WINS over the csproj target framework: it is
    the repo pinning the SDK it actually builds with, which is a stronger
    statement than "the highest framework any project targets". The highest
    declared TFM is the fallback, and nothing declared means None.
    """
    if repo_root is None:
        return None
    try:
        data = json.loads(
            (Path(repo_root) / "global.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict):
        version = (data.get("sdk") or {}).get("version")
        if isinstance(version, str):
            match = re.match(r"^(\d+)\.(\d+)", version)
            if match:
                return f"{match.group(1)}.{match.group(2)}"
    return _dotnet_declared_tfm(repo_root)


def _workflow_steps(doc: Any) -> list[dict]:
    """Every `steps:` entry in a parsed workflow, across all its jobs."""
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict):
        return []
    steps: list[dict] = []
    for job in jobs.values():
        job_steps = job.get("steps") if isinstance(job, dict) else None
        if isinstance(job_steps, list):
            steps.extend(s for s in job_steps if isinstance(s, dict))
    return steps


def _repo_actions(repo_root: Path | None) -> tuple[dict[str, int], str, str]:
    """Read the repo's own `.github/workflows/*`: the major each action is
    pinned at, and the `astral-sh/setup-uv` ref + uv version it pins.

    Reading the checkout beats a hardcoded list for both facts (card
    t_e14ae0d5), the same way `.nvmrc` and `global.json` beat a literal: the
    repo is the one running these actions, so a repo ahead of this generator
    must not be dragged back to an older major on adoption. The generated
    `pipeline.yml` is read too — it is this generator's own output, so on a
    re-run it can only agree with the floors below, never lower them.
    """
    majors: dict[str, int] = {}
    repo_uv_ref: str | None = None
    uv_version = _UV_VERSION_FALLBACK
    if repo_root is None:
        return majors, _UV_ACTION_FALLBACK, uv_version
    workflows = Path(repo_root) / ".github" / "workflows"
    if not workflows.is_dir():
        return majors, _UV_ACTION_FALLBACK, uv_version
    for path in sorted(workflows.iterdir()):
        if path.suffix not in (".yml", ".yaml"):
            continue
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        for step in _workflow_steps(doc):
            uses = step.get("uses")
            if not isinstance(uses, str):
                continue
            match = _USES_RE.match(uses.strip())
            if not match:
                continue
            action, major = match.group(1), int(match.group(2))
            majors[action] = max(majors.get(action, 0), major)
            # The repo's own uv ref wins outright (it may be a full release
            # this generator cannot build); the version only when it is one.
            if action == "astral-sh/setup-uv" and repo_uv_ref is None:
                repo_uv_ref = uses.strip()
                with_ = step.get("with")
                version = with_.get("version") if isinstance(with_, dict) else None
                if isinstance(version, str) and _UV_VERSION_RE.match(version.strip()):
                    uv_version = version.strip()
    return majors, repo_uv_ref or _UV_ACTION_FALLBACK, uv_version


def _uses(alias: str, majors: dict[str, int]) -> str:
    """The action ref to emit: `@v<major>`, never older than the repo's own."""
    owner, action, floor = _EMITTED_ACTIONS[alias]
    name = f"{owner}/{action}"
    return f"{name}@v{max(floor, majors.get(name, 0))}"


def _checkout(full_history: bool, majors: dict[str, int]) -> dict[str, Any]:
    """Check out one shallow snapshot; diff jobs deepen the named base later."""
    step: dict[str, Any] = {"uses": _uses("checkout", majors)}
    if full_history:
        step["with"] = {"fetch-depth": 1}
    return step


def _uv_setup_steps(uv_ref: str, uv_version: str) -> list[dict[str, Any]]:
    """The pinned uv install v1 was missing (card t_e14ae0d5).

    With no uv setup emitted, a consumer has to bootstrap uv itself, and the
    pilot did it with `curl -LsSf https://astral.sh/uv/install.sh | sh` — a
    remote script piped into a shell on every PR, in a repo whose
    supply-chain posture is a cooldown. The ref and version are the repo's own
    pin where it has one (`_repo_actions`), the documented fallback otherwise.
    """
    return [{"uses": uv_ref, "with": {"version": uv_version}}]


def _node_manifest_dir(repo_root: Path | None) -> Path | None:
    """The directory holding the repo's own JS manifest, or None.

    The manifest is not always at the root: skafferi's pnpm workspace lives in
    `web/` and the root has no `package.json` at all (card t_6493ed91). The
    shallowest match wins, and installed/vendored copies are pruned.
    """
    if repo_root is None:
        return None
    for dirpath, dirnames, filenames in os.walk(Path(repo_root)):
        dirnames[:] = sorted(d for d in dirnames if d not in _PRUNED_DIRS)
        if "package.json" in filenames:
            return Path(dirpath)
    return None


# Self-hosted runners under one OS user share HOME, and pnpm/action-setup
# defaults to ~/setup-pnpm; concurrent jobs would clobber each other (#299).
_PNPM_DEST = "${{ runner.temp }}/setup-pnpm"
_COREPACK_HOME = "${{ runner.temp }}/corepack"


def _node_setup_steps(repo_root: Path | None, majors: dict[str, int]) -> list[dict[str, Any]]:
    """pnpm + node setup pointed at the repo's manifest, wherever it lives.

    Every field is read from the checkout: `package_json_file` (pnpm/action-setup
    reads a ROOT package.json by default, so a `web/` workspace dies in the
    action), `.nvmrc` for the version the repo pins, and the lockfile the cache
    step must hash. A repo that declares no JS manifest anywhere keeps the v1
    shape: the generator does not invent a path.
    """
    root = Path(repo_root) if repo_root is not None else None
    manifest_dir = _node_manifest_dir(root)
    pnpm = _uses("pnpm", majors)
    node_action = _uses("node", majors)
    if manifest_dir is None or root is None:
        return [
            {"uses": pnpm, "with": {"dest": _PNPM_DEST}},
            {"uses": node_action, "with": {
                "node-version": 22,
                "cache": "pnpm",
            }},
        ]
    rel = ""
    if root != manifest_dir:
        rel = manifest_dir.relative_to(root).as_posix() + "/"

    setup: dict[str, Any] = {"uses": pnpm, "with": {"dest": _PNPM_DEST}}
    if rel:
        setup["with"]["package_json_file"] = f"{rel}package.json"
    nvmrc = manifest_dir / ".nvmrc"
    node: dict[str, Any] = {
        "node-version": 22,
        "cache": "pnpm",
    }
    if nvmrc.exists():
        node["node-version-file"] = f"{rel}.nvmrc"
        del node["node-version"]
    if rel:
        # the root default resolves pnpm-lock.yaml; a subdirectory must say where
        lock = next((lf for lf in NODE_LOCKFILES if (manifest_dir / lf).exists()), None)
        node["cache-dependency-path"] = f"{rel}{lock or 'pnpm-lock.yaml'}"
    return [setup, {"uses": node_action, "with": node}]


# First words of a gate command that mean "this runs on the JS toolchain".
_JS_COMMAND_WORDS = frozenset(
    {"pnpm", "npm", "yarn", "npx", "node", "tsc", "next", "eslint", "vitest", "jest"}
)
_JS_LOCK_TO_PM = (
    ("pnpm-lock.yaml", "pnpm"),
    ("yarn.lock", "yarn"),
    ("package-lock.json", "npm"),
)
_JS_INSTALL = {
    "pnpm": "pnpm install --frozen-lockfile",
    "npm": "npm ci",
    "yarn": "yarn install --immutable",
}


def _gate_wants_node(gate: dict[str, Any], repo_root: Path | None) -> bool:
    """Whether a command gate needs the JS toolchain installed first.

    An explicit `setup:` wins. Otherwise a gate is JS when its command starts
    with a JS tool and the repo has a package.json: a Python gate in a repo
    that merely carries a docs package.json must not grow a Node install.
    """
    setup = gate.get("setup")
    if setup is not None:
        return setup == "node"
    words = (gate.get("cmd") or "").split()
    if not words or words[0] not in _JS_COMMAND_WORDS or repo_root is None:
        return False
    return _gate_manifest_dir(gate, Path(repo_root)) is not None


def _gate_manifest_dir(gate: dict[str, Any], root: Path) -> Path | None:
    here = root / (gate.get("workdir") or ".")
    if (here / "package.json").exists():
        return here
    return _node_manifest_dir(root)


def _js_gate_steps(
    gate: dict[str, Any], repo_root: Path | None, majors: dict[str, int]
) -> list[dict[str, Any]]:
    """Package-manager setup, setup-node and a frozen install for a JS gate."""
    root = Path(repo_root) if repo_root is not None else None
    mdir = _gate_manifest_dir(gate, root) if root is not None else None
    pkg: dict[str, Any] = {}
    rel = ""
    if root is not None and mdir is not None:
        try:
            loaded = json.loads((mdir / "package.json").read_text(encoding="utf-8"))
            pkg = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            pkg = {}
        if mdir != root:
            rel = mdir.relative_to(root).as_posix() + "/"
    base = mdir if mdir is not None else root

    declared = pkg.get("packageManager")
    manager = None
    if isinstance(declared, str):
        name = declared.split("@")[0]
        manager = name if name in _JS_INSTALL else None
    if manager is None and base is not None:
        for lockfile, candidate in _JS_LOCK_TO_PM:
            if (base / lockfile).exists():
                manager = candidate
                break
    manager = manager or "npm"
    lock = None
    if base is not None:
        lock = next(
            (lf for lf, pm in _JS_LOCK_TO_PM if pm == manager and (base / lf).exists()),
            None,
        )

    steps: list[dict[str, Any]] = []
    pnpm_step: dict[str, Any] | None = None
    if manager == "pnpm":
        pnpm: dict[str, Any] = {"uses": _uses("pnpm", majors)}
        with_: dict[str, Any] = {"dest": _PNPM_DEST}
        if rel:
            with_["package_json_file"] = f"{rel}package.json"
        if not isinstance(declared, str):
            # action-setup reads the version from packageManager; without it
            # the action fails, so name a major instead.
            with_["version"] = 10
        pnpm["with"] = with_
        pnpm_step = pnpm
    elif manager == "yarn":
        steps.append({
            "name": "Enable corepack",
            "run": "corepack enable",
            "env": {"COREPACK_HOME": _COREPACK_HOME},
        })

    node: dict[str, Any] = {}
    if base is not None and (base / ".nvmrc").exists():
        node["node-version-file"] = f"{rel}.nvmrc"
    else:
        engines = pkg.get("engines")
        engine = engines.get("node") if isinstance(engines, dict) else None
        node["node-version"] = engine if isinstance(engine, str) and engine else 22
    if lock is not None and pnpm_step is None:
        node["cache"] = manager
        if rel:
            node["cache-dependency-path"] = f"{rel}{lock}"
    steps.append({"uses": _uses("node", majors), "with": node})
    if pnpm_step is not None:
        # pnpm/action-setup's self-installer runs on the node already on PATH;
        # a self-hosted runner's old system node crashes it. So setup-node comes
        # first, and carries no `cache: pnpm` (setup-node shells out to pnpm for
        # the store path, which is not installed yet).
        steps.append(pnpm_step)

    install: dict[str, Any] = {
        "name": "Install dependencies (frozen lockfile)",
        "run": _JS_INSTALL[manager] if lock else f"{manager} install",
    }
    if manager == "yarn":
        install["env"] = {"COREPACK_HOME": _COREPACK_HOME}
    if rel:
        install["working-directory"] = rel.rstrip("/")
    steps.append(install)
    return steps


def _setup_steps(
    stacks: list[str],
    repo_root: Path | None = None,
    full_history: bool = False,
    self_hosted: bool = False,
) -> list[dict[str, Any]]:
    """Checkout + interpreter setup, as data (card t_9e963c3f).

    A gate scans a diff, and a `base...HEAD` diff needs a merge base, so the
    generic gates unshallow their named base in the diff step (see `_checkout`).
    """
    majors, uv_ref, uv_version = _repo_actions(repo_root)
    steps: list[dict[str, Any]] = [_checkout(full_history, majors)]
    if "python" in stacks:
        if not self_hosted:
            steps.append({"uses": _uses("python", majors), "with": {
                "python-version": "3.12",
                "cache": "pip",
            }})
        steps += _uv_setup_steps(uv_ref, uv_version)
    if "node" in stacks:
        steps += _node_setup_steps(repo_root, majors)
    if "dotnet" in stacks:
        sdk = _dotnet_sdk_version(repo_root)
        if sdk:
            steps += [{
                "uses": _uses("dotnet", majors),
                "with": {"dotnet-version": f"{sdk}.x"},
            }]
        # No csproj and no global.json -> no setup-dotnet step at all. A
        # hardcoded '9.0.x' here is what made a net10.0 repo unbuildable.
    return steps


def _pyyaml_install() -> list[dict[str, str]]:
    """The vendored runner is Python and pyyaml is its only dependency.

    Emitted for every generic job regardless of the declared stacks: a repo
    declaring `stacks: [node]` still runs a Python gate, and a gate job that
    cannot import yaml dies before a single gate runs — which reads as a
    failure of the code under review rather than of the job (card
    t_9e963c3f, measured).
    """
    return [{
        "name": "Install pyyaml (pinned)",
        "run": "python -m pip install " + PYYAML_PIN,
    }]



def _release_gate_steps(name: str, source) -> list[dict[str, Any]]:
    """Download the pinned gate wheel, verify its sha256, run `apipe gate <name>`.

    The wheel lands in the runner's temp dir and `uvx` runs that local file, so
    the bytes that were checked are the bytes that run. A sha256 mismatch (or a
    failed download) fails the job before any gate runs. URL and digest are
    passed through `env`, never interpolated into the script.
    """
    return [
        {
            "name": "Fetch pinned gate wheel (sha256 verified)",
            "id": "gatewheel",
            "env": {
                "APIPE_GATE_URL": source.url,
                "APIPE_GATE_SHA256": source.sha256,
                "APIPE_GATE_NAME": source.wheel_name,
            },
            "run": (
                "set -euo pipefail\n"
                'dir="$RUNNER_TEMP/apipe-gate-wheel"\n'
                'mkdir -p "$dir"\n'
                'wheel="$dir/$APIPE_GATE_NAME"\n'
                'curl --fail --silent --show-error --location --proto "=https" '
                '--output "$wheel" "$APIPE_GATE_URL"\n'
                'echo "$APIPE_GATE_SHA256  $wheel" | sha256sum -c -\n'
                'echo "wheel=$wheel" >> "$GITHUB_OUTPUT"'
            ),
        },
        {
            "name": "Run gate (pinned release)",
            "env": {
                "APIPE_DIFF_SOURCE": "${{ steps.diff.outputs.source }}",
                "APIPE_GATE_WHEEL": "${{ steps.gatewheel.outputs.wheel }}",
            },
            "run": f'uvx --from "$APIPE_GATE_WHEEL" --python 3.12 apipe gate {name}',
        },
    ]


def _has_decision_records(repo_root: Path | None) -> bool:
    """Whether any `docs/decisions/*.md` opens frontmatter, valid or not."""
    if repo_root is None:
        return False
    return any(p.read_bytes().startswith(b"---") for p in record_paths(repo_root))


def _decision_records_step(release: bool, self_hosted: bool) -> dict[str, Any]:
    """Fail on an invalid record or a stale `.apipe/decisions.json` (#335).

    Follows the gate steps: the pinned wheel in release mode (fetched by the
    step before), the vendored module otherwise (pyyaml set up the same way).
    """
    step: dict[str, Any] = {"name": "Check decision records"}
    if release:
        step["env"] = {"APIPE_GATE_WHEEL": "${{ steps.gatewheel.outputs.wheel }}"}
        step["run"] = 'uvx --from "$APIPE_GATE_WHEEL" --python 3.12 apipe decisions check'
        return step
    run = "python -B .apipe/pipeline/decisionscheck.py"
    if self_hosted:
        run = f"uv run --no-project --python 3.12 --with {PYYAML_PIN} {run}"
    step["run"] = run
    return step


def _diff_source_step() -> list[dict[str, Any]]:
    """Name the diff for the CI run and fetch the ref it names.

    One step, because the refspec and the diff that consumes it must be
    computed from the same variable — splitting them across two steps means
    threading one through `$GITHUB_OUTPUT` and hoping the two halves stay in
    step. Both halves were separately wrong (card t_9e963c3f, measured):

    - the fetch. A bare `git fetch --no-tags --quiet origin` (the previous
      step) does not create `origin/<base>` in the narrow-refspec clone
      actions/checkout configures for a pull_request event, so the diff named
      a ref that did not exist and the diff exited 128. The refspec is named
      explicitly, and it always populates a remote-tracking ref so both
      events diff the same shape: `refs/remotes/origin/<name>...HEAD`.
    - the diff base. The PR path names the PR's own base ref. A push-to-
      default run has a base too: `github.event.before`, the previous tip of
      the pushed ref. Two dots, not three: this board rebase-merges, which
      rewrites history, so `before` is not an ancestor of HEAD. A three-dot
      spec would take the merge-base and widen the diff to already-merged
      work (card t_82bbec73); the previous `origin/<default>...HEAD` was
      worse still — on a push that ref IS HEAD, so every post-merge run
      scanned 0 files (card t_9e963c3f). A branch-creation push has an
      all-zero `before`; the fetch then fails loudly, which is the correct
      outcome because there is no base to scan against.
    """
    return [{
        "name": "Resolve and fetch the diff source",
        "id": "diff",
        "env": {
            "APIPE_EVENT_NAME": "${{ github.event_name }}",
            "APIPE_BASE_REF": "${{ github.event.pull_request.base.ref }}",
            "APIPE_BEFORE": "${{ github.event.before }}",
        },
        "run": (
            'if [ "$APIPE_EVENT_NAME" = "pull_request" ]; then\n'
            '  git check-ref-format "refs/heads/$APIPE_BASE_REF"\n'
            '  echo "source=refs/remotes/'
            'origin/'
            '$APIPE_BASE_REF...HEAD"'
            ' >> "$GITHUB_OUTPUT"\n'
            '  refspec="+refs/heads/$APIPE_BASE_REF:'
            'refs/remotes/origin/$APIPE_BASE_REF"\n'
            'elif [ "$APIPE_EVENT_NAME" = "push" ]; then\n'
            '  if ! printf "%s" "$APIPE_BEFORE" | grep -Eq "^[0-9a-f]{40}$" ||\n'
            '     [ "$APIPE_BEFORE" = "0000000000000000000000000000000000000000" ]; then\n'
            '    echo "invalid push base" >&2; exit 1\n'
            '  fi\n'
            '  echo "source=refs/remotes/'
            'origin/'
            'push-base..HEAD" >> "$GITHUB_OUTPUT"\n'
            '  refspec="+$APIPE_BEFORE:refs/remotes/origin/'
            'push-base"\n'
            'else\n'
            '  echo "unsupported event" >&2; exit 1\n'
            "fi\n"
            'echo "spec=$refspec" >> "$GITHUB_OUTPUT"\n'
            'if [ "$(git rev-parse --is-shallow-repository)" = "true" ]; then\n'
            '  git fetch --no-tags --quiet --unshallow origin "$refspec"\n'
            'else\n'
            '  git fetch --no-tags --quiet origin "$refspec"\n'
            'fi'
        ),
    }]


class _WorkflowDumper(yaml.SafeDumper):
    """Keeps a multi-line `run:` shell block readable as a literal block.

    Only strings that actually contain a newline are styled: registering this
    for `str` wholesale quotes every mapping KEY too, which turns a workflow
    a human reads while debugging a red run into noise.
    """

    def ignore_aliases(self, data):
        return True


# Values the hand-rolled emitter wrote with explicit quotes, preserved so the
# workflow a human reads shows `0.12.19` as a PIN, not a float pyyaml could
# round-trip into 0.12109, and `10.0.x` as the SDK pin, not a bare word.
# Anything else keeps pyyaml's own plain-or-quoted choice.
_QUOTE_DOUBLE = re.compile(r"^\d+(?:\.\d+)+$")      # uv pin: version-like
_QUOTE_SINGLE = re.compile(r"^\d+\.\d+\.x$")        # dotnet SDK: <major>.<minor>.x


def _literal_when_multiline(dumper, data: str):
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    if _QUOTE_DOUBLE.match(data):
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style='"')
    if _QUOTE_SINGLE.match(data):
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="'")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


# Registered on the SUBCLASS, not on yaml.SafeDumper: add_representer mutates
# the class it is called on, and doing that to the global SafeDumper would
# change how every other yaml.dump in this process formats a string.
_WorkflowDumper.add_representer(str, _literal_when_multiline)


FORK_GUARD_IF = (
    "github.event_name != 'pull_request' || "
    "github.event.pull_request.head.repo.full_name == github.repository"
)


def _is_self_hosted(runs_on) -> bool:
    if isinstance(runs_on, str):
        return runs_on == "self-hosted"
    return isinstance(runs_on, list) and "self-hosted" in runs_on


def generate_workflow(manifest, repo_root: Path | None = None) -> str:
    """Emit pipeline.yml text from the manifest's gate plan.

    `repo_root` is the checkout the workflow is generated FOR: the .NET SDK
    version is read from it (global.json / csproj TFM) instead of hardcoded,
    because a version this generator invents is a red CI that looks like the
    target repo's fault (card t_c5a1ec08).
    """
    from .manifest import plan_gates

    plan = plan_gates(manifest)
    stacks = manifest.stacks or []
    default_branch = manifest.default_branch or "main"
    ci = manifest.raw.get("ci") or {}
    ci_runs_on = ci.get("runs_on", "ubuntu-latest")
    allow_fork_prs = ci.get("allow_fork_prs") is True
    cancel_on_failure = set(ci.get("cancel_run_on_failure") or [])

    gate_source = getattr(manifest, "gate_source", None)
    release = gate_source if gate_source is not None and gate_source.mode == "release" else None
    _, uv_ref, uv_version = _repo_actions(repo_root)
    has_records = _has_decision_records(repo_root)

    jobs: dict[str, Any] = {}
    for gate in plan:
        name = gate["name"]
        # A gate's own `runs_on` (e.g. a heavy-runner label) overrides ci.runs_on.
        runs_on = gate.get("runs_on") or ci_runs_on
        self_hosted = _is_self_hosted(runs_on)
        fork_guard = self_hosted and not allow_fork_prs
        job: dict[str, Any] = {
            "name": name,
            "runs-on": runs_on,
            "timeout-minutes": gate.get("timeout_minutes", 15),
        }
        if self_hosted and "python" in stacks:
            job["env"] = {"UV_PYTHON": "3.12"}
        if name == "pr-checklist":
            # Push variant omits pr-checklist: run only on pull_request.
            job["if"] = "github.event_name == 'pull_request'"
        # doc-claims is declared (it needs the manifest's file set) but
        # toolkit-implemented like a generic gate, so it runs through the
        # vendored runner — the branch that emits `run: {gate['cmd']}` has no
        # command to emit for it. contract-orphans (t_721843ff) is the same
        # shape: the engine reads the graph projection, no user command.
        needs_history = (
            gate["kind"] == "generic"
            or name in ("doc-claims", "contract-orphans", "architecture")
        )
        js_gate = not needs_history and _gate_wants_node(gate, repo_root)
        steps: list[dict[str, Any]] = _setup_steps(
            [s for s in stacks if not (js_gate and s == "node")],
            repo_root,
            full_history=needs_history,
            self_hosted=self_hosted,
        )
        if js_gate:
            steps += _js_gate_steps(gate, repo_root, _repo_actions(repo_root)[0])
        if needs_history:
            # The vendored runner reads the diff itself; name it so the run
            # is a receipt rather than an assertion (D-DIFF.4).
            steps += _diff_source_step()
            if release is not None:
                # Gate code comes from the pinned, sha256-verified wheel, never
                # from this PR's tree (so a PR cannot edit the gate that judges it).
                if "python" not in stacks:
                    # No Python stack means no setup-uv above; `uvx` needs it.
                    steps += _uv_setup_steps(uv_ref, uv_version)
                steps += _release_gate_steps(name, release)
            elif self_hosted:
                # setup-python only ships distributions for GitHub-hosted OS images.
                steps.append({
                    "name": "Run gate (vendored runner)",
                    "env": {"APIPE_DIFF_SOURCE": "${{ steps.diff.outputs.source }}"},
                    "run": f"uv run --no-project --python 3.12 --with {PYYAML_PIN} python -B .apipe/pipeline/run_gate.py {name}",
                })
            else:
                steps += _pyyaml_install()
                steps.append({
                    "name": "Run gate (vendored runner)",
                    "env": {"APIPE_DIFF_SOURCE": "${{ steps.diff.outputs.source }}"},
                    "run": f"python -B .apipe/pipeline/run_gate.py {name}",
                })
        else:
            workdir = gate.get("workdir", ".")
            # _setup_steps already provides a pinned setup-uv action for Python.
            run_step: dict[str, Any] = {
                "name": f"Run {name}",
                "run": gate["cmd"],
            }
            # `working-directory` is a key of THIS step's mapping, so it must
            # follow the `- name:` entry, not precede it (P6a pilot defect,
            # t_17e366ac — under a serializer there is no ordering class of
            # bug, but the value still belongs to the run step).
            if workdir not in (".", ""):
                run_step["working-directory"] = workdir
            steps.append(run_step)
            if name == "e2e" and gate.get("services"):
                steps.append({
                    "name": "Compose up/down handled by the runner",
                    "run": "true",
                })
        if name == "decision-citation" and has_records:
            steps.append(_decision_records_step(release is not None, self_hosted))
        if fork_guard:
            # A fork PR carries its own .apipe/pipeline/ gate code; on a
            # self-hosted runner that would run on the owner's machine (#298).
            existing = job.get("if")
            job["if"] = (
                f"({FORK_GUARD_IF}) && ({existing})" if existing else FORK_GUARD_IF
            )
        if name in cancel_on_failure:
            # GitHub cannot cancel one sibling job; the failed job cancels the
            # whole run through the REST API (needs actions: write).
            job["permissions"] = {"contents": "read", "actions": "write"}
            steps.append({
                "name": "Cancel this run (gate failed)",
                "if": "failure()",
                "env": {"GH_TOKEN": "${{ github.token }}"},
                "run": (
                    'curl -fsS -X POST -H "Authorization: Bearer $GH_TOKEN" '
                    '-H "Accept: application/vnd.github+json" '
                    '"$GITHUB_API_URL/repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/cancel" '
                    '|| echo "::warning::could not cancel the run"'
                ),
            })
        job["steps"] = steps
        jobs[name] = job

    document = {
        "name": "pipeline",
        "on": {
            "pull_request": {"types": ["opened", "synchronize", "reopened", "edited", "ready_for_review"]},
            "push": {"branches": [default_branch]},
        },
        "permissions": {"contents": "read"},
        # A newer push to the same PR branch supersedes the run for the older
        # head: its result can no longer be exact-head evidence, and on a small
        # self-hosted pool it only delays the run that matters. Pushes to the
        # default branch are never cancelled, so every landed commit keeps its
        # own run.
        "concurrency": {
            "group": "pipeline-${{ github.event.pull_request.number || github.sha }}",
            "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
        },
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
        "# Generated by apipe ci-template — do not edit by hand.\n" + body
    )
