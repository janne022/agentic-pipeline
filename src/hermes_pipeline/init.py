"""init — `hpipe init`: detect markers, PROPOSE a manifest, vendor the gates.

Never invents commands without markers. The manifest is proposed for a human
to commit (`.hermes/pipeline.yaml.proposed`); this module never writes the
real `.hermes/pipeline.yaml`. Vendored gates land in `.hermes/pipeline/` as
flat modules — self-contained: CI runs them with only pyyaml installed, no
cross-repo imports.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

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
    "g0.py",
    "secrets.py",
    "dbguard.py",
    "prchecklist.py",
    "supplychain.py",
    "runner.py",
)

RUN_GATE_TEMPLATE = '''#!/usr/bin/env python3
"""Vendored gate entry: run the generic gates and exit with the ladder code.

Usage: python .hermes/pipeline/run_gate.py [gate ...]
Self-contained: needs only pyyaml. No cross-repo imports.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent  # .hermes/pipeline -> repo root

sys.path.insert(0, str(HERE))

from runner import run_checks  # noqa: E402


def _diff() -> str:
    base = os.environ.get("GITHUB_BASE_REF")
    if base:
        subprocess.run(
            ["git", "fetch", "--no-tags", "--quiet", "origin", base],
            cwd=ROOT, check=False,
        )
        spec = f"origin/{base}...HEAD"
    else:
        spec = "HEAD~1...HEAD"  # push / local; empty diff on the first commit
    proc = subprocess.run(
        ["git", "diff", "--unified=0", spec],
        cwd=ROOT, capture_output=True, text=True,
    )
    return proc.stdout if proc.returncode == 0 else ""


def _pr_body():
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            event = json.load(fh)
        body = (event.get("pull_request") or {}).get("body")
        return None if body is None else str(body)
    except (OSError, ValueError):
        return None


def main() -> int:
    gates = sys.argv[1:]
    return run_checks(
        ROOT, diff=_diff(), pr_body=_pr_body(),
        all_gates=bool(gates), only=gates or None,
    )


if __name__ == "__main__":
    sys.exit(main())
'''


def detect_markers(repo_root: Path) -> dict[str, str]:
    """Detect tool markers -> gate commands. Never invents without a marker."""
    repo_root = Path(repo_root)
    gates: dict[str, str] = {}

    pyproject = repo_root / "pyproject.toml"
    if pyproject.exists() and "pytest" in pyproject.read_text(encoding="utf-8"):
        gates["unit"] = "pytest -q"
    elif (repo_root / "package.json").exists():
        pkg = _read_json(repo_root / "package.json")
        if pkg and "test" in (pkg.get("scripts") or {}):
            lock = "pnpm-lock.yaml" if (repo_root / "pnpm-lock.yaml").exists() else None
            gates["unit"] = "pnpm test" if lock else "npm test"

    typecheck = _mypy_command(repo_root)
    if typecheck is None and (repo_root / "tsconfig.json").exists():
        typecheck = "tsc --noEmit"
    if typecheck:
        gates["typecheck"] = typecheck

    return gates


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
    return "\n".join(f"{name}: {gates[name]}" for name in order if name in gates)


def _flat(text: str) -> str:
    """Rewrite package-relative imports to sibling flat imports."""
    text = re.sub(r"^from \.(\w+) import", r"from \1 import", text, flags=re.M)
    text = re.sub(r"^from \. import (\w+(?:, \w+)*)$", r"import \1", text, flags=re.M)
    return text


def vendor_pipeline(target_root: Path) -> list[Path]:
    """Vendor gates + runner into `<target>/.hermes/pipeline/` as flat modules."""
    here = Path(__file__).resolve().parent
    out_dir = Path(target_root) / ".hermes" / "pipeline"
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name in VENDORED_MODULES:
        text = _flat((here / name).read_text(encoding="utf-8"))
        out = out_dir / name
        out.write_text(text, encoding="utf-8")
        written.append(out)
    run_gate = out_dir / "run_gate.py"
    run_gate.write_text(RUN_GATE_TEMPLATE, encoding="utf-8")
    written.append(run_gate)
    return written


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
        "## Frontend UX (when the change touches user-facing UI)",
        "",
        *FRONTEND_UX_CHECKLIST,
        "",
    ]
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def init_repo(repo_root: Path) -> int:
    repo_root = Path(repo_root).resolve()
    proposal = propose_manifest_yaml(repo_root)
    proposed_path = repo_root / ".hermes" / "pipeline.yaml.proposed"
    proposed_path.parent.mkdir(parents=True, exist_ok=True)
    proposed_path.write_text(proposal, encoding="utf-8")

    vendored = vendor_pipeline(repo_root)
    template = write_pr_template(repo_root)

    print(proposal_summary(repo_root))
    print(f"proposed manifest: {proposed_path}")
    print("review it, then commit as .hermes/pipeline.yaml")
    print(f"vendored {len(vendored)} files into .hermes/pipeline/")
    print(f"PR template: {template}")
    return 0


_ = shutil  # reserved for future clean re-vendor
