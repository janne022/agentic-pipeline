"""init — `hpipe init`: detect markers, PROPOSE a manifest, vendor the gates.

Never invents commands without markers. The manifest is proposed for a human
to commit (`.hermes/pipeline.yaml.proposed`); this module never writes the
real `.hermes/pipeline.yaml`. Vendored gates land in `.hermes/pipeline/` as
flat modules — self-contained: CI runs them with only pyyaml installed, no
cross-repo imports.
"""

from __future__ import annotations

import re
from pathlib import Path

from .conventions_schema import Conventions  # noqa: F401  (vendored layout)
from .manifest import ManifestError, load_validate

# Frontend-ux PR checklist lines — VERBATIM from t_055d26be comment 3, section D.
FRONTEND_UX_CHECKLIST = [
    "- [ ] journeys added/updated under `.hermes/journeys/` — every feature has failure + empty scenarios",
    "- [ ] every async action verified in idle / waiting / failed states (R1)",
    "- [ ] failed submit preserves typed input (R2)",
    "- [ ] destructive actions name the object in a confirm, or undo within 5 s (R3)",
    "- [ ] one primary action per view (R5)",
    "- [ ] axe: 0 critical, 0 serious (V3)",
    "- [ ] contrast: 0 failures, or waived with reason (V2)",
    "- [ ] vision findings, if any, each carry a DOM confirmation",
]

VENDORED_MODULES = (
    "manifest.py",
    "conventions_schema.py",
    "g0.py",
    "secrets.py",
    "dbguard.py",
    "prchecklist.py",
    "supplychain.py",
    "decisions.py",
    "docclaims.py",
    "agentdocs.py",
    "contractorphans.py",
    "runner.py",
)

