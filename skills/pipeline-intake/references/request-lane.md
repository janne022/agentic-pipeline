# The user-request lane

How a request @user makes becomes a card, a `triage` item, or a queued decision.
`SKILL.md` §1d states the one-line rules; this page is the detail, kept separate so an
agent reads only what it needs.

## D-L1 — one question picks the lane

*Can I write this card's acceptance criteria without asking @user anything?*

| answer | lane | what it looks like |
|---|---|---|
| yes | **a card with its own contract** | `kanban_create(..., completion_contract="<OWNER>/<REPO>")`, body with acceptance bullets |
| no — it needs shaping | **`triage`** | the raw request stays a card in `triage`; `kanban.auto_decompose` hands it to a specifier |
| no — it needs a decision | **`needs_input` + the queue** | a blocked card whose body names the missing decision |

Never invent the spec to avoid sitting in a lane. The failure this rule removes: a
"decide the packages" ask that quietly became the planner's architecture decision.

## D-L2 — reading the queue

`tenant` is a first-class, filterable column, and it is the queue key:

```bash
hermes kanban list --tenant janne-decision
```

It is a filter, **not a dispatch lane**. The dispatcher does not filter on `tenant`, so a
`tenant` card that is `ready` is dispatched like any other. The label is therefore safe
only on a **blocked** card.

There is no `hermes kanban edit --tenant` (measured: `edit` accepts only
`--title/--body/--priority/--result/--summary/--metadata`). The label is set at creation:

```
kanban_create(..., tenant="janne-decision")
```

Re-tagging an existing card needs a schema change or direct SQL; it is not a worker action.

## D-L3 — the queue is not the blocker pile

Blocked cards carry a `block_kind`:

- `needs_input` — a decision @user must make. **This is the queue.**
- `capability` — no credential, no access, no permission. Not a decision.
- a dependency wait — another card must finish first. Not a decision.

Tag only `needs_input`. A label that mixes "Janne must choose" with "no credential exists"
makes the queue unreadable.

## D-L4 — an answer becomes a record, not a comment

When @user answers, the answer lands as a decision record —
`<feature-root>/docs/decisions/<key>.md`, `## Decision` sufficient alone, superseded not
edited, surfaced by `apipe decisions` and its derived index. The card cites the key. A card
comment dies with the board and no agent reads it at the moment it matters.

## D-L5 — a shipped capability gets a soul line

A new tool or skill ships with **one** reference line in the profile souls that will use it —
one line, pointing at the skill, not a summary of it — and its detail is split into
references/ so the agent finds the page it needs instead of being handed everything.
Asserted mechanically: `tests/skills/test_soul_references.py` fails for a declared skill with
no reference in the soul of any profile it installs to.

## Architecture has no default until @user gives one

A repo whose manifest records no architecture is not a repo with an implicit choice. Ask.
Propose `vertical-slice` — vertical slices over horizontal layers are the house preference —
with `status: proposed`. It becomes `accepted` only when @user says so, and the answer is
written into the manifest's `conventions:` block. An agent that picks one silently is the
failure this whole lane exists to remove. The manifest-side `architecture:` key belongs with
t_ef540eb0's `conventions:` block (PR #31, unmerged at the time of writing); until then the
rule lives here and the honest fallback is to ask, not to assume.

## Worked examples

1. *"stuff like deciding packages or when to migrate"* → **`needs_input` + the queue.** The
   route is a decision, not one the planner may pick:

   ```bash
   hermes kanban create --assignee planner --tenant janne-decision \
     --title "DECISION: migrate skafferi typescript 6.0 → 7.x, or record the freeze?"
   hermes kanban list --tenant janne-decision
   ```

2. *"are you taking into account non api interfaces... messages, websockets?"* →
   **`needs_input` + the queue.** The measured half (contract drift is already
   protocol-agnostic) is done; whether the graph grows a v2 `channel` node is a choice, not
   the planner's:

   ```bash
   hermes kanban create --assignee planner --tenant janne-decision \
     --title "DECISION: streaming contracts — a v2 channel node, or v1 with the gap documented?"
   ```

3. *"we should ask the user for the type of architecture it would want"* → **a card with its
   own contract**, plus the rule above: the intake step asks when the repo records no
   architecture, and the default stays `proposed`. This one is durable policy, so it lands in
   this skill and the manifest, not in a decision card.

A request where no acceptance criteria can be written and no single decision is named — e.g.
*"make the board feel less chaotic"* — goes to **`triage`** and is left there for a specifier:

```bash
hermes kanban create --assignee planner --initial-status triage \
  --title "Board should feel less chaotic"
```
