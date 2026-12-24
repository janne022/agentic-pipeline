# Floor: the desktop app

Status: **proposed, not approved.** The owner chose the direction "Floor"; the
finished app has not been approved. There is no `design/APPROVED.md`, so nothing
is built from this yet.

- Reference: `design/app/index.html` (one clickable file; "Proto" in the title
  bar switches state and theme, simulates a handoff and runs the self-checks).
- Components: `design/app/components.md`.
- Tokens: `design/tokens/floor.tokens.json`, then `design/tokens/app.tokens.json`.
- Review: `design/critique/2026-12-24-app.md`.
- Penpot was not reachable: there are no Penpot pages and no PNG exports.

`design/floor/index.html` is the earlier study of the Floor tab alone. Where the
two differ, the app file counts.

## Idea

The line is a place. Stations sit on a calm canvas, work stands at them, and
arrows carry the outcome that leads along them. Outside the canvas is the
owner's desk. It is plain until something needs the owner, then yellow. The same
stations and arrows are drawn when a flow is run (Floor), looked back on (Run)
and changed (Flows).

## Window

| | |
|---|---|
| Smallest | 960 x 640 |
| Normal | 1280 x 800 |
| Small window | 380 x 640, always on top |

**Title bar** (45 px, drawn by us): logo, the name from 1260 px, the tabs Floor,
Queue (with its count), Flows, Runs, Insights, Settings, then the open run as
its own tab; drag area; the desk button with its count ("?" while not known);
command palette; connection state; small-window button; Windows caption buttons
(46 px wide, close red on hover).

| Width | Floor and Run |
|---|---|
| 1600 and up | three columns: desk or history, canvas, queue or facts |
| 1260 to 1599 | two columns: desk 296 px, canvas with the rest below |
| 960 to 1259 | one scrolling column; the desk folds into a band |

The other tabs are one scrolling column; a detail panel drops under its list
below 1260 px. Below 560 px the window is the small window. A window lower than
720 px gives the editor's canvas more room: tighter bars, the palette in one
row, problems and warnings side by side. The canvas is never scaled below 1: the
Floor grows up to 1.35, and every larger flow pans.

## Type

Segoe UI Variable, then Segoe UI. Run title 28/700, panel heading 22/700,
station and card title 18/600, body 15/400 at line height 1.5, lists 14, meta
13. Nothing below 13. Commands and file names in Cascadia Mono 13.

## Colour, spacing, shape

Cool graphite in dark, cool paper grey in light, following Windows unless set in
Settings. Colour belongs to state; it never says which kind a station is. One
extra colour, violet, means draft and nothing else. A dot grid marks a canvas
and nothing else. Spacing 4, 8, 12, 16, 24, 32. Panels radius 14, controls 8,
chips 10, cards and queue bays 12. Borders are the same on all four sides,
except the top bar of a process station, which has square corners under it. No
side stripes, no cards in cards.

## Stations

| | Process | Agent |
|---|---|---|
| Shape | square top, 4 px bottom corners, 6 px top bar | rounded (28 px on the Floor, 24 px in a flow) |
| Handles | square | round |
| Icon and word | chip icon, "process" | person icon, "agent" |

**On the Floor and in a run** (166 x 120): kind, title, then what the station
does, the run chips, or the passes of this run. A station never takes the colour
of a run. Three or more runs show the most urgent chip and "+n", which opens the
list. The queue is one chip with a count.

**In a flow** (184 wide): kind and title, then one row per outcome (44 px)
naming where it leads, then a footer with the limits. The outcome row is the
handle: it is what gets focus, shows "no arrow" in the stalled colour, and lights
its arrow. An end (Stop, Your desk, Merged, Done) is a dashed pill.

## Arrows

SVG paths of our own, right angles only.

**Floor and run:** fixed positions, one label per arrow with the outcome word.
Dotted: a failure path nothing has used. In a run: thick green taken, thick red
sent back, thick dashed yellow the current one; counts are part of the label.

**Flows:** stations stand on a grid (column 256, rows as high as their tallest
station). Arrows run only in the gutters between columns and the channels
between rows.

- An arrow to the next column goes through the gutter and enters the left side.
- Any other arrow has its own x in the gutter right of its source, its own lane
  in the channel beside the target's row, and its own entry point on the
  target's top or bottom. Lanes are ordered for the fewest crossings. In one
  gutter two arrows share an x only when the rows they pass do not meet.
