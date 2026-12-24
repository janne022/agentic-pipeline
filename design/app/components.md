# Components

The start of the gallery page (#848) and the parts list for the screens (#842).
Reference: `design/app/index.html`. Proposed, not approved.

Base: a shadcn/ui component, or "own". Every component takes data and callbacks
as props and fetches nothing (`docs/design-workflow.md`). Data names below are
what the screen needs, not an existing API.

Tabs: Fl Floor, Q Queue, Fw Flows, R Runs and one run, I Insights, S Settings,
all = every tab.

States every control has unless noted: rest, hover, focus (3 px outline),
disabled (dashed border, muted).

## Shell

| Component | Base | States | Data | Tabs |
|---|---|---|---|---|
| TitleBar | own (Tauri drag region) | narrow (logo only), wide (with name) | open tab, open run | all |
| TabNav | shadcn Tabs (as links) | current, with count, run tab | tabs, queue count, run id | all |
| CaptionButtons | own | hover, close hover | window controls | all, small window |
| DeskButton | shadcn Button | quiet, needs n (yellow), not known "?" | need count | all |
| ConnectionState | own | live with time, starting, disconnected | connection, last read | all |
| Banner | shadcn Alert | disconnected | age of data, retry interval | all |
| DeskSheet | shadcn Sheet | open, closed | DeskPanel | all |
| CommandPalette | shadcn Command in Dialog | results, no match, selected row | commands, flows, recent runs | all |
| KeysDialog | shadcn Dialog | open | key list | all |
| SmallWindow | own | needs you, nothing, starting, disconnected | needs, running, queue count | small window |

## Shared

| Component | Base | States | Data | Tabs |
|---|---|---|---|---|
| Button | shadcn Button | default, primary | label, action | all |
| SegmentedControl | shadcn ToggleGroup | pressed | options, value | Fl, Fw, R, S |
| Panel / PanelHeader | shadcn Card | plain, needs you (yellow) | title, note | all |
| StateLabel | own (Badge-like, icon and word) | the ten run states | state | all |
| VersionBadge | shadcn Badge | published vN, draft | flow version | Fw |
| Tag | shadcn Badge (outline, dashed) | plain | text | Q, R |
| EmptyBox | shadcn Card | with or without action | title, text, action | all |
| LoadingSteps | own | current step 1, 2, 3; never animated | step reached | all |
| ErrorBox | shadcn Alert (destructive) | with retry | what failed, what still works | all |
| LinkRow | shadcn Button (link) | hover underline | label, target | R, I |

## Desk

| Component | Base | States | Data | Tabs |
|---|---|---|---|---|
| DeskPanel | shadcn Card | needs you, nothing, one run, not known, with unreadable record | needs ordered by urgency | Fl, all (sheet) |
| DeskItem | own | first (tinted, with button), following, age frozen | run id, title, state, age, reason, what to do | Fl, sheet, small window |
| DeskBand | own | needs, nothing, not known | first need, count | Fl below 1260 px |
| YourMove | shadcn Card | waiting | decision, links, age | R |

## Canvas (#848)

| Component | Base | States | Data | Tabs |
|---|---|---|---|---|
| Canvas | own | pans, scaled 1 to 1.35 (Floor), draft (tint, frame), list alternative | flow, positions | Fl, Fw, R |
| FloorStation | own | process, agent; idle, with chips, with passes, current, trail step | station, runs at it or passes | Fl, R |
| RunChip | own | run state colours, "waiting for you" filled, queue count | run id, state | Fl |
| MoreRuns | shadcn Popover | closed, open | runs at a station | Fl |
| Pass | own | result state, stale (dashed) | result, head current or old | R |
| RepairMeter | own | used n of max | used, max | R |
| FlowStation | own | selected, connect target, problem, new in draft, current or visited in dry run | station, problems | Fw |
| OutcomeRow | own | connected, no arrow, connecting, picked in dry run, lights its arrow on hover or focus; button in a draft, focusable text when published | outcome, target | Fw |
| EndNode | own | end, desk reached, selected, target | kind of end | Fl, Fw, R |
| Arrow | own SVG, `layout()` in the prototype | plain, back (dashed), taken, sent back, current, unused, missing stub, lit | source, outcome, target | Fl, Fw, R |
| ArrowLabel | own | plain, strong | outcome word, count | Fl, R |
| HandoffMarker | own | travels once; absent with reduced motion | path | Fl |
| FlowThumbnail | own SVG | published, draft with new station | flow, positions | Fw |
| StationList | own | read only, editable (selects) | flow | Fl, Fw, R |

## Queue

| Component | Base | States | Data | Tabs |
|---|---|---|---|---|
| SlotBay | own | run state tint, free | run | Q |
| QueueRow | own (shadcn Button) | selected, waits for slot, blocked | position, run, flow, reason, blocker | Q |
| QueueDetail | shadcn Card with description list | blocked, blocking | chosen queue item | Q |
| SummaryList | own | queue, running, finished; empty, "n more" | runs | Fl, small window |

## Flows and editor

| Component | Base | States | Data | Tabs |
|---|---|---|---|---|
| FlowCard | shadcn Card as button | published, draft with author and change | flow, thumbnail | Fw |
| EditorBar | own | published, draft, missing n, disconnected | flow, counts | Fw |
| DraftRibbon | shadcn Alert | own draft, proposed by an agent, published | author, time, change | Fw |
| StationPalette | own toolbar of Buttons | wraps, one row when low | station types | Fw (draft) |
| ProblemsStrip | own | nothing missing, problems (buttons), connecting, warnings | problems, warnings | Fw |
| Inspector | own side panel | station, end, read only | chosen station, roles, flow | Fw |
| Field | shadcn Label, Input, Textarea, Select, Checkbox, RadioGroup | empty, filled, disabled | value | Fw, R, S |
| DryRunBar | own | choosing, stopped, ended | current station, outcomes, log | Fw |
| DiffView | own in ScrollArea | added, removed, skipped, no difference | two flow texts | Fw |
| PublishDialog | shadcn Dialog | blocked (missing), with warnings, ready | problems, warnings, difference | Fw |

## Runs, insights, settings

| Component | Base | States | Data | Tabs |
|---|---|---|---|---|
| RunFilters | shadcn Input, Select | with query, two ticked | filters | R |
| RunTable | shadcn Table, Checkbox | rows, no match, "load more" | run summaries | R |
| CompareTable | shadcn Table | same, differs (tinted and word) | two runs by station | R |
| TrailStepper | shadcn Button pair | whole trail, step n of m, ends disabled | handoffs of a run | R |
| TimeLanes | own | five kinds of time | intervals | R |
| History | own list | folded repeat, stale tag | events | R, Fl |
| Facts | own description list | value, none recorded | recorded facts | R |
| StationBars | own | rows with a number button | metric by station, period | I |
| CaseTable / CaseDetail | shadcn Table, Card, Breadcrumb | list, one case | cases | I |
| SettingRow | own | with switch, select, button or shown value | setting | S |
| Switch | shadcn Switch with "On"/"Off" text | on, off | value | S |
| LockedValue | own | off, unknown | value from the file | S |

## Own parts and their cost

Canvas, stations and arrows are the large work. Arrow layout is one function
(grid positions in, paths out) with no dependency and can be tested without a
screen: no path crosses a station, no two lanes coincide, every non-adjacent
arrow has its own entry point. Drag, connect mode and keyboard movement over the
canvas are also ours.