RUN_GATE_TEMPLATE = '''#!/usr/bin/env python3
"""Vendored gate entry: run the generic gates and exit with the ladder code.

Usage: python .hermes/pipeline/run_gate.py [gate ...]
Self-contained: needs only pyyaml. No cross-repo imports.

The diff is NAMED, not guessed (card t_2f933f3c). HPIPE_DIFF_SOURCE is set by
the generated workflow; GITHUB_BASE_REF is the older CI convention and still
honoured. When neither names a diff, the base is resolved and printed — and
there is no HEAD~1 fallback, because on a single-commit branch that fallback
is right by accident and wrong on every other branch.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent  # .hermes/pipeline -> repo root

sys.path.insert(0, str(HERE))

from runner import (
    format_gate_report, format_run_summary, run_checks, write_step_summary,
)  # noqa: E402


def _declared_source():
    """The diff the caller named, or None to resolve one."""
    named = os.environ.get("HPIPE_DIFF_SOURCE")
    if named:
        return named
    base = os.environ.get("GITHUB_BASE_REF")
    if base:
        subprocess.run(
            ["git", "fetch", "--no-tags", "--quiet", "origin", base],
            cwd=ROOT, check=False,
        )
        return f"refs/remotes/origin/{base}...HEAD"
    return None


def _spec_base(spec: str) -> str:
    """The base a diff spec names. `A...B` and `A..B` both name A.

    Splitting only on `...` returned the whole spec for a two-dot range, so
    the receipt claimed a base it never scanned — and the push-to-default
    workflow names a two-dot range (`github.event.before..HEAD`, card
    t_82bbec73).
    """
    head, three_dot, _ = spec.partition("...")
    if three_dot:
        return head
    return spec.partition("..")[0]


def _read_diff():
    """Return (diff_text, receipt). Raises SystemExit(2) when the diff cannot
    be obtained — never returns a scannable empty string for a failed command.

    Both ways of naming a diff (a declared HPIPE_DIFF_SOURCE/GITHUB_BASE_REF,
    and a resolved base) fall through ONE classification of the diff bytes.
    Two branches each classifying their own copy of the result is how the
    declared branch came to record a SCANNED pass for a diff that named no
    files (card t_f4729c55): the base was right, the state was assumed.
    """
    spec = _declared_source()
    if spec:
        base = _spec_base(spec)
        resolved_via = "--diff-source"
        declared = spec
    else:
        base, resolved_via = _resolve_base()
        if base is None:
            print(f"vendored runner: could not resolve a base for the diff: "
                  f"{resolved_via}. Name it with HPIPE_DIFF_SOURCE=<ref-range> "
                  "— there is no HEAD~1 fallback.", file=sys.stderr)
            raise SystemExit(2)
        spec = f"{base}...HEAD"
        declared = None

    command = f"git diff --unified=0 {spec}"
    proc = subprocess.run(
        ["git", "diff", "--unified=0", spec],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        print(f"vendored runner: `{command}` exited {proc.returncode}: "
              f"{(proc.stderr or '').strip()}", file=sys.stderr)
        print("no gate ran: the diff could not be obtained.", file=sys.stderr)
        raise SystemExit(2)

    receipt = {
        "state": "SCANNED", "source": "git", "base": base,
        "resolved_via": resolved_via, "command": command, "returncode": 0,
    }
    if declared is not None:
        receipt["declared"] = declared
    if not proc.stdout.strip():
        receipt["state"] = "EMPTY"
        receipt["state_reason"] = f"no changes against {base}"
        print(f"EMPTY (no changes against {base})", file=sys.stderr)
    else:
        print(f"base: {base}", file=sys.stderr)
        print(f"command: {command}", file=sys.stderr)
    return proc.stdout, receipt


def _git(*args):
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False
    )


def _readable(ref):
    """The shortest name for `ref` that git can still resolve, or None."""
    short = ref.replace("refs/remotes/", "").replace("refs/heads/", "")
    for candidate in (short, ref):
        if _git("rev-parse", "--verify", "--quiet",
                f"{candidate}^{{commit}}").returncode == 0:
            return candidate
    return None


def _nearest_ancestor(exclude):
    """The remote-tracking ref whose merge-base with HEAD is nearest HEAD.

    Same semantics as the `src/` resolver (card t_1a5bf7be, blocker 2), and
    the generated CI workflow runs THIS copy, so the two must not drift:

    1. **Ancestry.** Only genuine ancestors of HEAD are candidates. Without
       this, "first ref alphabetically" answers with an unrelated open PR
       branch, and `git diff side...HEAD` reports the two branches' combined
       divergence — the gate scans another PR's files.
    2. **Distance 0 is never a base.** A ref at distance 0 has a merge-base of
       HEAD with HEAD: the base IS the tip, so the diff is empty by
       construction and the runner reports a scan that never happened. The
       branch's own remote-tracking ref is exactly this, and in a
       `--single-branch` clone it is often the only ancestor ref present.

    `exclude` is a THIRD guard, supplied by the caller, and it is not
    redundant with the two above. Guard 2 only ever sees distance 0; the
    self-ref sits at distance > 0 whenever a developer has unpushed local
    commits, because `origin/<branch>` records the last *pushed* state. There
    it is a genuine ancestor that passes guard 1 and is nearer than the real
    base, so only `exclude` refuses it. Guard 2 covers the `--single-branch`
    clone; the caller's `exclude` covers unpushed commits.

    Returns None when nothing qualifies, which is the correct outcome: the
    caller then fails loudly rather than inventing a base.
    """
    listing = _git("for-each-ref", "--format=%(refname:short)", "refs/remotes")
    if listing.returncode != 0:
        return None
    candidates = []
    for ref in listing.stdout.split():
        if not ref.startswith("origin/") or ref == "origin/HEAD":
            continue
        if ref in exclude:
            continue
        if _git("merge-base", "--is-ancestor", ref, "HEAD").returncode != 0:
            continue
        counted = _git("rev-list", "--count", f"{ref}...HEAD")
        if counted.returncode != 0:
            continue
        try:
            distance = int(counted.stdout.strip())
        except ValueError:
            continue
        if distance == 0:
            continue
        candidates.append((distance, ref))
    if not candidates:
        return None
    # Nearest first; the name only breaks a genuine tie, so the result is
    # stable across runs rather than depending on the filesystem's order.
    distance, ref = min(candidates, key=lambda item: (item[0], item[1]))
    return _readable(ref)


def _self_refs():
    """The checked-out branch's own remote-tracking refs, by name."""
    refs = set()
    head = _git("symbolic-ref", "--quiet", "--short", "HEAD")
    branch = head.stdout.strip() if head.returncode == 0 else ""
    if branch:
        refs.add(f"origin/{branch}")
        refs.add(f"refs/remotes/origin/{branch}")
    return refs


def _resolve_base():
    """(base, resolved_via) or (None, reason). The target of origin/HEAD, else
    the nearest real ancestor. No HEAD~1."""
    proc = _git("symbolic-ref", "refs/remotes/origin/HEAD")
    if proc.returncode == 0 and proc.stdout.strip():
        target = _readable(proc.stdout.strip())
        if target:
            return target, "origin/HEAD"
    nearest = _nearest_ancestor(exclude=_self_refs())
    if nearest:
        return nearest, "nearest ancestor of HEAD"
    return None, ("no remote-tracking ref is a real ancestor of HEAD at "
                  "distance > 0 (the branch's own ref is the tip, never a base)")


def _pr_body():
    is_pr = os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        if is_pr:
            raise ValueError("pull request event payload is unavailable")
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            event = json.load(fh)
    except (OSError, ValueError) as exc:
        if is_pr:
            raise ValueError("pull request event payload is unreadable") from exc
        return None
    pr = event.get("pull_request") if isinstance(event, dict) else None
    if not isinstance(pr, dict):
        if is_pr:
            raise ValueError("pull request event payload is missing pull_request")
        return None
    body = pr.get("body")
    if body is not None and not isinstance(body, str):
        raise ValueError("pull request body must be text or null")
    return body or ""


def _write_empty_artifact(receipt):
    """EMPTY still gets an artifact. A reader must never find a missing or
    green-looking artifact and conclude the ladder passed."""
    out = ROOT / ".hermes" / "artifacts" / "last-check.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(
        {"exit_code": 0, "gates": [], "stopped_early": False, "diff": receipt},
        indent=2, sort_keys=True,
    ))


def main() -> int:
    gates = sys.argv[1:]
    body_gate = not gates or bool(set(gates) & {"pr-checklist", "decision-citation"})
    try:
        pr_body = _pr_body() if body_gate else None
    except ValueError as exc:
        print(f"vendored runner: {exc}", file=sys.stderr)
        return 2
    diff, receipt = _read_diff()
    if receipt.get("state") == "EMPTY" and not (body_gate and pr_body is not None):
        _write_empty_artifact(receipt)
        print("no gate ran: there is nothing to scan (EMPTY is not a pass).",
              file=sys.stderr)
        return 0
    code = run_checks(
        ROOT, diff=diff, pr_body=pr_body,
        all_gates=bool(gates), only=gates or None, diff_receipt=receipt,
        empty_diff_body_only=receipt.get("state") == "EMPTY" and pr_body is not None,
    )
    # Print the report from the artifact this run actually wrote, using the
    # same formatter the `hpipe` CLI uses. CI reads THIS stdout: no workflow
    # step uploads `.hermes/artifacts/`, so a note recorded but not printed
    # here is invisible in CI — a reader of the log could not tell "the gate
    # looked and decided" from "the rule never fired" (card t_3b542ea9
    # D-ENT.3). Read the artifact rather than reusing `run_checks`' return
    # value, so what is printed cannot drift from what was recorded.
    out = ROOT / ".hermes" / "artifacts" / "last-check.json"
    try:
        artifact = json.loads(out.read_text(encoding="utf-8"))
        gates_recorded = artifact["gates"]
    except (OSError, ValueError, KeyError):
        artifact, gates_recorded = {}, []
    # An invalid manifest or an undeclared gate name records WHY in the
    # artifact and runs no gate (exit 2). Print it, as `hpipe check` does, or
    # exit 2 reaches the caller with no result line (issue #202).
    for error in artifact.get("errors", []):
        print(f"config error: {error}", file=sys.stderr)
    for gate in gates_recorded:
        for line in format_gate_report(gate):
            print(line)
    # The workflow summary is where a reader of the run looks first, and it
    # is the only place a SKIP can be told apart from a gate that never
    # fired (card t_9e963c3f, D-CI.3). Written from the SAME artifact the
    # log was printed from, so the two cannot disagree.
    write_step_summary(
        format_run_summary(gates_recorded, artifact.get("diff", receipt))
    )
    return code


if __name__ == "__main__":
    sys.exit(main())
'''


