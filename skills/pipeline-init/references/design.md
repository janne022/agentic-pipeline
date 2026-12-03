# Design key: `design_workflow`

- `design_workflow`: `on`, `off`. Default `off`.

Ask only when `repo_kind` is `frontend` or `fullstack`. The workflow is
described in `docs/design-workflow.md` of the pipeline repo: design is decided
and stored under `design/` before React is built. Read it, do not copy it.

Recommend `on` for a product UI with its own look, `off` for an internal tool
or a UI that follows a ready component library. Say which reason applies.
