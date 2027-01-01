---
doc_id: merge-queue
kind: feature
covers:
  - tools/merge_queue.py
  - scripts/doc-stale.py
file_hashes:
  - fd077b08fe1d scripts/doc-stale.py
  - 060bc59e2a44 tools/merge_queue.py
fingerprint: sha256:f6a3df395916525d5a4f3c063fe4499072d4e92bad4fb67eee7ec0c2e319259c
---

# The merge queue

`tools/merge_queue.py` tests approved pull requests together and merges them as one batch,
so they do not have to be rebased one after the other. It is a tool of this repository only.

## Running it

From a checkout of `main` that is up to date, on Linux or in WSL, with `gh` logged in and the
self-hosted runners started:

```
uv run python tools/merge_queue.py plan 12 13 14   # says what would happen, writes nothing
uv run python tools/merge_queue.py run 12 13 14    # does it, in this order
```

Exit codes: 0 all merged, 1 some left, 2 stopped. `--timeout` (minutes, 180) bounds the whole
wait for tests; `--poll` (seconds, 60, at least 30) is the time between reads.

`run` merges the heads with `--no-ff` onto fresh `origin/main` in a temporary worktree, pushes
`queue/<id>`, opens one batch pull request, starts `full-suite.yml` on it and waits for that and
every check on exactly that commit. Then it merges the batch pull request, and GitHub marks the
contained pull requests as merged. Before it pushes and before it merges, it recomputes every
merge: the batch holds only the approved heads and document stamps. Right before the merge call it
reads the approvals, the checks and then `main` again.

After an interruption or a stop, run the same command again. It continues a batch that is still
valid, and otherwise closes it and starts again. Merged pull requests are not merged twice.

## Owner's paths

A pull request that touches `release.owner_paths` of `main`'s `.apipe/pipeline.yaml`, or the
gate and guard files, is refused unless it is named with `--owner-approved N`. The tool cannot
prove who passed the flag. An agent may pass it only when the owner approved that pull request
by number. The batch pull request records it.

A path counts if the pull request shows it (`main...head`) or if merging it into the batch changes
it. The second list is needed: a head with two merge bases can turn back a file that the first
does not show. The owner's paths are read again whenever `main` moved.

## Approval

A comment of the owner, a member or a collaborator approves a head only if it starts as
`apipe findings comment` writes it:

```
## qa-judge verdict

VERDICT: APPROVE
HEAD: <the 40-hex head>
```

An edited comment does not approve; post the verdict again. Anything newer that objects replaces an
approval, whoever wrote it: an unquoted, unfenced `VERDICT:` line with another value than `APPROVE`
(for this head, or with no `HEAD:` line), or, without such a line, "request changes" wording or a
blocking count in a comment that names the head. Other prose, such as "Do not merge <head>", is not
recognised. An edit counts at the time of the edit.

To withdraw an approval, post a newer verdict for the head (for example `VERDICT: REQUEST_CHANGES`
and its `HEAD:` line), or push a commit. Plain text such as "wait" does not withdraw it.

## What keeps a pull request out

- Not open, a draft, its base is not `main`, or it comes from a fork.
- The newest verdict on its current head is not an approval (see Approval).
- A failed check on its head. A pending or missing one is fine: the batch is tested in full.
- Owner's paths without the flag.
- A conflict with `main` or with a pull request before it. Send it back to a worker and a reviewer.
- A failing test. The batch is halved, each half is built from `main` and tested again, until
  one pull request is left; that one drops out.

## Document stamps

Two pull requests that change files covered by one document conflict only in its `file_hashes:`
and `fingerprint:` lines. The queue stamps such a document again, if it was `ok` on both sides.
A conflict in the text or in `covers:` stays a conflict. The same works by hand during a merge:
`uv run python scripts/doc-stale.py --settle`, then `git commit`.

## Limits

- GitHub merges the batch pull request into whatever `main` is then. The queue reads `main` right
  before that call, but a push in between still lands with it, untested. The queue reports this
  afterwards (`ALARM`). Closing the window needs a ruleset change (an up-to-date branch required).
  Approvals and checks can change in the same way after their last read.
- A runner that is lost, a cancelled or timed-out run and a failed set-up step stop the queue and
  blame nobody. A runner that dies in a way GitHub records as a failed test step is read as a
  test failure.
- A flaky test, or a `main` that is already red, is blamed on a pull request. Two pull requests
  that fail only together: the later one drops out.
- One queue at a time per clone. A second machine is not locked out.
- The queue's record of the branches it made is in the git common directory. Without it, a
  leftover `queue/` branch stays; delete it by hand.