def _read_declared_conventions(repo_root: Path) -> "Conventions | None":
    """The manifest's declared conventions, or None (no manifest / no block).

    Never raises: a broken manifest is `hpipe check`'s exit-2 concern, not
    `init`'s — a proposal is still more useful than a crash. But a manifest
    that parses and declares a manager IS honoured, that is D-V3.
    """
    path = repo_root / ".hermes" / "pipeline.yaml"
    if not path.exists():
        return None
    try:
        manifest = load_validate(path)
    except ManifestError:
        return None
    return manifest.conventions


# unit gate command per declared JS manager (D-V2 vocabulary).
_JS_UNIT_CMD = {
    "pnpm": "pnpm test",
    "npm": "npm test",
    "yarn": "yarn test",
    "bun": "bun test",
}

# The marker whose presence confirms the declared manager is really in use.
_JS_LOCK_FOR = {
    "pnpm": "pnpm-lock.yaml",
    "npm": "package-lock.json",
    "yarn": "yarn.lock",
    "bun": "bun.lockb",
}


def detect_markers(repo_root: Path) -> dict[str, str]:
    """Detect tool markers -> gate commands. Never invents without a marker.

    The JS package manager is the DECLARED one when the manifest declares it
    (D-V3): a repo that declares pnpm must never be proposed an `npm test`
    gate, lockfile present or not — a proposed manifest is something a human
    copies, and the first draft is what people keep. `auto` and an absent
    declaration fall back to artifact detection exactly as before.
    """
    repo_root = Path(repo_root)
    gates: dict[str, str] = {}

    pyproject = repo_root / "pyproject.toml"
    if pyproject.exists() and "pytest" in pyproject.read_text(encoding="utf-8"):
        gates["unit"] = "pytest -q"
    elif (repo_root / "package.json").exists():
        pkg = _read_json(repo_root / "package.json")
        pkg = pkg if isinstance(pkg, dict) else {}
        scripts = pkg.get("scripts") or {}
        if "test" in scripts:
            gates["unit"] = _js_unit_gate(repo_root)
        manager = _js_manager(repo_root, pkg)
        for script in ("typecheck", "lint", "build"):
            if script in scripts:
                gates[script] = (
                    f"npm run {script}" if manager == "npm" else f"{manager} {script}"
                )

    typecheck = _mypy_command(repo_root)
    if typecheck is None and "typecheck" in gates:
        typecheck = gates["typecheck"]
    if typecheck is None and (repo_root / "tsconfig.json").exists():
        typecheck = "tsc --noEmit"
    if typecheck:
        gates["typecheck"] = typecheck

    for name, cmd in _dotnet_commands(repo_root).items():
        gates.setdefault(name, cmd)

    return gates


