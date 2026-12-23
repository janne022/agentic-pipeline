# Graph keys: `graph_at_init`, `graph_languages`, `service_agent_files`

- `graph_at_init`: `on`, `off`. Default `on`: build the code graph when the
  pipeline is set up.
- `graph_languages`: `python`, `typescript`, `tsx`, or `auto`. A list of those
  languages without duplicates. `facts.graph_languages` shows what was found.
- `service_agent_files`: `on`, `off`. Default `off`.

Ask `service_agent_files` only when `facts.services` has more than one entry.
Recommend `on` for several services with different stacks, `off` otherwise.

## AGENTS.md per service

With more than one service, `apipe docs agents --write` generates these files;
the template below is for a single service.

Write one file at `<dir>/AGENTS.md` for each entry of `facts.services`, in
order of `dir`. Skip the entry whose `dir` is `.` when the repo has a root
`AGENTS.md` already. Never overwrite an existing file: put the proposed addition
in the PR body.

Template, with the angle-bracket parts filled from the facts:

```markdown
# <dir>

Stack: <stack>.

Read the root AGENTS.md first. Rules here apply to this directory only.

- Run this service's tests before you push a change under <dir>.
- Keep changes inside <dir> unless the task says otherwise.
```

The template holds no install commands, dates or absolute paths. Use the
repo-relative `dir` from the facts.
