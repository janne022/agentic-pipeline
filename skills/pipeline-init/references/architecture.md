# Structure keys: `architecture`, `multi_project_orchestrator`

- `architecture`: `vertical-slice`, `layered`, `clean`, `modular-monolith`,
  `other`, `auto`. Default `vertical-slice`.
- `multi_project_orchestrator`: `aspire`, `none`, `auto`. Default `aspire`.

Ask `architecture` for every repo that has code. For the reasons behind each
value see the `clean-architecture` skill if installed (optional). Recommend the structure the code
already has: look at the top-level directories under each `facts.services`
entry; if there is none, recommend `vertical-slice`.

Ask `multi_project_orchestrator` only for repos with .NET services or several
services. If `settings` shows it `detected` as `aspire`, ask for confirmation.
Recommend `none` for a single service.
