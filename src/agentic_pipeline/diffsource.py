"""diffsource — resolve the base ref, read the diff, and record what was read.

This module exists to prevent two specific defects (card t_2f933f3c), both of
which made `apipe check` report PASS while scanning nothing:

1. **A silently chosen base.** `HEAD~1` is the tempting fallback and it is
   wrong in the worst way: on a single-commit branch `HEAD~1` *is* the base,
   so the fallback returns the correct diff by accident and a partial scan is
   never noticed. The base is therefore resolved through a named chain, every
   step reported, with no last-resort fallback. A chain that ends without an
   answer is a hard failure, not a licence to guess.

2. **A scannable empty string standing in for a failed command.** `git diff`
   exiting non-zero — 129 outside a repository, 128 on an unusable range —
   used to yield `""`, which every gate then scanned and passed. A failed diff
   is a failure to obtain evidence: it exits non-zero, carrying its rc.

The receipt is the point. A reader must be able to tell *scanned* from
*assumed* without reading this source, so every run states the base it
resolved, the command it ran, and which state the diff turned out to be.
"""

from __future__ import annotations

import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .g0 import decode_diff, parse_diff

DIFF_EXIT_ERROR = 2

# The resolution chain, in order. Reported by name on every run and in the
# failure message, so a reader can see what was consulted and what was skipped.
CHAIN_STEPS = (
    "--base flag",
    ".apipe/pipeline.yaml base:",
    "origin/HEAD",
    "git remote show origin",
    "init.defaultBranch / nearest ancestor",
)

STATE_SCANNED = "SCANNED"
STATE_EMPTY = "EMPTY"
STATE_ERROR = "ERROR"


class DiffResolutionError(Exception):
    """No base could be resolved. Carries the trail of what was tried."""

    def __init__(self, message: str, trail: list[str] | None = None):
        self.trail = list(trail or [])
        super().__init__(message)


class DiffCommandError(Exception):
    """A diff command ran and failed. Carries rc, command, stderr and the
    receipt built so far, so the caller records what was attempted."""

    def __init__(self, message: str, *, returncode: int, command: str,
                 stderr: str, receipt: DiffReceipt | None = None):
        self.returncode = returncode
        self.command = command
        self.stderr = stderr
        self.receipt = receipt
        super().__init__(message)


@dataclass
class DiffReceipt:
    """What `apipe check` actually scanned, recorded for the reader."""

    state: str = STATE_ERROR
    source: str = "none"  # "git" | "file" | "none"
    declared: str | None = None  # what the caller named (--diff-source/--diff/--base)
    base: str | None = None
    resolved_via: str | None = None
    command: str | None = None
    returncode: int | None = None
    stderr: str | None = None
    files: list[str] = field(default_factory=list)
    added_lines: int = 0
    removed_lines: int = 0
    state_reason: str = ""
    trail: list[str] = field(default_factory=list)
    # The diff text itself. Not part of the recorded receipt (it would be
    # megabytes of JSON); it rides along so the caller scans exactly the bytes
    # this receipt describes, instead of re-running the command.
    text: str = field(default="", repr=False)

    def to_dict(self) -> dict[str, Any]:
        """The receipt as recorded. `text` is deliberately excluded: the
        artifact records WHAT was scanned, never the diff itself."""
        return {k: v for k, v in asdict(self).items() if k != "text"}

    @property
    def is_empty(self) -> bool:
        return self.state == STATE_EMPTY

    @property
    def is_error(self) -> bool:
        return self.state == STATE_ERROR

    def summary_lines(self) -> list[str]:
        """The human-facing report: the receipt, one fact per line."""
        lines = [f"diff source: {self.source}"]
        if self.declared:
            lines.append(f"diff source declared: {self.declared}")
        if self.base:
            via = self.resolved_via or "unknown"
            lines.append(f"base: {self.base} (resolved via {via})")
        else:
            lines.append("base: <none>")
        if self.command:
            lines.append(f"command: {self.command}")
        if self.returncode is not None:
            lines.append(f"command exit: {self.returncode}")
        lines.append(
            f"scanned: {len(self.files)} file(s), "
            f"{self.added_lines} added / {self.removed_lines} removed line(s)"
        )
        if self.state == STATE_EMPTY:
            lines.append(f"EMPTY ({self.state_reason})")
        elif self.state == STATE_ERROR:
            lines.append(f"DIFF ERROR ({self.state_reason})")
        if self.trail:
            lines.append("resolution trail: " + "; ".join(self.trail))
        return lines


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """List-form git invocation — no shell, so a ref name can never be a command."""
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", check=False
    )


