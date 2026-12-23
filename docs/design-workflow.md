---
doc_id: design-workflow
kind: feature
title: "Design workflow (React)"
status: current
covers:
  - src/agentic_pipeline/agent_roles_data/designer.md
  - tools/penpot/up.sh
file_hashes:
  - 2bcfa4db7f56 src/agentic_pipeline/agent_roles_data/designer.md
  - c8a1d8c32bae tools/penpot/up.sh
fingerprint: sha256:5bfc8955a206cea618ad97c4ad7584a274ea0b0b2de1dd30dcf2299c06e86146
---

# Design workflow (React)

Design is decided and stored in the repository before logic is built, and the UI
is separable from the logic. This stops design changes from stranding
frontend/backend logic and keeps the codebase from bloating.

## The five phases

| # | Phase | Who | Tool | Produces |
|---|-------|-----|------|----------|
| 1 | Product context | `designer` + owner | `/impeccable init` | `PRODUCT.md` |
| 2 | Visual exploration: 2-3 directions, tokens | `designer` + owner | Penpot via the `penpot` MCP server | Penpot pages; `design/tokens/*.json` (W3C DTCG); `design/frames/<screen>.png`; `DESIGN.md` (`/impeccable document`) |
| 3 | Critique | `designer` | `/impeccable critique`, `/impeccable audit` (+ Claude review: hierarchy, consistency, a11y, UX, responsive) | `design/critique/<yyyy-mm-dd>-<topic>.md`; owner approval in `design/APPROVED.md` |
| 4 | React implementation from the approved design | `frontend-worker` | repo code, tokens to CSS variables | `src/ui/` components, hooks/services, screens |
| 5 | Visual refinement | `frontend-worker` | browser screenshots vs `design/frames/`, Emil Kowalski skills, `/impeccable polish` + `/impeccable audit` | polished UI, same boundaries |

Phase 4 does not start until `PRODUCT.md`, `DESIGN.md`, `design/tokens/` and a
`design/APPROVED.md` entry covering the screen exist. The `frontend-worker`
stops and reports "design phase incomplete" otherwise. `design/APPROVED.md`
records the date, frames, tokens file and the DESIGN.md commit, and is written
only after the owner approves in chat.

### Controller checkpoint

A feature contract (or a single milestone) with `requires_product_direction:
true` cannot be dispatched (`acquire_lease`) until a product-direction approval
exists for the current artifact hash. `Controller.approve_product_direction`
records `{artifact_hash, approver, requester, approved_at}`.

- Hash (scheme v1): SHA-256 over, for `PRODUCT.md`, `DESIGN.md`,
  `design/APPROVED.md` in that order, `<path> NUL <sha256 hex of the file with
  CRLF folded to LF> LF`. A missing file refuses the approval and blocks
  dispatch. Editing any file changes the hash and needs a new approval; the
  approver must pass the hash they reviewed.
- Nothing is inferred from silence: no approval row, no dispatch.
- `approver` and `requester` (the session/worker that produced the artifacts)
  are free name strings and are not authenticated. The approval is refused when
  they match (case-insensitive) or when the approver is a worker that held a
  lease on the feature. Authenticated identity may replace this later.
- Approve-then-lease is refused too: `acquire_lease` returns
  `self_approval_refused` when the worker id (trimmed, case-insensitive) is an
  approver of the current artifact hash, before anything is written.
- The approval is journaled as a `PRODUCT_DIRECTION_APPROVED` event (station
  `product-direction`, no revision bump) in the same transaction as the row, so
  it appears in the feature history. A repeat approval by the same approver of
  the same hash adds no second event.
- Flag precedence: `requires_product_direction: true` on the contract wins over
  `false` on a milestone, and gates every milestone. With the contract flag
  false or absent, only milestones that set it to `true` are gated.

#### When it happens, what is reviewed, how it is recorded

- **When:** after phase 3 (critique and `design/APPROVED.md`) and before any
  flagged milestone is dispatched, and again whenever the artifacts change.
- **What is reviewed:** the three files in the hash (`PRODUCT.md`, `DESIGN.md`,
  `design/APPROVED.md`). The reviewer approves the hash they read.
- **How it is recorded:** `apipe controller approve-product-direction --feature
  <id> --approver <name> --requester <name> --artifact-hash <hash>` stores
  hash, approver, requester and time. The names are provenance only, not
  authenticated; the independence checks above are the only refusal paths.
  Accepted risks and open questions are not stored by the controller; keep them
  in `PRODUCT.md`/`DESIGN.md`, where they are part of the hash.
- **Changes:** editing any file makes the earlier approval `stale`: it no longer
  authorizes dispatch and a new approval for the new hash is required.

#### Reading the state

`apipe controller product-direction-status --feature <id> [--json]` is
read-only and prints `required`, `state`, current and approved artifact hash,
approver, requester and approval time. The same object is `product_direction`
from `Controller.get_product_direction` and `apipe controller status` (live read, never written to journal snapshots) and
in the read-only board API and feature view.

