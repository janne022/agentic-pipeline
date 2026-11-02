---
name: frontend-ux
description: "Build usable UI with journeys and verified states."
version: 0.1.0
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Frontend, UX, Accessibility, Journeys, Verification]
    related_skills: [gatekeeper]
---

# Frontend UX Skill

Trigger: use when building or changing user-facing UI — journeys, interaction states,
verification.

Start from what a person is trying to complete, define every state that journey can
reach, and verify those states from the accessibility tree and computed DOM before
looking at pixels. This skill owns usability behavior; `pipeline-worker` owns how the
work ships.

Before editing, load the referenced skill that owns the work in hand:
`impeccable` for visual direction and critique, `frontend-polish` for known-good
component patterns and contrast tooling, `dogfood` for exploratory QA, and
`web-ui-screenshots` for capture mechanics. Reuse their procedures; do not copy them
into this skill.

## When to Use

Use this skill for any task that creates or changes a user-facing interface. Do not use
it to select a visual style alone; start with `impeccable` when the task is chiefly
visual, then return here to prove the behavior is usable.

## A. Journeys over pages

UI work is specified in Gherkin under `.hermes/journeys/<feature>.feature`, selected
by manifest key `frontend.journeys_dir`. If the directory is absent, the journeys
pre-check is skipped, and the PR must say so; never report a silent pass. The
pre-check belongs inside the existing `e2e` job, not a separate gate.

```gherkin
Feature: Add a recipe
  A person saves a recipe so the planner can schedule it.

  Background:
    Given the pantry app is open on the recipes view

  Scenario: Add a recipe - happy path
    When I fill the recipe form with title "Pasta" and 4 ingredients
    And I submit the form
    Then "Pasta" appears in the recipe list
    And the form is closed

  Scenario: Add a recipe - validation failure
    When I submit the form with the title left empty
    Then the title field shows "Title is required" next to the field
    And the 4 ingredients I typed are still in the form
    And focus is on the title field

  Scenario: Add a recipe - server error
    Given the server rejects the save
    When I submit the completed form
    Then an error banner says the recipe was not saved and offers Retry
    And everything I typed is still in the form

  Scenario: Recipes - empty state
    Given I have no recipes
    Then I see "No recipes yet" with an Add recipe action
```

Validity is checkable:

1. One Feature is one capability a person completes, not one page or component.
2. Every feature with forms, lists, or network calls has at least one failure and one
   empty-state scenario. A happy-path-only feature is invalid.
3. Every Then is an observable UI state: what the person sees or can do next. "The API
   returns 201" is not a Then.
4. Scenario titles use `Capability - state` so pre-check can enumerate covered states.
5. Every Then maps to at least one machine assertion at V1 or later. Rephrase a Then
   that cannot be asserted.

**Page-description conversion is mandatory.** Given "build the settings page", do not
implement first. Enumerate the tasks a person completes there, write their journeys
including failure and empty states into `.hermes/journeys/`, post the derived journeys
on the task with "journeys: derived — corrections welcome, implementing against these",
then implement and add `journeys: derived` to the PR checklist. Never convert a page
description silently into one happy-path screen.

## B. Interaction rules R1-R7

"AX tree" below means roles, accessible names, and exposed states from the
accessibility tree. V0-V4 are verification ladder tiers.

### R1 — Every async action has idle, waiting, and failed states

**Violation:** submit spins for 30 seconds after a 500 and reports only in the console;
the person cannot tell that it failed.

**Deterministic check (V1):** force the request to fail, for example through CDP
`Fetch.failRequest`. Mid-flight, assert the trigger is disabled or `aria-busy`; after
failure, assert a visible alert/error in the AX tree with a Retry affordance, and
assert the trigger leaves its waiting state. Exercise idle too: the action is enabled
and distinguishable before it is triggered.

### R2 — Validation is inline, names the field, and preserves typed input

**Violation:** a toast says "Something went wrong", clears the form, and gives no clue
which field failed; the person must retype everything.

**Deterministic check (V1):** submit invalid input. For each invalid field assert
`aria-invalid=true`, adjacent error text bound through `aria-describedby`, and a message
that names the field or reason. Assert every input's `value` still equals what was
typed, and focus moves to the first invalid field. Use `frontend-polish`'s Zod
`safeParse` and path-targeted messages where the stack already supports them.

### R3 — Destructive actions require friction

**Violation:** one click permanently deletes the recipe with no confirmation or undo.

**Deterministic check (V1):** click Delete. Assert the object still exists and a dialog
names that exact object, with a destructive-styled confirmation. For soft delete,
assert Undo is available for at least 5 seconds and reverses the result. At V2, verify
the confirm button's resolved fill/foreground and required contrast, not its class name
or an image. `window.confirm` fails this rule for product UI because it cannot be
themed or name the object.