- Dashed: the arrow goes back. Missing: a short dotted stub.
- The arrow of an outcome under the pointer or focus turns the focus colour,
  4 px, and is drawn on top.

## Positions

A flow has stored grid positions in a layout file beside it. It is not part of
the flow's digest or signature. A station without a position is placed by one
rule: column = longest path from the start, ignoring arrows that go back;
stations in one column stack in the order the flow declares their arrows. The
rule is described, not prototyped.

## Tabs

**Floor.** The desk, the flow with its switch (Feature, Research) and Graph /
List, the queue, recently finished; on wide windows also running now and latest
events.

**Queue.** The writing slots as bays, the waiting runs in order with the reason,
and the chosen one with what blocks it and what it blocks. Changing the order
and starting do not exist yet, so nothing is drawn for them.

**Flows.** A gallery of flows as small drawings (a draft has a dashed violet
border, its author and what changed). One flow opens as the editor: bar (back,
name, published or draft, Graph / List, dry run, difference, publish), a line
that says which of the two you see, the station palette, what is missing and
what is risky, the canvas, and the station inspector at the right. Published is
read only.

- **Station creator:** kind, type or role, script or task, inputs, outcomes and
  their arrows, "tooling failed" and "unknown", repeatable, visits, retry, time
  limit, place. What a role may do is shown, not edited.
- **Draft:** violet tint and dot grid, 3 px dashed frame.
- **Publish:** shows what is missing (and links to it), warnings, what stays
  whatever is drawn, and the text difference; then "Sign and publish".
- **Dry run:** you say each outcome; the path and the current station light up.
  Nothing runs and no marker moves.
- Without a mouse: Enter on an outcome, arrows to the station, Enter. Shift with
  arrows moves a station. Drag by the title moves it by mouse.

**Runs and one run.** History with search, state and flow filters; two ticked
runs compare station by station. One run: "Your move", the canvas with passes,
Previous and Next along its trail (the step's arrow and station light up), time
lanes, history, recorded facts.

**Insights.** Defects let through and times you stepped in, by station; repeating
patterns. A number opens its cases, a case opens its run.

**Settings.** WSL distro and repository; auto-merge and the paths left to the
owner, shown and changed only in the file; notifications, small window on top,
start with Windows, theme, keys; version and update.

**Everywhere.** The desk opens as a sheet (D). Command palette (Ctrl K). Keys 1
to 6 for the tabs.

**Small window, tray, notification.** Small window: verdict in its title bar,
needs you, running, the queue button. Tray icons differ by shape (nothing,
running, needs you, disconnected, starting) and never animate; the menu has
open, small window, notifications, quit. One Windows notification when a run
starts needing the owner, with "Open run" and "Dismiss"; never for running or
finished work. Tray and notification are specified here, not prototyped.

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
| empty | what appears here and how to start; the Floor still draws the flow |
| loading (WSL starting) | three still steps: start WSL, reach the pipeline, read the journal, with the current one marked; desk says "Not known yet" |
| disconnected | dashed banner with the age of the data, retry; ages frozen; editing and publishing off; nothing moves |
| error | a red box naming the file or record that cannot be read and what still works |
| very full | counts stay true; lists scroll; "n more" leads to the full list; a flow of 200 stations pans |
| needs you | the desk turns yellow, its count in the title bar, window title and tray |

"Not known" never looks like "nothing".

## Movement

| What | How long | What it explains |
|---|---|---|
| a marker travels an arrow, once; the station takes it | 600 ms, 240 ms | a run really was handed to that station |
| the desk turns yellow | 240 ms | something now needs you |
| a list row moves to its new place | 200 ms | its state or order changed |
| the "+n" list opens | 150 ms | where the list came from |

Easing `cubic-bezier(.2,0,0,1)`. Nothing repeats and nothing moves without an
event, so an idle window costs no animation. Connecting an arrow, a dry run and
stepping a trail only light the path. With reduced motion, a hidden window or a
lost connection nothing moves; the end state is shown and missed handoffs are not
replayed. The desk, row and list transitions are specified, not prototyped.

## Parts

Tailwind and shadcn/ui for the standard controls; our own canvas, stations,
arrows and time lanes. No graph library, no watermark. Per component:
`design/app/components.md`.

## Accessibility

Everything on a canvas is also a list. A station is a group named by title and
kind; chips and outcomes can be reached by Tab. Focus is a 3 px outline. State
is icon, word and colour together. Text is at least 4.5:1 in dark and light (the
prototype measures all visible text). Targets are at least 44 px. Announcements
are polite.