| state | meaning |
|-------|---------|
| `not_required` | neither the contract nor any milestone sets `requires_product_direction` |
| `pending` | no approval for the current hash (also when an artifact file is missing, current hash is then null) |
| `approved` | an approval exists for the current hash |
| `stale` | an approval recorded for this feature exists, but only for an older hash |

Approval is per artifact hash, not per feature: two features whose artifacts
hash the same are both `approved` by one approval (this matches what dispatch
accepts), and `approved_for_feature` names the feature it was recorded for
(its own row is preferred when it has one). A legacy row with a NULL
`feature_id` counts for a matching current hash (`approved_for_feature` is
null) but cannot be attributed to a feature when the hash is old, so it never
makes a feature `stale`; that shows `pending`. `stale` is display only.
Dispatch checks the current hash alone.

## UI versus logic

- Tokens (`design/tokens/*.json`) are turned into CSS variables by a generator;
  components never hard-code colours, spacing or fonts.
- Presentational components (`src/ui/`) render only from props and tokens: no
  data fetching, no global state, no business rules, no imports from
  api/services/stores.
- Logic lives in hooks/services behind typed interfaces.
- Screens compose hooks and presentational components.
- A design change touches only tokens and presentational components.

```tsx
// src/ui/InvoiceRow.tsx - presentational: props + tokens only
export interface InvoiceRowProps {
  title: string;
  amount: string;
  status: "paid" | "due";
  onOpen: () => void;
}
export function InvoiceRow({ title, amount, status, onOpen }: InvoiceRowProps) {
  return (
    <button className="invoice-row" data-status={status} onClick={onOpen}>
      <span>{title}</span>
      <span>{amount}</span>
    </button>
  ); // .invoice-row uses var(--space-3), var(--color-surface), ...
}

// src/features/invoices/useInvoices.ts - logic behind a typed interface
export interface InvoiceService { list(): Promise<Invoice[]>; }
export function useInvoices(service: InvoiceService) {
  const [items, setItems] = useState<Invoice[]>([]);
  useEffect(() => { service.list().then(setItems); }, [service]);
  return { items };
}

// src/features/invoices/InvoicesScreen.tsx - composes both
export function InvoicesScreen({ service }: { service: InvoiceService }) {
  const { items } = useInvoices(service);
  return <>{items.map(i => (
    <InvoiceRow key={i.id} title={i.title} amount={format(i.amount)}
      status={i.paid ? "paid" : "due"} onOpen={() => open(i.id)} />
  ))}</>;
}
```

## Penpot setup

The `designer` role holds the Penpot MCP tools and read-only built-in browser tools (to capture the live site); `frontend-worker` holds browser tools to check a page it built.

1. `tools/penpot/up.sh` starts Penpot (official compose, pinned tag) at
   http://localhost:9001, bound to 127.0.0.1. Secrets are generated into the
   git-ignored `tools/penpot/.env`.
2. Register the first account in the Penpot UI (the owner does this).
3. Enable MCP: Your account > Integrations > MCP Server, enable it and create a
   key (shown once, non-recoverable, one key per user). Export it as the
   `PENPOT_MCP_KEY` environment variable before starting Claude Code. Never
   write the key to a file; `.mcp.json` references `${PENPOT_MCP_KEY}`.
4. The server URL for this self-hosted install is
   `http://localhost:9001/mcp/stream?userToken=...` (Penpot docs: the remote
   form `https://<your-penpot-domain>/mcp/stream?userToken=YOUR_MCP_KEY`).
5. The MCP plugin runs inside a Penpot browser tab. Per the Penpot docs, a tab
   must be open with the file connected (File > MCP Server > Connect), only one
   tab can own MCP at a time, MCP acts on the currently focused page, and the
   tab must not be put to sleep or unloaded. Remote MCP exports shapes through
   `export_shape` but cannot write to local file paths or import local images.

## Security notes

- impeccable engine: the vendored launcher `scripts/impeccable` runs a native
  engine binary. If none is present it downloads
  `https://github.com/pbakaus/impeccable/releases/download/engine-v<VERSION>/<asset>`
  once into `~/.impeccable/bin/<VERSION>/`, and runs it only after its SHA-256
  matches `engine-checksums.txt` shipped in the repository (fail closed). The
  engine then runs unsandboxed with the agent's environment and network access.
  To keep hooks off the network, pre-fetch once on a trusted network (run
  any engine verb through `skills/impeccable/scripts/impeccable`; the checked
  binary is cached under `~/.impeccable/bin/<VERSION>/`), or set `IMPECCABLE_BIN`
  to a preinstalled binary. Both overrides weaken the pin: `IMPECCABLE_BIN` is
  exec'd with no checksum or probe, and `IMPECCABLE_DOWNLOAD_BASE` redirects the
  download host (the checksum still applies, but only to what the manifest
  lists). The unversioned `~/.impeccable/bin/impeccable` is probed, not hashed.
  Set these only in the owner's own environment, never in committed config.
