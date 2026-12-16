---
key: agentic-pipeline-rename
status: accepted
decided_by: janne
decided_at: 2026-11-20
scope: pyproject.toml
supersedes: none
evidence:
  - "Owner approval 2026-11-20: pivot from hermes-pipeline to a release-friendly, user-configurable agentic-pipeline"
  - "pyproject.toml declares the MIT license; the repository had no LICENSE file before this record"
  - "Owner decision 2026-11-30: full rename before publishing, no compatibility window"
enforced_by:
  - test:tests/test_legacy_names.py::test_no_legacy_names_in_tracked_files
---

# Rename to agentic-pipeline, configurable and releasable

## Decision

The project pivots from "hermes-pipeline" to a release-friendly, user-configurable "agentic-pipeline". Hermes runtime integration remains as one optional adapter.

### Names

- Distribution `agentic-pipeline`, import package `agentic_pipeline`.
- CLI `apipe`, with `apipe-mcp` and `apipe-dev-mcp`; MCP server keys `apipe` and `apipe-dev`.
- Environment prefix `APIPE_`; project directory `.apipe/`.
- `PIPELINE_GUARD_DISABLE` stays unchanged as the single bypass.
- The Hermes runtime's own `~/.hermes` and `HERMES_*` runtime variables are not renamed.

### Compatibility

None. The rename is complete in one step: the old `hpipe*` scripts, `HPIPE_*` variables, the `.hermes/` project directory and the `hermes_pipeline` import stop working. Existing installs re-run `apipe install claude --force` and move their `.hermes/` project files to `.apipe/`. (Amended 2026-11-30: the owner dropped the one-minor-release compatibility window planned on 2026-11-20 before publishing.)

### Configuration

One validated layer, in order: built-in defaults, user file `~/.config/agentic-pipeline/config.toml`, project manifest, `APIPE_*` environment. Each value's source is shown. Safety settings (guard rules, gates, protected branches, CI contract, vendored list, supply-chain, merge policy) are project-only and tighten-only: the user file and environment cannot loosen them. The vendored gate ladder reads only the committed manifest.

### Distribution

GitHub releases now. PyPI (trusted publishing) only after the installed wheel works without a checkout.

### Repository rename

The GitHub repository is renamed after the code, CLI and MCP names have changed.

## Scope

`pyproject.toml`: every rename PR changes the distribution name, scripts or version there, so each cites this record, while unrelated PRs rarely touch that file and are not forced to cite it.