def _git_file_text(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """git output that holds FILE text (a diff): UTF-8, undecodable bytes become
    U+FFFD (#558), and no universal newlines: a lone CR stays in its line (a diff
    line ends at LF only). The streams are decoded here, so `stdout` and `stderr`
    are text as before. Refs and paths go through `_git`, which stays strict."""
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, check=False)
    proc.stdout = decode_diff(proc.stdout or b"")
    proc.stderr = decode_diff(proc.stderr or b"")
    return proc


def _commit_exists(repo: Path, ref: str) -> bool:
    return _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode == 0


def _readable(repo: Path, ref: str) -> str | None:
    """The shortest name for `ref` that git can still resolve, or None.

    Reported to a human and recorded in the receipt, so `refs/heads/main` is
    shortened to `main` and a remote-tracking ref to `origin/main`. The
    shorthand is tried FIRST and re-verified — a shorter name is only used
    when it resolves, so the receipt never names a ref git cannot read.
    """
    short = None
    if ref.startswith("refs/heads/"):
        short = ref[len("refs/heads/"):]
    elif ref.startswith("refs/remotes/"):
        short = ref[len("refs/remotes/"):]
    for candidate in ([short, ref] if short else [ref]):
        if _commit_exists(repo, candidate):
            return candidate
    return None


def not_a_repository(repo: Path) -> str | None:
    """The reason `repo` is not a git repository, or None if it is one.

    Checked up front so a non-repo is reported as a non-repo. Without this the
    chain runs to its end and reports "could not resolve a base" for a
    directory that simply has no `.git` — true, but the wrong diagnosis.
    """
    proc = _git(repo, "rev-parse", "--git-dir")
    if proc.returncode == 0:
        return None
    detail = (proc.stderr or "").strip().splitlines()
    return detail[0] if detail else "not a git repository"


def _manifest_base(repo: Path) -> str | None:
    """`base:` from .apipe/pipeline.yaml, or None. A broken manifest is the
    ladder's config error to report, not this function's to swallow silently —
    it is skipped here and surfaces as exit 2 when the manifest is loaded."""
    from .manifest import ManifestError, load_validate

    try:
        manifest = load_validate(Path(repo) / ".apipe" / "pipeline.yaml")
    except ManifestError:
        return None
    return manifest.base


def _origin_head(repo: Path) -> str | None:
    """The TARGET of refs/remotes/origin/HEAD, verified to exist.

    The target matters, not the short name: `origin/HEAD -> origin/main` names
    a remote-tracking ref that a fresh clone or a CI runner may not have, while
    the target is a real branch in the same repository.
    """
    proc = _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD")
    target = proc.stdout.strip() if proc.returncode == 0 else ""
    if not target:
        return None
    return _readable(repo, target)


def _remote_head(repo: Path) -> str | None:
    """`git remote show origin` HEAD branch, offline variant only.

    `git remote show origin` without -n queries the network, which a gate must
    never do; with -n git reports the HEAD branch as '(not queried)' on most
    clones, so this is a best-effort step and the caller falls through.
    """
    if "origin" not in _git(repo, "remote").stdout.split():
        return None
    proc = _git(repo, "remote", "show", "-n", "origin")
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("HEAD branch:"):
            branch = stripped.split(":", 1)[1].strip()
            if branch and branch != "(not queried)":
                for candidate in (f"refs/remotes/origin/{branch}",
                                  f"origin/{branch}", branch):
                    readable = _readable(repo, candidate)
                    if readable:
                        return readable
    return None