def _dotnet_commands(repo_root: Path) -> dict[str, str]:
    """`dotnet build` / `dotnet test` for a .NET repo, from a real marker.

    The subject is the root solution (`*.sln`/`*.slnx`) when there is one —
    that is the MILTON layout — otherwise the shallowest `*.csproj`. No
    solution and no csproj means no command: this function never invents one.
    """
    solutions = sorted(repo_root.glob("*.sln")) + sorted(repo_root.glob("*.slnx"))
    projects = sorted(repo_root.rglob("*.csproj"))
    if solutions:
        subject = solutions[0].name
    elif projects:
        shallowest = min(projects, key=lambda p: (len(p.parts), str(p)))
        subject = str(shallowest.relative_to(repo_root))
    else:
        return {}
    commands = {"build": f"dotnet build {subject}"}
    if any(_is_test_project(p) for p in projects):
        commands["unit"] = f"dotnet test {subject}"
    return commands


def _is_test_project(csproj: Path) -> bool:
    """`.Tests`/`.Test` in the name, or the project says so about itself."""
    if set(re.split(r"[.\-_]", csproj.stem.lower())) & {"test", "tests"}:
        return True
    try:
        text = csproj.read_text(encoding="utf-8")
    except OSError:
        return False
    return ("Microsoft.NET.Test.Sdk" in text
            or re.search(r"<IsTestProject>\s*true\s*</IsTestProject>", text,
                         re.IGNORECASE) is not None)


