# Floor: the desktop app

Status: **proposed, not approved.** The owner chose the direction "Floor"; the
finished design has not been seen by the owner. Reference:
`design/floor/index.html` (open it; the "Prototype" button switches screen,
state, flow and theme). Tokens: `design/tokens/floor.tokens.json`. Review:
`design/critique/2026-12-23-floor.md`. Penpot was not connected, so there are no
Penpot frames and no PNG exports.

It replaces the description of the old board. Nothing here is implemented.

## Idea

The line is a place. Stations sit on a calm canvas, work stands at them, and
arrows carry the outcome that leads along them. Outside the canvas is the
owner's desk. It is plain until something needs the owner, then yellow.

## Window

| | |
|---|---|
| Smallest | 960 x 640 |
| Normal | 1280 x 800 |
| Small window | 380 x 640, always on top |

**Title bar** (45 px, drawn by us, surface colour): logo and name, the screen
tabs (Floor, the open run), the drag area, the connection state, the small-window
button, then minimise, maximise, close as Windows draws them (46 px wide, close
red on hover). Double click on the drag area maximises.

| Width | Layout |
|---|---|
| 1600 and up | desk 340 px, canvas with "Running now" and "Latest events", rail 340 px with queue and finished |
| 1260 to 1599 | desk 296 px, canvas, queue and finished below it |
| 960 to 1259 | desk folds into a band: the first item, "Open run", and "3 more" with their state icons; canvas below; queue count and next item in the canvas header |

The window never scrolls as a whole in the two side-desk layouts; each column
scrolls by itself. In the band layout the content scrolls. The canvas is never
scaled below 1: it grows up to 1.35 when there is room, and pans when the flow
is larger than its box.

## Type

Segoe UI Variable, then Segoe UI. Run title 24/700, panel heading 19/700,
station and card title 16/600, body 15/400 at line height 1.5, lists 14, meta 13.
Nothing below 13.

## Colour, spacing, shape

Cool graphite in dark, cool paper grey in light, following Windows. Colour
belongs to state; it never says which kind a station is. A dot grid marks the
canvas and nothing else. Spacing 4, 8, 12, 16, 24, 32. Panels radius 14,
controls 8, chips 10. Nothing inside a rounded box draws its own border against
the corner: lists are divided by lines, not by cards in cards, and no side
stripes.

## Stations

| | Process | Agent |
|---|---|---|
| Shape | square corners (4 px), 6 px top bar | rounded (28 px) |
| Handles | square | round |
| Icon and word | chip icon, "process" | person icon, "agent" |

Size 166 x 120. Contents: kind, title, then either what the station does (when
nobody is there) or the run chips.

**Runs at a station.** A station never takes the colour of a run. Each chip has
its own state colour, tint and icon, and is a 44 px button that opens the run.

| Runs | Shown |
|---|---|
| 0 | one line saying what the station does |
| 1 or 2 | one chip each |
| 3 or more | the most urgent chip and a "+n" button with up to three state icons; it opens a list of all runs there |
| queue | one chip with a count ("3 queued") |

Urgency: waiting for you, failed, tooling failed, stalled, running, waiting for
CI, quiet, queued.

**Split and join** are narrow process stations labelled "split" and "join".

## Arrows

SVG paths of our own, right angles only, one label per arrow with the outcome
word. A loop back is routed below the stations. Labels sit on the line when it
runs down, above it when it runs across; an arrow never crosses a label other
than its own. Dotted: a failure path nothing has used (overview). In a run:
thick green taken, thick red sent back, thick dashed yellow and moving the
current one, thin dotted unused. Counts are part of the label ("passed 3x").

The owner is reached by a port, "Your desk", inside the canvas.

## Where positions come from

1. A flow has stored positions (x and y per station id) in a layout file beside
   the flow. It is not part of the flow's digest or signature: moving a box
   changes nothing about what runs.
2. A station without a stored position, or a flow without the file, is placed by
   one rule: the column is the longest path from the start, ignoring arrows that
   go back; stations in one column stack top to bottom in the order the flow
   declares their arrows; arrows that go back run below. No crossing
   minimisation.

The two flows drawn here use stored positions (the feature line in two rows).
The fallback rule is described, not prototyped.

## Room for the editor