def _nearest_ancestor(repo: Path, exclude: set[str] | None = None) -> str | None:
    """The remote-tracking ref whose merge-base with HEAD is nearest HEAD.

    The last chain step must not answer "whichever ref sorts first". On a
    busy repository that is an unrelated open PR branch, and `git diff
    side...HEAD` then reports the two branches' *combined divergence* — the
    gates scan other people's files and the receipt still reads as verified.

    Two guards, both load-bearing, and each was a real defect at the time of
    writing (card t_1a5bf7be):

    1. **Ancestry.** Only refs that are genuinely ancestors of HEAD are
       candidates. Measured on this repo at head a888299
       (`for-each-ref refs/remotes`, then `merge-base --is-ancestor <ref>
       HEAD` per ref): 18 remote branches, 17 sideways, and the ONLY ancestor
       is the branch's own `origin/kanban/t_2f933f3c-diff-source` at distance
       0. `origin/main` is itself one of the 17 sideways refs there —
       `merge-base --is-ancestor origin/main a888299` returns rc=1, merge-base
       `a0eea201`. An earlier version of this docstring claimed the opposite
       ("only origin/main is the base"); the measurement above is the one to
       trust, and a claim like that is what let a fixture model a world where
       the self-ref could not win.

    2. **Distance 0 is never a base.** A ref at distance 0 from HEAD has a
       merge-base of HEAD with HEAD, which means the base *is* the tip and
       `git diff base...HEAD` is empty by construction. The branch's own
       remote-tracking ref is exactly this, and in a `--single-branch` clone it
       is frequently the only ancestor ref present — so without this guard the
       whole diff is scanned as `0 file(s)` and the ladder exits 0 having run
       no gate at all.

    `exclude` is a THIRD guard, supplied by the caller, and it is not
    redundant with the two above. This rejection only ever sees distance 0;
    the self-ref sits at distance > 0 whenever a developer has unpushed local
    commits, because `origin/<branch>` records the last *pushed* state. There
    the self-ref is a genuine ancestor that passes guard 1, and it is nearer
    than the real base, so only the caller's `exclude` refuses it. Guard 2 is
    what covers the `--single-branch` clone; the caller's `exclude` is what
    covers unpushed commits. Each is mutation-pinned in
    `tests/test_diff_source.py` and neither substitutes for the other — see
    `_default_branch` for the measured CLI run of each.

    So this step ranks by distance instead of by name, and a repository whose
    base is not present locally simply does not resolve here — which is the
    correct outcome: the next step in the chain, or a hard failure.
    """
    exclude = exclude or set()
    listing = _git(repo, "for-each-ref", "--format=%(refname:short)", "refs/remotes")
    if listing.returncode != 0:
        return None
    candidates: list[tuple[int, str]] = []
    for ref in listing.stdout.split():
        if not ref.startswith("origin/") or ref == "origin/HEAD":
            continue
        if ref in exclude:
            continue
        if _git(repo, "merge-base", "--is-ancestor", ref, "HEAD").returncode != 0:
            continue
        counted = _git(repo, "rev-list", "--count", f"{ref}...HEAD")
        if counted.returncode != 0:
            continue
        try:
            distance = int(counted.stdout.strip())
        except ValueError:
            continue
        # Distance 0 means the ref IS the tip: `git diff ref...HEAD` is empty
        # by construction, so choosing it would scan nothing and still pass.
        if distance == 0:
            continue
        candidates.append((distance, ref))
    if not candidates:
        return None
    # Nearest first; the ref name only breaks a genuine tie, so the result
    # is stable across runs instead of depending on the filesystem's order.
    distance, ref = min(candidates, key=lambda item: (item[0], item[1]))
    return _readable(repo, ref)


