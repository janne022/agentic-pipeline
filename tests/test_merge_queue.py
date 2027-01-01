"""tools/merge_queue.py (#867): real git repositories, a fake GitHub."""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("merge_queue", _ROOT / "tools" / "merge_queue.py")
assert _spec is not None and _spec.loader is not None
mq = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mq
_spec.loader.exec_module(mq)
ds = mq.ds

REPO = "o/r"
MANIFEST = """version: 1
repo: {owner: o, name: r, default_branch: main}
stacks: [python]
release:
  enabled: true
  auto_merge: true
  full_suite: full-suite.yml
  owner_paths: [tools/]
"""
CODE = "".join(f"V{i} = {i}\n" for i in range(40))
DOC = "---\ndoc_id: demo\ncovers:\n  - src/demo.py\n---\n\n# Demo\n"


def git(root, *args, check=True):
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    assert not check or done.returncode == 0, done.stderr
    return done.stdout.strip()


def write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class Fake:
    """The methods of mq.GitHub over a bare repository; CI is decided from the tree of the head."""

    def __init__(self, tmp):
        self.origin, self.seed, self.work = tmp / "origin.git", tmp / "seed", tmp / "work"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(tmp, "clone", "-q", str(self.origin), str(self.seed))
        self._identity(self.seed)
        git(self.seed, "checkout", "-qb", "main")
        for rel, text in ((".apipe/pipeline.yaml", MANIFEST), ("src/demo.py", CODE),
                          ("docs/demo.md", DOC), ("tools/x.py", "X = 1\n")):
            write(self.seed, rel, text)
        ds.stamp(self.seed / "docs/demo.md", str(self.seed))
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-qm", "base")
        git(self.seed, "push", "-q", "origin", "HEAD:refs/heads/main")
        git(tmp, "clone", "-q", str(self.origin), str(self.work))
        self._identity(self.work)
        self.pulls, self.notes, self.dispatched, self.calls = {}, {}, [], []
        self.online, self.suite, self.merge_error, self.on_dispatch = True, None, None, None
        self.cancelled = []

    def _identity(self, root):
        git(root, "config", "user.name", "t")
        git(root, "config", "user.email", "t@example.invalid")

    # -- setting the scene --
    def push_head(self, number, edit, message="change"):
        exists = number in self.pulls
        git(self.seed, "fetch", "-q", "origin")
        start = self.pulls[number]["head"]["sha"] if exists else "origin/main"
        git(self.seed, "checkout", "-qB", f"pr{number}", start)
        edit(self.seed)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-qm", message)
        git(self.seed, "push", "-q", "origin", f"HEAD:refs/pull/{number}/head")
        return git(self.seed, "rev-parse", "HEAD")

    def add(self, number, edit, approve=True, body="## Decisions\n\nnone\n", **extra):
        head = self.push_head(number, edit)
        self.pulls[number] = {"number": number, "state": "open", "draft": False, "merged": False,
                              "base": {"ref": "main"}, "head": {"sha": head, "repo": {"full_name": REPO}},
                              "body": body, "html_url": f"https://x/{number}", "merge_commit_sha": None, **extra}
        self.notes[number] = []
        if approve:
            self.verdict(number, head)
        return head

    def verdict(self, number, head, word="APPROVE", who="OWNER"):
        self.note(number, f"## qa-judge verdict\n\nVERDICT: {word}\nHEAD: {head}\n\n```json findings\n[]\n```\n", who)

    def note(self, number, body, who="OWNER", edited=None):
        """A comment; `edited` is the minute of a later edit."""
        when = len(self.notes[number]) + 1
        self.notes[number].append({"id": when, "author_association": who, "body": body,
                                   "created_at": f"2027-01-01T00:{when:02}:00Z",
                                   "updated_at": f"2027-01-01T00:{edited or when:02}:00Z"})

    def move_main(self, rel="late.txt"):
        git(self.seed, "fetch", "-q", "origin")
        git(self.seed, "checkout", "-qB", "main", "origin/main")
        write(self.seed, rel, "late\n")
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-qm", "late")
        git(self.seed, "push", "-q", "origin", "HEAD:refs/heads/main")

    # -- the layer --
    def ref(self, name):
        return git(self.origin, "rev-parse", "-q", "--verify", name, check=False)

    def files(self, sha):
        return git(self.origin, "ls-tree", "-r", "--name-only", sha).splitlines()

    def pull(self, number):
        pull = json.loads(json.dumps(self.pulls[number]))
        if "branch" in self.pulls[number] and pull["state"] == "open":
            pull["head"]["sha"] = self.ref("refs/heads/" + pull["branch"])
        return pull

    def comments(self, number):
        return self.notes.get(number, [])

    def check_runs(self, sha):
        return []

    def statuses(self, sha):
        return []

    def required_checks(self, branch):
        return []

    def runners(self):
        return [{"name": "one", "status": "online" if self.online else "offline",
                 "labels": [{"name": "self-hosted"}, {"name": "hermes-heavy"}]}]

    def _result(self, sha):
        if self.suite:
            return self.suite(sha)
        return "failure" if "bad.txt" in self.files(sha) else "success"

    def runs(self, sha):
        rows = []
        if any(p.get("branch") and self.pull(n)["head"]["sha"] == sha for n, p in self.pulls.items()):
            rows.append({"id": int(sha[:8], 16) * 2, "path": ".github/workflows/pipeline.yml",
                         "event": "pull_request", "head_sha": sha, "status": "completed", "conclusion": "success",
                         "run_number": 1})
        if sha in self.dispatched:
            result = self._result(sha)
            status = "in_progress" if result == "running" else "completed"
            rows.append({"id": int(sha[:8], 16) * 2 + 1, "path": ".github/workflows/full-suite.yml",
                         "event": "workflow_dispatch", "head_sha": sha, "status": status,
                         "conclusion": None if result == "running" else result, "run_number": 1})
        return rows

    def jobs(self, run_id):
        sha = next(s for s in self.dispatched if int(s[:8], 16) * 2 + 1 == run_id)
        step = "failure" if self._result(sha) == "failure" else "cancelled"
        return [{"name": "full-suite", "conclusion": self._result(sha), "runner_name": "one",
                 "steps": [{"name": "Set up job", "conclusion": "success"}, {"name": "Run unit", "conclusion": step}]}]

    def dispatch(self, workflow, branch, head):
        self.calls.append(("dispatch", head))
        assert workflow == "full-suite.yml" and self.ref("refs/heads/" + branch) == head
        self.dispatched.append(head)
        if self.on_dispatch:
            hook, self.on_dispatch = self.on_dispatch, None
            hook()

    def cancel(self, run_id):
        self.cancelled.append(run_id)

    def find_pull(self, branch):
        return next((n for n, p in self.pulls.items() if p.get("branch") == branch and p["state"] == "open"), None)

    def open_pull(self, branch, title, body):
        number = 1000 + len(self.pulls)
        self.calls.append(("open", branch))
        self.pulls[number] = {"number": number, "state": "open", "draft": False, "merged": False, "branch": branch,
                              "base": {"ref": "main"}, "head": {"sha": "", "repo": {"full_name": REPO}},
                              "body": body, "title": title, "html_url": f"https://x/{number}",
                              "merge_commit_sha": None}
        return number

    def close_pull(self, number, comment):
        self.calls.append(("close", number))
        self.pulls[number]["head"]["sha"] = self.pull(number)["head"]["sha"]
        self.pulls[number]["state"] = "closed"

    def merge(self, number, sha):
        self.calls.append(("merge", sha))
        if self.merge_error == "refused":
            raise mq.mergeauth.SourceError("refused")
        assert self.pull(number)["head"]["sha"] == sha
        main = self.ref("refs/heads/main")
        tree = git(self.origin, "merge-tree", "--write-tree", main, sha).splitlines()[0]
        self._identity(self.origin)
        new = git(self.origin, "commit-tree", tree, "-p", main, "-p", sha, "-m", "merge")
        git(self.origin, "update-ref", "refs/heads/main", new)
        for pull in self.pulls.values():
            head = pull["head"]["sha"] or sha
            if pull["state"] == "open" and subprocess.run(
                    ["git", "merge-base", "--is-ancestor", head, new], cwd=self.origin).returncode == 0:
                pull.update(state="closed", merged=True, merge_commit_sha=new, head={"sha": head, "repo": {"full_name": REPO}})
        if self.merge_error:
            raise mq.mergeauth.SourceError("timed out")