def _js_manager(repo_root: Path, pkg: dict) -> str:
    """pnpm/yarn/npm: the `packageManager` field, else the lockfile, else npm."""
    declared = pkg.get("packageManager")
    if isinstance(declared, str) and declared.split("@")[0] in ("pnpm", "yarn", "npm"):
        return declared.split("@")[0]
    for lockfile, manager in (
        ("pnpm-lock.yaml", "pnpm"),
        ("yarn.lock", "yarn"),
        ("package-lock.json", "npm"),
    ):
        if (repo_root / lockfile).exists():
            return manager
    return "npm"


def _js_unit_gate(repo_root: Path) -> str:
    """The unit gate for a package.json repo, honouring the declared manager.

    Returns the command; when the declared manager's lockfile is absent, the
    caller should surface that in init output (`_js_gate_note`).
    """
    conv = _read_declared_conventions(repo_root)
    declared = conv.js_package_manager if conv is not None else None
    if declared == "auto":
        return _artifact_js_unit(repo_root)
    if declared is not None and conv is not None and conv.is_declared("js_package_manager"):
        return _JS_UNIT_CMD[declared]
    # Undeclared (no manifest / no block / key absent): artifacts decide, as
    # on the pre-conventions behaviour. The D-V2 default is a proposal `init`
    # may state, never a fact about the repo — it must not override the
    # repo's own lockfile.
    return _artifact_js_unit(repo_root)


def _artifact_js_unit(repo_root: Path) -> str:
    lock = "pnpm-lock.yaml" if (repo_root / "pnpm-lock.yaml").exists() else None
    return "pnpm test" if lock else "npm test"


def _js_gate_note(repo_root: Path) -> str | None:
    """Visible assumption for the proposed unit gate (D-V3): when the declared
    manager's artifacts are absent, say so instead of silently substituting."""
    conv = _read_declared_conventions(repo_root)
    declared = conv.js_package_manager if conv is not None else None
    if declared in (None, "auto"):
        return None
    if conv is None or not conv.is_declared("js_package_manager"):
        # Undeclared key: the gate falls back to artifacts, so the note must
        # not claim an assumption the gate is not making.
        return None
    lock = _JS_LOCK_FOR[declared]
    if (repo_root / lock).exists():
        return None
    return f"proposed unit gate assumes {declared}; no {lock} found"


def _read_json(path: Path):
    import json

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _mypy_command(repo_root: Path) -> str | None:
    """mypy configured? Then `mypy <pkgs>` for discovered packages."""
    configured = False
    pyproject = repo_root / "pyproject.toml"
    if pyproject.exists() and "[tool.mypy]" in pyproject.read_text(encoding="utf-8"):
        configured = True
    for name in ("mypy.ini", "setup.cfg"):
        p = repo_root / name
        if p.exists() and "mypy" in p.read_text(encoding="utf-8"):
            configured = True
    if not configured:
        return None
    pkgs = _python_packages(repo_root)
    if not pkgs:
        return None  # no package dirs found -> never invent a target
    return "mypy " + " ".join(pkgs)