Not designed. Reserved: the canvas panel is a row, so a 320 px side panel can
open at its right (the canvas pans in the rest, and on 960 px the panel lies
over it); handles already exist on every station edge; selection will use the
focus colour as an outline, which no state uses as a border.

## Screens

**Floor.** Desk, flow canvas with flow switch and Graph / List toggle, queue,
recently finished.

**Run.** In this order: "Your move" (what to do, the two links, what the app
cannot do), then the canvas with passes inside the stations, the time lanes
under it, the history and the recorded facts.

- Passes are 26 px squares with the state icon. A result for an older head is
  dashed and grey, and the station says "2 stale".
- Time lanes: one row per kind of time (agents, tests and CI, sent back,
  approving review, waiting for you) on one time axis, each with icon, words and
  total. Position and words carry it, not colour alone.
- History: newest first. Repeats of one event fold into one row with a button
  ("5 times since 12:47"). Stale CI results carry a "stale: old head" tag. "Load
  full history" at the end.
- Facts: last progress, worker lease, worktree hold, milestones, CI and review
  as controller records, verification, product direction, traceability.

**Small window.** Its own title bar (verdict, keep on top, open main window,
minimise, close). Groups: needs you, running, queue, recently finished, as rows
with number, title, state and reason. The first row has the pass ticks.

**Tray.** Five icons that differ by shape: outline mark (nothing needs you),
mark with a play wedge (running), solid yellow diamond (needs you), struck
circle (disconnected), three dots (WSL starting). The tooltip carries the
numbers; 16 px has no room for them. The icon never animates. Menu: open, small
window, notifications on or off, quit. Closing the window keeps the app in the
tray.

**Windows notification.** Title "Waiting for you: #651", one sentence with the
reason, buttons "Open run" and "Dismiss". Sent once when a run starts needing
the owner; several at once become one ("3 runs need you"). Not sent while the
main window has focus, never for running or finished work, and no button that
approves, merges or cancels. Windows draws the frame.

## States

| State | Icon | Words |
|---|---|---|
| queued | dashed circle | Queued |
| running | play triangle | Running |
| waiting for CI | hourglass | Waiting for CI |
| quiet, healthy | crescent | Quiet, healthy |
| stalled | flat line with a spike | Stalled |
| waiting for you | diamond with mark | Waiting for you |
| failed | crossed circle | Failed |
| tooling failed | wrench | Tooling failed |
| done | check | Done |
| cancelled | struck circle | Cancelled |

The desk holds waiting for you, failed, tooling failed and stalled.

| App state | Shown |
|---|---|
| nothing at all | the flow with what each station does; desk plain; one sentence on how to start |
| one run | the run's chip on the floor; its facts below; desk says nothing needs you and names the run |
| disconnected from WSL | dashed banner "You see data from 13:42, 14 min old", retry, ages frozen and marked "as of 13:42", motion stops |
| WSL is starting | the flow from the last session, a progress line, desk and lists say "Not known yet" |
| one unreadable feature | one line naming it in the desk and the queue; the rest is normal |

## Movement

| What | How long | What it explains |
|---|---|---|
| a dot travels an arrow, once | 600 ms | a run was handed to that station |
| dashes march on the current arrow of an open run | 1200 ms, repeating | where this run is waiting to go |
| a list row fades and slides into place | 200 ms | its state or order changed |
| the desk turns yellow | 240 ms | something now needs you |
| the "+n" list opens | 150 ms | where the list came from |
| a line sweeps while WSL starts | 1400 ms, repeating | still working |

Easing `cubic-bezier(.2,0,0,1)`. Nothing else moves. With reduced motion all of
it is off and the end state is shown at once; no information is lost. When the
window is hidden or minimised nothing moves, and missed changes are not replayed
when it comes back. The prototype shows the march, the dot (button "Replay a
handoff"), the list opening and the sweep; the row and desk transitions are
specified only.

## Parts

Tailwind and shadcn/ui: Card (panels), Button, ToggleGroup (flow, graph or
list), Popover (the "+n" list, "3 more"), Alert (disconnected), ScrollArea.
Stations, chips, arrows and time lanes are our own components: stations are
HTML boxes positioned over one SVG. No React Flow and no other graph library.

## Accessibility

Each station is a group named by title, kind and the runs there; chips are
buttons. The List view carries the same content as the graph. Focus is a 3 px
outline. Announcements are polite. Verdict in the window title and tray
tooltip.
