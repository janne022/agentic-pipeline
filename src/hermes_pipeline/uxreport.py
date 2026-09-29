"""uxreport — `hpipe ux-report`: advisory flow-cost and clutter counts.

**This is not a gate.** It is not in `LADDER_ORDER`, not in `plan_gates`, not a
`ci.required_checks` item, and it never changes `hpipe check`'s exit code. It
prints *named* counts with the selector or regex that produced each one, so a
human or the `gatekeeper` reviewer can see where a flow is long or a surface is
dense — and decides what to do about it.

Two refusals, both deliberate and load-bearing:

* **No composite score.** No score, index, grade or percentage is emitted at
  any level. One scalar hides which rule fired and invents precision the inputs
  do not have.
* **No "logical placement" number.** Whether an action *belongs* on a page is
  not deterministically countable from source or DOM; any number for it is a
  judgement wearing a decimal point. It stays a reviewer judgement.

Every count is a **proxy** for rendered complexity, not a measurement of it: a
component used 5 times renders 5 times while contributing 1 to a file-level
count, and a class-name heuristic cannot see runtime state. Each rule's
evidence says what it misses, and the report's `NOT MEASURED` section repeats
the limitation, so silence is never read as a pass.

Offline and deterministic: stdlib `re`/`json`/`pathlib` only (plus the local
`diffsource` git resolver, reused so the diff base is resolved exactly as the
ladder resolves it). No network, no model, no browser. Two runs over identical
inputs produce byte-identical output: no timestamps, no absolute machine paths,
no dict-ordering dependence.

Exit codes follow `hpipe`: 0 on a successful analysis (including zero findings),
2 for a genuine config/usage error — a manifest the loader rejects, a
`--journeys-dir` that is a file, or a `git diff` that fails on a resolved base.
An unresolvable base is NOT an error here: the surface rules then count the
repository's own UI files instead, and say so in the scope line.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .diffsource import DiffCommandError, DiffResolutionError, read_diff
from .manifest import ManifestError, load_validate

UI_SUFFIXES = (".ts", ".tsx", ".js", ".jsx")
# Directories whose UI files are build output or vendored code, not a surface a
# user meets. Only consulted on the no-diff fallback path.
SKIP_DIRS = frozenset({
    ".git", "node_modules", "dist", "build", "coverage", ".venv", "venv",
    "__pycache__", ".next", "vendor", ".hermes",
})

FLOW_STEPS = "flow-steps"
FLOW_FAILURE = "flow-failure-longer-than-happy"
SURFACE_INTERACTIVE = "surface-interactive-count"
SURFACE_FORM_FIELDS = "surface-form-field-count"
SURFACE_PRIMARIES = "surface-competing-primaries"

# Stable, greppable rule ids in report order. `test_uxreport.py` pins this set.
RULES = (FLOW_STEPS, FLOW_FAILURE, SURFACE_INTERACTIVE, SURFACE_FORM_FIELDS,
         SURFACE_PRIMARIES)

STEP_RE_TEXT = r"^\s*(Given|When|Then|And|But)\b"
STEP_RE = re.compile(STEP_RE_TEXT)
SCENARIO_RE = re.compile(r"^\s*Scenario(?:\s+Outline)?\s*:\s*(?P<name>.*?)\s*$")
TAG_RE = re.compile(r"^\s*(?P<tags>@\S+(?:\s+@\S+)*)\s*$")

# A scenario is failure/empty-state when its NAME or TAGS say so. This is a
# heuristic and it is stated as one: a failure path named without any marker is
# classified happy-path, so it cannot be reported as longer than itself.
FAILURE_MARKERS = (
    "fail", "error", "invalid", "empty", "not found", "missing", "denied",
    "rejected", "unhappy", "sad", "unavailable", "no result",
)

INTERACTIVE_SELECTOR = "button, input, select, textarea, a, [role=button]"
INTERACTIVE_RE = re.compile(
    r"<\s*(?:button|input|select|textarea|a)\b"
    r"|role\s*=\s*[\"'{]?\s*button\b",
    re.I,
)
FORM_RE = re.compile(r"<form\b.*?</form>", re.S | re.I)
FIELD_SELECTOR = "input, select, textarea inside a <form>...</form>"
FIELD_RE = re.compile(r"<\s*(?:input|select|textarea)\b", re.I)
PRIMARY_SELECTOR = (
    r"<(button|input) ... variant=[\"']?(default|primary)"
    r" | bg-primary | btn-primary | type=[\"']?submit"
)
PRIMARY_RE = re.compile(
    r"<\s*(?:button|input)\b[^>]*?"
    r"(?:variant\s*=\s*[\"'{]?\s*(?:default|primary)\b"
    r"|\bbg-primary\b|\bbtn-primary\b"
    r"|type\s*=\s*[\"'{]?\s*submit\b)",
    re.I,
)

STEP_MISSES = (
    "misses: Scenario Outline example rows are not expanded, and a step written "
    "with `*` or a non-English keyword is not counted"
)
COMPARISON_MISSES = (
    "misses: the happy baseline is the FIRST non-failure scenario in the file "
    "(not the longest), and a failure path carrying no marker and no tag is "
    "classified happy-path"
)
INTERACTIVE_MISSES = (
    "misses: a component used N times renders N times but contributes 1 to a "
    "file-level count, elements produced at runtime (state, portals, "
    "third-party widgets) are invisible, and matches inside comments or "
    "strings are counted"
)
FIELD_MISSES = (
    "misses: a field grouped by a div-based form region rather than a <form> "
    "element contributes 0, and repeated fields from one component count once"
)
PRIMARY_MISSES = (
    "misses: an unstyled plain <button> is not counted as a primary action, and "
    "one source line rendering twice counts once"
)

NOT_MEASURED: tuple[str, ...] = (
    "source-line counts are a PROXY for rendered complexity, not a measurement "
    "of it: a component used 5 times renders 5 times while contributing 1 to a "
    "file-level count, and a class-name heuristic cannot see runtime state",
    "logical placement (whether an action BELONGS on this page) is not "
    "implemented: it is not deterministically countable from source or DOM, so "
    "any number for it would be a judgement wearing a decimal point — it stays "
    "a gatekeeper reviewer judgement",
    "time-on-task, error rate and completion rate need real-user "
    "instrumentation this pipeline does not have",
    "vision/screenshot analysis (the frontend-ux V4 tier) is not used here",
)


class UxReportError(Exception):
    """Config/usage error — the caller maps this to exit 2."""


def build_report(repo: Path, journeys_dir: Path | None = None) -> dict:
    """The whole report as a plain dict (JSON-safe, deterministic)."""
    repo = Path(repo)
    if not repo.is_dir():
        raise UxReportError(f"--repo is not a directory: {repo}")

    scope, ui_files = _resolve_scope(repo)
    rules = _flow_rules(repo, _journeys_root(repo, journeys_dir))
    rules += _surface_rules(repo, ui_files)

    not_measured = list(NOT_MEASURED)
    for rule in rules:
        if rule["state"] == "SKIP":
            not_measured.append(
                f"{rule['rule']}: NOT MEASURED — {'; '.join(rule['evidence'])}"
            )
    return {"scope": scope, "rules": rules, "not_measured": not_measured}


def render_json(report: dict) -> str:
    return json.dumps(report, indent=2, sort_keys=True)


def render_human(report: dict) -> str:
    scope = report["scope"]
    lines = [
        "hpipe ux-report — advisory flow-cost and clutter counts (NOT a gate).",
        f"scope: {scope['kind']} base={scope['base']} "
        f"changed={scope['changed_files']} ui={scope['ui_files']} "
        f"({scope['detail']})",
        "",
    ]
    for rule in report["rules"]:
        evidence = "; ".join(rule["evidence"])
        if rule["state"] == "SKIP":
            lines.append(f"{rule['rule']}: SKIP {evidence}")
        else:
            lines.append(f"{rule['rule']}: {rule['count']} {evidence}")
    lines += ["", "NOT MEASURED"]
    lines += [f"- {entry}" for entry in report["not_measured"]]
    return "\n".join(lines)


def _measured(rule: str, count: int, evidence: list[str]) -> dict:
    return {"rule": rule, "count": count, "state": "MEASURED", "evidence": evidence}


def _skip(rule: str, note: str) -> dict:
    return {"rule": rule, "count": None, "state": "SKIP", "evidence": [note]}


def _rel(repo: Path, path: Path) -> str:
    """Repo-relative posix path, so the report never carries a machine path."""
    try:
        return path.relative_to(repo).as_posix()
    except ValueError:
        return path.name


def _journeys_root(repo: Path, override: Path | None) -> Path:
    """`--journeys-dir`, else `frontend.journeys_dir` from the manifest."""
    if override is not None:
        root = Path(override)
        if not root.is_absolute():
            root = repo / root
        if root.exists() and not root.is_dir():
            raise UxReportError(f"--journeys-dir is not a directory: {root}")
        return root
    try:
        manifest = load_validate(repo / ".hermes" / "pipeline.yaml")
    except ManifestError as exc:
        raise UxReportError("manifest: " + "; ".join(exc.errors)) from exc
    return repo / manifest.journeys_dir


def _resolve_scope(repo: Path) -> tuple[dict, list[str]]:
    """Which UI files count. The diff is authoritative when one resolves.

    A base that cannot be resolved is not an error for an advisory report: the
    scan then falls back to the repository's own UI files and the scope line
    says `worktree`, so a reader can never mistake it for a diff-scoped count.
    A `git diff` that FAILS on a resolved base is a config error and exits 2 —
    publishing a count from a diff that could not be read would be a fabricated
    zero.
    """
    try:
        receipt = read_diff(repo)
    except DiffCommandError as exc:
        raise UxReportError(f"the diff could not be obtained: {exc}") from exc
    except DiffResolutionError as exc:
        ui = sorted(
            _rel(repo, path)
            for path in repo.rglob("*")
            if path.is_file()
            and path.suffix in UI_SUFFIXES
            and not SKIP_DIRS.intersection(path.relative_to(repo).parts[:-1])
        )
        detail = f"no diff resolved ({str(exc).splitlines()[0]}); " \
                 "counted every UI file under the repo instead"
        return {"kind": "worktree", "base": None, "changed_files": len(ui),
                "ui_files": len(ui), "detail": detail}, ui

    ui = sorted(
        path for path in receipt.files
        if path.endswith(UI_SUFFIXES) and (repo / path).is_file()
    )
    scope = {
        "kind": "diff",
        "base": receipt.base,
        "changed_files": len(receipt.files),
        "ui_files": len(ui),
        "detail": receipt.command or "git diff",
    }
    return scope, ui


def _parse_feature(text: str) -> list[dict]:
    """Scenarios with their step counts, in file order.

    A line-based subset of Gherkin: `Scenario:` / `Scenario Outline:`, the tag
    lines above them, and `Given/When/Then/And/But` step lines.
    """
    scenarios: list[dict] = []
    pending: list[str] = []
    for raw in text.splitlines():
        tags = TAG_RE.match(raw)
        if tags:
            pending.extend(t.lstrip("@").lower() for t in tags.group("tags").split())
            continue
        header = SCENARIO_RE.match(raw)
        if header:
            scenarios.append({"name": header.group("name"), "tags": tuple(pending),
                              "steps": 0})
            pending = []
            continue
        if scenarios and STEP_RE.match(raw):
            scenarios[-1]["steps"] += 1
    return scenarios


def _is_failure(scenario: dict) -> bool:
    haystack = " ".join((scenario["name"], *scenario["tags"])).lower()
    return any(marker in haystack for marker in FAILURE_MARKERS)


def _flow_rules(repo: Path, root: Path) -> list[dict]:
    if not root.is_dir():
        note = (
            f"journeys dir absent ({_rel(repo, root)}) — no .feature file was "
            "read, so this is a SKIP and not a count of zero"
        )
        return [_skip(FLOW_STEPS, note), _skip(FLOW_FAILURE, note)]

    step_evidence: list[str] = []
    comparison_evidence: list[str] = []
    total_steps = 0
    findings = 0

    for path in sorted(root.glob("*.feature")):
        rel = _rel(repo, path)
        try:
            scenarios = _parse_feature(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise UxReportError(f"could not read {rel}: {exc}") from exc
        steps = sum(scenario["steps"] for scenario in scenarios)
        total_steps += steps
        listed = ", ".join(f"{s['name']}={s['steps']}" for s in scenarios)
        step_evidence.append(
            f"{rel}: {len(scenarios)} scenario(s), {steps} step(s) [{listed}]"
        )

        happy = next((s for s in scenarios if not _is_failure(s)), None)
        if happy is None:
            if scenarios:
                comparison_evidence.append(
                    f"{rel}: {len(scenarios)} failure/empty scenario(s) but no "
                    "happy-path scenario to compare against"
                )
            continue
        for scenario in scenarios:
            if _is_failure(scenario) and scenario["steps"] > happy["steps"]:
                findings += 1
                comparison_evidence.append(
                    f"{rel}: failure '{scenario['name']}' {scenario['steps']} "
                    f"step(s) > happy '{happy['name']}' {happy['steps']} step(s)"
                )

    step_evidence.append(f"regex='{STEP_RE_TEXT}' — {STEP_MISSES}")
    if not comparison_evidence:
        comparison_evidence.append(
            "no failure/empty-state scenario is longer than its feature's happy "
            "path"
        )
    comparison_evidence.append(
        "threshold: failure steps > happy steps, strictly (no margin); "
        f"failure markers={FAILURE_MARKERS} — {COMPARISON_MISSES}"
    )
    return [
        _measured(FLOW_STEPS, total_steps, step_evidence),
        _measured(FLOW_FAILURE, findings, comparison_evidence),
    ]


def _surface_rules(repo: Path, ui_files: list[str]) -> list[dict]:
    interactive: list[tuple[str, int]] = []
    forms: list[tuple[str, int, list[int]]] = []
    competing: list[str] = []

    for rel in ui_files:
        try:
            text = (repo / rel).read_text(encoding="utf-8")
        except OSError as exc:
            raise UxReportError(f"could not read {rel}: {exc}") from exc

        interactive.append((rel, len(INTERACTIVE_RE.findall(text))))

        per_region: list[int] = []
        for index, region in enumerate(FORM_RE.findall(text), start=1):
            per_region.append(len(FIELD_RE.findall(region)))
            primaries = len(PRIMARY_RE.findall(region))
            if primaries >= 2:
                competing.append(
                    f"{rel}: form#{index} carries {primaries} candidate primary "
                    "action(s)"
                )
        outside = len(PRIMARY_RE.findall(FORM_RE.sub("\n", text)))
        if outside >= 2:
            competing.append(
                f"{rel}: outside any <form>, {outside} candidate primary action(s)"
            )
        forms.append((rel, sum(per_region), per_region))

    return [
        _measured(
            SURFACE_INTERACTIVE,
            sum(count for _rel_name, count in interactive),
            [f"{rel}={count}" for rel, count in interactive]
            + [f"selector='{INTERACTIVE_SELECTOR}' — {INTERACTIVE_MISSES}"],
        ),
        _measured(
            SURFACE_FORM_FIELDS,
            sum(total for _rel_name, total, _regions in forms),
            [
                f"{rel}: {len(regions)} form region(s), fields per region={regions}"
                for rel, _total, regions in forms
            ]
            + [f"selector='{FIELD_SELECTOR}' — {FIELD_MISSES}"],
        ),
        _measured(
            SURFACE_PRIMARIES,
            len(competing),
            (competing or ["no region carries 2 or more candidate primary actions"])
            + [f"selector='{PRIMARY_SELECTOR}' — {PRIMARY_MISSES}"],
        ),
    ]
