# Product

<!-- impeccable:product-schema 1 -->

## Platform

desktop (Windows, built with Tauri)

## Users

One user: the owner of a repository, on a Windows PC. The app stays open for
hours beside other work, often as the small always-on-top window or only as a
tray icon, sometimes maximised. They glance at it far more often than they study
it. Nobody else is an audience.

## Product Purpose

One app that shows work moving through the line, says when a person is needed,
and lets the owner shape the line. It answers, in this order:

1. Does something need me?
2. What is running, and is it healthy?
3. What waits?
4. What happened?
5. Which station should be changed, and how?

A change that makes a later question easier at the cost of an earlier one is
wrong. "Not known" (disconnected, starting) must never look like "nothing".

## The model on the screen

- A **station** is the one building block. It is a **process** (script, check,
  CI, wait, question to the owner, merge, another flow) or an **agent** (a role
  with a task). CI and review are stations like any other.
- A station ends with exactly one **outcome**. Each arrow carries the outcome
  that leads along it. Code decides the next station, never a model.
- A **flow** is any graph of stations, with loops, splits and joins. The app
  draws what the flow says, not a fixed line. A station with a limit shows how
  much of it is used ("2 of 2").
- A flow is **published** (runs use it, signed by the owner) or a **draft**
  (nothing runs it). An agent may propose a draft; only the owner publishes.
- A **run** is one feature going through a flow. A station can hold many runs
  in different states.
- Some things are built into merging and are not stations: the safety checks,
  the exact commit, the owner's say over changes to the line, the branch rules.
  No flow can remove them.

## Tabs

Floor (live), Queue, Flows (with the station editor), Runs, Insights, Settings,
and the open run. The desk is reachable from each.

## Operating Context

The pipeline and its controller database and journal run in WSL. The app runs on
Windows and reads them over localhost. It polls, and loads nothing from another
server. WSL can be stopped, starting or unreachable.

## Capabilities and Constraints

- The app never approves, merges, releases or cancels a run, also not from a
  notification. CI and review values are the controller's records and are
  labelled so.
- Auto-merge and the paths left to the owner are shown; they are changed in the
  file, by the owner.
- The one thing the design writes is a flow: edit a draft, discard it, sign and
  publish it. This is designed, not built, and needs engine support the design
  does not assume to exist.
- Changing the queue order and starting a run are later functions and are not
  drawn.
- The old board's create and edit actions and its three manual requests are not
  drawn. The owner must have them drawn or dropped before the old pages are
  deleted.
- Stations are HTML boxes and arrows are SVG paths of our own. No graph library.

## Evidence on Hand

`docs/board.md` defines the verdicts, the stall rule (20 minutes, or 3 empty
schedules) and what must not be lost. The data in the prototype is made up as an
example: run numbers, titles, counts, times and flows are not real records.

## Accessibility & Inclusion

- Everything in a graph is also in a list that works by keyboard and screen
  reader.
- State is carried by icon, text and colour together, never colour alone.
- Text contrast at least 4.5:1 in dark and light; lines and focus at least 3:1.
- Targets at least 44 px (Windows caption buttons are 46 px wide, 44 px high).
- No text below 13 px, and a canvas is never scaled below 1.
- Motion only explains a real change; the app works without it, and an idle
  window does not animate.
- Verdict in the window title and tray tooltip; changes announced politely.