@pytest.fixture
def fake(tmp_path):
    return Fake(tmp_path)


def run(fake, *args, command="run"):
    said, now = [], [0.0]

    def sleep(seconds):
        assert seconds >= 30
        now[0] += seconds
    code = mq.main([command, *map(str, args)], host=fake, cwd=fake.work, sleep=sleep,
                   clock=lambda: now[0], say=said.append)
    return code, "\n".join(said)


def add_file(rel, text="x\n"):
    return lambda root: write(root, rel, text)


def change(old, new):
    def edit(root):
        write(root, "src/demo.py", (root / "src/demo.py").read_text().replace(old, new))
        ds.stamp(root / "docs/demo.md", str(root))
    return edit


def merged(fake):
    return sorted(n for n, p in fake.pulls.items() if p["merged"] and "branch" not in p)


def queue_branches(fake):
    return git(fake.origin, "for-each-ref", "--format=%(refname)", "refs/heads/queue")


def batches(fake):
    return [p for p in fake.pulls.values() if "branch" in p]


def test_two_pulls_on_one_document_land_in_one_batch(fake):
    fake.add(1, change("V1 = 1\n", "V1 = 100\n"), body="## Decisions\n\n- `user-extensions`\n")
    fake.add(2, change("V30 = 30", "V30 = 300"))
    code, out = run(fake, 1, 2)
    assert code == 0, out
    assert merged(fake) == [1, 2] and len(batches(fake)) == 1
    tree = fake.work
    git(tree, "pull", "-q")
    assert ds.check_doc(tree / "docs/demo.md", str(tree))["state"] == "ok"
    assert [c[0] for c in fake.calls] == ["open", "dispatch", "merge"]
    assert queue_branches(fake) == ""
    body = batches(fake)[0]["body"]
    for part in ("## Requirements", "## Acceptance", "## Decisions", "- `user-extensions`", "#1", "#2"):
        assert part in body
    assert body.rstrip().endswith("🤖 Generated with [Claude Code](https://claude.com/claude-code)")