def _self_refs(repo: Path) -> set[str]:
    """The current branch's own remote-tracking refs, by name.

    Returned rather than passed as a literal so the exclusion follows the
    branch actually checked out — in a `--single-branch` clone the self-ref is
    the only ancestor ref present, and naming it explicitly is what keeps the
    resolution from answering with the tip.
    """
    refs: set[str] = set()
    head = _git(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = head.stdout.strip() if head.returncode == 0 else ""
    if branch:
        refs.add(f"origin/{branch}")
        refs.add(f"refs/remotes/origin/{branch}")
    # A detached HEAD has no branch name; HEAD's own remote ref is then the
    # only thing that can be at distance 0, and the distance guard already
    # rejects it. Named here anyway so the reason is stated in one place.
    detached = _git(repo, "rev-parse", "--symbolic-full-name", "HEAD")
    if detached.returncode == 0 and detached.stdout.strip().startswith("refs/"):
        refs.add(f"origin/{detached.stdout.strip().split('/')[-1]}")
    return refs


def _default_branch(repo: Path) -> str | None:
    """`init.defaultBranch`, then the nearest ancestor remote branch.

    Both are verified: a stale config value is worse than no value at all.
    The config value is user/global state leaking into a repository it says
    nothing about, so it is only accepted when the ref it names really
    resolves here — and the receipt records which step decided.

    The nearest-ancestor step is handed the branch's own remote-tracking ref
    to exclude, and that exclusion is LOAD-BEARING — not redundant defence in
    depth. An earlier revision of this docstring claimed the opposite ("that
    exclusion is DEFENCE IN DEPTH, not the fix", "decisive in 0 of 24
    topologies"). That claim was false: all 24 generated topologies planted
    the self-ref at distance 0, where the step's own guard already refuses
    it, so none of them could separate the two guards.

    Both guards are load-bearing, each in its own topology:

    * **Distance > 0 (unpushed local commits).** `origin/<branch>` records
      the last PUSHED state, so a developer ahead of it has a genuine
      ancestor at distance 1 that the distance-0 guard never inspects. Only
      the call-site `exclude` stops it winning the nearest-first ranking over
      the real base. Measured on this tree with
      `GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null`, so the
      nearest-ancestor step is the rung that resolves
      (`uv run python tools/probe_unpushed_cli.py`): `origin/feature`
      distance 1, `origin/main` distance 2, both `merge-base --is-ancestor`
      rc=0, and one CLI run per variant, differing by this argument alone:

          WITH    exclude -> base origin/main    scanned 3 file(s)  FAIL: g0-laziness  EXIT=1
          WITHOUT exclude -> base origin/feature scanned 1 file(s)  PASS: g0-laziness  EXIT=0

      A committed, pushed g0 violation becomes a pass, and the receipt still
      names a base and reads as verified.

    * **Distance 0 (`--single-branch` clone).** The self-ref is the only
      ancestor ref present, and nothing else can be excluded by name in a way
      that matters — the step's own distance-0 rejection is what refuses it
      there, and it is one omitted argument away from regressing silently.

    Each is pinned by its own test, and the pair is asserted to *disagree*:
    `test_pushed_work_behind_unpushed_commits_is_still_scanned`,
    `test_distance_zero_guard_covers_the_single_branch_clone`, and
    `test_each_guard_covers_a_topology_the_other_does_not` in
    `tests/test_diff_source.py`. Removing the exclude fails the first;
    removing the distance-0 guard fails the second. Neither guard may be
    deleted as redundant — measured, the pair has no redundant member.
    """
    proc = _git(repo, "config", "--get", "init.defaultBranch")
    if proc.returncode == 0 and proc.stdout.strip():
        name = proc.stdout.strip()
        for candidate in (f"origin/{name}", name):
            readable = _readable(repo, candidate)
            if readable:
                return readable
    return _nearest_ancestor(repo, exclude=_self_refs(repo))


def resolve_base(repo: Path, explicit: str | None = None) -> tuple[str, str, list[str]]:
    """Resolve the diff base. Returns (ref, resolved_via, trail).

    Raises DiffResolutionError when the chain runs out. There is deliberately
    no HEAD~1 fallback: see the module docstring.
    """
    trail: list[str] = []

    def note(step: str, outcome: str) -> None:
        trail.append(f"{step} -> {outcome}")

    if explicit:
        note(CHAIN_STEPS[0], f"{explicit} (given)")
        readable = _readable(repo, explicit)
        if not readable:
            raise DiffResolutionError(_trail_text(trail, explicit), trail)
        return readable, CHAIN_STEPS[0], trail

    note(CHAIN_STEPS[0], "not given")

    manifest_base = _manifest_base(repo)
    if manifest_base:
        readable = _readable(repo, manifest_base)
        note(CHAIN_STEPS[1],
             manifest_base if readable else
             f"{manifest_base} does not resolve to a commit")
        if readable:
            return readable, CHAIN_STEPS[1], trail
    else:
        note(CHAIN_STEPS[1], "not set")

    origin_head = _origin_head(repo)
    if origin_head:
        note(CHAIN_STEPS[2], origin_head)
        return origin_head, CHAIN_STEPS[2], trail
    note(CHAIN_STEPS[2], "refs/remotes/origin/HEAD is not a symref to a commit")

    remote_head = _remote_head(repo)
    if remote_head:
        note(CHAIN_STEPS[3], remote_head)
        return remote_head, CHAIN_STEPS[3], trail
    note(CHAIN_STEPS[3], "origin is absent or reports no HEAD branch")

    default_branch = _default_branch(repo)
    if default_branch:
        note(CHAIN_STEPS[4], default_branch)
        return default_branch, CHAIN_STEPS[4], trail
    note(CHAIN_STEPS[4], "init.defaultBranch unset and no remote-tracking branch")

    raise DiffResolutionError(_trail_text(trail, explicit), trail)


def _trail_text(trail: list[str], explicit: str | None) -> str:
    lines = [
        "could not resolve a base for the diff — there is no HEAD~1 fallback, "
        "because a fallback that is accidentally right is never caught.",
        "tried, in order:",
    ]
    lines += [f"  {entry}" for entry in trail]
    wanted = f"--base {explicit}" if explicit else "--base main"
    lines.append(
        f"name the base explicitly ({wanted}), or set `base:` in "
        ".apipe/pipeline.yaml, or set origin/HEAD with `git remote set-head origin -a`."
    )
    return "\n".join(lines)


def _receipt_from_text(text: str, receipt: DiffReceipt) -> DiffReceipt:
    """Classify a diff we obtained: SCANNED, or EMPTY with the reason.

    EMPTY means the diff names no files at all — the branch genuinely has no
    changes against the base. A diff that only removes lines still names files
    and is reported with its file list, so the receipt never claims 'no
    changes' when there are some.
    """
    files = parse_diff(text)
    receipt.text = text
    receipt.files = [f.path for f in files]
    receipt.added_lines = sum(len(f.added) for f in files)
    receipt.removed_lines = sum(len(f.removed) for f in files)
    if not files:
        base = receipt.base or "<base>"
        receipt.state = STATE_EMPTY
        receipt.state_reason = f"no changes against {base}"
    else:
        receipt.state = STATE_SCANNED
        receipt.state_reason = f"{len(files)} file(s) in the diff"
    return receipt


def read_diff(
    repo: Path,
    diff_path: Path | None = None,
    base_flag: str | None = None,
    diff_source: str | None = None,
) -> DiffReceipt:
    """Read the diff to scan. Raises DiffResolutionError / DiffCommandError."""
    repo = Path(repo)

    # An explicit diff file is taken at its word — it IS the named evidence.
    if diff_path is not None:
        try:
            # Bytes, decoded strictly as before: a diff file may hold a lone CR.
            text = Path(diff_path).read_bytes().decode("utf-8")
        except OSError as exc:
            raise DiffCommandError(
                f"could not read the diff file: {exc}",
                returncode=1,
                command=f"read {diff_path}",
                stderr=str(exc),
            ) from exc
        receipt = DiffReceipt(
            source="file", declared=str(diff_path), state=STATE_SCANNED
        )
        receipt.command = f"read {diff_path}"
        receipt.state_reason = f"read from {diff_path}"
        return _receipt_from_text(text, receipt)

    declared = diff_source or base_flag
    if diff_source is not None and _looks_like_file(diff_source):
        candidate = Path(diff_source)
        if not candidate.exists():
            raise DiffCommandError(
                f"--diff-source file does not exist: {diff_source}",
                returncode=1,
                command=f"read {diff_source}",
                stderr="no such file",
            )
        return read_diff(repo, diff_path=candidate, diff_source=diff_source)

    # A git-backed run needs a repository. Reported as exactly that, rather
    # than as a base that could not be resolved: the diagnosis decides the
    # remedy, and "you are not in a repo" has a different fix than "name a base".
    reason = not_a_repository(repo)
    if reason is not None:
        raise DiffResolutionError(
            f"not a git repository: {repo}\n  git says: {reason}\n"
            "There is no diff to scan, so no gate can report a verdict.",
            [],
        )

    # --diff-source RANGE: the caller names the diff, so nothing is resolved.
    if diff_source is not None:
        base, _via, _trail = _base_of_range(diff_source)
        receipt = DiffReceipt(
            source="git", declared=diff_source, base=base,
            resolved_via="--diff-source",
        )
        _run_diff(repo, receipt, diff_source)
        return receipt

    base, via, trail = resolve_base(repo, base_flag)
    receipt = DiffReceipt(source="git", declared=declared, base=base,
                          resolved_via=via, trail=trail)
    _run_diff(repo, receipt, f"{base}...HEAD")
    return receipt


def _looks_like_file(value: str) -> bool:
    """A --diff-source naming an existing file is a file; anything else is a range."""
    return value.endswith((".patch", ".diff")) or Path(value).is_file()


def _base_of_range(spec: str) -> tuple[str | None, None, list[str]]:
    # "..." first, then "..": a two-dot spec carries no "...", so splitting on
    # "..." alone would leave the whole "A..HEAD" as the base — a base that was
    # never scanned, printed back as "no changes against A..HEAD".
    range_sep = "..." if "..." in spec else ".."
    base = spec.split(range_sep, 1)[0].strip() or None
    return base, None, [f"--diff-source -> {spec} (given)"]


def _run_diff(repo: Path, receipt: DiffReceipt, spec: str) -> None:
    """Run `git diff` for `spec` and classify the outcome. Never yields a
    scannable empty string for a command that failed."""
    args = ["diff", "--unified=0", spec]
    receipt.command = f"git {' '.join(args)}"
    proc = _git_file_text(repo, *args)
    receipt.returncode = proc.returncode
    receipt.stderr = (proc.stderr or "").strip() or None
    if proc.returncode != 0:
        detail = receipt.stderr or "(no stderr)"
        receipt.state = STATE_ERROR
        receipt.state_reason = (
            f"`{receipt.command}` exited {proc.returncode}: {detail}"
        )
        raise DiffCommandError(
            receipt.state_reason,
            returncode=proc.returncode,
            command=receipt.command,
            stderr=detail,
            receipt=receipt,
        )
    _receipt_from_text(proc.stdout, receipt)
