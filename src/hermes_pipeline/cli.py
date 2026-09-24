"""cli — `hpipe` console script: check / ci-template / init.

Exit codes 0 pass / 1 violation / 2 config error (check); 0 otherwise.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hpipe")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="run the gate ladder")
    p_check.add_argument("--repo", default=".", type=Path)
    p_check.add_argument("--diff", type=Path, default=None,
                         help="diff file; default: git diff vs base branch")
    p_check.add_argument("--pr-body", type=Path, default=None)
    p_check.add_argument("--all", action="store_true", dest="all_gates")
    p_check.add_argument("gates", nargs="*", help="run only these gates")

    p_ci = sub.add_parser("ci-template", help="generate .github/workflows/pipeline.yml")
    p_ci.add_argument("--repo", default=".", type=Path)

    p_init = sub.add_parser("init", help="propose a manifest, vendor the gates")
    p_init.add_argument("--repo", default=".", type=Path)

    args = parser.parse_args(argv)
    repo: Path = args.repo.resolve()

    if args.command == "check":
        return _check(repo, args)
    if args.command == "ci-template":
        return _ci_template(repo)
    return _init(repo)


def _read_diff(repo: Path, diff_path: Path | None) -> str:
    if diff_path is not None:
        return diff_path.read_text(encoding="utf-8")
    base = _default_branch(repo)
    spec = f"origin/{base}...HEAD" if base else "HEAD~1...HEAD"
    proc = subprocess.run(
        f"git diff --unified=0 {spec}", shell=True, cwd=repo,
        capture_output=True, text=True,
    )
    return proc.stdout if proc.returncode == 0 else ""


def _default_branch(repo: Path) -> str | None:
    proc = subprocess.run(
        "git symbolic-ref --short refs/remotes/origin/HEAD",
        shell=True, cwd=repo, capture_output=True, text=True,
    )
    ref = proc.stdout.strip()
    return ref.split("/")[-1] if ref else None


def _check(repo: Path, args) -> int:
    import json

    from .runner import run_checks

    diff = _read_diff(repo, args.diff)
    pr_body = args.pr_body.read_text(encoding="utf-8") if args.pr_body else None
    code = run_checks(
        repo, diff=diff, pr_body=pr_body, all_gates=args.all_gates,
        only=args.gates or None,
    )
    artifact = json.loads(
        (repo / ".hermes" / "artifacts" / "last-check.json").read_text()
    )
    for gate in artifact["gates"]:
        print(f"{gate['status']}: {gate['name']}")
        for line in gate["violations"]:
            print(f"  {line}")
        for line in gate["warnings"]:
            print(f"  WARNING: {line}")
    return code


def _ci_template(repo: Path) -> int:
    from .citemplate import generate_workflow
    from .manifest import ManifestError, load_validate

    try:
        manifest = load_validate(repo / ".hermes" / "pipeline.yaml")
    except ManifestError as e:
        for err in e.errors:
            print(f"config error: {err}", file=sys.stderr)
        return 2
    out = repo / ".github" / "workflows" / "pipeline.yml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(generate_workflow(manifest))
    print(f"wrote {out}")
    return 0


def _init(repo: Path) -> int:
    from .init import init_repo

    return init_repo(repo)
