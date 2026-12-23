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

One app that shows work moving through the line and says when a person is
needed. It answers four questions, in this order:

1. Does something need me?
2. What is running, and is it healthy?
3. What waits?
4. What happened?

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
- A **run** is one feature going through a flow. A station can hold many runs
  in different states.

## Operating Context

The pipeline and its controller database and journal run in WSL. The app runs on
Windows and reads them over localhost. It polls, and loads nothing from another
server. WSL can be stopped, starting or unreachable.

## Capabilities and Constraints

Stage 1 (this design) is read-only: it shows recorded data and never approves,
merges, releases or cancels, also not from a notification. CI and review values
are the controller's records and are labelled so. The flow editor of stage 4
lives in the same app and has a reserved place, not a design.

The old board's create and edit actions and its three manual requests are not
drawn. They must be drawn or dropped by the owner before the old pages are
deleted.

Stations are HTML boxes and arrows are SVG paths of our own. No graph library.

## Evidence on Hand

`docs/board.md` defines the verdicts, the stall rule (20 minutes, or 3 empty
schedules) and what must not be lost. The design uses the run of issue 651
(PR 743) as example content; times and all other features are invented.

## Accessibility & Inclusion

- Everything in a graph is also in a list that works by keyboard and screen
  reader.
- State is carried by icon, text and colour together, never colour alone.
- Text contrast at least 4.5:1 in dark and light; lines and focus at least 3:1.
- Targets at least 44 px (Windows caption buttons are 46 px wide, 44 px high).
- No text below 13 px, and the canvas is never scaled below 1.
- Motion only explains a change; the app works without it.
- Verdict in the window title and tray tooltip; changes announced politely.
