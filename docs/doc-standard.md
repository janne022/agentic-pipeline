---
doc_id: doc-standard
kind: reference
title: Feature documentation standard
status: current
covers:
  - scripts/doc-stale.py
  - tests/test_doc_stale.py
  - docs/_template.md
file_hashes:
  - 29481a7bf71f docs/_template.md
  - fd077b08fe1d scripts/doc-stale.py
  - fe59e847b53b tests/test_doc_stale.py
fingerprint: sha256:d13b8f3ecbaea74669145520c391ff44cffe7b1426896c2066fd6e08dddbb6a5
---

# Feature documentation standard

**Code carries the contract. Markdown beside the feature carries the WHY.**

This is the template every feature doc follows, and the rule that keeps it honest.
`docs/comment-standard.md` covers the other half — when prose belongs in a markdown file
rather than a comment.

## The template

Copy `docs/_template.md`. It is a real file with the headings filled in as guidance, not
a schema:

```bash
cp docs/_template.md docs/my-feature.md    # then edit every heading
```

Only `_template.md` itself is the template. A copy is an ordinary doc from the start:
while its `covers:` are the placeholder `<path/to/module.py>` it reports `BROKEN` and
`--stamp` refuses it. Replace the placeholders with the files the doc describes.

Its sections, and why each exists:

| section | why it is there |
|---|---|
| What it does | one paragraph, reader's terms. If it needs a list it is two documents. |
| Why it exists | the problem, and what you cannot do without it |
| Using it | the smallest example that works, copied from a real run |
| Design decisions | one bullet per decision, each linking its record |
| Behaviour worth knowing | truncation, caps, ordering, failure modes |
| Known limitations | what it does **not** do — this stops the next agent assuming a capability that is not there |
| Changing it | the invariants a contributor must keep true |
| Verification | a command and its result, not a promise |
| Change log | only what a reader relied on |

**Known limitations is the one that earns the document.** A limitation you hide is a bug
you have not written yet, and it is the section a future agent reads to decide whether
the feature already does what it is about to build.

## Staleness is deterministic, not a convention

An agent that forgets to update a doc is the normal case, so "please keep the docs
updated" does not work. `scripts/doc-stale.py` makes it arithmetic.

A doc declares the files it describes, and records a fingerprint of their content.
`--stamp` also writes a `file_hashes:` list (one short hash per covered file), so a
`STALE` report can name the files that changed:

```yaml
---
doc_id: graph-projection
kind: feature
covers:
  - src/agentic_pipeline/repo_graph/service.py
fingerprint: sha256:dda39c5e7dcffb1d34c6c522def1636ab7f281abec520bf92dd3827f12a243cc
---
```

```bash
scripts/doc-stale.py docs                 # check: ok / STALE / UNPINNED / BROKEN / NOFILES / template
scripts/doc-stale.py docs/<name>.md --stamp  # re-fingerprint a doc you just read
scripts/doc-stale.py docs --json          # for tooling
scripts/doc-stale.py --settle             # during a merge: stamp conflicts
```

Exit code is 1 if anything is not `ok`, `template` or `exempt`, so it runs as a gate.
A failure names the document, the changed or missing files and a `next:` step: what to
fix, then "correct the text first, then stamp" with the command. A path that is neither a directory nor a `.md` file is an error, and so is a
directory with no `.md` file under it. `--stamp` skips the template and the exempt
records, and refuses a doc with no `covers:` or with a covered file that does not exist.

`--settle` works on a merge in progress. A document whose conflict is only in its stamp lines
(`file_hashes:`, `fingerprint:`), and that was `ok` in both parents, is stamped again from the
merged tree; so is one that a merge without conflicts left `STALE`. Every other conflict stays and
is named. The merge queue uses it (`docs/merge-queue.md`). It changes nothing in the check.

| state | meaning |
|---|---|
| `ok` | fingerprint matches the current content of every covered file |
| `STALE` | a covered file changed since the fingerprint was taken |
| `UNPINNED` | no fingerprint yet — run `--stamp` |
| `BROKEN` | a covered file does not exist (renamed or deleted) |
| `NOFILES` | declares no `covers:` — a doc that cannot be checked |
| `exempt` | a record of the past with no `covers:`: `docs/decisions/`, `docs/releases/`, and the records of the Pipeline 2.0 program in `docs/pipeline-v2/` (`p<n>-testing.md`, `progress.md`, `program.md`, `execution-briefs.md`, `inventory.md`, `testing-extension.md`, `decisions.md`, `rfc.md`); not checked |
| `template` | not a doc: a file named `_template.md`. Never checked, never stamped |

Four properties, each covered by a test in `tests/test_doc_stale.py`:

- **Content, not mtime.** A `git checkout` or a rebase does not make a doc stale, because
  the fingerprint is over LF-normalised bytes — so a CRLF checkout (`core.autocrlf=true`)
  reads the same content as an LF one. A doc that survives a rebase is correct.
- **Only claimed files.** Changing a file the doc does not list leaves it `ok`. A doc is
  stale because of what it claims, not because its directory moved.
- **Deletion counts.** A deleted covered file is `BROKEN`, not `ok` — otherwise deleting
  the code leaves the doc looking fresh, which is the exact failure this exists to catch.
- **Reproducible offline.** The fingerprint is a sha256 over sorted `(path, content)`
  pairs, computable from a clean checkout with no network and no memory of the last run.

## The rule for agents

When a change touches a file listed in some doc's `covers`, that doc is now STALE, and
the same PR must either re-stamp it (`--stamp`, when the doc's text is still true) or
update its text. A green PR that leaves a STALE doc is incomplete.

If the change makes the doc *wrong* rather than merely incomplete, fix the text first,
then stamp. Stamping a doc you did not read is how a doc rots with a fresh timestamp.

## Queries

PR #37 (`DOCUMENTED_BY` / `RATIONALE_FOR` / `SUPERSEDES`) puts these docs in the repo
graph, so a symbol resolves to the markdown that documents it:

```bash
apipe graph query --repo . documentation <symbol-id>
apipe graph query --repo . decision <path-prefix-or-key>
```

Both return navigation evidence, not proof — the referenced markdown must still be read
before acting on it. A decision record that a superseded record points away from is one
the reader will not contradict.
