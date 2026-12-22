"""Gate entry: run the generic gates for a repo and exit with the ladder code.

One code path for two callers. The vendored `.apipe/pipeline/run_gate.py` is a
thin shim that calls `main(ROOT, gates)`; `apipe gate <name>...` (the form a
target uses when it pins a released wheel, see `gate_source` in the manifest)
calls `gate_cli_main`. Both therefore give the same exit code and the same
report. This module is vendored with the gate modules, so it imports only the
stdlib and its vendored siblings (pyyaml is the only third-party dependency).

The diff is NAMED, not guessed (card t_2f933f3c). APIPE_DIFF_SOURCE is set by
the generated workflow; GITHUB_BASE_REF is the older CI convention and still
honoured. When neither names a diff, the base is resolved and printed, and
there is no HEAD~1 fallback, because on a single-commit branch that fallback
is right by accident and wrong on every other branch.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .gitdiff import read_range_diff
from .runner import (
    format_gate_report, format_run_summary, print_report_line, run_checks,
    write_step_summary,
)

VENDORED_LABEL = "vendored runner"
CLI_LABEL = "apipe gate"


def _declared_source(root: Path):
    """The diff the caller named, or None to resolve one."""
    named = os.environ.get("APIPE_DIFF_SOURCE")
    if named:
        return named
    base = os.environ.get("GITHUB_BASE_REF")
    if base:
        subprocess.run(
            ["git", "fetch", "--no-tags", "--quiet", "origin", base],
            cwd=root, check=False,
        )
        return f"refs/remotes/origin/{base}...HEAD"
    return None


def _spec_base(spec: str) -> str:
    """The base a diff spec names. `A...B` and `A..B` both name A.

    Splitting only on `...` returned the whole spec for a two-dot range, so
    the receipt claimed a base it never scanned, and the push-to-default
    workflow names a two-dot range (`github.event.before..HEAD`, card
    t_82bbec73).
    """
    head, three_dot, _ = spec.partition("...")
    if three_dot:
        return head
    return spec.partition("..")[0]


def _read_diff(root: Path, label: str):
    """Return (diff_text, receipt). Raises SystemExit(2) when the diff cannot
    be obtained, never returns a scannable empty string for a failed command.

    Both ways of naming a diff (a declared APIPE_DIFF_SOURCE/GITHUB_BASE_REF,
    and a resolved base) fall through ONE classification of the diff bytes.
    Two branches each classifying their own copy of the result is how the
    declared branch came to record a SCANNED pass for a diff that named no
    files (card t_f4729c55): the base was right, the state was assumed.
    """
    spec = _declared_source(root)
    if spec:
        base = _spec_base(spec)
        resolved_via = "--diff-source"
        declared = spec
    else:
        base, resolved_via = _resolve_base(root)
        if base is None:
            print(f"{label}: could not resolve a base for the diff: "
                  f"{resolved_via}. Name it with APIPE_DIFF_SOURCE=<ref-range> "
                  "— there is no HEAD~1 fallback.", file=sys.stderr)
            raise SystemExit(2)
        spec = f"{base}...HEAD"
        declared = None

    command = f"git diff --unified=0 {spec}"
    # Bytes, decoded by `decode_diff`: text mode would turn a lone CR in an
    # added line into a line end, and the gates would not see the rest of it.
    # Files git shows as binary but that are text are read again as text.
    got = read_range_diff(root, spec)
    diff_text = got.text
    if got.returncode != 0:
        print(f"{label}: `{got.command}` exited {got.returncode}: "
              f"{got.stderr}", file=sys.stderr)
        print("no gate ran: the diff could not be obtained.", file=sys.stderr)
        raise SystemExit(2)

    receipt = {
        "state": "SCANNED", "source": "git", "base": base,
        "resolved_via": resolved_via, "command": command, "returncode": 0,
    }
    if declared is not None:
        receipt["declared"] = declared
    if not diff_text.strip():
        receipt["state"] = "EMPTY"
        receipt["state_reason"] = f"no changes against {base}"
        print(f"EMPTY (no changes against {base})", file=sys.stderr)
    else:
        print(f"base: {base}", file=sys.stderr)
        print(f"command: {command}", file=sys.stderr)
    note = got.note()
    if note:
        print(note, file=sys.stderr)
    return diff_text, receipt


def _git(root: Path, *args):
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", check=False
    )


def _readable(root: Path, ref):
    """The shortest name for `ref` that git can still resolve, or None."""
    short = ref.replace("refs/remotes/", "").replace("refs/heads/", "")
    for candidate in (short, ref):
        if _git(root, "rev-parse", "--verify", "--quiet",
                f"{candidate}^{{commit}}").returncode == 0:
            return candidate
    return None


def _nearest_ancestor(root: Path, exclude):
    """The remote-tracking ref whose merge-base with HEAD is nearest HEAD.

    Same semantics as the `src/` resolver (card t_1a5bf7be, blocker 2):

    1. **Ancestry.** Only genuine ancestors of HEAD are candidates. Without
       this, "first ref alphabetically" answers with an unrelated open PR
       branch, and `git diff side...HEAD` reports the two branches' combined
       divergence, so the gate scans another PR's files.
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
    base, so only `exclude` refuses it.

    Returns None when nothing qualifies, which is the correct outcome: the
    caller then fails loudly rather than inventing a base.
    """
    listing = _git(root, "for-each-ref", "--format=%(refname:short)", "refs/remotes")
    if listing.returncode != 0:
        return None
    candidates = []
    for ref in listing.stdout.split():
        if not ref.startswith("origin/") or ref == "origin/HEAD":
            continue
        if ref in exclude:
            continue
        if _git(root, "merge-base", "--is-ancestor", ref, "HEAD").returncode != 0:
            continue
        counted = _git(root, "rev-list", "--count", f"{ref}...HEAD")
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
    return _readable(root, ref)


def _self_refs(root: Path):
    """The checked-out branch's own remote-tracking refs, by name."""
    refs = set()
    head = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = head.stdout.strip() if head.returncode == 0 else ""
    if branch:
        refs.add(f"origin/{branch}")
        refs.add(f"refs/remotes/origin/{branch}")
    return refs