- The `designer` subagent has no Bash and no WebFetch. Besides Read, Grep,
  Glob, Write and Edit it has the Penpot tools, the browser tools and read-only
  `apipe` queries, so it can open pages but cannot run commands. Its write scope
  (`design/`, `PRODUCT.md`, `DESIGN.md`) is also enforced by the pipeline-guard
  hook: Claude Code puts `agent_type` in the hook input of a call made inside a
  subagent, and the hook refuses a Write/Edit by `designer` outside that scope.
  A main session or another agent carries no such `agent_type` and is not
  restricted by this rule. Still review its diff.
- Hooks (`.claude/settings.json`) run the engine on SessionStart, after every
  Edit/Write (5 s timeout) and on Stop (30 s deep pass). They never block an
  edit. Disable with `.impeccable/config.json` `hook.enabled: false`.
- Live mode could otherwise spawn `claude`/`codex` with approvals bypassed for
  "Apply"; `.claude/settings.json` sets `IMPECCABLE_LIVE_COPY_AGENT=chat` so
  edits stay in the chat session.
- Penpot is bound to localhost and its secrets live in the git-ignored
  `tools/penpot/.env`. The MCP key is a password: do not share it in logs or
  screenshots, and regenerate it if it leaks. Because Penpot takes it as a
  `userToken=` query parameter, never paste a resolved URL into a file, issue,
  PR or transcript; only the `${PENPOT_MCP_KEY}` placeholder may be committed
  (a test enforces this for every tracked json, yaml and md file).
- Vendored skills (`skills/impeccable`, Emil Kowalski's) are third-party content
  pinned by commit (see each `VENDORED.md`); re-vendor to update, never edit.
  Penpot's upstream compose file is vendored the same way in
  `tools/penpot/upstream/`, which holds only that file; `up.sh` and the local
  override stay in `tools/penpot/`.

## Planned pipeline gates (not implemented yet)

None of the checks below exists yet: no code, manifest entry or hook
implements them. This section only fixes what they will do, so they can be
built without new design decisions.

### Checks

| id | checks | level | owner | threshold, skill |
| --- | --- | --- | --- | --- |
| `ui-boundary` | presentational components may not import the data layer (api/services/stores) | `FAIL` | CI | - |
| `design-lint` | `npx impeccable detect --json` on changed UI files | `WARN` | frontend-worker | - |
| `visual-diff` | rendered screens against `design/frames/` | `WARN` | qa-judge | reviewed baseline; `testing-visual-regression` |
| `tap-size` | interactive targets are at least 44x44 CSS px | `FAIL` | frontend-worker | 44x44 px; `testing-accessibility` (geometry) |
| `overflow-320` | no horizontal scroll at 320 px viewport width | `FAIL` | frontend-worker | `scrollWidth <= innerWidth` at 320 px; `testing-browser-e2e` (measures actual `innerWidth`) |
| `collision` | no overlapping interactive elements or text | `FAIL` | qa-judge | no intersecting bounding boxes; `testing-visual-regression` (stable geometry) |
| `reduced-motion` | with `prefers-reduced-motion: reduce`, nothing stays hidden | `FAIL` | frontend-worker | all content visible after load; `testing-browser-e2e` |
| `focus-visible` | the first Tab shows a visible focus indicator | `FAIL` | qa-judge | indicator on the focused element; `testing-accessibility` (keyboard journeys) |
| `heading-order` | exactly one `h1`, no skipped heading level | `WARN` | designer | `h1` count 1, levels step by 1; `testing-accessibility` (AX snapshot) |

The three skills state no numeric threshold of their own, except that
`testing-browser-e2e` measures widths at 1440 and 390. `overflow-320` adds a
320 px run; the 1440 and 390 runs of that skill stay as they are. A check
whose evidence is missing is `NOT_MEASURED` as the skills define it, and
`NOT_MEASURED` is not a pass.

### Waivers

```yaml
waivers:
  - path: web/src/components/Toolbar.tsx
    check: tap-size
    target: ".toolbar-dense button"
    reason: "Dense desktop-only toolbar; a 44 px row would hide half the actions."
    approver: owner
```

A waiver covers one check on one target, never a whole gate. A waiver with
an empty or missing `reason` is refused, and so is one whose `check` is not
an id in the table.

### Fix rounds and end states

At most 3 fix rounds. The gate then ends in one of:

- `PASS`: no open `FAIL`.
- `OPEN`: the `FAIL`s still open after the cap, listed; goes to the owner.
- `DONE`: the owner stopped, and the open list is kept.

`WARN`s never block, but are listed in every end state.

### Where it runs

The gate runs as a pipeline gate or a `frontend-worker` step, not as a second
Stop hook, because the impeccable hooks already run there.
