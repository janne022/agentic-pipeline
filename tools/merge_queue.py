#!/usr/bin/env python3
"""A merge queue for this repository (#867): approved pull requests are tested and merged as one batch.

    uv run python tools/merge_queue.py plan 12 13
    uv run python tools/merge_queue.py run 12 13 [--owner-approved 13]

How it works, what drops a pull request out and the limits: docs/merge-queue.md.
Nothing of a pull request is executed here: this file, `scripts/doc-stale.py` and the package come from
the checkout the tool is started in, and git runs with hooks off. Every GitHub call goes through
`GitHub`, which tests replace. Exit 0: all merged; 1: some left; 2: stopped.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from agentic_pipeline import gh_run, manifest, mergeauth, mergedecide, mergereview, review_findings  # noqa: E402
from agentic_pipeline.decisions import citation_keys  # noqa: E402

_spec = importlib.util.spec_from_file_location("merge_queue_doc_stale", ROOT / "scripts" / "doc-stale.py")
assert _spec is not None and _spec.loader is not None
ds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ds)

PREFIX = "queue/"
PIPELINE = ".github/workflows/pipeline.yml"
MIN_POLL = 30
REBUILDS = 3
# Who may approve: the repository is public, and anyone can write a comment that reads like a verdict.
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")
# How `apipe findings comment` starts an approval. Only the very first lines count: nothing can quote or
# fence them.
APPROVAL = "## qa-judge verdict\n\nVERDICT: APPROVE\nHEAD: {}\n"
# Objections are read leniently, from any line that starts like one.
_QUOTED = re.compile(r"(?m)^[ \t]*>.*$")
_VERDICT = re.compile(r"(?im)^(?:[^\w\n]|_)*VERDICT[ \t*_`]*[:|](.*)$")
_HEAD = re.compile(r"(?im)^(?:[^\w\n]|_)*HEAD[ \t*_`]*[:|][\W_]*([0-9a-f]{7,40})\b")
# no configuration or `.gitmodules` of a head may leave a submodule out of a list
EVERY = "--ignore-submodules=none"  # g0:allow:secrets #867 a git option, not a secret
FAILED_ENTRY = ("failure", "timed_out", "startup_failure", "action_required")
FOOTER = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"


class Stop(Exception):
    """The queue stops: nothing more is merged, and no pull request is blamed."""


class GitHub:
    """Every call to GitHub. Reads go through `mergeauth`; a change is sent once and never repeated."""

    def __init__(self, repo: str):
        self.repo = repo

    def _rows(self, endpoint: str, key: str) -> list[dict]:
        return mergeauth._rows_from_pages(mergeauth._gh_api_pages(endpoint), key, endpoint)

    def _send(self, *args: str) -> str:
        try:
            done = gh_run.run(["gh", *args])
        except subprocess.TimeoutExpired as exc:
            raise mergeauth.SourceError(gh_run.timeout_message(exc)) from exc
        if done.returncode != 0:
            raise mergeauth.SourceError(f"gh {' '.join(args[:3])}: {done.stderr.strip()}")
        return done.stdout

    def pull(self, number):
        return mergeauth.gh_api(f"repos/{self.repo}/pulls/{number}")

    def comments(self, number):
        return mergereview.issue_comments(self.repo, number)

    def check_runs(self, sha):
        return mergeauth.check_runs_for_sha(self.repo, sha)

    def statuses(self, sha):
        return mergeauth.commit_statuses_for_sha(self.repo, sha)

    def required_checks(self, branch):
        return mergeauth.required_checks_for_branch(self.repo, branch)

    def runs(self, sha):
        return mergeauth.actions_runs_for_sha(self.repo, sha)

    def jobs(self, run_id):
        return mergeauth.run_job_outcomes(self.repo, run_id)

    def runners(self):
        return self._rows(f"repos/{self.repo}/actions/runners?per_page=100", "runners")

    def dispatch(self, workflow, branch, head):
        mergeauth.dispatch_workflow(self.repo, workflow, branch, head)

    def cancel(self, run_id):
        self._send("api", "--method", "POST", f"repos/{self.repo}/actions/runs/{run_id}/cancel")

    def find_pull(self, branch):
        owner = self.repo.split("/")[0]
        found = mergeauth.gh_api(f"repos/{self.repo}/pulls?state=open&head={owner}:{branch}")
        return found[0]["number"] if found else None

    def open_pull(self, branch, title, body):
        return json.loads(self._send("api", "--method", "POST", f"repos/{self.repo}/pulls", "-f", f"title={title}",
                                     "-f", f"head={branch}", "-f", "base=main", "-f", f"body={body}"))["number"]

    def close_pull(self, number, comment):
        self._send("pr", "close", str(number), "--repo", self.repo, "--comment", comment)

    def merge(self, number, sha):
        self._send("pr", "merge", str(number), "--repo", self.repo, "--merge", "--match-head-commit", sha)


def git(cwd, *args, ok=(0,)) -> subprocess.CompletedProcess:
    """git with hooks, signing and fsmonitor off: a merge here runs nothing."""
    argv = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
            "-c", "commit.gpgsign=false", "-c", "merge.verifySignatures=false", *args]
    done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="surrogateescape", check=False)
    if done.returncode not in ok:
        raise Stop(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done


def rev(cwd, name: str) -> str:
    return git(cwd, "rev-parse", "--verify", f"{name}^{{commit}}").stdout.strip()


def contains(cwd, tip: str, commit: str) -> bool:
    return git(cwd, "merge-base", "--is-ancestor", commit, tip, ok=(0, 1)).returncode == 0


def common_dir(cwd) -> Path:
    return (Path(cwd) / git(cwd, "rev-parse", "--git-common-dir").stdout.strip()).resolve()


@contextlib.contextmanager
def locked(cwd):
    """One queue at a time on this machine; the lock goes away with the process."""
    import fcntl

    with open(common_dir(cwd) / "apipe-merge-queue.lock", "w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Stop("another merge queue is running on this machine") from None
        yield


def changed_paths(cwd, *revisions: str) -> list[str]:
    """The paths that differ; a rename is listed with both sides."""
    flags = ("--name-only", "--no-renames", EVERY, "-z")
    out = git(cwd, "diff", *flags, *revisions, "--").stdout
    return [path for path in out.split("\0") if path]


def owner_why(number: int, paths: list[str], owner_paths, approved) -> str | None:
    owned = mergedecide._left_to_owner(paths, owner_paths)
    if not owned or number in approved:
        return None
    return (f"touches the owner's paths ({', '.join(owned[:5])}); only with --owner-approved {number}, "
            "after the owner approved it by number")


def objection(body: str, head: str) -> str | None:
    """The verdict with which `body` speaks against `head`, or None. In doubt it does."""
    text = mergereview.unquoted(_QUOTED.sub("", body))
    heads = _HEAD.findall(text)
    if heads and not any(head.startswith(found.lower()) for found in heads):
        return None  # a verdict on another head
    for value in _VERDICT.findall(text):
        word = re.sub(r"[ \-]", "_", value.strip(" \t*`._|").upper())
        if word != "APPROVE":
            return word or "unreadable"
    return None


def prose_objection(body: str, head: str) -> str | None:
    """A refusal without a `VERDICT:` line."""
    text = _QUOTED.sub("", body)
    parsed = review_findings.parse_comment(mergereview.unquoted(text))
    if parsed and parsed["verdict"] != "APPROVE" and parsed["head"] in (None, head):
        return parsed["verdict"]
    if mergereview.verdict_sign(text) == "negative" and mergereview.names_head(
            mergereview.CITATION_RE.findall(text), head):
        return "REQUEST_CHANGES"
    return None


def prove(cwd, base: str, tip: str, heads: dict[int, str], owner_paths, approved) -> None:
    """Raise `Stop` unless `base..tip` holds only merges of approved heads plus document stamps, and each
    merge that changes an owner's path belongs to a pull request in `approved`.

    Reads git objects only, and recomputes every merge: it does not trust what the build did."""
    def fail(why):
        raise Stop(f"proof of the batch failed: {why}")

    commit = tip
    merged = set()
    while commit != base:
        parents = git(cwd, "rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]
        if len(parents) != 2:
            fail(f"{commit[:12]} is not a merge of two commits")
        first, second = parents
        if second not in heads.values():
            fail(f"{commit[:12]} merges {second[:12]}, which is not an approved head")
        merged.add(second)
        number = next(n for n, head in heads.items() if head == second)  # the one the build merged
        if why := owner_why(number, changed_paths(cwd, first, commit), owner_paths, approved):
            fail(f"#{number} {why}")
        _prove_tree(cwd, commit, first, second, fail)
        commit = first
    for number, head in heads.items():
        if head not in merged and not contains(cwd, tip, head):
            fail(f"#{number} is not in the batch")


def _prove_tree(cwd, commit, first, second, fail) -> None:
    out = git(cwd, "merge-tree", "--write-tree", "--no-messages", "-z", first, second, ok=(0, 1)).stdout
    tree, *stages = [part for part in out.split("\0") if part]
    conflicted: dict[str, dict[str, str]] = {}  # path -> stage -> blob, as git's merge leaves the index
    for row in stages:
        meta, _, path = row.partition("\t")
        _mode, oid, stage = meta.split()
        conflicted.setdefault(path, {})[stage] = oid
    flags = ("-r", "-z", "--no-renames", EVERY)
    raw = git(cwd, "diff-tree", *flags, tree, f"{commit}^{{tree}}").stdout.split("\0")
    changed = {}
    for meta, path in zip(raw[:-1:2], raw[1::2], strict=True):
        changed[path] = meta.lstrip(":").split()
    if set(conflicted) - set(changed):
        fail(f"{commit[:12]} keeps conflict markers in {', '.join(sorted(set(conflicted) - set(changed)))}")

    def text(ref, path):
        data = ds.blob(str(cwd), ref, path)
        if data is None:
            fail(f"{path} is not a file in {ref[:12]}")
        return data.decode("utf-8", "surrogateescape")

    for path, (old_mode, new_mode, _old, _new, status) in changed.items():
        if not (path.endswith(".md") and status == "M" and old_mode == new_mode):
            fail(f"{commit[:12]} differs from git's merge in {path}")
        if path in conflicted:
            # the base git merged from, which is not one of the merge bases when there are several
            if "1" not in conflicted[path]:
                fail(f"{path} was added on both sides")
            base_text = git(cwd, "cat-file", "blob", conflicted[path]["1"]).stdout
            wanted = ds.merge_stripped(str(cwd), base_text, text(first, path), text(second, path))
        else:
            wanted = ds.strip_stamps(text(tree, path))
        if wanted is None or ds.strip_stamps(text(commit, path)) != wanted:
            fail(f"{commit[:12]} differs from git's merge in {path} beyond the stamp lines")
        if not all(ds.ok_at(str(cwd), ref, path) for ref in (first, second, commit)):
            fail(f"{path} was stamped although it was not ok in both parents, or the stamp is wrong")


@dataclass
class Member:
    number: int
    head: str
    body: str


def test_failed(job: dict, offline: set[str]) -> bool:
    """Did a test or gate command of this job fail? A lost runner, a cancel, a timeout or a failed set-up
    step is the infrastructure's failure, not the pull request's."""
    if job.get("runner_name") in offline:
        return False
    return any(step.get("conclusion") == "failure" and str(step.get("name", "")).startswith("Run ")
               and not step["name"].startswith(("Run actions/", "Run astral-sh/"))
               for step in job.get("steps") or [])


class Queue:
    def __init__(self, cwd, host, repo, suite, owner_paths, *, approved=(), sleep=time.sleep,
                 clock=time.monotonic, say=print, poll=60, timeout=180):
        self.cwd, self.host, self.repo, self.suite = Path(cwd), host, repo, suite
        self.owner_paths, self.approved = owner_paths, set(approved)
        self.sleep, self.clock, self.say = sleep, clock, say
        self.poll = max(MIN_POLL, poll)
        self.deadline = clock() + timeout * 60
        self.state_file = common_dir(cwd) / "apipe-merge-queue.json"
        self.merged: dict[int, str] = {}
        self.refused: dict[int, str] = {}
        self.dropped: dict[int, str] = {}
        self.links: list[str] = []

    def fetch_main(self) -> str:
        git(self.cwd, "fetch", "--quiet", "--no-tags", "origin", "+refs/heads/main:refs/remotes/origin/main")
        return rev(self.cwd, "refs/remotes/origin/main")

    def approval(self, number: int, head: str) -> str | None:
        """None when the newest verdict on exactly `head` approves it, else why not."""
        newest = None
        # an edit counts at its own time, so that an older comment edited to object is the newest word
        for comment in sorted(self.host.comments(number), key=lambda c: (c["updated_at"], c["id"])):
            body = (comment.get("body") or "").replace("\r\n", "\n")
            if why := objection(body, head):
                newest = why
            elif body.startswith(APPROVAL.format(head)):
                if comment.get("author_association") in TRUSTED:
                    edited = comment["updated_at"] != comment["created_at"]
                    newest = "an edited comment, post the verdict again" if edited else "APPROVE"
            elif why := prose_objection(body, head):
                newest = why
        if newest == "APPROVE":
            return None
        return f"no approval for head {head[:12]}" + (f" (newest verdict: {newest})" if newest else "")

    def failed_checks(self, head: str) -> list[str]:
        latest = {}
        for run in sorted(self.host.check_runs(head), key=lambda r: r["id"]):
            latest[((run.get("app") or {}).get("id"), run["name"])] = run
        failed = [name for (_, name), run in latest.items() if run.get("conclusion") in FAILED_ENTRY]
        states: dict[str, str] = {}
        for status in self.host.statuses(head):  # newest first
            states.setdefault(status["context"], status["state"])
        return sorted(failed + [name for name, state in states.items() if state in ("failure", "error")])

    def entry(self, number: int, base: str) -> Member | None:
        """The pull request as a batch member, or None with the reason recorded."""
        pull = self.host.pull(number)
        head = pull["head"]["sha"]
        if pull.get("merged"):
            self.merged.setdefault(number, f"already merged: {pull.get('html_url')}")
            return None
        why = None
        if pull.get("state") != "open":
            why = "not open"
        elif pull.get("draft"):
            why = "a draft"
        elif pull["base"]["ref"] != "main":
            why = f"its base is {pull['base']['ref']}, not main"
        elif ((pull["head"].get("repo") or {}).get("full_name") or "").casefold() != self.repo.casefold():
            why = "from a fork"
        else:
            why = self.approval(number, head)
        if not why and (failed := self.failed_checks(head)):
            why = f"failed check on its head: {', '.join(failed)}"
        if not why:
            why = self.owner_refusal(number, head, base)
        if why:
            self.refused[number] = why
            return None
        return Member(number, head, pull.get("body") or "")

    def owner_refusal(self, number: int, head: str, base: str) -> str | None:
        git(self.cwd, "fetch", "--quiet", "--no-tags", "origin", f"refs/pull/{number}/head")
        if git(self.cwd, "cat-file", "-e", f"{head}^{{commit}}", ok=(0, 1, 128)).returncode:
            return f"its head {head[:12]} cannot be fetched"
        # what the pull request shows; what its merge really changes is checked at the build and in `prove`
        return owner_why(number, changed_paths(self.cwd, f"{base}...{head}"), self.owner_paths, self.approved)

    def prove(self, base: str, tip: str, heads: dict[int, str]) -> None:
        prove(self.cwd, base, tip, heads, self.owner_paths, self.approved)

    def entries(self, numbers: list[int], base: str) -> list[Member]:
        return [m for n in numbers if n not in self.dropped and (m := self.entry(n, base))]

    def build(self, members: list[Member], base: str) -> tuple[str, list[Member]]:
        """Merge the members onto `base` in a temporary worktree; one that conflicts is dropped."""
        built: list[Member] = []
        with tempfile.TemporaryDirectory(prefix="apipemq-") as folder:
            tree = os.path.join(folder, "batch")
            git(self.cwd, "worktree", "add", "--quiet", "--detach", tree, base)
            try:
                for member in members:
                    if contains(tree, "HEAD", member.head):
                        if contains(tree, base, member.head):
                            self.dropped[member.number] = "its head is already in main"
                        else:
                            built.append(member)  # inside a pull request merged before it
                        continue
                    why = self.merge_one(tree, member)
                    if why:
                        self.dropped[member.number] = why
                        git(tree, "reset", "--quiet", "--hard")
                        continue
                    # one merge base can hide what the merge changes, so the merge itself is listed
                    refused = owner_why(member.number, changed_paths(tree, "HEAD^1", "HEAD"), self.owner_paths,
                                        self.approved)
                    if refused:
                        self.refused[member.number] = refused
                        git(tree, "reset", "--quiet", "--hard", "HEAD^1")
                    else:
                        built.append(member)
                return rev(tree, "HEAD"), built
            finally:
                git(self.cwd, "worktree", "remove", "--force", tree)

    def merge_one(self, tree: str, member: Member) -> str | None:
        done = git(tree, "merge", "--no-ff", "--no-commit", member.head, ok=(0, 1, 2, 128))
        if git(tree, "rev-parse", "-q", "--verify", "MERGE_HEAD", ok=(0, 1)).returncode:
            return f"cannot be merged: {done.stderr.strip()}"
        try:
            _, kept = ds.settle(tree)
        except RuntimeError as exc:
            return f"cannot be merged: {exc}"
        if kept:
            return "conflict: " + "; ".join(f"{path} ({why})" for path, why in sorted(kept.items()))
        git(tree, "commit", "--quiet", "--no-edit", "-m", f"queue: merge #{member.number} ({member.head[:12]})")
        return None

    def load(self) -> dict:
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError as exc:
            raise Stop(f"{self.state_file} is unreadable: {exc}") from exc

    def save(self, name: str, entry: dict | None) -> None:
        state = self.load()
        if entry is None:
            state.pop(name, None)
        else:
            state[name] = entry
        temp = self.state_file.with_suffix(".tmp")
        temp.write_text(json.dumps(state), encoding="utf-8")
        temp.replace(self.state_file)

    def remote_tip(self, name: str) -> str | None:
        out = git(self.cwd, "ls-remote", "origin", f"refs/heads/{name}").stdout.split()
        return out[0] if out else None

    def body(self, base: str, tip: str, built: list[Member]) -> str:
        keys = sorted(set().union(*(citation_keys(m.body) for m in built)))
        flagged = sorted(m.number for m in built if m.number in self.approved)
        lines = ["A batch of the merge queue (`tools/merge_queue.py`, docs/merge-queue.md).", "",
                 *(f"- #{m.number} at `{m.head}`" for m in built), ""]
        if flagged:
            lines += [f"Run with `--owner-approved` for {', '.join(f'#{n}' for n in flagged)}. The tool cannot "
                      "prove who passed the flag.", ""]
        lines += ["## Requirements", "",
                  f"- `main` at `{base}` gets exactly the heads above, merged in this order, and document stamps.",
                  "", "## Acceptance", "",
                  f"- The queue recomputed every merge of `{tip}` before it pushed, and does so again before it "
                  "merges.",
                  f"- Every check and `{self.suite}` succeed on `{tip}`; otherwise nothing is merged.",
                  "", "## Decisions", "", *([f"- `{key}`" for key in keys] or ["none"]), "", FOOTER]
        return "\n".join(lines) + "\n"

    def publish(self, base: str, tip: str, built: list[Member]) -> tuple[str, dict]:
        name = PREFIX + tip[:12]
        entry = self.load().get(name) or {"base": base, "tip": tip, "pr": None, "dispatched": False,
                                          "heads": {str(m.number): m.head for m in built}}
        self.save(name, entry)  # before the push: an interrupted run must know the branch is its own
        git(self.cwd, "push", "--quiet", "origin", f"{tip}:refs/heads/{name}")
        entry["pr"] = self.host.find_pull(name)
        if not entry["pr"]:
            title = "Merge queue: " + ", ".join(f"#{m.number}" for m in built)
            try:
                entry["pr"] = self.host.open_pull(name, title, self.body(base, tip, built))
            except mergeauth.SourceError as exc:
                entry["pr"] = self.host.find_pull(name)  # read back, never send twice
                if not entry["pr"]:
                    raise Stop(f"the batch pull request for {name} was not opened: {exc}") from exc
        self.save(name, entry)
        link = self.host.pull(entry["pr"]).get("html_url")
        self.links.append(link)
        self.say(f"batch {name}: {', '.join(f'#{m.number}' for m in built)} -> {link}")
        return name, entry

    def close_batch(self, name: str, why: str) -> None:
        """Close a replaced batch and delete its branch; only a branch this tool recorded."""
        entry = self.load().get(name)
        if not entry or not name.startswith(PREFIX):
            return
        number = entry["pr"] or self.host.find_pull(name)
        if number and self.host.pull(number).get("state") == "open":
            self.host.close_pull(number, f"Merge queue: {why}")
        for run in self.host.runs(entry["tip"]):
            if run.get("status") != "completed":
                with contextlib.suppress(mergeauth.SourceError):
                    self.host.cancel(run["id"])
        self.delete_branch(name, entry["tip"])

    def delete_branch(self, name: str, tip: str) -> None:
        there = self.remote_tip(name)
        if there == tip:
            git(self.cwd, "push", "--quiet", "origin", f":refs/heads/{name}")
        elif there:
            self.say(f"left {name}: it is at {there[:12]}, not at the commit this tool pushed")
        self.save(name, None)

    def offline_runners(self) -> set[str]:
        """Stops when no self-hosted runner could take a job."""
        runners = self.host.runners()
        labels = {r["name"]: {label["name"] for label in r.get("labels", [])} for r in runners}
        heavy = any("hermes-heavy" in names for names in labels.values())
        if not any(r.get("status") == "online" and "self-hosted" in labels[r["name"]]
                   and (not heavy or "hermes-heavy" in labels[r["name"]]) for r in runners):
            raise Stop("no self-hosted runner is online (the full suite needs one); start the runners and run again")
        return {r["name"] for r in runners if r.get("status") != "online"}

    def judge(self, tip: str, offline: set[str]) -> tuple[str, str]:
        """("green" | "wait" | "red" | "infra", why), from what GitHub shows on exactly `tip`."""
        runs = self.host.runs(tip)
        checks: dict = {}
        for check in sorted(self.host.check_runs(tip), key=lambda c: c["id"]):
            checks[((check.get("app") or {}).get("id"), check["name"])] = check
        if any(row.get("head_sha") != tip for row in [*runs, *checks.values()]):
            return "infra", "GitHub returned a result of another head"
        latest: dict = {}
        for run in sorted(runs, key=lambda r: (r.get("run_number", 0), r["id"])):
            latest[(run["path"], run["event"])] = run
        states: dict[str, str] = {}
        for status in self.host.statuses(tip):
            states.setdefault(status["context"], status["state"])

        broken, waiting = [], []
        for run in latest.values():
            name = f"{run['path'].rsplit('/', 1)[-1]} run {run['id']}"
            if run.get("status") != "completed":
                waiting.append(name)
            elif run.get("conclusion") not in ("success", "skipped"):
                failed = [j for j in self.host.jobs(run["id"])  # every attempt is listed
                          if j.get("run_attempt") == run.get("run_attempt") and test_failed(j, offline)]
                if failed:
                    return "red", f"{', '.join(j['name'] for j in failed)} failed in {name}"
                broken.append(f"{name} ended {run.get('conclusion')}")
        if any(state == "failure" for state in states.values()):
            return "red", "a commit status failed"
        broken += [f"status {n} is {s}" for n, s in states.items() if s == "error"]
        waiting += [n for n, s in states.items() if s == "pending"]
        for check in checks.values():
            if check.get("status") != "completed":
                waiting.append(check["name"])
            elif check.get("conclusion") not in ("success", "neutral", "skipped"):
                broken.append(f"check {check['name']} ended {check.get('conclusion')}")
        for context, app in self.host.required_checks("main"):
            found = [c for (a, n), c in checks.items() if n == context and app in (None, a)]
            if not found and states.get(context) != "success":
                waiting.append(f"required {context} (missing)")
            elif any(c.get("conclusion") == "skipped" for c in found):
                broken.append(f"required check {context} was skipped")
        for path, event in ((PIPELINE, "pull_request"), (f".github/workflows/{self.suite}", "workflow_dispatch")):
            run = latest.get((path, event))
            if not run:
                waiting.append(f"{path} (no run)")
            elif run.get("conclusion") == "skipped":
                broken.append(f"{path} was skipped")
        if waiting:
            return "wait", ", ".join(waiting)
        return ("infra", "; ".join(broken)) if broken else ("green", "")

    def wait(self, name: str, entry: dict) -> tuple[str, str]:
        tip = entry["tip"]
        offline = self.offline_runners()
        path = f".github/workflows/{self.suite}"
        if not entry["dispatched"] and not any(r["path"] == path and r["event"] == "workflow_dispatch"
                                               for r in self.host.runs(tip)):
            entry["dispatched"] = True
            self.save(name, entry)
            try:
                self.host.dispatch(self.suite, name, tip)
            except mergeauth.DispatchUnknown as exc:
                self.say(f"starting {self.suite} had no clear outcome ({exc}); waiting for the run to show")
        while True:
            kind, why = self.judge(tip, offline)
            if kind == "infra":
                raise Stop(f"infrastructure failure, no pull request is blamed: {why}")
            if kind != "wait":
                return kind, why
            if self.clock() >= self.deadline:
                raise Stop(f"timed out waiting for: {why}; run again to continue")
            self.sleep(self.poll)
            offline = self.offline_runners()

    def moved(self, base: str, entry: dict, built: list[Member]) -> str | None:
        """Read again everything the merge rests on. Main comes last: nothing runs between that read and
        the merge call."""
        for member in built:
            now = self.entry(member.number, base)
            if not now or now.head != member.head:
                return f"#{member.number} changed"
        pull = self.host.pull(entry["pr"])
        if pull["head"]["sha"] != entry["tip"] or pull["base"]["ref"] != "main":
            return "the batch branch moved"
        kind, why = self.judge(entry["tip"], set())
        if kind != "green":
            raise Stop(f"the batch is no longer green, nothing was merged; run again ({why})")
        self.prove(base, entry["tip"], {m.number: m.head for m in built})
        return "main moved" if self.fetch_main() != base else None

    def merge(self, name: str, base: str, entry: dict, built: list[Member]) -> None:
        tip, number = entry["tip"], entry["pr"]
        error = None
        try:
            self.host.merge(number, tip)
        except mergeauth.SourceError as exc:
            error = exc
        pull = self.host.pull(number)
        for _ in range(3):
            if pull.get("merged") or error:
                break
            self.sleep(MIN_POLL)
            pull = self.host.pull(number)
        if not pull.get("merged"):
            raise Stop(f"the merge of batch #{number} is not confirmed ({error or 'not shown as merged'}); "
                       "look at it before running again")
        # what landed, compared with what was tested
        self.fetch_main()
        landed = pull.get("merge_commit_sha")
        parents = git(self.cwd, "rev-list", "--parents", "-n", "1", landed).stdout.split()[1:]
        trees = {git(self.cwd, "rev-parse", f"{c}^{{tree}}").stdout for c in (landed, tip)}
        if parents != [base, tip] or len(trees) != 1 or not contains(self.cwd, "refs/remotes/origin/main", landed):
            raise Stop(f"ALARM: batch #{number} was merged, but main does not hold the tested tree "
                       f"(merge {landed}, tested {tip}); check main now")
        missing = [m.number for m in built]
        for attempt in range(5):
            missing = [n for n in missing if not self.host.pull(n).get("merged")]
            if not missing:
                break
            if attempt < 4:
                self.sleep(MIN_POLL)
        for member in built:
            if member.number not in missing:
                self.merged[member.number] = f"merged in batch #{number}"
        self.delete_branch(name, tip)
        if missing:
            raise Stop(f"ALARM: batch #{number} was merged, but GitHub does not show as merged: "
                       + ", ".join(f"#{n}" for n in missing))

    def process(self, numbers: list[int], resume: str | None = None) -> None:
        for _ in range(REBUILDS):
            base = self.fetch_main()
            _, self.suite, self.owner_paths = settings(self.cwd, base)  # main may have changed them
            members = self.entries(numbers, base)
            if not members:
                return
            old = self.load().get(resume) if resume else None
            if old and old["base"] == base and old["heads"] == {str(m.number): m.head for m in members}:
                git(self.cwd, "fetch", "--quiet", "--no-tags", "origin", f"refs/heads/{resume}")
                tip, built = old["tip"], members
            else:
                if resume:
                    self.close_batch(resume, "replaced by a new batch")
                tip, built = self.build(members, base)
            resume = None
            if not built:
                return
            self.prove(base, tip, {m.number: m.head for m in built})
            name, entry = self.publish(base, tip, built)
            kind, why = self.wait(name, entry)
            if kind == "red":
                self.close_batch(name, f"the test failed ({why})")
                if len(built) == 1:
                    self.dropped[built[0].number] = f"breaks the batch: {why}"
                    return
                half = len(built) // 2
                self.process([m.number for m in built[:half]])
                self.process([m.number for m in built[half:]])
                return
            if change := self.moved(base, entry, built):
                self.say(f"{change}; building again")
                self.close_batch(name, f"{change}; built again")
                numbers = [m.number for m in built]
                continue
            self.merge(name, base, entry, built)
            return
        raise Stop("main or a pull request kept moving; run again")

    def run(self, numbers: list[int]) -> None:
        base = self.fetch_main()
        eligible = {m.number: m.head for m in self.entries(numbers, base)}
        resume = None
        for name, entry in list(self.load().items()):
            usable = (resume is None and entry["base"] == base and self.remote_tip(name) == entry["tip"]
                      and all(eligible.get(int(n)) == head for n, head in entry["heads"].items())
                      and (not entry["dispatched"] or any(r["event"] == "workflow_dispatch"
                                                          for r in self.host.runs(entry["tip"])))
                      # a finished red or broken batch is tested anew: an old result blames nobody
                      and self.judge(entry["tip"], set())[0] in ("green", "wait")
                      and self.still_proven(name, entry))
            if usable:
                resume = (name, [int(n) for n in entry["heads"]])
            else:
                self.close_batch(name, "left over from an earlier run")
        rest = list(eligible)
        if resume:
            rest = [n for n in rest if n not in resume[1]]
            self.process(resume[1], resume[0])
        if rest:
            self.process(rest)

    def still_proven(self, name: str, entry: dict) -> bool:
        """A batch of an earlier run, proved with the flags of this one; else it is built anew."""
        git(self.cwd, "fetch", "--quiet", "--no-tags", "origin", f"refs/heads/{name}")
        try:
            self.prove(entry["base"], entry["tip"], {int(n): head for n, head in entry["heads"].items()})
        except Stop:
            return False
        return True

    def plan(self, numbers: list[int]) -> None:
        """Say what `run` would do. Pushes nothing, opens nothing, records nothing."""
        base = self.fetch_main()
        members = self.entries(numbers, base)
        if members:
            tip, built = self.build(members, base)
            if built:
                self.prove(base, tip, {m.number: m.head for m in built})
            for member in built:
                self.say(f"would merge #{member.number} at {member.head[:12]}")
        try:
            self.offline_runners()
        except Stop as exc:
            self.say(f"note: {exc}")

    def report(self, numbers: list[int]) -> None:
        for title, found in (("merged", self.merged), ("dropped", self.dropped), ("refused", self.refused)):
            for number, why in sorted(found.items()):
                self.say(f"{title} #{number}: {why}")
        for link in self.links:
            self.say(f"batch pull request: {link}")


def settings(cwd, main: str = "refs/remotes/origin/main") -> tuple[str, str, list[str]]:
    """(repository, full-suite workflow, owner paths) from the manifest on `main`, never from a head."""
    text = git(cwd, "show", f"{main}:.apipe/pipeline.yaml").stdout
    with tempfile.TemporaryDirectory(prefix="apipemq-") as folder:
        path = Path(folder) / "pipeline.yaml"
        path.write_text(text, encoding="utf-8")
        try:
            read = manifest.load_validate(path)
        except manifest.ManifestError as exc:
            raise Stop(f"main's .apipe/pipeline.yaml is unreadable: {exc}") from exc
    return f"{read.owner}/{read.name}", read.release_full_suite or "full-suite.yml", read.release_owner_paths


def main(argv=None, *, host=None, cwd=None, sleep=time.sleep, clock=time.monotonic, say=print) -> int:
    parser = argparse.ArgumentParser(description="merge approved pull requests in batches (docs/merge-queue.md)")
    parser.add_argument("command", choices=("plan", "run"))
    parser.add_argument("pulls", nargs="+", type=int, metavar="PR")
    parser.add_argument("--owner-approved", action="append", type=int, default=[], metavar="N",
                        help="the owner approved pull request N for the queue; it may touch the owner's paths")
    parser.add_argument("--timeout", type=float, default=180, help="minutes to wait for tests in all (180)")
    parser.add_argument("--poll", type=int, default=60, help="seconds between reads, at least 30 (60)")
    args = parser.parse_args(argv)
    cwd = Path(cwd or ROOT)
    numbers = list(dict.fromkeys(args.pulls))
    queue = None
    try:
        git(cwd, "fetch", "--quiet", "--no-tags", "origin", "+refs/heads/main:refs/remotes/origin/main")
        repo, suite, owner_paths = settings(cwd)
        queue = Queue(cwd, host or GitHub(repo), repo, suite, owner_paths, approved=args.owner_approved,
                      sleep=sleep, clock=clock, say=say, poll=args.poll, timeout=args.timeout)
        if args.command == "plan":
            queue.plan(numbers)
            queue.report(numbers)
            return 0
        with locked(cwd):
            queue.run(numbers)
    except (Stop, mergeauth.SourceError, mergereview.ReviewGhError, KeyError, OSError) as exc:
        if queue:
            queue.report(numbers)
        say(f"stopped: {type(exc).__name__ + ': ' if not isinstance(exc, Stop) else ''}{exc}")
        return 2
    queue.report(numbers)
    return 0 if all(n in queue.merged for n in numbers) else 1


if __name__ == "__main__":
    sys.exit(main())