def _python_packages(repo_root: Path) -> list[str]:
    pkgs: list[str] = []
    src = repo_root / "src"
    base = src if src.is_dir() else repo_root
    for child in sorted(base.iterdir()):
        if child.is_dir() and (child / "__init__.py").exists():
            pkgs.append(str(child.relative_to(repo_root)))
    return pkgs


def propose_manifest_yaml(repo_root: Path) -> str:
    """Schema-valid proposed manifest text (written as *.proposed for a human)."""
    gates = detect_markers(repo_root)
    lines = [
        "version: 1",
        "",
        "# PROPOSED by hpipe init — review, edit, then commit as .hermes/pipeline.yaml",
    ]
    if gates:
        lines.append("gates:")
        for name in ("lint", "typecheck", "unit", "build", "contract_drift", "e2e"):
            if name in gates:
                lines.append(f'  {name}: {{ cmd: "{gates[name]}" }}')
    else:
        lines.append("gates: {}")
    return "\n".join(lines) + "\n"


def proposal_summary(repo_root: Path) -> str:
    """One line per detected gate, e.g. `unit: pytest -q` — the human-readable emit."""
    gates = detect_markers(repo_root)
    if not gates:
        return "no gate commands detected (no markers found)"
    order = ("lint", "typecheck", "unit", "build", "contract_drift", "e2e")
    lines = [f"{name}: {gates[name]}" for name in order if name in gates]
    note = _js_gate_note(repo_root)
    if note:
        lines.append(note)
    return "\n".join(lines)


def _flat(text: str) -> str:
    """Rewrite package-relative imports to sibling flat imports.

    The relative import may sit at any indentation (a lazy import inside a
    function), so the rewrite keeps the line's leading whitespace.
    """
    text = re.sub(
        r"^([ \t]*)from \.(\w+) import", r"\1from \2 import", text, flags=re.M
    )
    text = re.sub(r"^from \. import (\w+(?:, \w+)*)$", r"import \1", text, flags=re.M)

    def _collapse(m: re.Match[str]) -> str:
        # `import (...)` is not valid Python: the parenthesized form (a block
        # the formatter wrapped) must become one flat `import a, b, c` line.
        names = [n.strip().rstrip(",") for n in m.group(1).split(",")]
        return "import " + ", ".join(n for n in names if n)

    text = re.sub(
        r"^from \. import \((.*?)\)", _collapse, text,
        flags=re.MULTILINE | re.DOTALL,
    )
    return text


def vendor_pipeline(target_root: Path) -> list[Path]:
    """Vendor gates + runner into `<target>/.hermes/pipeline/` as flat modules."""
    here = Path(__file__).resolve().parent
    out_dir = Path(target_root) / ".hermes" / "pipeline"
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name in VENDORED_MODULES:
        raw = (here / name).read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
        out = out_dir / name
        out.write_bytes(_flat(raw).replace("\r\n", "\n").encode("utf-8"))
        written.append(out)
    run_gate = out_dir / "run_gate.py"
    run_gate.write_bytes(RUN_GATE_TEMPLATE.replace("\r\n", "\n").encode("utf-8"))
    written.append(run_gate)
    return written


ARTIFACTS_GITIGNORE_ENTRY = ".hermes/artifacts/"
PYCACHE_GITIGNORE_ENTRY = ".hermes/pipeline/__pycache__/"
ARTIFACTS_GITIGNORE_COMMENT = (
    "# Local pipeline artifacts (written by .hermes/pipeline/ — never committed)"
)


