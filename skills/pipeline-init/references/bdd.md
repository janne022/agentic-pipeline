# Test keys: `bdd`, `bdd_runner`, `e2e_runner`

- `bdd`: `on`, `off`. Default `on`.
- `bdd_runner`: `cucumber-js`, `pytest-bdd`, `reqnroll`, `other`, `none`, `auto`.
- `e2e_runner`: `playwright`, `cypress`, `other`, `none`, `auto`. Only for
  `repo_kind` `frontend` or `fullstack`.

Ask `bdd_runner` only when `bdd=on`. If `facts.packages.bdd` already names a
runner, it is detected: ask for confirmation, not a choice.

## BDD packages by stack

| Stack | `bdd_runner` | Package | Install | Official docs |
| --- | --- | --- | --- | --- |
| JS / TS | `cucumber-js` | `@cucumber/cucumber` | `npm install --save-dev @cucumber/cucumber` | https://github.com/cucumber/cucumber-js/blob/main/docs/installation.md |
| Python | `pytest-bdd` | `pytest-bdd` | `pip install pytest-bdd` | https://pytest-bdd.readthedocs.io/en/stable/ |
| .NET | `reqnroll` | `Reqnroll` plus one execution package | `dotnet add package Reqnroll.MsTest` | https://docs.reqnroll.net/latest/installation/setup-project.html |

Notes, from those pages:

- The cucumber-js page documents `npm install` and `yarn add`; for `pnpm` or
  `bun` use that manager's add command for the same package. For a `uv` project
  use `uv add pytest-bdd` (https://docs.astral.sh/uv/concepts/projects/dependencies/).
- Cucumber must be a project dependency, not a global install.
- Reqnroll needs the package of the repo's test framework: `Reqnroll.NUnit`,
  `Reqnroll.MsTest`, `Reqnroll.TUnit` or `Reqnroll.xUnit`. The command above is
  the documented MsTest example; swap the suffix.

## Another stack

Search for a maintained, popular Gherkin or BDD package for that stack. Report
the evidence: package name, registry page, latest release date and docs URL. Do
not state an install command you have not read in the official docs. If no
package is good, say so and leave `bdd_runner` undeclared.

## E2E

For `e2e_runner`, recommend `playwright` unless `facts.packages.e2e` shows
another. Install steps are in the official docs, not here:
https://playwright.dev/docs/intro and
https://docs.cypress.io/app/get-started/install-cypress.
