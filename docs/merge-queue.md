---
doc_id: merge-queue
kind: feature
covers:
  - tools/merge_queue.py
  - scripts/doc-stale.py
file_hashes:
  - fd077b08fe1d scripts/doc-stale.py
  - c26ecb88fb93 tools/merge_queue.py
fingerprint: sha256:ace360bdac2a3026c44025cde43acdcd4ded63b2c0f7dc055f1f992f0f1b97d5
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
merge: the batch holds only the approved heads and document stamps.

After an interruption or a stop, run the same command again. It continues a batch that is still
valid, and otherwise closes it and starts again. Merged pull requests are not merged twice.

## Owner's paths

A pull request that touches `release.owner_paths` of `main`'s `.apipe/pipeline.yaml`, or the
gate and guard files, is refused unless it is named with `--owner-approved N`. The tool cannot
prove who passed the flag. An agent may pass it only when the owner approved that pull request
by number. The batch pull request records it.

## What keeps a pull request out

- Not open, a draft, its base is not `main`, or it comes from a fork.
- The newest verdict on its current head is not an approval. Only verdicts of the owner, a
  member or a collaborator can approve.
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

- A runner that is lost, a cancelled or timed-out run and a failed set-up step stop the queue and
  blame nobody. A runner that dies in a way GitHub records as a failed test step is read as a
  test failure.
- A flaky test, or a `main` that is already red, is blamed on a pull request. Two pull requests
  that fail only together: the later one drops out.
- One queue at a time per clone. A second machine is not locked out.
- The queue's record of the branches it made is in the git common directory. Without it, a
  leftover `queue/` branch stays; delete it by hand.