def ensure_artifacts_gitignored(repo_root: Path) -> Path:
    """Append `ARTIFACTS_GITIGNORE_ENTRY` and `PYCACHE_GITIGNORE_ENTRY` to the
    target repo's `.gitignore`.

    The pycache entry covers bytecode a vendored gate run might still leave
    in `.hermes/pipeline/__pycache__/` (generated CI runs with `python -B`).

    The vendored ladder writes `.hermes/artifacts/last-check.json` on every run
    (`runner.py` `_write_artifact`, `run_gate.py` `_write_empty_artifact`) and
    no generated workflow uploads it, so an un-ignored copy never reaches CI —
    it only dirties a local worktree, where a worker's `git add -A` commits a
    gate artifact. `.hermes/pipeline/` stays tracked; only the artifact
    directory is ignored.

    Creates `.gitignore` when the repo has none and never duplicates the entry,
    so re-running `hpipe init` is how an already-adopted repo picks the entry
    up — the same vendoring path, no separate reconcile command. Returns the
    `.gitignore` path.
    """
    path = Path(repo_root) / ".gitignore"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    ignored = {line.strip().strip("/") for line in text.splitlines()}
    missing = [
        e
        for e in (ARTIFACTS_GITIGNORE_ENTRY, PYCACHE_GITIGNORE_ENTRY)
        if e.strip("/") not in ignored
    ]
    if not missing:
        return path
    if text and not text.endswith("\n"):
        text += "\n"
    path.write_text(
        text + ARTIFACTS_GITIGNORE_COMMENT + "\n" + "".join(e + "\n" for e in missing),
        encoding="utf-8",
        newline="\n",
    )
    return path


def write_pr_template(repo_root: Path) -> Path:
    out = Path(repo_root) / ".github" / "pull_request_template.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "## Requirements",
        "",
        "<!-- what must be true for this work to be accepted -->",
        "",
        "## Acceptance",
        "",
        "<!-- evidence that each requirement holds: commands run, outputs, links -->",
        "",
        "## Decisions",
        "",
        "<!-- Keys from accepted decision records that govern the changed paths,",
        "     one per line: a backticked key and what it decided. The decision-citation",
        "     gate fails a change under an accepted scope that cites no key.",
        "     Find them with `hpipe decisions list` / `hpipe decisions get <key>`.",
        "     Leave as `none` when this change is governed by no record. -->",
        "none",
        "",
        "## Frontend UX (when the change touches user-facing UI)",
        "",
        *FRONTEND_UX_CHECKLIST,
        "",
    ]
    out.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return out


def init_repo(repo_root: Path) -> int:
    repo_root = Path(repo_root).resolve()
    proposal = propose_manifest_yaml(repo_root)
    proposed_path = repo_root / ".hermes" / "pipeline.yaml.proposed"
    proposed_path.parent.mkdir(parents=True, exist_ok=True)
    proposed_path.write_text(proposal, encoding="utf-8", newline="\n")

    vendored = vendor_pipeline(repo_root)
    template = write_pr_template(repo_root)
    gitignore = ensure_artifacts_gitignored(repo_root)

    labels_proposed = None
    if not (repo_root / ".hermes" / "labels.yaml").exists():
        from .labels import PROPOSED_PATH, propose_labels

        labels_proposed = repo_root / PROPOSED_PATH
        with open(labels_proposed, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(propose_labels(repo_root))

    print(proposal_summary(repo_root))
    if labels_proposed is not None:
        print(f"proposed labels: {labels_proposed}")
        print("review and tailor it, commit as .hermes/labels.yaml, "
              "then run `hpipe labels sync --apply`")
    print(f"proposed manifest: {proposed_path}")
    print("review it, then commit as .hermes/pipeline.yaml")
    print(f"vendored {len(vendored)} files into .hermes/pipeline/")
    print(f"PR template: {template}")
    print(
        f"gitignore: {ARTIFACTS_GITIGNORE_ENTRY} and {PYCACHE_GITIGNORE_ENTRY} "
        f"ignored in {gitignore}"
    )
    return 0