### R4 — Forms beyond eight visible input controls are stepped

**Violation:** a 14-field create dialog is one long scroll with one submit, inviting
abandonment.

**Deterministic check (V0 then V1):** V0 counts source `input`, `select`, and `textarea`
controls within each form/dialog and warns on the first adoption cycle. V1 counts
visible textbox, combobox, and spinbutton nodes in the route's AX tree; more than eight
requires 2-4 steps with progress, Back preserving state, and per-step validation.

### R5 — Exactly one primary action, predictably placed

**Violation:** two solid buttons compete, or "Save" is a ghost top-left link while
"Cancel" is solid.

**Deterministic check (V2):** assert exactly one element with the resolved primary fill
per view/dialog. Assert it is last in reading order: at the end of a dialog footer or
form, or at the conventional top-right page position in LTR. Compare bounding rects
with sibling actions and assert the primary fill's contrast against the surface is at
least as strong as the secondary action's.

### R6 — No dead ends

**Violation:** a blank area where a list should be, so the person cannot tell whether it
loaded, is empty, or broke; error pages offer no way forward.

**Deterministic check (V1):** mount with an empty fixture and assert an empty-state
container with a useful button/link in the AX tree. Force an error and assert Retry,
Back, or another recovery action. Search for a term guaranteed to match nothing and
assert "no matches for X" plus a clear-filters action.

### R7 — Never color alone; keyboard and focus are first class

**Violation:** a red-dot-only invalid chip, an invisible dark-theme focus ring, or a modal
that lets focus escape with Tab.

**Deterministic check (V1/V2/V3):** assert every status is paired with a text label or
icon exposed by its accessible name. Run axe `color-contrast` at V3. Walk Tab,
Shift+Tab, Enter, and Escape: assert order, a visible `:focus-visible` ring with at
least 3:1 contrast against adjacent colors, and Escape closing the dialog.

## C. Verification ladder V0-V4

Run cheap deterministic evidence first. Stop escalation for a behavior when its tier
passes; escalate because a tier failed or the question is visual.

| Tier | Evidence | Cost |
|---|---|---|
| V0 | Static source scan in the G0 job, **advisory warnings only**: R4 field counts, `window.confirm`/`alert(`, icon buttons without `aria-label`, list views without an empty-state path. Diff-scoped, never whole-repo | free |
| V1 | AX-tree assertions for every journey scenario: roles, names, disabled/`aria-busy`, error text, focus, and preserved input values | seconds |
| V2 | Computed styles and geometry: resolved contrast, pairwise bounding-rect occlusion, focus-ring contrast, and >=24x24 CSS px hit targets | seconds-minutes |
| V3 | axe-core at each journey end-state; critical and serious findings block | seconds |
| V4 | Vision/screenshot review of the real served build, marker-verified and never mid-transition | highest |

V1 uses the same data a screen reader receives, so it cannot mistake an invisible
control for a usable one. Drive the real served app rather than a Storybook mock.

For V2, run `frontend-polish`'s `scripts/check_contrast.py` on declared token pairs and
`scripts/contrast_audit_dom.js` in the served DOM; composite translucent ancestors,
and report unmeasured nodes as unmeasured, never as passes. Occlusion checks intersect
bounding rectangles of interactive elements and account for legitimate ancestor and
sibling geometry. Measure resolved values on real elements; an inlined Tailwind theme
variable can render correctly while absent from `:root`.

### V4 rules of engagement

1. Use `web-ui-screenshots` against the real served build, wait for target-view markers,
   hash outputs, and never capture a transition as a settled state.
2. **Every vision finding is a hypothesis until DOM-confirmed.** Name the selector or AX
   node and state transition that proves it.
3. **Vision invents numbers.** Re-measure every quantitative claim—contrast, overlap,
   font size, coordinates—through computed style or bounding rectangles.
4. Confirm structural claims such as clipping, overlap, or omission against DOM
   geometry, not pixels.
5. **No fix ships from pixels alone. An unconfirmable finding is dropped, not fixed.**
   Reporting that outcome is correct; fixing a nonexistent defect is not.

Before review, run one `dogfood` pass over the journey surfaces, checking the browser
console after navigation and every significant interaction. Behavior findings become
new scenarios in `.hermes/journeys/`: journeys grow instead of the report growing.

## D. Enforcement

**Task creation.** Intake pins `skills=["pipeline-worker", "frontend-ux"]` for every
user-facing UI task. Pinning aids dispatch but evaporates on reclaim, so the task body
must carry the relevant journeys and acceptance criteria; neither is load-bearing alone.

