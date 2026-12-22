# Ticket 748-pipeline-widget: Pipeline widget: a live view of the current run (#748)

issue: none
branch: none

## Goal
Issue #748: a small read-only widget page that shows at a glance what the pipeline is doing and whether it is stuck, served by the existing `apipe board` server at `/widget`.

## Requirements
1. Read issue #748, src/agentic_pipeline/local_board.py, local_board.html, docs/board.md, PRODUCT.md and DESIGN.md if present, and the surface notes under .impeccable/surfaces. The widget reuses the board's visual language; no new design system, framework, font or dependency.
2. `GET /widget` serves a new self-contained page (src/agentic_pipeline/local_widget.html; make sure it is packaged like local_board.html). Same loopback Host check and security headers. The page gets no board token and sends GET requests only.
3. Data: one new GET endpoint with a bounded, allow-listed payload. Reuse `board_feature` and `board_event`; lease ids, idempotency keys, event details and tokens never leave the server. Do not weaken existing endpoints.
4. The main feature is the one with the latest journal event. Show its title or id, five steps (worker, verification, CI, review, merge decision) with done, current and problem states, the time since the last change, whether a worker is active, the PR link when repository and number are known, and the last few events in plain words. List other features in one line each.
5. Put the state logic (step, stalled, needs the owner) in one pure Python function with table tests, not in the page. Repeated empty `MILESTONE_SCHEDULED` events are not progress: the 94 of live run 4 must not make it look alive. Say in words why something counts as stalled and since when; put the threshold in one named constant.
6. The database can only say what was recorded. Never claim that a process is running or dead. CI and review values are the controller's records; label them so.
7. Refresh about every 5 seconds, paused while hidden. Keep the last data on an error and show clearly that it is old. Empty database: a short hint how to start.
8. Works from 320 px wide, light and dark, keyboard and screen reader (no live region that speaks on every refresh), and with reduced motion. State is never shown by colour alone. All database text is inserted as text, never as HTML.
9. docs/board.md: how to start it against the default database, and how to open it as its own small window on Windows with the pipeline in WSL (for example Edge or Chrome `--app=http://127.0.0.1:8765/widget`).
10. Look at it in the browser at 320 and 420 px, light and dark, with fixture data for each state, and save the screenshots under .apipe/scratch/ (not committed). Name their paths in the report.

## Acceptance
- [ ] Table tests of the state function: active, waiting for CI, stalled by empty schedules (run 4's shape), QA defects, needs the owner, finished, no features.
- [ ] Tests: `/widget` and its endpoint refuse a wrong Host and POST; the payload has no lease id, idempotency key or token.
- [ ] Test: a title that contains HTML is shown as text.
- [ ] Seen in the browser in every state, and with the server stopped.
- [ ] `wsl_pytest tests/test_local_board.py tests/test_architecture.py` plus the new test file passes (state counts).

## Files
- src/agentic_pipeline/local_board.py
- src/agentic_pipeline/local_widget.html
- docs/board.md
- tests

## Out of scope
- Any write or lifecycle action. Changes to the existing board page beyond at most one link.
- Publishing data outside the machine.

## Decisions
- `user-extensions`
- Run the decision-citation gate and cite anything else it names.
