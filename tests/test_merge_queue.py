"""tools/merge_queue.py (#867): real git repositories, a fake GitHub."""
import importlib.util
import json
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
        self.notes[number].append({
            "id": len(self.notes[number]) + 1, "author_association": who,
            "body": f"## qa-judge verdict\n\nVERDICT: {word}\nHEAD: {head}\n\n```json findings\n[]\n```\n"})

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
    (lambda f, h: f.notes[1].append({"id": 2, "body": f"Base {'0a' * 20}. REQUEST CHANGES for {h}"}),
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
    mq.prove(work, base, good, {1: head})
    write(work, "extra.txt", "x\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "extra")
    with pytest.raises(mq.Stop, match="proof"):
        mq.prove(work, base, git(work, "rev-parse", "HEAD"), {1: head})
    git(work, "reset", "-q", "--hard", good)
    write(work, "src/demo.py", "evil\n")
    git(work, "commit", "-qa", "--amend", "--no-edit")
    with pytest.raises(mq.Stop, match="proof"):
        mq.prove(work, base, git(work, "rev-parse", "HEAD"), {1: head})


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