def test_the_batch_body_passes_the_gates(fake):
    from agentic_pipeline.decisions import violations_for
    from agentic_pipeline.prchecklist import check_pr_body
    fake.add(1, add_file("a.txt"), body="## Decisions\n\n- `user-extensions`\n")
    run(fake, 1)
    body = batches(fake)[0]["body"]
    assert not list(check_pr_body(body))
    assert not violations_for(_ROOT, ["src/agentic_pipeline/user_thing.py"], body.replace(
        "- `user-extensions`", "- `user-extensions`\n- `deterministic-ci-waits`"))
    assert {str(v).split("accepted decision '")[1].split("'")[0] for v in violations_for(_ROOT, ["src/agentic_pipeline/x.py"], body)} == {
        "deterministic-ci-waits"}


def test_plan_writes_nothing(fake):
    fake.add(1, add_file("a.txt"))
    fake.add(2, add_file("b.txt"), approve=False)
    refs = git(fake.origin, "for-each-ref")
    local = git(fake.work, "for-each-ref", "refs/heads")
    code, out = run(fake, 1, 2, command="plan")
    assert code == 0 and "would merge #1" in out and "refused #2" in out
    assert fake.calls == [] and git(fake.origin, "for-each-ref") == refs
    assert git(fake.work, "for-each-ref", "refs/heads") == local
    assert not list((fake.work / ".git").glob("apipe-merge-queue*"))
    assert len(git(fake.work, "worktree", "list").splitlines()) == 1


def test_a_code_conflict_drops_only_the_second(fake):
    fake.add(1, change("V1 = 1\n", "V1 = 100\n"))
    fake.add(2, change("V1 = 1\n", "V1 = 200\n"))
    fake.add(3, add_file("c.txt"))
    code, out = run(fake, 1, 2, 3)
    assert code == 1 and merged(fake) == [1, 3]
    assert "dropped #2" in out and "src/demo.py" in out


def test_a_head_moved_after_approval_is_refused(fake):
    old = fake.add(1, add_file("a.txt"))
    new = fake.push_head(1, add_file("more.txt"))
    fake.pulls[1]["head"]["sha"] = new
    code, out = run(fake, 1)
    assert code == 1 and "no approval for head" in out and fake.calls == [] and old != new


@pytest.mark.parametrize("setup, reason", [
    (lambda f, h: f.verdict(1, h, "REQUEST_CHANGES"), "REQUEST_CHANGES"),
    (lambda f, h: f.notes[1].clear(), "no approval"),
    (lambda f, h: f.note(1, f"Base {'0a' * 20}. REQUEST CHANGES for {h}", "NONE"),
     "REQUEST_CHANGES"),
    (lambda f, h: f.notes[1][0].update(author_association="NONE"), "no approval"),
    (lambda f, h: f.pulls[1].update(draft=True), "draft"),
    (lambda f, h: f.pulls[1].update(state="closed"), "not open"),
    (lambda f, h: f.pulls[1].update(base={"ref": "dev"}), "base"),
    (lambda f, h: f.pulls[1]["head"].update(repo={"full_name": "x/r"}), "fork"),
    (lambda f, h: setattr(f, "check_runs", lambda sha: [
        {"id": 1, "name": "unit", "head_sha": sha, "app": {"id": 1}, "status": "completed",
         "conclusion": "failure"}]), "failed check"),
])
def test_entry_conditions_are_named(fake, setup, reason):
    head = fake.add(1, add_file("a.txt"))
    setup(fake, head)
    code, out = run(fake, 1)
    assert code == 1 and "refused #1" in out and reason in out and fake.calls == []


@pytest.mark.parametrize("edit", [
    add_file("tools/new.py"),
    lambda root: git(root, "mv", "tools/x.py", "elsewhere.py"),
])
def test_owner_paths_need_the_flag_also_by_rename(fake, edit):
    fake.add(1, edit)
    code, out = run(fake, 1)
    assert code == 1 and "--owner-approved 1" in out and fake.calls == []
    code, out = run(fake, 1, "--owner-approved", 1)
    assert code == 0, out
    assert "--owner-approved" in batches(fake)[0]["body"]


def test_main_moved_before_the_merge_rebuilds(fake):
    fake.add(1, add_file("a.txt"))
    fake.on_dispatch = fake.move_main
    code, out = run(fake, 1)
    assert code == 0, out
    assert len(batches(fake)) == 2 and batches(fake)[0]["state"] == "closed"
    assert [c[0] for c in fake.calls].count("merge") == 1
    assert "late.txt" in fake.files("refs/heads/main") and queue_branches(fake) == ""


