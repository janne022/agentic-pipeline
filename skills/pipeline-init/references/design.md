# Design key: `design_workflow`

- `design_workflow`: `on`, `off`. Default `off`.

Ask only when `repo_kind` is `frontend` or `fullstack`. In the workflow, design
is decided and stored under `design/` before React is built. Details are in
`docs/design-workflow.md` of the pipeline repo (optional reading, not part of
this repository): read it there, do not copy it.

Recommend `on` for a product UI with its own look, `off` for an internal tool
or a UI that follows a ready component library. Say which reason applies.