def _resolve_base(root: Path):
    """(base, resolved_via) or (None, reason). The target of origin/HEAD, else
    the nearest real ancestor. No HEAD~1."""
    proc = _git(root, "symbolic-ref", "refs/remotes/origin/HEAD")
    if proc.returncode == 0 and proc.stdout.strip():
        target = _readable(root, proc.stdout.strip())
        if target:
            return target, "origin/HEAD"
    nearest = _nearest_ancestor(root, exclude=_self_refs(root))
    if nearest:
        return nearest, "nearest ancestor of HEAD"
    return None, ("no remote-tracking ref is a real ancestor of HEAD at "
                  "distance > 0 (the branch's own ref is the tip, never a base)")


def _pr_body():
    """(body, draft) of the event's PR; (None, False) outside a PR.

    Only an explicit `draft: true` is a draft: a missing or odd value is ready.
    """
    is_pr = os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        if is_pr:
            raise ValueError("pull request event payload is unavailable")
        return None, False
    try:
        with open(path, encoding="utf-8") as fh:
            event = json.load(fh)
    except (OSError, ValueError) as exc:
        if is_pr:
            raise ValueError("pull request event payload is unreadable") from exc
        return None, False
    pr = event.get("pull_request") if isinstance(event, dict) else None
    if not isinstance(pr, dict):
        if is_pr:
            raise ValueError("pull request event payload is missing pull_request")
        return None, False
    body = pr.get("body")
    if body is not None and not isinstance(body, str):
        raise ValueError("pull request body must be text or null")
    return body or "", pr.get("draft") is True


def _write_empty_artifact(root: Path, receipt):
    """EMPTY still gets an artifact. A reader must never find a missing or
    green-looking artifact and conclude the ladder passed."""
    out = root / ".apipe" / "artifacts" / "last-check.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(
        {"exit_code": 0, "gates": [], "stopped_early": False, "diff": receipt},
        indent=2, sort_keys=True,
    ), encoding="utf-8")


def main(root, gates, label: str = VENDORED_LABEL) -> int:
    """Run `gates` (all generic gates when empty) in the repo at `root`."""
    root = Path(root)
    gates = list(gates)
    body_gate = not gates or bool(set(gates) & {"pr-checklist", "decision-citation"})
    try:
        pr_body, pr_draft = _pr_body() if body_gate else (None, False)
    except ValueError as exc:
        print(f"{label}: {exc}", file=sys.stderr)
        return 2
    diff, receipt = _read_diff(root, label)
    if receipt.get("state") == "EMPTY" and not (body_gate and pr_body is not None):
        _write_empty_artifact(root, receipt)
        print("no gate ran: there is nothing to scan (EMPTY is not a pass).",
              file=sys.stderr)
        return 0
    code = run_checks(
        root, diff=diff, pr_body=pr_body,
        all_gates=bool(gates), only=gates or None, diff_receipt=receipt,
        empty_diff_body_only=receipt.get("state") == "EMPTY" and pr_body is not None,
        pr_draft=pr_draft,
    )
    # Print the report from the artifact this run actually wrote, using the
    # same formatter the `apipe` CLI uses. CI reads THIS stdout: no workflow
    # step uploads `.apipe/artifacts/`, so a note recorded but not printed
    # here is invisible in CI (card t_3b542ea9 D-ENT.3). Read the artifact
    # rather than reusing `run_checks`' return value, so what is printed
    # cannot drift from what was recorded.
    out = root / ".apipe" / "artifacts" / "last-check.json"
    try:
        artifact = json.loads(out.read_text(encoding="utf-8"))
        gates_recorded = artifact["gates"]
    except (OSError, ValueError, KeyError):
        artifact, gates_recorded = {}, []
    # An invalid manifest or an undeclared gate name records WHY in the
    # artifact and runs no gate (exit 2). Print it, as `apipe check` does, or
    # exit 2 reaches the caller with no result line (issue #202).
    for error in artifact.get("errors", []):
        print(f"config error: {error}", file=sys.stderr)
    for gate in gates_recorded:
        for line in format_gate_report(gate):
            print_report_line(line)
    # The workflow summary is where a reader of the run looks first, and it
    # is the only place a SKIP can be told apart from a gate that never
    # fired (card t_9e963c3f, D-CI.3). Written from the SAME artifact the
    # log was printed from, so the two cannot disagree.
    write_step_summary(
        format_run_summary(gates_recorded, artifact.get("diff", receipt))
    )
    return code


def repo_root(start: Path) -> Path:
    """The work tree containing `start` (git's answer), else `start` itself."""
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=start,
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    top = proc.stdout.strip()
    return Path(top) if proc.returncode == 0 and top else Path(start)


def gate_cli_main(argv: list[str]) -> int:
    """`apipe gate <name> [<name> ...]`, run in the repo given by the cwd."""
    names = list(argv)
    if not names or any(n.startswith("-") for n in names):
        print("usage: apipe gate <name> [<name> ...]  "
              "(gates: g0-laziness secrets db-guard pr-checklist supply-chain "
              "decision-citation; the diff is named by APIPE_DIFF_SOURCE)",
              file=sys.stderr)
        return 2
    return main(repo_root(Path.cwd()), names, label=CLI_LABEL)