def test_a_pull_moved_during_the_test_is_not_merged(fake):
    fake.add(1, add_file("a.txt"))

    def move():
        fake.pulls[1]["head"]["sha"] = fake.push_head(1, add_file("sneak.txt"))
    fake.on_dispatch = move
    code, out = run(fake, 1)
    assert code == 1 and merged(fake) == [] and "no approval for head" in out


def test_a_red_batch_of_four_drops_the_bad_one(fake):
    for number, name in ((1, "a.txt"), (2, "b.txt"), (3, "bad.txt"), (4, "d.txt")):
        fake.add(number, add_file(name))
    code, out = run(fake, 1, 2, 3, 4)
    assert code == 1, out
    assert merged(fake) == [1, 2, 4] and "dropped #3" in out
    assert all(p["state"] == "closed" for p in batches(fake)) and queue_branches(fake) == ""


def test_a_cancelled_run_blames_nobody(fake):
    fake.add(1, add_file("a.txt"))
    fake.add(2, add_file("b.txt"))
    fake.suite = lambda sha: "cancelled"
    code, out = run(fake, 1, 2)
    assert code == 2 and "dropped" not in out and merged(fake) == [] and "infrastructure" in out


def test_a_rerun_after_a_cancelled_run_tests_a_new_batch(fake):
    fake.add(1, add_file("a.txt"))
    fake.suite = lambda sha: "cancelled"
    assert run(fake, 1)[0] == 2
    first = fake.dispatched[0]
    fake.suite = lambda sha: "cancelled" if sha == first else "success"
    git(fake.work, "config", "user.name", "u")  # another commit id for the same batch
    code, out = run(fake, 1)
    assert code == 0, out
    assert merged(fake) == [1] and queue_branches(fake) == "" and len(batches(fake)) == 2


@pytest.mark.parametrize("conclusion", ["skipped", None])
def test_a_required_check_that_is_skipped_or_missing_is_not_success(fake, conclusion):
    fake.add(1, add_file("a.txt"))
    fake.required_checks = lambda branch: [("unit", None)]
    if conclusion:
        fake.check_runs = lambda sha: [{"id": 1, "name": "unit", "head_sha": sha, "app": {"id": 1},
                                        "status": "completed", "conclusion": conclusion}] if fake.dispatched else []
    code, out = run(fake, 1, "--timeout", 5)
    assert code == 2 and merged(fake) == [] and "unit" in out


def test_no_runner_online_stops_before_dispatch(fake):
    fake.add(1, add_file("a.txt"))
    fake.online = False
    code, out = run(fake, 1)
    assert code == 2 and "no self-hosted runner is online" in out
    assert not any(c[0] == "dispatch" for c in fake.calls)


def test_the_wait_is_bounded_and_a_rerun_continues(fake):
    fake.add(1, add_file("a.txt"))
    fake.suite = lambda sha: "running"
    code, out = run(fake, 1, "--timeout", 5)
    assert code == 2 and "timed out" in out and merged(fake) == []
    fake.suite = None
    code, out = run(fake, 1)
    assert code == 0, out
    assert [c[0] for c in fake.calls] == ["open", "dispatch", "merge"]
    code, out = run(fake, 1)
    assert code == 0 and "already merged" in out
    assert [c[0] for c in fake.calls].count("merge") == 1


def test_a_missing_full_suite_is_never_success(fake):
    fake.add(1, add_file("a.txt"))
    fake.dispatch = lambda *a: None
    code, out = run(fake, 1, "--timeout", 5)
    assert code == 2 and merged(fake) == []


