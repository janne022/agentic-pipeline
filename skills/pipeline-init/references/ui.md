# UI keys: `ui_library`, `ui_styling`

Ask only when `repo_kind` is `frontend` or `fullstack`.

- `ui_library`: `shadcn`, `heroui`, `mui`, `radix`, `other`, `none`, `auto`.
- `ui_styling`: `tailwind`, `css-modules`, `vanilla-extract`,
  `styled-components`, `css`, `other`, `none`, `auto`.

Pick the library with the `pick-ui-library` skill if installed (optional;
`apipe install claude --design` adds it). It holds the curated list and the
reasons; do not repeat it here. Recommend what `facts.packages.ui` and
`facts.packages.styling` already show. If they show two libraries, the key is
undecided: name both and ask. A choice outside the allowed values is `other`;
say which one in the PR body.
