"""citemplate — `hpipe ci-template`: generate .github/workflows/pipeline.yml.

One job per gate; job names EXACTLY the canonical names (C1). Triggers:
pull_request (opened/synchronize/reopened) + push to default_branch. The push
variant omits pr-checklist (expressed as a job-level `if` condition).
Per-stack setup steps; timeout-minutes from the GateSpec.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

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


def _checkout(full_history: bool) -> list[str]:
    """The checkout step, at full depth only where the diff reader needs it.

    `actions/checkout` is depth-1 by default, which leaves no merge base — and
    the generic gates diff `origin/<base>...HEAD`, which needs one (card
    t_6493ed91). The declared gates read the working tree only.
    """
    steps = ["      - uses: actions/checkout@v4"]
    if full_history:
        steps += ["        with:", "          fetch-depth: 0"]
    return steps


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


def _node_setup_steps(repo_root: Path | None) -> list[str]:
    """pnpm + node setup pointed at the repo's manifest, wherever it lives.

    Every field is read from the checkout: `package_json_file` (pnpm/action-setup
    reads a ROOT package.json by default, so a `web/` workspace dies in the
    action), `.nvmrc` for the version the repo pins, and the lockfile the cache
    step must hash. A repo that declares no JS manifest anywhere keeps the v1
    shape: the generator does not invent a path.
    """
    root = Path(repo_root) if repo_root is not None else None
    manifest_dir = _node_manifest_dir(root)
    if manifest_dir is None or root is None:
        return [
            "      - uses: pnpm/action-setup@v4",
            "      - uses: actions/setup-node@v4",
            "        with:",
            "          node-version: 22",
            "          cache: pnpm",
        ]
    rel = ""
    if root != manifest_dir:
        rel = manifest_dir.relative_to(root).as_posix() + "/"

    steps = ["      - uses: pnpm/action-setup@v4"]
    if rel:
        steps += [
            "        with:",
            f"          package_json_file: {rel}package.json",
        ]
    nvmrc = manifest_dir / ".nvmrc"
    node = [
        f"          node-version-file: {rel}.nvmrc"
        if nvmrc.exists()
        else "          node-version: 22",
        "          cache: pnpm",
    ]
    if rel:
        # the root default resolves pnpm-lock.yaml; a subdirectory must say where
        lock = next((lf for lf in NODE_LOCKFILES if (manifest_dir / lf).exists()), None)
        node.append(f"          cache-dependency-path: {rel}{lock or 'pnpm-lock.yaml'}")
    return steps + ["      - uses: actions/setup-node@v4", "        with:", *node]


def _setup_steps(
    stacks: list[str],
    repo_root: Path | None = None,
    full_history: bool = False,
) -> list[str]:
    steps: list[str] = []
    if "python" in stacks:
        steps += _checkout(full_history)
        steps += [
            "      - uses: actions/setup-python@v5",
            "        with:",
            "          python-version: '3.12'",
            "          cache: pip",
        ]
    if "node" in stacks:
        steps += _checkout(full_history)
        steps += _node_setup_steps(repo_root)
    if "dotnet" in stacks:
        steps += _checkout(full_history)
        sdk = _dotnet_sdk_version(repo_root)
        if sdk:
            steps += [
                "      - uses: actions/setup-dotnet@v4",
                "        with:",
                f"          dotnet-version: '{sdk}.x'",
            ]
        # No csproj and no global.json -> no setup-dotnet step at all. A
        # hardcoded '9.0.x' here is what made a net10.0 repo unbuildable.
    if not steps:
        steps += _checkout(full_history)
    return steps


def _pyyaml_pin(stacks: list[str]) -> str | None:
    if "python" in stacks:
        return "pyyaml==6.0.3"  # D9: pinned, flagged for janne's dep review
    return None


def _diff_source_step() -> list[str]:
    """Name the diff for the CI run (cards t_2f933f3c, t_82bbec73, D-DIFF.4).

    A CI job that cannot say which diff it scanned is asserting, not
    verifying. The PR path names the PR's own base ref. A push-to-default run
    has a base too: `github.event.before`, the previous tip of the pushed ref,
    so the push variant names the pushed range `before..HEAD`.

    Two dots, not three: this board rebase-merges, which rewrites history, so
    `before` is not an ancestor of HEAD. A three-dot spec would take the
    merge-base, fall back to an older common commit, and widen the diff to
    already-merged work — a false-positive source on main. The old
    `origin/<default>...HEAD` was worse still: on a push that ref IS HEAD, so
    every post-merge run scanned 0 files and passed.
    """
    return [
        "      - name: Resolve the diff source",
        "        id: diff",
        "        run: |",
        "          if [ \"${{ github.event_name }}\" = \"pull_request\" ]; then",
        "            echo \"source=refs/remotes/origin/${{ github.event.pull_request.base.ref }}...HEAD\" >> \"$GITHUB_OUTPUT\"",
        "          else",
        "            echo \"source=${{ github.event.before }}..HEAD\" >> \"$GITHUB_OUTPUT\"",
        "          fi",
    ]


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

    lines: list[str] = []
    lines.append("# Generated by hpipe ci-template — do not edit by hand.")
    lines.append("name: pipeline")
    lines.append("")
    lines.append("on:")
    lines.append("  pull_request:")
    lines.append("    types: [opened, synchronize, reopened]")
    lines.append("  push:")
    lines.append("    branches:")
    lines.append(f"      - {default_branch}")
    lines.append("")
    lines.append("permissions:")
    lines.append("  contents: read")
    lines.append("")

    yaml_pin = _pyyaml_pin(stacks)

    # NOTE: no blank line after `jobs:` — one would end the block mapping and
    # re-root every job key at top level in the parsed YAML.
    lines.append("jobs:")

    for gate in plan:
        name = gate["name"]
        lines.append(f'  "{name}":')
        lines.append(f"    name: {name}")
        lines.append("    runs-on: ubuntu-latest")
        lines.append(f"    timeout-minutes: {gate.get('timeout_minutes', 15)}")
        if name == "pr-checklist":
            # Push variant omits pr-checklist: run only on pull_request.
            lines.append("    if: github.event_name == 'pull_request'")
            lines.append("    # push variant omits this job: github.event_name == 'push' skips it")
        lines.append("    steps:")
        # doc-claims is declared (it needs the manifest's file set) but
        # toolkit-implemented like a generic gate, so it runs through the
        # vendored runner — the branch that emits `run: {gate['cmd']}` has no
        # command to emit for it.
        needs_history = gate["kind"] == "generic" or name == "doc-claims"
        lines.extend(_setup_steps(stacks, repo_root, full_history=needs_history))
        if yaml_pin:
            lines.append("      - name: Install pyyaml (pinned)")
            lines.append("        run: python -m pip install " + yaml_pin)
        if needs_history:
            # The vendored runner reads the diff itself; name it so the run
            # is a receipt rather than an assertion (D-DIFF.4).
            lines.extend(_diff_source_step())
            lines.append("      - name: Fetch the base ref")
            lines.append("        run: git fetch --no-tags --quiet origin")
            lines.append("      - name: Run gate (vendored runner)")
            lines.append("        env:")
            lines.append('          HPIPE_DIFF_SOURCE: "${{ steps.diff.outputs.source }}"')
            lines.append("        run: python .hermes/pipeline/run_gate.py "
                         + name)
        else:
            workdir = gate.get("workdir", ".")
            lines.append(f"      - name: Run {name}")
            # `working-directory` is a key of THIS step's mapping, so it must
            # follow the `- name:` line; emitted above it, it attached to the
            # previous step (the pinned-pyyaml install, or the diff-source
            # step of a generic job) — the P6a pilot defect (t_17e366ac).
            if workdir not in (".", ""):
                lines.append("        working-directory: " + workdir)
            lines.append(f"        run: {gate['cmd']}")
            if name == "e2e" and gate.get("services"):
                lines.append("        # compose up/down handled by the runner")
        lines.append("")

    return "\n".join(lines)
