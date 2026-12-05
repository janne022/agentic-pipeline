---
doc_id: <kebab-case-name>          # stable id; never reused after a rename
kind: feature                       # feature | decision | reference
title: <one line, no trailing period>
status: current                     # current | superseded
covers:                             # the files this doc is the documentation FOR
  - <path/to/module.py>
supersedes:                         # decisions only: the doc_id this replaces
  - <older-doc-id>
decided_by: <who decided>            # decisions only
decided_at: <YYYY-MM-DD>            # decisions only
scope: <path prefix or *>            # decisions only: what the decision covers
# A decision RECORD (docs/decisions/*.md) also needs, when accepted, a front matter list:
#   enforced_by: [<typed form>, ...]   # see docs/rule-enforcers.md; none:#<issue> if nothing enforces it
fingerprint: sha256:<stamped by --stamp>   # NEVER hand-write this
---

<!-- One paragraph. What it does, in the reader's terms. If this needs a list, it is
     two documents. -->

# <Title>

## What it does

<!-- The behaviour, concretely. An example input and its output beats a description. -->

## Why it exists

<!-- The problem this solves, and what you cannot do without it. Skip if obvious. -->

## Using it

<!-- The smallest complete example that works, copied from a real run. -->

## Design decisions

<!-- One bullet per decision, each linking its record:
     - <what was chosen> — [why](decisions/NNNN-slug.md) -->

## Behaviour worth knowing

<!-- The non-obvious cases. Truncation, caps, ordering, failure modes. A reader who
     hits one of these in production should have found it here first. -->

## Known limitations

<!-- What it does NOT do. This is the section that stops the next agent from assuming
     a capability that is not there. Be specific and honest; a limitation you hide is
     a bug you have not written yet. -->

## Changing it

<!-- What a contributor must keep true. The invariants, the tests that pin them, and
     what must be updated in this file when they change. -->

## Verification

<!-- How this doc was checked, and when. A command and its result, not a promise:

     uv run pytest tests/<file>.py -q   # 42 passed, 2026-09-27
     scripts/doc-stale.py --stamp docs/<this>.md
     -->

## Change log

<!-- Only when something a reader relied on changed. -->

| Date | Change |
|------|--------|
| 2026-09-27 | Initial version. |