def test_an_extra_commit_in_the_batch_is_caught(fake):
    head = fake.add(1, add_file("a.txt"))
    base = fake.ref("refs/heads/main")
    work = fake.work
    git(work, "fetch", "-q", "origin", "refs/pull/1/head")
    git(work, "checkout", "-q", "--detach", base)
    git(work, "merge", "-q", "--no-ff", head)
    good = git(work, "rev-parse", "HEAD")
    prove(work, base, good, {1: head})
    write(work, "extra.txt", "x\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "extra")
    with pytest.raises(mq.Stop, match="proof"):
        prove(work, base, git(work, "rev-parse", "HEAD"), {1: head})
    git(work, "reset", "-q", "--hard", good)
    write(work, "src/demo.py", "evil\n")
    git(work, "commit", "-qa", "--amend", "--no-edit")
    with pytest.raises(mq.Stop, match="proof"):
        prove(work, base, git(work, "rev-parse", "HEAD"), {1: head})


@pytest.mark.parametrize("error, code, count", [("taken", 0, 1), ("refused", 2, 0)])
def test_an_unknown_merge_outcome_is_read_back(fake, error, code, count):
    fake.add(1, add_file("a.txt"))
    fake.merge_error = error
    got, out = run(fake, 1)
    assert got == code, out
    assert [c[0] for c in fake.calls].count("merge") == 1 and len(merged(fake)) == count


def test_a_second_queue_is_refused(fake):
    fake.add(1, add_file("a.txt"))
    with mq.locked(fake.work):
        code, out = run(fake, 1)
    assert code == 2 and "another merge queue" in out and fake.calls == []


def test_hooks_of_the_repository_do_not_run(fake, tmp_path):
    hook = fake.work / ".git" / "hooks" / "post-checkout"
    hook.write_text(f"#!/bin/sh\ntouch {tmp_path / 'ran'}\n")
    hook.chmod(0o755)
    fake.add(1, add_file("a.txt"))
    assert run(fake, 1)[0] == 0 and not (tmp_path / "ran").exists()


def test_the_jobs_of_a_real_failure_decide_the_blame():
    job = {"steps": [{"name": "Run unit", "conclusion": "failure"}], "runner_name": "a"}
    assert mq.test_failed(job, set())
    assert not mq.test_failed(job, {"a"})  # the runner is gone
    for name in ("Set up job", "Run actions/checkout@v7", "Check the head"):
        assert not mq.test_failed({"steps": [{"name": name, "conclusion": "failure"}]}, set())


def prove(work, base, tip, heads, approved=()):
    mq.prove(work, base, tip, heads, ["tools/"], set(approved))


# -- F1: what the batch really changes, not what one merge base shows --

def two_merge_bases(fake):
    """main = merge(P1, P2), P1 changes tools/x.py, P2 is older in history and newer by date; the head is its
    own merge of the two with tools/x.py taken from P2."""
    seed = fake.seed
    git(seed, "checkout", "-qB", "main", "origin/main")
    start = git(seed, "rev-parse", "HEAD")
    write(seed, "tools/x.py", "X = 2\n")
    commit_at(seed, "2027-01-02", "p1")
    first = git(seed, "rev-parse", "HEAD")
    git(seed, "checkout", "-qb", "side", start)
    write(seed, "side.txt", "s\n")
    commit_at(seed, "2027-01-03", "p2")
    second = git(seed, "rev-parse", "HEAD")
    git(seed, "checkout", "-q", "main")
    git(seed, "merge", "-q", "--no-ff", second)
    git(seed, "push", "-q", "origin", "HEAD:refs/heads/main")
    git(seed, "checkout", "-qb", "turn", first)
    git(seed, "merge", "-q", "--no-ff", "--no-commit", second)
    write(seed, "tools/x.py", "X = 1\n")
    write(seed, "harmless.txt", "h\n")
    commit_at(seed, "2027-01-04", "head")
    head = git(seed, "rev-parse", "HEAD")
    git(seed, "push", "-q", "origin", "HEAD:refs/pull/1/head")
    fake.pulls[1] = {"number": 1, "state": "open", "draft": False, "merged": False, "base": {"ref": "main"},
                     "head": {"sha": head, "repo": {"full_name": REPO}}, "body": "## Decisions\n\nnone\n",
                     "html_url": "https://x/1", "merge_commit_sha": None}
    fake.notes[1] = []
    fake.verdict(1, head)
    assert len(git(seed, "merge-base", "--all", "main", head).split()) == 2
    return head


def commit_at(root, day, message):
    git(root, "add", "-A")
    env = {**os.environ, "GIT_COMMITTER_DATE": f"{day}T00:00:00Z", "GIT_AUTHOR_DATE": f"{day}T00:00:00Z"}
    subprocess.run(["git", "commit", "-qm", message], cwd=root, check=True, env=env)


def owner_file(fake):
    return git(fake.origin, "show", "main:tools/x.py")


def test_two_merge_bases_cannot_hide_an_owner_file(fake):
    two_merge_bases(fake)
    code, out = run(fake, 1)
    assert code == 1 and "--owner-approved 1" in out and "tools/x.py" in out and fake.calls == []
    assert owner_file(fake) == "X = 2"


def test_the_proof_needs_the_flag_for_what_each_merge_changes(fake):
    head = two_merge_bases(fake)
    work = fake.work
    git(work, "fetch", "-q", "origin", "main", "refs/pull/1/head")
    base = fake.ref("refs/heads/main")
    git(work, "checkout", "-q", "--detach", base)
    git(work, "merge", "-q", "--no-ff", head)
    tip = git(work, "rev-parse", "HEAD")
    prove(work, base, tip, {1: head}, approved=[1])
    with pytest.raises(mq.Stop, match="--owner-approved 1"):
        prove(work, base, tip, {1: head})


def test_a_resumed_batch_needs_the_flag_again(fake):
    two_merge_bases(fake)
    fake.suite = lambda sha: "running"
    assert run(fake, 1, "--owner-approved", 1, "--timeout", 5)[0] == 2
    fake.suite = None
    git(fake.work, "config", "user.name", "u")
    code, out = run(fake, 1)
    assert code == 1 and "--owner-approved 1" in out and owner_file(fake) == "X = 2"
    assert not any(c[0] == "merge" for c in fake.calls) and queue_branches(fake) == ""


def test_owner_paths_are_read_again_when_main_moved(fake):
    fake.add(1, add_file("a.txt"))

    def widen():
        git(fake.seed, "fetch", "-q", "origin")
        git(fake.seed, "checkout", "-qB", "main", "origin/main")
        write(fake.seed, ".apipe/pipeline.yaml", MANIFEST.replace("[tools/]", "[tools/, a.txt]"))
        git(fake.seed, "commit", "-qam", "widen")
        git(fake.seed, "push", "-q", "origin", "HEAD:refs/heads/main")
    fake.on_dispatch = widen
    code, out = run(fake, 1)
    assert code == 1 and "--owner-approved 1" in out and merged(fake) == []


# -- F2: what counts as an approval --

VERDICT = "## qa-judge verdict\n\nVERDICT: {word}\nHEAD: {head}\n"


@pytest.mark.parametrize("body", [
    VERDICT.replace("{word}", "CANNOT_JUDGE"),
    VERDICT.replace("{word}", "NOT_YET"),
    "VERDICT: REQUEST_CHANGES\n",
    "- **Verdict:** cannot judge\nHEAD: {head}\n",
    "## qa-judge verdict\n\nVERDICT: APPROVE\nHEAD: {head}\n\nVERDICT: REQUEST_CHANGES\n",
])
def test_a_later_verdict_replaces_an_approval(fake, body):
    head = fake.add(1, add_file("a.txt"))
    fake.note(1, body.replace("{head}", head))
    code, out = run(fake, 1)
    assert code == 1 and "no approval for head" in out and fake.calls == []


@pytest.mark.parametrize("body", [
    "I do NOT approve.\n\n> ## qa-judge verdict\n>\n> VERDICT: APPROVE\n> HEAD: {head}\n",
    "## qa-judge verdict\n\nAn example:\n\n```\nVERDICT: APPROVE\nHEAD: {head}\n```\n",
    "## QA review\n\nNot yet; do not approve {head}\n",
    "## qa-judge verdict\n\nVERDICT: APPROVE\nHEAD: {short}\n",
])
def test_what_only_looks_like_an_approval(fake, body):
    head = fake.add(1, add_file("a.txt"), approve=False)
    fake.note(1, body.replace("{head}", head).replace("{short}", head[:12]))
    code, out = run(fake, 1)
    assert code == 1 and "no approval for head" in out and fake.calls == []


@pytest.mark.parametrize("body", [
    "> VERDICT: REQUEST_CHANGES\n\nThat was round 1.\n",
    "```\nVERDICT: REQUEST_CHANGES\n```\n",
    VERDICT.replace("{word}", "REQUEST_CHANGES").replace("{head}", "0a" * 20),
])
def test_a_quoted_or_older_verdict_does_not_replace_an_approval(fake, body):
    head = fake.add(1, add_file("a.txt"))
    fake.note(1, body.replace("{head}", head))
    code, out = run(fake, 1)
    assert code == 0, out


def test_the_comment_of_apipe_findings_counts(fake):
    from agentic_pipeline.review_findings import verdict_comment
    head = fake.add(1, add_file("a.txt"), approve=False)
    report = f"VERDICT: APPROVE\nHEAD: {head}\n\nEVIDENCE:\n- x\n\n```json findings\n[]\n```\n"
    fake.note(1, verdict_comment(report.encode(), head).replace("\n", "\r\n"), "COLLABORATOR")
    code, out = run(fake, 1)
    assert code == 0, out


@pytest.mark.parametrize("kind", ["the approval", "an older objection"])
def test_an_edited_comment(fake, kind):
    head = fake.add(1, add_file("a.txt"), approve=False)
    if kind == "the approval":
        fake.note(1, VERDICT.format(word="APPROVE", head=head), edited=9)
    else:
        fake.note(1, "VERDICT: REQUEST_CHANGES\n", edited=9)
        fake.verdict(1, head)
    code, out = run(fake, 1)
    assert code == 1 and "no approval for head" in out and fake.calls == []


# -- F3 and other reads made before their use --

def on_second_proof(monkeypatch, hook):
    real, seen = mq.prove, []

    def wrapped(*args):
        real(*args)
        seen.append(1)
        if len(seen) == 2:
            hook()
    monkeypatch.setattr(mq, "prove", wrapped)


def test_main_moved_during_the_second_proof_rebuilds(fake, monkeypatch):
    fake.add(1, add_file("a.txt"))
    on_second_proof(monkeypatch, fake.move_main)
    code, out = run(fake, 1)
    assert code == 0, out
    assert len(batches(fake)) == 2 and [c[0] for c in fake.calls].count("merge") == 1


def test_a_failing_second_proof_merges_nothing(fake, monkeypatch):
    fake.add(1, add_file("a.txt"))

    def boom():
        raise mq.Stop("proof of the batch failed: test")
    on_second_proof(monkeypatch, boom)
    code, out = run(fake, 1)
    assert code == 2 and not any(c[0] == "merge" for c in fake.calls)


def test_a_batch_that_stops_being_green_is_not_merged(fake):
    fake.add(1, add_file("a.txt"))
    reads = []

    def once(sha):
        reads.append(1)
        return "success" if len(reads) == 1 else "failure"
    fake.suite = once
    code, out = run(fake, 1)
    assert code == 2 and "no longer green" in out and merged(fake) == []


def test_a_failed_step_of_an_earlier_attempt_blames_nobody(fake):
    fake.add(1, add_file("a.txt"))
    fake.suite = lambda sha: "cancelled"
    real = fake.runs
    fake.runs = lambda sha: [{**r, "run_attempt": 2} for r in real(sha)]
    fake.jobs = lambda run_id: [{"name": "full-suite", "run_attempt": 1, "runner_name": "one",
                                 "steps": [{"name": "Run unit", "conclusion": "failure"}]}]
    code, out = run(fake, 1)
    assert code == 2 and "infrastructure" in out and "dropped" not in out


def test_a_conflict_is_proved_with_the_base_git_merged_from(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    git(root, "init", "-qb", "main")
    git(root, "config", "user.name", "t")
    git(root, "config", "user.email", "t@example.invalid")
    write(root, "src/demo.py", CODE)
    write(root, "docs/demo.md", DOC + "\nA0\n\nmid\n\nB0\n")

    def step(day, message, edit=None, old="", new=""):
        if edit:
            write(root, edit, (root / edit).read_text().replace(old, new))
        ds.stamp(root / "docs/demo.md", str(root))
        commit_at(root, day, message)
        return git(root, "rev-parse", "HEAD")

    start = step("2027-01-01", "start")
    x = step("2027-01-02", "x", "docs/demo.md", "A0", "A1")
    git(root, "checkout", "-qb", "y", start)
    y = step("2027-01-03", "y", "docs/demo.md", "B0", "B1")
    tips = []
    for name, one, other in (("left", x, y), ("right", y, x)):
        git(root, "checkout", "-qb", name, one)
        git(root, "merge", "-q", "--no-ff", "--no-commit", other)
        step("2027-01-04", name)
        tips.append(name)
    git(root, "checkout", "-q", "left")
    step("2027-01-05", "revert A", "docs/demo.md", "A1", "A0")
    left = step("2027-01-05", "code", "src/demo.py", "V1 = 1\n", "V1 = 100\n")
    git(root, "checkout", "-q", "right")
    right = step("2027-01-05", "code", "src/demo.py", "V30 = 30", "V30 = 300")
    git(root, "checkout", "-q", "--detach", left)
    git(root, "merge", "--no-ff", "--no-commit", right, check=False)
    assert ds.settle(str(root)) == (["docs/demo.md"], {})
    git(root, "commit", "-qm", "queue")
    prove(root, left, git(root, "rev-parse", "HEAD"), {1: right})


# -- F5: every guard has a test that fails without it --

def merged_in_work(fake):
    """(work, base, head, the merge of head onto main) in the queue's clone."""
    head = fake.add(1, add_file("a.txt"))
    work, base = fake.work, fake.ref("refs/heads/main")
    git(work, "fetch", "-q", "origin", "main", "refs/pull/1/head")
    git(work, "checkout", "-q", "--detach", base)
    git(work, "merge", "-q", "--no-ff", head)
    return work, base, head, git(work, "rev-parse", "HEAD")


def amend(work, rel, text):
    write(work, rel, text)
    git(work, "add", "-A")
    git(work, "commit", "-q", "--amend", "--no-edit")
    return git(work, "rev-parse", "HEAD")


def test_proof_refuses_a_head_that_is_not_approved_and_a_missing_one(fake):
    work, base, head, tip = merged_in_work(fake)
    with pytest.raises(mq.Stop, match="not an approved head"):
        prove(work, base, tip, {1: base})
    with pytest.raises(mq.Stop, match="#1 is not in the batch"):
        prove(work, base, base, {1: head})


def test_proof_refuses_changed_document_text(fake):
    work, base, head, _ = merged_in_work(fake)
    tip = amend(work, "docs/demo.md", (work / "docs/demo.md").read_text() + "slipped in\n")
    with pytest.raises(mq.Stop, match="beyond the stamp lines"):
        prove(work, base, tip, {1: head})


def test_proof_refuses_a_stamp_on_a_document_that_was_stale(fake):
    fake.move_main("src/demo.py")
    work, base, head, _ = merged_in_work(fake)
    ds.stamp(work / "docs/demo.md", str(work))
    tip = amend(work, "a.txt", "x\n")
    with pytest.raises(mq.Stop, match="was stamped although"):
        prove(work, base, tip, {1: head})


def test_proof_refuses_kept_conflict_markers(fake):
    head = fake.add(1, add_file("a.txt", "theirs\n"))
    fake.move_main("a.txt")
    work, base = fake.work, fake.ref("refs/heads/main")
    git(work, "fetch", "-q", "origin", "main", "refs/pull/1/head")
    tree = git(work, "merge-tree", "--write-tree", base, head, check=False).splitlines()[0]
    tip = git(work, "commit-tree", tree, "-p", base, "-p", head, "-m", "m")
    with pytest.raises(mq.Stop, match="conflict markers"):
        prove(work, base, tip, {1: head})


def test_a_head_that_cannot_be_fetched_is_refused(fake):
    fake.add(1, add_file("a.txt"))
    fake.pulls[1]["head"]["sha"] = "1" * 40
    fake.verdict(1, "1" * 40)
    code, out = run(fake, 1)
    assert code == 1 and "cannot be fetched" in out


def test_a_branch_that_moved_is_left_alone(fake):
    fake.add(1, add_file("a.txt"))
    fake.suite = lambda sha: "running"
    assert run(fake, 1, "--timeout", 5)[0] == 2
    name = queue_branches(fake)
    other = fake.ref("refs/heads/main")
    git(fake.origin, "update-ref", name, other)
    fake.suite = None
    git(fake.work, "config", "user.name", "u")
    code, out = run(fake, 1)
    assert code == 0 and "left queue/" in out, out
    assert fake.ref(name) == other


def test_only_a_queue_branch_is_ever_deleted(fake):
    fake.add(1, add_file("a.txt"))
    main = fake.ref("refs/heads/main")
    git(fake.origin, "branch", "keep", main)
    (fake.work / ".git" / "apipe-merge-queue.json").write_text(json.dumps(
        {"keep": {"base": "0" * 40, "tip": main, "pr": None, "dispatched": False, "heads": {}}}))
    assert run(fake, 1)[0] == 0
    assert fake.ref("refs/heads/keep") == main


def test_a_batch_pull_request_on_another_head_is_not_merged(fake):
    fake.add(1, add_file("a.txt"))
    real, notes, armed = fake.pull, fake.comments, []

    def comments(number):
        if fake.dispatched and not armed:
            armed.append(True)  # the members are read again: the next read of the batch is the re-check
        return notes(number)

    def pull(number):
        found = real(number)
        if "branch" in found and armed == [True]:
            armed.append(False)
            found["head"]["sha"] = "2" * 40
        return found
    fake.comments, fake.pull = comments, pull
    code, out = run(fake, 1)
    assert code == 0 and "the batch branch moved" in out, out


def test_a_result_of_another_head_is_not_believed(fake):
    fake.add(1, add_file("a.txt"))
    fake.check_runs = lambda sha: [{"id": 1, "name": "unit", "head_sha": "f" * 40, "app": {"id": 1},
                                    "status": "completed", "conclusion": "success"}] if fake.dispatched else []
    code, out = run(fake, 1)
    assert code == 2 and "another head" in out and merged(fake) == []


@pytest.mark.parametrize("wrong", ["tree", "parents", "not in main"])
def test_a_merge_that_is_not_the_tested_one_raises_the_alarm(fake, wrong):
    fake.add(1, add_file("a.txt"))

    def merge(number, sha):
        main = fake.ref("refs/heads/main")
        fake._identity(fake.origin)
        tree = f"{main if wrong == 'tree' else sha}^{{tree}}"
        parents = [sha, main] if wrong == "parents" else [main, sha]
        new = git(fake.origin, "commit-tree", tree, "-p", parents[0], "-p", parents[1], "-m", "m")
        if wrong == "not in main":
            git(fake.origin, "update-ref", "refs/heads/elsewhere", new)
            git(fake.work, "fetch", "-q", "origin", "elsewhere")
        else:
            git(fake.origin, "update-ref", "refs/heads/main", new)
        fake.pulls[number].update(merged=True, merge_commit_sha=new, head={"sha": sha})
    fake.merge = merge
    code, out = run(fake, 1)
    assert code == 2 and "does not hold the tested tree" in out, out


def test_a_member_not_shown_as_merged_raises_the_alarm(fake):
    fake.add(1, add_file("a.txt"))
    real = fake.pull
    fake.pull = lambda number: {**real(number), "merged": False} if number == 1 else real(number)
    code, out = run(fake, 1)
    assert code == 2 and "does not show as merged: #1" in out, out


def test_what_the_pull_request_shows_counts_even_if_main_has_it_already(fake):
    def both(root):
        write(root, "tools/x.py", "X = 2\n")
        write(root, "a.txt", "x\n")
    fake.add(1, both)
    fake.move_main("tools/x.py")
    git(fake.seed, "checkout", "-q", "main")
    write(fake.seed, "tools/x.py", "X = 2\n")
    git(fake.seed, "commit", "-qam", "the same change")
    git(fake.seed, "push", "-q", "origin", "HEAD:refs/heads/main")
    code, out = run(fake, 1)
    assert code == 1 and "--owner-approved 1" in out and fake.calls == []


def test_proof_refuses_a_changed_file_mode(fake):
    work, base, head, _ = merged_in_work(fake)
    (work / "docs/demo.md").chmod(0o755)
    git(work, "add", "-A")
    git(work, "commit", "-q", "--amend", "--no-edit")
    with pytest.raises(mq.Stop, match="differs from git's merge in docs/demo.md"):
        prove(work, base, git(work, "rev-parse", "HEAD"), {1: head})