**V0 is advisory in v1.** The generic `g0-laziness` job carries the V0 static
scan as **warnings**, not blocking: `run_checks` fails only on a `FAIL` status, so
`ui-field-count`, `ui-native-confirm`, `ui-icon-button-no-label`, and
`ui-list-no-empty-state` are reported and never fail the gate. They are regex
heuristics, so the first adoption cycle can false-positive; promotion to
blocking is deferred until a measured noise rate justifies it. Suppress a hit
with `g0:allow:<rule> <reference>` on the offending line; a pragma without a
reference is itself a violation.

**V0 evidence is the diff, not the repository.** The scan sees only the ADDED
lines of CHANGED `.ts/.tsx/.js/.jsx/.mjs/.cjs` files. A long form, a native
confirm, an unlabelled icon button, or a list view that predates the diff is
invisible to it. A V0 miss is silent — never read a green V0 as proof the
repository is clean, and confirm R3/R4/R6 at V1 against the served DOM.

**What each V0 rule actually decides.** They are text patterns, so each one
states the boundary it refuses to cross, and a boundary is a miss, not a pass:
`ui-field-count` counts the controls strictly inside one `<form>`/`role="dialog"`
region, so controls on the same line after `</form>` belong to what follows;
`ui-icon-button-no-label` recognises only `svg`/`*Icon` children, so a
`<Trash2 />` button is a miss; `ui-list-no-empty-state` fires only on a `.map()`
whose JSX is on the same line or the lines its expression spans, and stays quiet
for a collection that cannot be empty (`Array.from({length: n})`, a module
CONSTANT with or without a leading underscore, a render already wrapped in
`{x ? … : null}`) and for a file that
already carries a length guard, an `Empty*`/`No*` component, or a similar
translation key. A `.filter(…)` result still fires, whether the binding is
named `rows` or `_rows` — that is the R6 dead end; only a provably non-empty
array literal, synthetic array, or object-key list silences it.

**CI-blocking in v1.** When `frontend.journeys_dir` exists, its pre-check runs
inside the declared `e2e` job: a `*.feature` stem with no `@journey:<stem>` tag
in the e2e sources FAILs the gate. R1/R2/R3/R5-R7 are asserted there at V1-V3.
Red journeys mean red CI; a repository `completion_contract` must
not complete until required checks pass on the exact head, and recovery is fix-forward,
never red merge or force-completion.

**Advisory/local in v1.** Run the ladder order, V2 DOM contrast and occlusion, the
computed focus checks, and the `dogfood` pass locally, then report the results. **Token
contrast (V2) is advisory/local in v1, run through the `frontend-polish` scripts, and
reported by the checklist line `contrast: 0 failures, or waived with reason`. The v1
`gates` schema keys remain exactly `lint`, `typecheck`, `unit`, `build`,
`contract_drift`, and `e2e`: there is no `contrast` gate key.** Promoting token
contrast to a blocking CI gate is a v2 schema change and is explicitly deferred.

### PR checklist lines (verbatim)

- [ ] journeys added/updated under `.hermes/journeys/` — every feature has failure + empty scenarios
- [ ] every async action verified in idle / waiting / failed states (R1)
- [ ] failed submit preserves typed input (R2)
- [ ] destructive actions name the object in a confirm, or undo within 5 s (R3)
- [ ] one primary action per view (R5)
- [ ] axe: 0 critical, 0 serious (V3); review each `incomplete` finding using evidence appropriate to its rule, measuring contrast for contrast findings — `incomplete` is not a pass
- [ ] contrast: 0 failures, or waived with reason (V2)
- [ ] vision findings, if any, each carry a DOM confirmation

**Reviewer rule.** `gatekeeper` must cite the affected journey scenario and/or numbered
R1-R7 rule for every UI behavior finding, with DOM/AX confirmation. A vision-only
finding without DOM confirmation is returned as unverified rather than fixed.

## Pitfalls

- A rendering check is not a usability check: happy-path AX presence says nothing about
  waiting, failure, empty, focus, or input preservation.
- Async verification without a controlled mid-flight assertion can miss a button that
  never entered a waiting state.
- A console-only error is invisible to the person using the interface.
- A story/mock proves component wiring, not the real served journey.
- A locally green `hpipe check` is advisory; exact-head CI is the repository authority.
- A screenshot can be internally consistent and still be the previous view, a blank
  widget, or a transition; marker, hash, and DOM checks decide.
- An inherited or undefined color can render as a silent pass/fail without a token name
  explaining why. Measure the resolved element.

## Verification

The implementation is complete only when every applicable journey scenario has V1
evidence; axe reports zero critical and serious findings; V2 quantities come from
computed style or bounding rectangles; the checklist is reported exactly; and each V4
finding names its DOM/AX proof. Record command output and waivers in the PR, and keep
the interaction evidence attached to the journey scenario it proves.
